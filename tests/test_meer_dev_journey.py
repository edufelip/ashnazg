import asyncio
import json
import os
import signal
import socket
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from scripts import meer_dev_journey as journey


class FakeDevice:
    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []

    def adb_cmd(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        value = self.responses.get(args, "")
        if callable(value):
            value = value(args, kwargs)
        return SimpleNamespace(stdout=value, returncode=0)


class FakeMeerRun(journey.MeerRun):
    def __init__(self, root: Path, *, observations=None):
        self.observations = root / "observations.json"
        self.observations.write_text(json.dumps(observations or {}), encoding="utf-8")
        self.out = root
        self.report = {"accepted_actions": 0, "checkpoints": []}
        self.device = FakeDevice()
        self.current_boot = "boot-a"
        self.boot_id = "boot-a"
        self.mcp = None
        self.host = None
        self.admitted = False
        self.owns_fixture = False
        self._checks = 0
        self.commands = []

    def _check(self, message="check"):
        self._checks += 1

    def _boot_id(self):
        return self.current_boot

    def command(self, *args, **kwargs):
        self.commands.append((args, kwargs))
        return super().command(*args, **kwargs)


class MeerDevJourneyTests(unittest.TestCase):
    def _run(self, **kwargs):
        root = Path(self.temp.name)
        return FakeMeerRun(root, **kwargs)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.temp.cleanup()

    def test_mismatched_source_is_rejected_before_services_or_device(self):
        root = Path(self.temp.name)
        app = root / "mobile"
        app.mkdir()
        (app / "index.js").write_text("alternate branch")
        with patch.object(journey, "_preflight", return_value="1"), patch.object(
                journey, "services") as serve, patch.object(journey, "MeerRun") as worker:
            result = asyncio.run(journey.verify(app, root / "app.apk", "a" * 64, "cli",
                                               "emulator-5554", root / "receipt", "b" * 64))
        self.assertEqual((result["status"], result["stage"]), ("incomplete", "source"))
        serve.assert_not_called()
        worker.assert_not_called()

    def test_focus_must_name_the_approved_package_on_display_zero(self):
        runner = self._run()
        for display, package, expected in ((0, journey.PACKAGE, True), (1, journey.PACKAGE, False),
                                            (0, journey.PACKAGE + ".other", False)):
            window = f"FocusedWindows:\n  displayId={display}, name='9ac21 {package}/.MainActivity'\n"
            runner.command = lambda *args, **kwargs: window
            self.assertEqual(runner.focused(), expected)

    def test_notification_denial_requires_exact_app_permission_controller_and_unique_action(self):
        runner = self._run(observations={"mock_login": 1})
        runner.report.update(stage="mock_login", verified_install=True)
        controller = ("com.google.android.permissioncontroller/"
                      "com.android.permissioncontroller.permission.ui.GrantPermissionsActivity")
        dispatches = []
        runner._dispatch = lambda action, target: dispatches.append((action, target))
        message = {"text": "Allow GuiaBrechó Dev to send you notifications?"}
        button = {"text": "Don’t allow", "enabled": True, "clickable": True}
        prompt = {"nodes": [message, button], "truncated": False}
        for nodes in ([message, button, button], [button], [{"text": "Allow access to contacts?"}, button],
                      [{"text": "Allow Another app to send you notifications?"}, button]):
            self.assertFalse(runner.decline_notifications(dict(prompt, nodes=nodes)))
        self.assertFalse(runner.decline_notifications(dict(prompt, truncated=True)))
        runner.command = lambda *args, **kwargs: "FocusedWindows:\n displayId=0, name='fa app/.Fake'\n"
        with self.assertRaisesRegex(journey.JourneyError, "permission controller"):
            runner.decline_notifications(prompt)
        runner.command = lambda *args, **kwargs: f"FocusedWindows:\n displayId=0, name='fa {controller}'\n"
        self.assertTrue(runner.decline_notifications(prompt))
        self.assertFalse(runner.decline_notifications(prompt))
        self.assertEqual(dispatches, [("tap", {"text": "Don’t allow"})])

    def _assert_wait_rejects(self, snapshot, message="unique selectors"):
        runner = self._run()
        runner.snapshot = lambda: snapshot
        runner.focused = lambda: True
        with patch.object(journey.time, "monotonic", side_effect=(0.0, 0.0, 1.0)), patch.object(
            journey.time, "sleep", return_value=None
        ):
            with self.assertRaisesRegex(journey.JourneyError, message):
                runner.wait(("login-submit-button",), timeout=0.1)

    @staticmethod
    def _free_port():
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            return probe.getsockname()[1]

    @staticmethod
    def _unix_request(path: Path, request: bytes) -> bytes:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(3)
            client.connect(str(path))
            client.sendall(request)
            chunks = []
            while True:
                block = client.recv(65536)
                if not block:
                    return b"".join(chunks)
                chunks.append(block)

    def _run_fixture_service_script(self, root: Path, bundle: str):
        app = root / "app"
        (app / "node_modules/expo/bin").mkdir(parents=True)
        (app / "mock-server").mkdir()
        (app / "mock-server/server.js").write_text(
            """
const http = require('node:http');
const port = Number(process.env.MOCK_SERVER_PORT);
const server = http.createServer((req, res) => {
  req.resume();
  req.on('end', () => {
    const body = req.url === '/health' ? JSON.stringify({ok: true}) : 'ok';
    res.writeHead(200, {'content-length': Buffer.byteLength(body), 'connection': 'close'});
    res.end(body);
  });
});
server.listen(port, '127.0.0.1');
""",
            encoding="utf-8",
        )
        (app / "node_modules/expo/bin/cli").write_text(
            """
const http = require('node:http');
const args = process.argv;
const port = Number(args[args.indexOf('--port') + 1]);
const body = process.env.BUNDLE_CONTENT || 'bundle';
const server = http.createServer((req, res) => {
  let value = req.url === '/status' ? 'packager-status:running' : body;
  if (req.url === '/') value = 'manifest';
  res.writeHead(200, {'content-length': Buffer.byteLength(value), 'connection': 'close'});
  res.end(value);
});
server.listen(port, '127.0.0.1');
""",
            encoding="utf-8",
        )
        (app / "package.json").write_text("{}", encoding="utf-8")
        service = Path(__file__).parents[1] / "scripts" / "meer_fixture_services.cjs"
        server_port, api_port = self._free_port(), self._free_port()
        while api_port == server_port:
            api_port = self._free_port()
        env = os.environ.copy()
        env["BUNDLE_CONTENT"] = bundle
        process = subprocess.Popen(
            [shutil.which("node") or "node", str(service), str(root), str(server_port), str(api_port)],
            cwd=app,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    stderr = process.stderr.read().decode(errors="replace")
                    raise AssertionError(f"fixture service exited: {stderr}")
                if (root / "metro.sock").exists() and (root / "api.sock").exists():
                    break
                time.sleep(0.02)
            else:
                self.fail("fixture service sockets did not appear")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                ready = True
                for port in (server_port, api_port):
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                            pass
                    except OSError:
                        ready = False
                        break
                if ready:
                    break
                time.sleep(0.02)
            else:
                self.fail("fixture service upstreams did not appear")
            try:
                self._unix_request(
                    root / "metro.sock",
                    b"GET / HTTP/1.1\r\nHost: test\r\nConnection: close\r\n\r\n",
                )
                self._unix_request(
                    root / "metro.sock",
                    b"GET /index.bundle HTTP/1.1\r\nHost: test\r\nConnection: close\r\n\r\n",
                )
                self._unix_request(
                    root / "api.sock",
                    b"POST /auth/login HTTP/1.1\r\nHost: test\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
                )
            except Exception as exc:
                stderr = process.stderr.read().decode(errors="replace") if process.poll() is not None else ""
                raise AssertionError(f"fixture service request failed: {exc}; stderr={stderr}") from exc
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                try:
                    observations = json.loads((root / "observations.json").read_text())
                except (FileNotFoundError, json.JSONDecodeError):
                    observations = {}
                if observations.get("metro_manifest") == 1 and observations.get("mock_login") == 1:
                    return observations
                time.sleep(0.02)
            self.fail("fixture service did not record manifest and mock observations")
        finally:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=3)
            if process.stdout is not None:
                process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()

    def test_fixture_service_records_complete_bundle_and_mock_login_observations(self):
        observations = self._run_fixture_service_script(Path(self.temp.name), "x" * 2048)
        self.assertEqual(observations["bundle"], 1)
        self.assertEqual(observations["bundle_bytes"], 2048)
        self.assertEqual(len(observations["bundle_transport_sha256"]), 64)
        self.assertEqual(observations["mock_login"], 1)

    def test_fixture_service_does_not_drop_a_nonempty_small_bundle(self):
        observations = self._run_fixture_service_script(Path(self.temp.name), "small bundle")
        self.assertEqual(observations["bundle"], 1)

    def test_wait_rejects_duplicate_ui_selectors(self):
        self._assert_wait_rejects(
            {
                "truncated": False,
                "nodes": [
                    {"testId": "login-submit-button"},
                    {"testId": "login-submit-button"},
                ],
            }
        )

    def test_wait_rejects_truncated_ui_snapshots(self):
        self._assert_wait_rejects(
            {
                "truncated": True,
                "nodes": [{"testId": "login-submit-button"}],
            }
        )

    def test_wait_rejects_snapshot_without_a_nodes_list(self):
        # A malformed/truncated MCP response must be a bounded journey failure,
        # not an implementation-level KeyError.
        self._assert_wait_rejects({"truncated": False})

    def test_journey_rejects_absent_bundle_observation(self):
        runner = self._run(observations={})
        runner.command = lambda *args, **kwargs: "ok"
        runner.wait = lambda names, timeout=25: {
            "truncated": False,
            "snapshotId": 1,
            "nodes": [{"testId": "login-submit-button"}],
        }
        with self.assertRaisesRegex(journey.JourneyError, "no completed Metro bundle"):
            runner.journey(43127)

    def test_journey_rejects_absent_mock_api_observation(self):
        runner = self._run(observations={"bundle": 1})
        runner.command = lambda *args, **kwargs: "ok"
        runner.wait = lambda names, timeout=25: {
            "truncated": False,
            "snapshotId": 1,
            "nodes": [{"testId": "login-submit-button"}],
        }
        runner.checkpoint = lambda name, snapshot: None
        runner.act = lambda action, target=None, value=None: None
        with self.assertRaisesRegex(journey.JourneyError, "mock.*API|mock sign-in"):
            runner.journey(43127)

    def test_act_rejects_an_explicit_ambiguous_dispatch(self):
        runner = self._run()
        runner.focused = lambda: True
        runner.mcp = SimpleNamespace(
            call_tool=lambda name, params: {
                "structuredContent": {"dispatch": {"outcome": "ambiguous"}}
            }
        )
        with self.assertRaisesRegex(journey.JourneyError, "unconfirmed input"):
            runner.act("tap", {"testId": "login-submit-button"})

    def test_act_rejects_accepted_dispatch_with_ambiguous_snapshot(self):
        runner = self._run()
        runner.focused = lambda: True
        runner.mcp = SimpleNamespace(
            call_tool=lambda name, params: {
                "structuredContent": {
                    "dispatch": {"outcome": "accepted"},
                    "snapshot": {
                        "truncated": False,
                        "nodes": [
                            {"testId": "login-submit-button"},
                            {"testId": "login-submit-button"},
                        ],
                    },
                }
            }
        )
        with self.assertRaisesRegex(journey.JourneyError, "ambiguous"):
            runner.act("tap", {"testId": "login-submit-button"})

    def test_command_fences_emulator_identity_changes(self):
        runner = self._run()
        self.assertEqual(runner.command("shell", "echo", "ok"), "")
        runner.current_boot = "boot-b"
        with self.assertRaisesRegex(journey.JourneyError, "emulator changed"):
            runner.command("shell", "echo", "changed")

    def test_installed_match_rejects_duplicate_package_paths(self):
        runner = self._run()
        package_path = "package:/data/app/a/base.apk"
        runner.command = lambda *args, **kwargs: package_path + "\n" + package_path + "\n"
        self.assertFalse(runner.installed_match("a" * 64))

    def test_run_preserves_existing_installation_and_still_releases_lease(self):
        runner = self._run()
        calls = []
        runner.acquire = lambda index, case: calls.append("acquire")
        runner._start = lambda: calls.append("start")
        runner.installed = lambda: True
        runner.release = lambda: calls.append("release") or True
        runner.observed = lambda: {}
        apk = Path(self.temp.name) / "not-read.apk"
        with self.assertRaisesRegex(journey.JourneyError, "existing Meer installation preserved"):
            runner.run(43127, apk, "a" * 64)
        self.assertEqual(calls, ["acquire", "start", "release"])
        self.assertNotIn("install", [args[0] for args, _ in runner.commands])

    def test_run_releases_after_install_failure_when_no_app_is_owned(self):
        runner = self._run()
        calls = []
        runner.acquire = lambda index, case: calls.append("acquire")
        runner._start = lambda: calls.append("start")
        runner.installed = lambda: False
        runner.command = lambda *args, **kwargs: calls.append(args[0]) or "Failure"
        runner.release = lambda: calls.append("release") or True
        runner.observed = lambda: {}
        apk = Path(self.temp.name) / "app.apk"
        apk.write_bytes(b"disposable apk input")
        digest = journey._file_digest(apk)
        with self.assertRaisesRegex(journey.JourneyError, "unable to verify installed build"):
            runner.run(43127, apk, digest)
        self.assertEqual(calls, ["acquire", "start", "install", "release"])

    def test_fixture_service_script_passes_node_syntax_check(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed")
        script = Path(__file__).parents[1] / "scripts" / "meer_fixture_services.cjs"
        result = subprocess.run([node, "--check", str(script)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_services_rejects_incomplete_staged_app_without_launching(self):
        app = Path(self.temp.name) / "app"
        app.mkdir()
        out = Path(self.temp.name) / "out"
        out.mkdir()

        async def enter():
            async with journey.services(app, out):
                self.fail("incomplete app unexpectedly launched services")

        with self.assertRaisesRegex(journey.JourneyError, "staged Meer application is incomplete"):
            asyncio.run(enter())

    def test_services_rejects_missing_private_toolchain_before_launching(self):
        app = Path(self.temp.name) / "app"
        (app / "node_modules/expo/bin").mkdir(parents=True)
        (app / "mock-server").mkdir()
        (app / "node_modules/expo/bin/cli").write_text("", encoding="utf-8")
        (app / "mock-server/server.js").write_text("", encoding="utf-8")
        (app / "package.json").write_text("{}", encoding="utf-8")
        out = Path(self.temp.name) / "out"
        out.mkdir()

        async def enter():
            async with journey.services(app, out):
                self.fail("missing toolchain unexpectedly launched services")

        with patch.object(journey.shutil, "which", return_value=None):
            with self.assertRaisesRegex(journey.JourneyError, "bubblewrap"):
                asyncio.run(enter())

    def test_services_launch_is_network_isolated_and_uses_private_service_script(self):
        app = Path(self.temp.name) / "app"
        (app / "node_modules/expo/bin").mkdir(parents=True)
        (app / "mock-server").mkdir()
        (app / "node_modules/expo/bin/cli").write_text("", encoding="utf-8")
        (app / "mock-server/server.js").write_text("", encoding="utf-8")
        (app / "package.json").write_text("{}", encoding="utf-8")
        out = Path(self.temp.name) / "out"
        out.mkdir()

        class Listener:
            def __init__(self, port):
                self.sockets = [SimpleNamespace(getsockname=lambda: ("127.0.0.1", port))]
                self.closed = False

            def close(self):
                self.closed = True

            async def wait_closed(self):
                return None

        class Child:
            returncode = None

            def terminate(self):
                self.returncode = -15

            async def wait(self):
                return self.returncode

            def kill(self):
                self.returncode = -9

        async def enter():
            listeners = [Listener(43127), Listener(43128)]
            with patch.object(
                journey.asyncio,
                "start_server",
                new=AsyncMock(side_effect=listeners),
            ), patch.object(
                journey.asyncio,
                "create_subprocess_exec",
                new=AsyncMock(return_value=Child()),
            ) as create, patch.object(journey, "_healthy", return_value=True), patch.object(
                journey.shutil, "which", side_effect=lambda name: "/usr/bin/" + name
            ):
                async with journey.services(app, out) as (port, observations):
                    self.assertEqual(port, 43127)
                    self.assertTrue(str(observations).endswith("observations.json"))
                argv = create.await_args.args
                self.assertEqual(argv[0], "bwrap")
                self.assertIn("--unshare-net", argv)
                self.assertIn("--chdir", argv)
                self.assertIn(str(app), argv)
                self.assertTrue(argv[argv.index("--chdir") + 3].endswith("meer_fixture_services.cjs"))

        asyncio.run(enter())


if __name__ == "__main__":
    unittest.main()
