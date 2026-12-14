import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from trial import Trial, check_host, foreground, ready_element, wait_for_capacity, other_ci_active


def host():
    return {"schema": 1, "ready": True, "phones": [], "limits": {
        "limits": {"max_devices": 1, "min_free_mb": 6144},
        "usage": {"devices": 0}, "can_boot": True}}


class TrialTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        with patch("builtins.print"):
            self.t = Trial(self.root)
        self.bundle = "com.edufelip.meer.dev"

    def test_wait_before_allocating_a_device(self):
        with patch("trial.os.getloadavg", side_effect=[(38,), (6,), (6,)]), \
                patch("trial.available", side_effect=[10 << 30, 19 << 30]), \
                patch("trial.time.sleep") as sleep:
            wait_for_capacity(30, 16)
        self.assertEqual(sleep.call_count, 2)

    def test_quiet_qualification_rejects_busy_host_and_low_memory(self):
        with patch("trial.os.getloadavg", side_effect=[(10,), (9,), (8,)]), \
                patch("trial.available", side_effect=[15 << 30, 16 << 30]), \
                patch("trial.other_ci_active", return_value=False), \
                patch("trial.time.sleep") as sleep:
            wait_for_capacity(30, 16, quiet=True)
        self.assertEqual(sleep.call_count, 2)

    def test_workers_exclude_own_job_and_idle_listeners(self):
        proc = self.root / "proc"
        def process(pid, parent, name):
            directory = proc / str(pid)
            directory.mkdir(parents=True)
            (directory / "comm").write_text(name + "\n")
            (directory / "status").write_text(f"Name:\t{name}\nPPid:\t{parent}\n")
        process(11, 0, "Runner.Listener")
        process(12, 11, "Runner.Worker")
        process(13, 12, "bash")
        process(14, 13, "python3")
        with patch("trial.os.getpid", return_value=14):
            self.assertFalse(other_ci_active(proc))
            process(15, 11, "Runner.Worker")
            self.assertTrue(other_ci_active(proc))

    def test_quiet_host_waits_for_foreign_ci_before_starting(self):
        with patch("trial.os.getloadavg", return_value=(2,)), \
                patch("trial.available", return_value=19 << 30), \
                patch("trial.other_ci_active", side_effect=[True, False]), \
                patch("trial.time.sleep") as sleep:
            wait_for_capacity(30, 16, quiet=True)
            wait_for_capacity(30, 16)
        sleep.assert_called_once_with(10)

    def test_wait_is_bounded(self):
        with patch("trial.os.getloadavg", return_value=(40,)), \
                patch("trial.time.monotonic", side_effect=[0, 1, 5]), \
                patch("trial.time.sleep") as sleep, self.assertRaises(TimeoutError):
            wait_for_capacity(5, 16)
        sleep.assert_called_once_with(4)

    def test_random_directory_collision_preserves_old_receipts(self):
        with patch("trial.secrets.token_hex", side_effect=[self.t.name[2:], "ffff" if self.t.name != "axffff" else "0000"]), \
                patch("builtins.print"):
            other = Trial(self.root)
        self.assertNotEqual(other.out, self.t.out)
        self.assertTrue(self.t.out.is_dir())

    def test_limit_check_is_not_host_readiness(self):
        check_host(host())
        for change in ({"ready": False}, {"phones": [{"state": "off"}]}, {"schema": 2}):
            with self.assertRaises(RuntimeError):
                check_host(dict(host(), **change))

    def test_running_does_not_imply_foreground(self):
        app = {"bundle_id": self.bundle, "installed": True, "running": True}
        doc = {"apps": [app]}
        for state in ("running", "background", "busy", "foreground (inactive)", "foreground"):
            app["processes"] = [{"state": state}]
            self.assertEqual(foreground(doc, self.bundle), state == "foreground")
        self.assertFalse(foreground(doc, "other"))
        self.assertFalse(foreground(dict(doc, locked=True), self.bundle))

    def test_target_only_in_visible_app(self):
        el = {"app": self.bundle, "id": "target", "frame": [0, 0, 12, 12]}
        self.assertTrue(ready_element({"elements": [el]}, self.bundle, "target"))
        for change in ({"app": "other"}, {"covered": True}, {"offscreen": True},
                       {"frame": [0, 0, 0, 1]}, {"id": "target-more"}):
            self.assertFalse(ready_element({"elements": [dict(el, **change)]}, self.bundle, "target"))

    def test_does_not_accept_already_installed_bundle(self):
        with patch.object(self.t, "query", return_value={"apps": {self.bundle: {}}}), \
                patch.object(self.t, "phone") as phone, self.assertRaisesRegex(RuntimeError, "already"):
            self.t.install(Path("Meer.app"), self.bundle)
        phone.assert_not_called()

    def test_zero_exit_without_registration_fails(self):
        with patch.object(self.t, "phone", return_value="ok"), \
                patch.object(self.t, "query", return_value={"apps": {}}), \
                self.assertRaisesRegex(RuntimeError, "without LaunchServices"):
            self.t.install(Path("Meer.app"), self.bundle)

    def test_late_registration_preserves_failure_and_never_retries(self):
        with patch.object(self.t, "phone", side_effect=RuntimeError("timeout")) as phone, \
                patch.object(self.t, "query", side_effect=[{"apps": {}}, {"apps": {self.bundle: {}}}]), \
                self.assertRaisesRegex(RuntimeError, "timeout"):
            self.t.install(Path("Meer.app"), self.bundle)
        self.assertEqual(phone.call_count, 1)
        self.assertIn("registered_after_error", self.t.report["stages"])
        self.assertNotIn("installed", self.t.report["stages"])

    def test_preflight_failure_never_stops_another_device(self):
        with patch.object(self.t, "command", return_value=json.dumps(dict(host(), ready=False))) as cmd, \
                self.assertRaisesRegex(RuntimeError, "host check"):
            self.t.run(None, None)
        self.assertEqual(cmd.call_count, 1)

    def test_map_interaction_alone_does_not_pass_rendering(self):
        with patch.object(self.t, "command", return_value=json.dumps(host())), \
                patch.object(self.t, "boot"), patch.object(self.t, "install"), \
                patch.object(self.t, "launch"), patch.object(self.t, "cleanup"), \
                patch("map_check.map_check") as interaction:
            self.t.run(Path("Meer.app"), self.bundle, map_test=True)
        interaction.assert_called_once_with(self.t, self.bundle)
        self.assertEqual(self.t.report["result"], "inconclusive")

    def test_low_reserve_interrupts_short_snapshot_without_poll_retries(self):
        from journey import _poll
        from trial import ResourceLimit
        with patch("trial.available", return_value=1) as free, patch("trial.subprocess.Popen") as popen:
            with self.assertRaises(ResourceLimit):
                _poll(float("inf"), lambda: self.t.phone("snapshot", "--json", timeout=1))
            free.assert_called_once()
            popen.assert_not_called()

    def test_launch_failure_still_cleans_owned_device(self):
        commands = []

        def cli(*args, **kwargs):
            commands.append(args)
            if args[0] == "check":
                return json.dumps(host())
            if args[:2] == ("device", "create"):
                self.t.device.mkdir(parents=True)
            if args[:2] == ("device", "delete"):
                self.t.device.rmdir()
            if args[:2] == ("device", "list"):
                return json.dumps(host())
            return ""

        with patch.object(self.t, "command", side_effect=cli), patch.object(self.t, "boot"), \
                patch.object(self.t, "install"), patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.root)), \
                patch.object(self.t, "launch", side_effect=RuntimeError("no UI")), \
                self.assertRaisesRegex(RuntimeError, "no UI"):
            self.t.run(Path("Meer.app"), self.bundle)
        self.assertIn(("stop", self.t.name), commands)
        self.assertIn(("device", "delete", self.t.name, "--stop"), commands)
        self.assertEqual(self.t.report["result"], "failed")
        self.assertIn("cleaned", self.t.report["stages"])

    def test_missing_scene_lifecycle_has_a_specific_failure(self):
        logs = self.t.device / "data/var/log"
        logs.mkdir(parents=True)
        message = b"Application failed to launch: UIScene life cycle is required for apps built with this SDK."
        (logs / "oslog.Meer.187.log").write_bytes(b"x" * (8 << 20) + message)
        with patch.object(self.t, "phone", return_value="Meer: 187"), \
                patch.object(self.t, "query", return_value={"apps": []}), \
                self.assertRaisesRegex(RuntimeError, "UIKit requires UIScene"):
            self.t.launch(self.bundle, "login-guest-cta")
        self.t.save_diagnostics()
        evidence = (self.t.out / "oslog.Meer.187.log").read_bytes()
        self.assertEqual(len(evidence), 8 << 20)
        self.assertTrue(evidence.endswith(message))

    def test_long_socket_path_rejected_before_boot(self):
        with self.assertRaisesRegex(ValueError, "Metal"):
            Trial(self.root / ("x" * 80))

    def test_nested_scope_members_are_counted_once(self):
        from trial import members
        (self.root / "sub").mkdir()
        (self.root / "cgroup.procs").write_text("1\n2\n")
        (self.root / "sub/cgroup.procs").write_text("2\n3\n")
        self.assertEqual(members(self.root), {"1", "2", "3"})
