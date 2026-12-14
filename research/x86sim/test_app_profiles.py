import contextlib
import io
import os
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest
from unittest.mock import patch

from app_profiles import get_profile
from journey import _validate
import trial


class AppProfiles(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = self.root / "Example.app"
        self.app.mkdir()
        (self.app / "Info.plist").write_bytes(plistlib.dumps({
            "UIApplicationSceneManifest": {"UISceneConfigurations": {"UIWindowSceneSessionRoleApplication": [{}]}}
        }))
        (self.app / "Example").write_bytes(b"test")
        (self.app / "main.jsbundle").write_bytes(bytes.fromhex("c61fbc03c103191f") + b"Hermes")
        self.info = dict(valid=True, errors=[], executable={"path": "Example"}, bundle_id="com.housegains.app.dev")
        self.enterContext(patch.dict(os.environ, X86SIM_TRIAL_ROOT=str(self.root)))
        self.enterContext(patch.object(trial, "verify_app", return_value=self.info))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def invoke(self, *options):
        with patch.object(sys, "argv", ["trial.py", "--app", str(self.app), *options]):
            trial.main()

    def test_exact_registry_and_fresh_steps(self):
        for name, bundle, target, end in (
            ("housegains", "com.housegains.app.dev", "theme-choose.sticker", "housegains.auth.password"),
            ("mychampions", "com.edufelip.mychampions.dev", "auth.signIn.emailInput", "auth.signIn.passwordInput"),
            ("comradia", "com.edufelip.comradia.dev", "welcome-cta-start", "welcome-cta-start"),
            ("easypolitics", "com.edufelip.easypolitics.dev", "nav-metodologia", "budget-stage-initial"),
        ):
            profile = get_profile(name)
            self.assertEqual(profile["bundle"], bundle)
            self.assertEqual(profile["target"], target)
            steps = profile["steps"]
            _validate(steps)
            self.assertEqual(steps[0]["id"], target)
            self.assertEqual(steps[-1]["id"], end)
            for i, step in enumerate(steps):
                self.assertEqual(step["action"], "tap_id" if i % 2 else "assert_visible")
            steps.clear()
            self.assertTrue(get_profile(name)["steps"])

    def test_profile_evidence_before_boot(self):
        with patch.object(trial.Trial, "run", autospec=True) as run:
            def passed(t, *args, **kwargs):
                t.report["result"] = "pass"
            run.side_effect = passed
            self.invoke("--profile", "housegains", "--count", "2")
            self.assertEqual(run.call_count, 2)
            self.assertNotEqual(run.call_args_list[0].args[0].name, run.call_args_list[1].args[0].name)
            session, app, bundle, flow = run.call_args.args
            self.assertEqual(bundle, self.info["bundle_id"])
            self.assertEqual(flow, get_profile("housegains"))
            self.assertEqual(run.call_args.kwargs["target"], flow["target"])
            self.assertEqual(session.report["profile"], "housegains")
            self.assertEqual(session.report["executable"], "Example")
            self.assertEqual(session.report["sha256"], {k: trial.digest(app / k)
                                                         for k in ["Example", "main.jsbundle"]})

    def test_invalid_options_and_bundle_never_allocate(self):
        for args in [[], ["--profile", "../anything"], ["--profile", "mychampions"],
                     *[["--profile", "housegains", option] for option in ("--map", "--warm", "--performance")],
                     ["--profile", "housegains", "--flow", "bad.json"]]:
            with self.assertRaises(SystemExit):
                self.invoke(*args)
        self.info["valid"] = False
        with self.assertRaises(SystemExit):
            self.invoke("--profile", "housegains")
        self.assertFalse((self.root / "runs").exists())

    def test_missing_scene_or_bundle_fails_before_boot(self):
        for name in ["Info.plist", "main.jsbundle", "Example"]:
            path = self.app / name
            original = path.read_bytes()
            path.write_bytes(plistlib.dumps({}) if name == "Info.plist" else b"")
            with self.assertRaises(SystemExit):
                self.invoke("--profile", "housegains")
            path.write_bytes(original)
        self.assertFalse((self.root / "runs").exists())

    def test_recovery_returns_via_in_content_link_clear_of_status_bar(self):
        taps = [s["id"] for s in get_profile("mychampions")["steps"] if s["action"] == "tap_id"]
        self.assertEqual(taps, ["auth.signIn.forgotPasswordLink", "auth.forgotPassword.backToSignInButton"])
