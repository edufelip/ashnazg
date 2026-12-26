import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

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
