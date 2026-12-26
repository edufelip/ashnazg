import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from scripts.workflows import fleet


ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "examples/workflows/fleet_worker.py"


class FleetContractTests(unittest.TestCase):
    def test_main_rejects_unknown_verb(self):
        self.assertEqual(fleet.main(["unknown"]), 2)

    def test_private_context_has_port_and_sanitized_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            with fleet.FleetCoordinator(workspace=Path(tmp), workers=1) as coordinator:
                worker = coordinator.prewarm()[0]
                self.assertEqual(worker.workspace.stat().st_mode & 0o777, 0o700)
                self.assertTrue(1024 <= worker.port < 65536)
                self.assertEqual(worker.environment["ASHNAZG_FLEET_WORKER"], worker.worker_id)
                self.assertNotIn("ANDROID_SERIAL", worker.environment)
                self.assertNotIn("ASHNAZG_TOKEN", worker.environment)
                self.assertNotIn("ASHNAZG_AGENT_ADDR", worker.environment)

    def test_job_selection_reuses_suite_queue_locks_and_dependencies(self):
        with tempfile.TemporaryDirectory() as tmp:
            coordinator = fleet.FleetCoordinator(workspace=Path(tmp), workers=1)
            jobs = [
                fleet.WorkItem("ready", locks=("shared",)),
                fleet.WorkItem("blocked", needs=("missing",)),
                fleet.WorkItem("other", estimate_ms=20),
            ]
            self.assertEqual(
                coordinator.select(jobs, succeeded=set(), held=set()).key, "other"
            )
            coordinator.close()

    def test_local_process_result_is_not_device_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = fleet.run_local(
                [sys.executable, str(WORKER), "--sleep-ms", "0"],
                workspace=Path(tmp),
            )
            self.assertEqual(result["evidence_scope"], "local_process")
            self.assertFalse(result["device_evidence"])
            self.assertEqual(result["device_evidence_records"], [])

    def test_parallel_workers_overlap_and_are_distinct(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = fleet.run_local(
                [sys.executable, str(WORKER), "--sleep-ms", "100"],
                workspace=Path(tmp), workers=8, items=8, prewarm=8,
            )
            self.assertEqual(result["status"], "passed")
            rows = result["results"]
            self.assertEqual(len(rows), 8)
            self.assertEqual(len({row["workspace"] for row in rows}), 8)
            self.assertEqual(len({row["port"] for row in rows}), 8)
            self.assertEqual(len({row["lease_id"] for row in rows}), 8)
            starts = [row["started_ns"] for row in rows]
            ends = [row["finished_ns"] for row in rows]
            self.assertLess(max(starts), min(ends), "workers did not overlap")

    def test_prewarmed_reuse_stays_under_two_seconds(self):
        with tempfile.TemporaryDirectory() as tmp:
            coordinator = fleet.FleetCoordinator(workspace=Path(tmp), workers=1)
            coordinator.prewarm(1)
            durations = []
            for index in range(5):
                started = time.monotonic()
                row = coordinator.run_item(
                    fleet.WorkItem(f"warm-{index}"),
                    [sys.executable, str(WORKER), "--sleep-ms", "0"],
                )
                self.assertEqual(row["status"], "passed")
                durations.append(time.monotonic() - started)
            elapsed = max(durations)
            coordinator.close()
            self.assertLess(elapsed, 2.0, f"warm reuse took {elapsed:.3f}s")

    def test_reuse_resets_home_temp_cache_and_state(self):
        program = """
import os
from pathlib import Path
for key in ("HOME", "TMPDIR", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME"):
    marker = Path(os.environ[key]) / "previous-job"
    marker.touch(exist_ok=False)
"""
        report = fleet.run_local([sys.executable, "-c", program], workers=1, items=2, prewarm=1)
        self.assertEqual(report["status"], "passed")
        self.assertTrue(report["cleanup"])

    def test_unverified_stop_preserves_running_marker_and_lease(self):
        with fleet.FleetCoordinator(workers=2) as coordinator:
            worker = coordinator.prewarm(2)[0]
            with mock.patch.object(worker, "_finish_process", return_value=False):
                result = worker.run(fleet.WorkItem("first", locks=("shared",)),
                                    [sys.executable, "-c", "pass"], timeout=5)
                self.assertFalse(result["cleanup"])
                self.assertIn("shared", coordinator.broker.held_locks)
                marker = json.loads((worker.workspace / fleet.MARKER_NAME).read_text())
                self.assertEqual(marker["state"], "running")
                rows = coordinator.run([fleet.WorkItem("second", locks=("shared",))],
                                       [sys.executable, "-c", "pass"])
                self.assertEqual(rows[0]["status"], "blocked")
            self.assertTrue(worker.close())
            self.assertFalse(coordinator.broker.held_locks)

    def test_failed_release_blocks_dependent_work(self):
        with mock.patch.object(fleet.LeaseBroker, "release", return_value=False):
            jobs = [fleet.WorkItem("first"), fleet.WorkItem("next", needs=("first",))]
            report = fleet.run_local([sys.executable, "-c", "pass"], work_items=jobs)
        self.assertEqual(report["status"], "failed")
        self.assertFalse(report["cleanup"])
        self.assertEqual([r["status"] for r in report["results"]], ["infrastructure_error", "blocked"])

    def test_mobile_verification_pins_cli_identity_and_refuses_failed_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = root / "suite-command"
            binary.write_text("#!/usr/bin/env python3\nprint(" + repr(json.dumps(
                {"status": "passed", "run_id": "run-a", "manifest_sha256": "a"*64})) + ")\n")
            binary.chmod(0o700)
            with mock.patch("scripts.suite_evidence.verify", return_value={"status": "passed", "expected": 1}) as verify, \
                    mock.patch.object(fleet.FleetCoordinator, "close", return_value=False):
                with tempfile.TemporaryDirectory() as workspace:
                    report = fleet.run_mobile(binary, root, ["emulator-5554"], binary, binary,
                                              root / "output", workspace=Path(workspace))
            verify.assert_called_once_with(root.resolve() / "output", "run-a", "a"*64)
            self.assertEqual(report["status"], "failed")
            self.assertFalse(report["verified"])
            self.assertEqual(report["device_evidence_records"], [])

    def test_mobile_admission_and_only_assigned_workers_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
                os.environ, {"ASHNAZG_KEEP_INTERACTIVE": "1", "CI": "1"}):
            root = Path(tmp)
            binary = root / "suite-command"
            binary.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
