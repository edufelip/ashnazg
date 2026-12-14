import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import perf
from trial import Trial


BUNDLE = "com.edufelip.meer.dev"


class FakeTrial:
    name = "private"
    cg = "old"
    sample = object()
    launch = Trial.launch
    install = Trial.install

    def __init__(self, out):
        self.out = out
        self.report = {"stages": {"created": 3, "booted": 6, "services_ready": 10}}
        self.events = []
        self.installed = False
        self.running = False
        self.stuck = False
        self.lose_registration = False
        self.hide_on_repeat = False

    def stage(self, name):
        stages = self.report["stages"]
        if name in stages:
            name = "repeat_" + name
        stages[name] = max(stages.values()) + 1

    def command(self, *args, timeout):
        self.events.append((*args, timeout))

    def boot(self):
        self.events.append(("boot", self.cg))
        self.stage("booted")
        self.stage("services_ready")

    def phone(self, cmd, *args, **kwargs):
        self.events.append((cmd, *args))
        if cmd == "install":
            self.installed = True
        elif cmd == "terminate":
            self.running = self.stuck
            self.installed = not self.lose_registration
        elif cmd == "launch":
            self.running = True
        else:
            raise AssertionError(cmd)
        return "ok"

    def query(self, cmd, *args):
        if cmd == "listapps":
            return {"apps": [BUNDLE] if self.installed else []}
        if cmd == "app-state":
            return {"apps": [{"bundle_id": BUNDLE, "running": self.running,
                              "installed": self.installed, "processes": [{"state": "foreground"}]}]}
        if cmd == "snapshot":
            hidden = self.hide_on_repeat and "repeat_foreground" in self.report["stages"]
            return {"elements": [{"app": BUNDLE, "id": "login-guest-cta",
                                  "covered": hidden, "frame": [0, 0, 1, 1]}]}
        raise AssertionError(cmd)

    def wait(self, predicate, seconds, what):
        if not predicate():
            raise RuntimeError(what)


class PerfTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.t = FakeTrial(Path(temp.name))
        health = patch.object(perf, "wait_for_dev_api", side_effect=self.health)
        health.start()
        self.addCleanup(health.stop)

    def health(self, sample):
        self.assertIs(sample, self.t.sample)
        self.t.events.append("health")
        return len(self.t.events)

    def test_same_device_and_install(self):
        t = self.t
        perf.run(t, "Meer.app", BUNDLE)
        launch = ("launch", "--oslog", BUNDLE)
        self.assertEqual(t.events, [("stop", "private", 90), ("boot", None),
                                    ("install", "Meer.app"), "health", launch,
                                    ("terminate", BUNDLE), "health", launch])
        self.assertTrue(t.running)
        self.assertEqual(t.report["visible_targets"], ["login-guest-cta"] * 2)
        self.assertEqual(t.report["performance"], {
            "initial_boot_s": 7, "warm_boot_s": 2, "install_s": 1,
            "first_launch_s": 3, "relaunch_s": 3})

    def assert_failure(self, reason):
        with self.assertRaisesRegex(RuntimeError, reason):
            perf.run(self.t, "Meer.app", BUNDLE)
        self.assertNotIn("performance", self.t.report)
        self.assertEqual(self.t.events.count(("install", "Meer.app")), 1)
        self.assertIn("test_ready", self.t.report["stages"])

    def test_process_still_running(self):
        self.t.stuck = True
        self.assert_failure("process exit")
        self.assertNotIn("repeat_launch_requested", self.t.report["stages"])

    def test_registration_lost(self):
        self.t.lose_registration = True
        self.assert_failure("registration")
        self.assertNotIn("repeat_launch_requested", self.t.report["stages"])

    def test_login_target_lost(self):
        self.t.hide_on_repeat = True
        self.assert_failure("interactive login-guest-cta")
        self.assertIn("repeat_foreground", self.t.report["stages"])

class DiskCloneTests(unittest.TestCase):
    def test_template_is_stopped_and_clone_always_cleaned(self):
        for success in (True, False):
            with tempfile.TemporaryDirectory() as temp:
                source = Trial(Path(temp))
                target = Trial(Path(temp))
                def copy(verb, parent, name, timeout):
                    self.assertEqual(parent, source.name)
                    self.assertEqual((verb, name), ("clone", target.name))
                    target.device.mkdir(parents=True)
                source.command = copy
                def boot():
                    if not success:
                        raise RuntimeError("bad clone")
                    target.stage("services_ready")
                with patch("perf.Trial", return_value=target), patch.object(target, "boot", boot), \
                     patch.object(target, "cleanup") as cleanup:
                    if success:
                        self.assertIn("clone_boot_s", perf.clone_timing(source))
                    else:
                        with self.assertRaisesRegex(RuntimeError, "bad clone"):
                            perf.clone_timing(source)
                    cleanup.assert_called_once_with(stopped_template=source.name)
                self.assertEqual(target.report["result"], "pass" if success else "failed")
