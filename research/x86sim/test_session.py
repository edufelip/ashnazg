import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import session
from trial import Trial


class SessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.marker = self.root / "interactive.json"
        self.cleanups = []
        self.calls = []
        def fake(t, *args, **kwargs):
            self.calls.append(args)
            if args[0] == "check":
                return json.dumps({"schema": 1, "ready": True, "phones": [], "limits": {
                    "limits": {"max_devices": 1, "min_free_mb": 6144},
                    "usage": {"devices": 0}, "can_boot": True}})
            if args[:2] == ("device", "create"):
                t.device.mkdir(parents=True)
            if args[2:3] == ("screenshot",):
                Path(args[3]).write_bytes(b"\x89PNG\r\n\x1a\n")
            return ""
        for p in [patch.object(Trial, "command", fake), patch.object(Trial, "boot"),
                  patch.object(Trial, "save_diagnostics"), patch("session.signal.signal"),
                  patch.object(Trial, "cleanup", lambda t: self.cleanups.append(t.name)), patch("builtins.print")]:
            p.start()
            self.addCleanup(p.stop)

    def run_command(self, *argv):
        session.dispatch(self.root, session.parser().parse_args(argv))

    def test_owned_start_resume_and_idempotent_stop(self):
        self.run_command("start")
        t = session.attach(self.root)
        self.run_command("tap", "22", "55")
        self.assertEqual(self.calls[-1], ("--phone", t.name, "tap", "22", "55"))
        self.run_command("stop")
        self.run_command("stop")
        self.assertEqual(self.cleanups, [t.name])
        self.assertFalse(self.marker.exists())

    def test_start_refuses_recorded_owner_and_bad_proof(self):
        self.run_command("start")
        t = session.attach(self.root)
        with self.assertRaises(RuntimeError):
            self.run_command("start")
        (t.device / ".ashnazg-owner").write_text("other")
        with self.assertRaises(RuntimeError):
            self.run_command("stop")
        self.assertTrue(self.marker.exists())
        self.assertFalse(self.cleanups)

    def test_start_boot_failure_unwinds_owned_device(self):
        with patch.object(Trial, "boot", side_effect=RuntimeError("failed")):
            with self.assertRaises(RuntimeError):
                self.run_command("start")
        self.assertEqual(len(self.cleanups), 1)
        self.assertFalse(self.marker.exists())

    def test_never_attach_outside_runs(self):
        self.marker.write_text(json.dumps({"name": "../ax0001", "nonce": "fake"}))
        with self.assertRaises(ValueError):
            self.run_command("stop")
        self.assertFalse(self.cleanups)

    def test_failed_stop_preserves_marker(self):
        self.run_command("start")
        with patch.object(Trial, "cleanup", side_effect=RuntimeError("failed")):
            with self.assertRaises(RuntimeError):
                self.run_command("stop")
        self.assertTrue(self.marker.exists())

    def test_install_then_launch_and_unique_target(self):
        self.run_command("start")
        bundle = "com.example.app"
        with patch("session.verify_app", return_value={"valid": True, "bundle_id": bundle}), \
                patch.object(Trial, "install") as install, patch.object(Trial, "launch") as launch:
            self.run_command("install", str(self.root))
            self.run_command("launch", "--target", "guest")
            install.assert_called_once_with(self.root, bundle)
            launch.assert_called_once_with(bundle, "guest")
        el = {"app": bundle, "id": "guest", "ref": "e5", "frame": [1, 2, 30, 40]}
        with patch.object(Trial, "query", return_value={"elements": [el, dict(el, covered=True)]}):
            self.run_command("tap-id", "guest")
            self.assertEqual(self.calls[-1][2:], ("tap", "e5"))
        with patch.object(Trial, "query", return_value={"elements": [el, el]}):
            with self.assertRaises(RuntimeError):
                self.run_command("tap-id", "guest")

    def test_screenshot_and_validation(self):
        self.run_command("start")
        dest = self.root / "file.png"
        self.run_command("screenshot", str(dest))
        with self.assertRaises(ValueError):
            self.run_command("screenshot", str(dest))
        with self.assertRaises(ValueError):
            self.run_command("swipe", "10", "10", "20", "20", "-5")
