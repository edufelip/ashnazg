"""End-to-end contract checks for the live Android exploration adapter.

The tests use the real Python CLI and the real Rust executable, while the
authenticated guest is a loopback recorder. No Android device is contacted.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import socketserver
import sys
import subprocess
import tempfile
import threading
import unittest
import uuid


REPOSITORY = Path(__file__).resolve().parents[1]
PACKAGE = "dev.example.fixture"
TOKEN = "live-e2e-guest-token"
HOME_MARKER = f"{PACKAGE}:id/home"
DETAILS_MARKER = f"{PACKAGE}:id/details"
OPEN_DETAILS = f"{PACKAGE}:id/open_details"


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(3)
        for line in self.rfile:
            request = json.loads(line)
            reply = self.server.dispatch(request)
            if reply is None:  # Simulate a lost reply after an accepted click.
                return
            envelope = {"jsonrpc": "2.0", "id": request["id"], **reply}
            self.wfile.write((json.dumps(envelope) + "\n").encode())


class RecordingGuest(socketserver.TCPServer):
    """Serialize authenticated requests just like the controller on Android."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.address = "%s:%s" % self.server_address
        self.foreground = PACKAGE
        self.screen = "Home"
        self.methods = []
        self.observations = []
        self.mutation_count = 0
        self.drop_tap_reply = False

    def dispatch(self, request):
        method, params = request["method"], request.get("params", {})
        self.methods.append(method)
        denied = {"error": {"code": -32003, "message": "private-guest-error"}}
        if request.get("token") != TOKEN:
            return denied
        if method == "scope_foreground":
            return {"result": {"package": self.foreground, "scopeVersion": 1}}
        if params.get("package") != PACKAGE:
            return denied
        if method == "scoped_explore_snapshot" and params.get("params") == {}:
            token = str(uuid.uuid4())
            self.observations.append(token)
            flags = {"enabled": True, "clickable": False, "password": False}
            marker = HOME_MARKER if self.screen == "Home" else DETAILS_MARKER
            nodes = [{**flags, "testId": marker, "text": "private-label"},
                     {**flags, "testId": "android:id/content"}]
            if self.screen == "Home":
                nodes.append({**flags, "testId": OPEN_DETAILS, "clickable": True})
            return {"result": {"observation": token, "truncated": False, "nodes": nodes,
                               "trace": "private-trace"}}
        if method == "scoped_explore_tap" and self.screen == "Home" and self.observations:
            if params.get("params") != {"action": "tap", "target": {"testId": OPEN_DETAILS},
                                        "observation": self.observations[-1]}:
                return denied
            self.mutation_count += 1
            self.screen = "Details"
            if self.drop_tap_reply:
                return None
            return {"result": {"dispatch": {"outcome": "accepted"}, "settled": True,
                               "trace": "private-trace"}}
        return denied


class LiveAndroidExplorerCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not os.environ.get("ASHNAZG_BIN"):
            raise unittest.SkipTest("set ASHNAZG_BIN to the matching build for CLI tests")
        cls.binary = Path(os.environ["ASHNAZG_BIN"]).resolve(strict=True)

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="ashnazg-live-e2e-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = self.root / "state"
        self.guest = RecordingGuest()
        self.addCleanup(self.guest.server_close)
        worker = threading.Thread(target=self.guest.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.guest.shutdown)
        self.env = os.environ.copy()
        self.env.update({
            "ASHNAZG_STATE_ROOT": str(self.state),
            "ASHNAZG_AGENT_ADDR": self.guest.address,
            "ASHNAZG_TOKEN": TOKEN,
        })
        self.lease = self._start_lease(scoped=True)
        self.addCleanup(self._release, self.lease)

    def _run(self, args: list[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            args,
            cwd=REPOSITORY,
            env=self.env,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        if check and result.returncode:
            self.fail(f"command failed ({result.returncode})\nstdout={result.stdout}\nstderr={result.stderr}")
        return result

    def _start_lease(self, *, scoped: bool, extra=()) -> dict:
        worktree = Path(tempfile.mkdtemp(dir=self.root))
        proof = worktree / "proof"
        args = [
            str(self.binary), "session", "start", "--worktree", str(worktree),
            "--owner-id", "live-e2e", "--backend", "adb", "--mode", "fresh",
            "--client-kind", "mcp", "--proof-out", str(proof),
        ]
        if scoped:
            args += ["--action-scope", "fixture", "--allow-package", PACKAGE, "--allow-operation", "tap"]
        result = self._run([*args, *extra], check=True)
        lease = json.loads(result.stdout)
        lease["proof_path"] = str(proof)
        return lease

    def _release(self, lease: dict) -> None:
        for action in ("drain", "release"):
            self._run([
                str(self.binary), "session", action, "--session-id", lease["session_id"],
                "--generation", str(lease["generation"]), "--owner-id", "live-e2e",
                "--proof-file", lease["proof_path"],
            ], check=True)

    def _plan(self) -> Path:
        path = self.root / "plan.json"
        path.write_text(json.dumps({
            "schema": 1,
            "package": PACKAGE,
            "screens": {
                "Home": {"marker": HOME_MARKER, "taps": {"details": OPEN_DETAILS}},
                "Details": {"marker": DETAILS_MARKER, "taps": {}},
            },
            "changed_screens": ["Details"],
            "hints": {"Home": {"details": "Details"}},
        }))
        return path

    def _explore(self, *, budget: int = 1) -> subprocess.CompletedProcess[str]:
        return self._run([
            sys.executable, "-B", "-m", "scripts.explore_android", str(self._plan()),
            "--live", "--budget", str(budget), "--ashnazg", str(self.binary),
            "--session-id", self.lease["session_id"], "--generation", str(self.lease["generation"]),
            "--owner-id", "live-e2e", "--proof-file", self.lease["proof_path"],
        ])

    @staticmethod
    def _report(result: subprocess.CompletedProcess[str]) -> dict:
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise AssertionError(f"live CLI did not return JSON: {result.stdout!r} {result.stderr!r}") from exc

    def test_live_walk_reports_observed_path_without_guest_identifiers(self):
        result = self._explore()
        self.assertEqual(result.returncode, 0, result.stderr)
        report = self._report(result)
        self.assertEqual(report["execution_kind"], "live_android_exploration")
        self.assertEqual(report["status"], "observed")
        self.assertTrue(report["live_backend"])
        self.assertEqual(report["moves"], 1)
        self.assertEqual(report["path"], ["Home", "Details"])
        self.assertEqual(self.guest.mutation_count, 1)
        self.assertEqual(self.guest.methods, [
            "scope_foreground", "scoped_explore_snapshot",
            "scope_foreground", "scoped_explore_snapshot",
            "scope_foreground", "scoped_explore_tap",
            "scope_foreground", "scoped_explore_snapshot",
        ])
        rendered = result.stdout + result.stderr
        for private in (PACKAGE, TOKEN, "private-", "android:id", self.lease["session_id"],
                        self.lease["proof_path"], *self.guest.observations):
            self.assertNotIn(private, rendered)

    def test_host_emits_only_exploration_fields(self):
        command = [
            str(self.binary), "explore-step", "--session-id", self.lease["session_id"],
            "--generation", str(self.lease["generation"]), "--owner-id", "live-e2e",
            "--proof-file", self.lease["proof_path"], "--package", PACKAGE,
        ]
        result = json.loads(self._run(command, check=True).stdout)
        self.assertEqual(set(result), {"observation", "truncated", "nodes"})
        self.assertEqual([n["testId"] for n in result["nodes"]], [HOME_MARKER, OPEN_DETAILS])
        for node in result["nodes"]:
            self.assertEqual(set(node), {"testId", "enabled", "clickable", "password"})
        tap = [*command, "--tap", OPEN_DETAILS, "--observation", result["observation"]]
        self.assertEqual(json.loads(self._run(tap, check=True).stdout),
                         {"dispatch": {"outcome": "accepted"}, "settled": True})

    def test_budget_zero_observes_without_dispatching(self):
        result = self._explore(budget=0)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = self._report(result)
        self.assertEqual(report["moves"], 0)
        self.assertEqual(report["path"], ["Home"])
        self.assertEqual(self.guest.mutation_count, 0)
        self.assertNotIn("scoped_explore_tap", self.guest.methods)

    def test_lost_tap_reply_is_inconclusive_without_retry(self):
        self.guest.drop_tap_reply = True
        result = self._explore()
        self.assertNotEqual(result.returncode, 0)
        report = self._report(result)
        self.assertEqual(report["status"], "inconclusive")
        self.assertEqual(self.guest.mutation_count, 1)
        self.assertEqual(self.guest.methods.count("scoped_explore_tap"), 1)

    def test_foreground_mismatch_stops_before_snapshot(self):
        self.guest.foreground = "other.example.package"
        result = self._explore()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self._report(result)["stop_reason"], "observation_failed")
        self.assertEqual(self.guest.methods, ["scope_foreground"])

    def test_invalid_requests_do_not_reach_guest(self):
        def denied(lease, *, package=PACKAGE, generation=None, extra=()):
            result = self._run([
                str(self.binary), "explore-step", "--session-id", lease["session_id"],
                "--generation", str(generation or lease["generation"]), "--owner-id", "live-e2e",
                "--proof-file", lease["proof_path"], "--package", package, *extra,
            ])
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
            self.assertEqual(self.guest.methods, [])

        denied(self.lease, package="dev.example.other")
        denied(self.lease, generation=self.lease["generation"] + 1)
        denied(self.lease, extra=["--tap", OPEN_DETAILS])
        denied(self.lease, extra=["--tap", "other.app:id/open", "--observation", str(uuid.uuid4())])
        for grant in [(), ("--allow-package", "second.app"), ("--allow-operation", "type")]:
            lease = self._start_lease(scoped=bool(grant), extra=grant)
            self.addCleanup(self._release, lease)
            denied(lease)


if __name__ == "__main__":
    unittest.main()