assert os.environ["ASHNAZG_KEEP_INTERACTIVE"] == os.environ["CI"] == "1"
out = Path(sys.argv[sys.argv.index("--output")+1])
out.mkdir()
identity = {"run_id": "run-a", "manifest_sha256": "b" * 64}
(out / "0.assigned").write_text(json.dumps(dict(identity, worker_id="w1")))
print(json.dumps(dict(identity, status="passed")))
""")
            binary.chmod(0o700)
            with mock.patch("scripts.suite_evidence.verify", return_value={"status": "passed", "expected": 1}):
                report = fleet.run_mobile(binary, root, ["emulator-5554", "emulator-5556"],
                                          binary, binary, root / "output")
            self.assertEqual(report["status"], "passed", report)
            self.assertEqual(report["device_evidence_records"], [{"serial": "emulator-5556"}])

    def test_failed_child_still_cleans_workspace_and_lease(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = fleet.run_local(
                [sys.executable, "-c", "import sys; sys.exit(7)"],
                workspace=Path(tmp),
            )
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["results"][0]["status"], "failed")
            self.assertTrue(result["results"][0]["cleanup"])
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_same_lock_is_serialized_without_duplicate_leases(self):
        with tempfile.TemporaryDirectory() as tmp:
            items = [fleet.WorkItem(f"same-{index}", locks=("shared",)) for index in range(4)]
            result = fleet.run_local(
                [sys.executable, str(WORKER), "--sleep-ms", "10"],
                workspace=Path(tmp), workers=4, work_items=items,
            )
            self.assertEqual([row["status"] for row in result["results"]], ["passed"] * 4)
            self.assertEqual(len({row["lease_id"] for row in result["results"]}), 4)

    def test_raw_child_output_is_hashed_not_returned(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = fleet.run_local(
                [sys.executable, "-c", "print('fleet-secret-output')"],
                workspace=Path(tmp),
            )
            row = result["results"][0]
            self.assertNotIn("fleet-secret-output", row)
            self.assertEqual(len(row["stdout_sha256"]), 64)

    def test_mobile_command_is_one_explicit_execute_invocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            suite = root / "suite"
            suite.mkdir(mode=0o700)
            agent = root / "agent.apk"
            fixture = root / "fixture.apk"
            agent.write_bytes(b"agent")
            fixture.write_bytes(b"fixture")
            command = fleet.build_mobile_command(
                Path(sys.executable), suite, ["emulator-5554", "emulator-5556"],
                agent, fixture, root / "fresh-output",
            )
            self.assertEqual(command[1:5], ["test", str(suite), "--execute", "--workers"])
            self.assertEqual(command.count("--serial"), 2)
            self.assertIn("--split", command)
            self.assertEqual(command[command.index("--api") + 1], "35")
            self.assertEqual(command[command.index("--abi") + 1], "x86_64")

    def test_recover_only_removes_dead_owned_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            foreign = root / "foreign"
            foreign.mkdir(mode=0o700)
            marker = root / ("a" * 32 + "-worker-1")
            marker.mkdir(mode=0o700)
            (marker / fleet.MARKER_NAME).write_text(json.dumps({
                "schema": 1,
                "run_id": "a" * 32,
                "owner_pid": 0,
                "process_pid": 0,
                "worker_id": "worker-1",
            }))
            live = root / ("b" * 32 + "-worker-2")
            live.mkdir(mode=0o700)
            (live / fleet.MARKER_NAME).write_text(json.dumps({
                "schema": 1,
                "run_id": "b" * 32,
                "owner_pid": os.getpid(),
                "process_pid": 0,
                "worker_id": "worker-2",
            }))
            self.assertEqual(fleet.recover(root), 1)
            self.assertTrue(foreign.exists())
            self.assertFalse(marker.exists())
            self.assertTrue(live.exists())

    def test_rejects_more_than_eight_workers(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                fleet.FleetCoordinator(workspace=Path(tmp), workers=9)

    def test_thousand_private_cycles_leave_zero_leakage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for _ in range(1000):
                coordinator = fleet.FleetCoordinator(workspace=root, workers=1)
                coordinator.prewarm()
                coordinator.close()
                self.assertEqual(list(root.iterdir()), [])
            self.assertEqual(fleet.recover(root), 0)

    def test_cli_module_exercise(self):
        with tempfile.TemporaryDirectory() as tmp:
            completed = subprocess.run(
                [sys.executable, "-m", "scripts.workflows", "fleet",
                 "--workspace", tmp, "--workers", "2", "--items", "2",
                 "--prewarm", "2", "--command", sys.executable, str(WORKER),
                 "--sleep-ms", "5"],
                cwd=ROOT, capture_output=True, text=True, timeout=30,
                env={k: v for k, v in os.environ.items()
                     if k not in {"ANDROID_SERIAL", "ASHNAZG_TOKEN", "ASHNAZG_AGENT_ADDR"}},
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            output = json.loads(completed.stdout)
            self.assertEqual(output["evidence_scope"], "local_process")
            self.assertFalse(output["device_evidence"])


if __name__ == "__main__":
    unittest.main()
