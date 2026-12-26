from __future__ import annotations

import contextlib
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from scripts.workflows import grid


ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "examples/workflows/grid_worker.py"


def _tmpdir() -> tempfile.TemporaryDirectory:
    requested = os.environ.get("TMPDIR")
    directory = requested if requested and Path(requested).is_dir() else None
    return tempfile.TemporaryDirectory(dir=directory)


def _host(*, capacity: int = 4, host_id: str = "linux", trusted: bool = True) -> grid.HostSpec:
    return grid.HostSpec(
        host_id,
        "linux_android",
        ("android", "simulator"),
        capacity=capacity,
        trusted=trusted,
    )


def _request(session_id: str, *, sleep_ms: int = 0, secret: str = "", **kwargs) -> grid.SessionRequest:
    command = [
        sys.executable,
        str(WORKER),
        "--sleep-ms",
        str(sleep_ms),
        "--marker",
        session_id,
    ]
    if secret:
        command.extend(("--secret", secret))
    return grid.SessionRequest(session_id, tuple(command), capabilities=("android",), **kwargs)


class GridContractTests(unittest.TestCase):
    def test_host_families_and_public_summary_omit_endpoint(self):
        hosts = (
            grid.HostSpec("linux", "linux_android", ("android", "simulator")),
            grid.HostSpec("apple", "apple_silicon_android", ("android", "simulator", "arm64")),
            grid.HostSpec("ios", "mac_ios", ("ios", "simulator")),
            grid.HostSpec("physical", "physical_ios", ("ios", "physical"), runner="ssh",
                          endpoint="lab.example.invalid", physical=True, evidence_scope="device"),
        )
        self.assertEqual([host.platform for host in hosts], [
            "linux_android", "apple_silicon_android", "mac_ios", "physical_ios",
        ])
        self.assertNotIn("endpoint", hosts[-1].public())
        self.assertEqual(hosts[-1].public()["evidence_scope"], "device")

    def test_capability_and_capacity_scheduling(self):
        with _tmpdir() as tmp:
            root = Path(tmp)
            with grid.GridScheduler([_host(capacity=2)], workspace=root, max_sessions=4) as scheduler:
                report = scheduler.run([_request(f"capacity-{index}", sleep_ms=30) for index in range(6)])
            self.assertEqual(report["status"], "passed", report)
            self.assertTrue(report["cleanup"])
            self.assertEqual(len(report["results"]), 6)
            self.assertEqual(len({row["lease_id"] for row in report["results"]}), 6)
            self.assertTrue(all(row["evidence_scope"] == "host_simulation" for row in report["results"]))
            self.assertFalse(report["device_evidence"])
            self.assertEqual(list((root / "sessions").iterdir()), [])

    def test_twenty_concurrent_sessions_use_actual_isolated_processes(self):
        """Stress admission with twenty real child processes, not a mock runner."""

        with _tmpdir() as tmp:
            root = Path(tmp)
            barrier = root / "ready"
            barrier.mkdir(mode=0o700)
            requests = [
                grid.SessionRequest(
                    f"stress-{index}",
                    (sys.executable, str(WORKER), "--barrier-dir", str(barrier.resolve()),
                     "--barrier-size", "20", "--secret", "stress-secret"),
                    capabilities=("android",),
                )
                for index in range(20)
            ]
            started = time.monotonic_ns()
            with grid.GridScheduler([_host(capacity=20)], workspace=root, max_sessions=20) as scheduler:
                report = scheduler.run(requests)
            elapsed = (time.monotonic_ns() - started) / 1_000_000_000
            self.assertEqual(report["status"], "passed", report)
            self.assertTrue(report["cleanup"])
            self.assertEqual(len(report["results"]), 20)
            markers = list(barrier.glob("*.ready"))
            self.assertEqual(len(markers), 20)
            self.assertEqual({path.read_text(encoding="utf-8") for path in markers},
                             {request.session_id for request in requests})
            self.assertEqual(len({row["lease_id"] for row in report["results"]}), 20)
            self.assertTrue(all(row["runner"]["cleanup_verified"] for row in report["results"]))
            runner_starts = [row["runner"]["started_ns"] for row in report["results"]]
            runner_finishes = [row["runner"]["finished_ns"] for row in report["results"]]
            self.assertLess(max(runner_starts), min(runner_finishes), "sessions did not overlap")
            self.assertLess(elapsed, 8.0, f"20-session stress run took {elapsed:.2f}s")

    def test_output_is_hashed_and_secrets_are_not_in_report(self):
        with _tmpdir() as tmp:
            with grid.GridScheduler([_host()], workspace=Path(tmp)) as scheduler:
                report = scheduler.run([_request("secret-output", secret="do-not-log-this")])
            encoded = json.dumps(report, sort_keys=True)
            self.assertNotIn("do-not-log-this", encoded)
            row = report["results"][0]
            self.assertEqual(len(row["runner"]["stdout_sha256"]), 64)
            self.assertNotIn("command", row)

    def test_untrusted_and_physical_hosts_fail_closed(self):
        with _tmpdir() as tmp:
            request = _request("untrusted")
            with grid.GridScheduler([_host(trusted=False)], workspace=Path(tmp)) as scheduler:
                report = scheduler.run([request])
            self.assertEqual(report["status"], "blocked")
            self.assertEqual(report["results"][0]["status"], "blocked")

        physical = grid.HostSpec("phone", "physical_android", ("android", "physical"), physical=True)
        with _tmpdir() as tmp:
            request = _request("phone", platform="physical_android", physical=True)
            with grid.GridScheduler([physical], workspace=Path(tmp), allow_physical=False) as scheduler:
                report = scheduler.run([request])
            self.assertEqual(report["status"], "blocked")
            self.assertIn("physical", report["results"][0]["error_code"])

        with _tmpdir() as tmp:
            request = _request("phone-ok", platform="physical_android", physical=True)
            with grid.GridScheduler([physical], workspace=Path(tmp), allow_physical=True) as scheduler:
                report = scheduler.run([request])
            self.assertEqual(report["status"], "passed", report)
            self.assertFalse(report["device_evidence"])
            self.assertEqual(report["evidence_scope"], "host_simulation")
            self.assertEqual(report["configured_evidence_scopes"], ["device"])

    def test_one_workspace_has_one_scheduler_and_no_concurrent_recovery(self):
        with _tmpdir() as tmp:
            root = Path(tmp)
            with grid.GridScheduler([_host()], workspace=root):
                with self.assertRaises(grid.GridError):
                    grid.GridScheduler([_host()], workspace=root)
                with self.assertRaises(grid.GridError):
                    grid.recover(root)
            with grid.GridScheduler([_host()], workspace=root) as replacement:
                self.assertTrue(replacement.close())

    def test_corrupt_recovery_path_preserves_unrelated_files_and_lease(self):
        with _tmpdir() as tmp:
            root = Path(tmp)
            unrelated = root / "backup"
            unrelated.mkdir()
            sentinel = unrelated / "keep"
            sentinel.write_text("mine")
            manager = grid.LeaseManager(root)
            lease = manager.acquire(session_id="dead", host_id="linux")
            manager.update_runtime(lease, runner="local", workspace=unrelated)
            record = grid._read_record(lease.marker)
            record.update(owner_pid=1000000000, process_pid=1000000001)
            grid._safe_record(lease.marker, record)
            self.assertEqual(grid.recover(root)["uncertain"], 1)
            self.assertEqual(sentinel.read_text(), "mine")
            self.assertTrue(lease.marker.exists())

    def test_fencing_tamper_blocks_release(self):
        with _tmpdir() as tmp:
            manager = grid.LeaseManager(Path(tmp))
            lease = manager.acquire(session_id="tamper", host_id="linux")
            record = grid._read_record(lease.marker)
            record["fencing_token"] += 1
            grid._safe_record(lease.marker, record)
            self.assertFalse(manager.verify(lease))
            self.assertFalse(manager.release(lease))
            self.assertEqual(manager.active, (lease,))

    def test_fencing_counter_survives_released_marker_cleanup(self):
        with _tmpdir() as tmp:
            root = Path(tmp)
            first_manager = grid.LeaseManager(root)
            first = first_manager.acquire(session_id="first", host_id="linux")
            self.assertTrue(first_manager.release(first))
            first_manager.drop_marker(first)
            second_manager = grid.LeaseManager(root)
            second = second_manager.acquire(session_id="second", host_id="linux")
            self.assertGreater(second.fencing_token, first.fencing_token)

    def test_recovery_removes_only_dead_local_and_preserves_remote(self):
        with _tmpdir() as tmp:
            root = Path(tmp)
            manager = grid.LeaseManager(root)
            local = manager.acquire(session_id="dead-local", host_id="linux")
            local_workspace = root / "sessions" / f"dead-local-{local.fencing_token}"
            (root / "sessions").mkdir(mode=0o700)
            local_workspace.mkdir(mode=0o700)
            manager.update_runtime(local, runner="local", workspace=local_workspace)
            local_record = grid._read_record(local.marker)
            local_record.update(owner_pid=1000000000, owner_start=None, process_pid=1000000001, process_start=None)
            grid._safe_record(local.marker, local_record)
            session = {**local_record, "state": "running"}
            grid._safe_record(local_workspace / "session.json", {**session, "process_pid": 1000000002})
            self.assertEqual(grid.recover(root)["uncertain"], 1)
            self.assertTrue(local.marker.exists())
            grid._safe_record(local_workspace / "session.json", session)

            remote = manager.acquire(session_id="dead-remote", host_id="linux")
            manager.update_runtime(remote, runner="ssh")
            remote_record = grid._read_record(remote.marker)
            remote_record.update({"owner_pid": 0, "owner_start": None, "process_pid": 0, "process_start": None})
            grid._safe_record(remote.marker, remote_record)

            report = grid.recover(root)
            self.assertEqual(report["removed"], 1)
            self.assertEqual(report["preserved"], 1)
            self.assertFalse(local.marker.exists())
            self.assertFalse(local_workspace.exists())
            self.assertTrue(remote.marker.exists())

    def test_content_addressed_cache_verifies_and_materializes(self):
        with _tmpdir() as tmp:
            root = Path(tmp)
            cache = grid.BuildCache(root / "cache")
            digest = cache.put_bytes(b"immutable build bytes")
            self.assertEqual(digest, cache.digest(b"immutable build bytes"))
            self.assertTrue(cache.contains(digest))
            self.assertEqual(cache.put_bytes(b"immutable build bytes"), digest)
            destination = root / "copy.bin"
            cache.materialize(digest, destination)
            self.assertEqual(destination.read_bytes(), b"immutable build bytes")
            cache_path = cache._path(digest)
            cache_path.write_bytes(b"tampered")
            with self.assertRaises(grid.GridError):
                cache.get_bytes(digest)

    def test_absent_build_digest_blocks_admission(self):
        with _tmpdir() as tmp:
            root = Path(tmp)
            cache = grid.BuildCache(root / "cache")
            request = _request("missing-build", build_digest="a" * 64)
            with grid.GridScheduler([_host()], workspace=root / "grid", cache=cache) as scheduler:
                report = scheduler.run([request])
            self.assertEqual(report["status"], "blocked")
            self.assertIn("build", report["results"][0]["error_code"])

    def test_existing_session_directory_is_never_adopted_or_removed(self):
        with _tmpdir() as tmp:
            root = Path(tmp)
            with grid.GridScheduler([_host()], workspace=root) as scheduler:
                collision = root / "sessions" / "example-1"
                collision.mkdir(mode=0o700)
                original = collision / "session.json"
                original.write_text("keep this file")
                result = scheduler.run([_request("example")])
                self.assertEqual(result["status"], "blocked")
                self.assertEqual(original.read_text(), "keep this file")
                self.assertFalse(scheduler.leases.active)

    def test_session_marker_tamper_preserves_work_and_lease(self):
        with _tmpdir() as tmp:
            with grid.GridScheduler([_host()], workspace=Path(tmp)) as scheduler:
                command = (sys.executable, "-c", "open('session.json', 'w').write('{}')")
                report = scheduler.run([grid.SessionRequest("tamper", command)])
                self.assertFalse(report["cleanup"])
                self.assertEqual(len(scheduler.leases.active), 1)
                self.assertTrue((Path(tmp) / "sessions/tamper-1/session.json").exists())

    def test_ssh_cannot_run_without_a_persistent_lease_registry(self):
        host = grid.HostSpec("remote", "linux_android", ("android",), runner="ssh",
                             endpoint="lab.example.invalid", trusted=True)
        runner = mock.Mock()
        with grid.GridScheduler([host], runners={"remote": runner}) as scheduler:
            report = scheduler.run([_request("test")])
            self.assertEqual(report["status"], "blocked")
            self.assertIn("--workspace", report["results"][0]["error_code"])
            runner.run.assert_not_called()

    def test_ssh_uncertain_exit_retains_host_even_after_local_client_closes(self):
        for script in ("exit 255", "kill -TERM $$", "exec sleep 10"):
            with self.subTest(script=script), _tmpdir() as tmp:
                root = Path(tmp)
                client = root / "fake-ssh"
                client.write_text("#!/bin/sh\n" + script + "\n")
                client.chmod(0o700)
                host = grid.HostSpec("remote", "linux_android", ("android",), runner="ssh",
                                     endpoint="lab.example.invalid", trusted=True)
                runner = grid.SSHStdioRunner(host.endpoint, ssh_binary=str(client))
                with grid.GridScheduler([host], workspace=root, runners={"remote": runner}) as scheduler:
                    result = scheduler.run([_request("lost", timeout=0.2)])
                    self.assertFalse(result["cleanup"])
                    self.assertEqual(result["quarantined_hosts"], ["remote"])
                    self.assertEqual(scheduler.run([_request("next")])["status"], "blocked")
                self.assertEqual(grid.recover(root)["preserved"], 1)

    def test_ssh_command_is_explicit_and_shell_argument_safe(self):
        runner = grid.SSHStdioRunner("builder@example.invalid")
        command = runner.build_command(("python3", "-c", "print('a b; token=secret')"))
        self.assertEqual(command[:4], ("ssh", "-T", "--", "builder@example.invalid"))
        self.assertEqual(command[4], "python3")
        self.assertEqual(command[5], "-c")
        self.assertIn("'a b; token=secret'", command[6])
        self.assertNotIn("shell=True", repr(command))

    def test_cli_accepts_verb_at_index_zero(self):
        with _tmpdir() as tmp:
            root = Path(tmp)
            config = root / "hosts.json"
            config.write_text(json.dumps({"hosts": [_host().public()]}), encoding="utf-8")
            stdout = StringIO()
            with contextlib.redirect_stdout(stdout):
                code = grid.main([
                    "grid", "--config", str(config), "--workspace", str(root / "grid"),
                    "--session-id", "cli", "--platform", "linux_android",
                    "--capability", "android", "--command", sys.executable, str(WORKER),
                ])
            self.assertEqual(code, 0)
            report = json.loads(stdout.getvalue())
            self.assertEqual(report["status"], "passed")
            self.assertEqual(report["evidence_scope"], "host_simulation")

    def test_cli_rejects_command_and_requests_together(self):
        with _tmpdir() as tmp:
            config = Path(tmp) / "hosts.json"
            config.write_text(json.dumps({"hosts": [_host().public()]}), encoding="utf-8")
            with mock.patch("sys.stderr", new=StringIO()):
                code = grid.main([
                    "grid", "--config", str(config), "--command", sys.executable,
                    "--requests", "[]",
                ])
            self.assertEqual(code, 2)

    def test_dispatcher_runs_twenty_requests_from_json_array(self):
        with _tmpdir() as tmp:
            root = Path(tmp)
            config = root / "hosts.json"
            config.write_text(json.dumps({"hosts": [_host(capacity=20).public()]}), encoding="utf-8")
            requests = [
                {
                    "session_id": f"dispatch-{index}",
                    "platform": "linux_android",
                    "capabilities": ["android"],
                    "command": [sys.executable, str(WORKER), "--sleep-ms", "60"],
                }
                for index in range(20)
            ]
            environment = dict(os.environ)
            environment["TMPDIR"] = str(Path(tmp).parent)
            completed = subprocess.run(
                [sys.executable, "-m", "scripts.workflows", "grid",
                 "--config", str(config), "--workspace", str(root / "grid"),
                 "--max-sessions", "20", "--requests", json.dumps(requests)],
                cwd=ROOT,
                env=environment,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            report = json.loads(completed.stdout)
            self.assertEqual(report["status"], "passed", report)
            self.assertEqual(len(report["results"]), 20)
            self.assertEqual(report["evidence_scope"], "host_simulation")
            self.assertNotIn("command", completed.stdout)

    def test_worker_failure_still_releases_verified_lease(self):
        with _tmpdir() as tmp:
            command = (sys.executable, "-c", "raise SystemExit(7)")
            request = grid.SessionRequest("failed", command, capabilities=("android",))
            with grid.GridScheduler([_host()], workspace=Path(tmp)) as scheduler:
                report = scheduler.run([request])
                self.assertEqual(scheduler.leases.active, ())
            self.assertEqual(report["status"], "failed")
            self.assertTrue(report["cleanup"])
            self.assertEqual(report["results"][0]["status"], "failed")

    def test_timeout_terminates_process_group_and_releases_lease(self):
        with _tmpdir() as tmp:
            request = grid.SessionRequest(
                "timeout",
                (sys.executable, "-c", "import time; time.sleep(10)"),
                capabilities=("android",),
                timeout=0.1,
            )
            with grid.GridScheduler([_host()], workspace=Path(tmp)) as scheduler:
                report = scheduler.run([request])
                self.assertEqual(scheduler.leases.active, ())
            self.assertEqual(report["status"], "failed")
            self.assertEqual(report["results"][0]["status"], "timeout")
            self.assertTrue(report["results"][0]["cleanup"])

    def test_connection_drop_retains_fenced_lease_and_quarantines_host(self):
        class DroppingRunner:
            def run(self, command, *, workspace, timeout, environment, on_started, on_finished):
                raise grid.RunnerDrop("transport dropped; token=not-logged")

        with _tmpdir() as tmp:
            root = Path(tmp)
            with grid.GridScheduler([_host()], workspace=root, runners={"linux": DroppingRunner()}) as scheduler:
                first = scheduler.run([_request("drop")])
                self.assertEqual(first["status"], "failed")
                self.assertEqual(first["results"][0]["status"], "connection_lost")
                self.assertFalse(first["results"][0]["cleanup"])
                self.assertNotIn("not-logged", json.dumps(first))
                self.assertEqual(len(scheduler.leases.active), 1)
                second = scheduler.run([_request("after-drop")])
                self.assertEqual(second["status"], "blocked")
                marker = scheduler.leases.active[0].marker
                record = grid._read_record(marker)
                record.update({
                    "owner_pid": 0,
                    "owner_start": None,
                    "process_pid": 0,
                    "process_start": None,
                    "runner": "local",
                })
                grid._safe_record(marker, record)
                recovered = scheduler.recover()
                self.assertEqual(recovered["uncertain"], 1)
                self.assertTrue(marker.exists())
                self.assertFalse(scheduler.close())
            with grid.GridScheduler([_host()], workspace=root) as reopened:
                self.assertEqual(reopened.run([_request("still-held")])["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
