import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

import profile_ci as ci
import profile_batch as runner
import trial


class TrustedCI(unittest.TestCase):
    def setUp(self):
        self.out = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = "edufelip/housegains-mono"
        actor = {"login": "edufelip"}
        self.run_info = dict(status="in_progress", head_branch="main", event="push",
                             head_repository={"full_name": self.repo}, repository={"full_name": self.repo},
                             actor=actor, triggering_actor=actor, head_sha="a"*40, path=ci.WORKFLOW,
                             id=123, run_attempt=4)

    def test_rejects_untrusted_requests_before_execution(self):
        self.assertTrue(ci.trusted(self.run_info, self.repo, "main"))
        with patch.object(ci, "execute") as execute, patch.object(ci, "github") as api:
            for key, wrong in dict(status="completed", head_branch="pull", event="pull_request",
                                   head_repository={"full_name": "someone/fork"}, repository=None,
                                   actor={"login": "other"}, triggering_actor={"login": "other"},
                                   head_sha="../", path="other.yml", id=-1, run_attempt="4").items():
                with self.subTest(key=key):
                    ci.process("housegains", {}, {**self.run_info, key: wrong}, self.out)
            execute.assert_not_called()
            api.assert_not_called()

    def test_publish_only_once_for_verified_attempt(self):
        with patch.object(ci, "execute") as execute, patch.object(ci, "github", return_value=self.run_info) as api:
            for _ in range(2):
                ci.process("housegains", {}, self.run_info, self.out)
            execute.assert_called_once()
            self.assertEqual(api.call_count, 2)
            args = api.call_args.args
            self.assertEqual(args[:2], (self.repo, "statuses/" + "a"*40))
            self.assertIn("context=ashnazg/ios-123-4", args)
            self.assertIn("state=success", args)

    def test_canceled_or_replaced_run_cannot_publish(self):
        with patch.object(ci, "execute"), patch.object(ci, "github") as api:
            for change in [{"head_sha": "b"*40}, {"run_attempt": 5}, {"status": "completed"}]:
                api.return_value = {**self.run_info, **change}
                ci.process("housegains", {}, self.run_info, self.out)
            self.assertEqual(api.call_count, 3)

    def test_missing_completion_marker_fails_closed(self):
        d = self.out / "housegains-123-4"
        d.mkdir()
        (d / "head").write_text("a"*40)
        with patch.object(ci, "execute") as execute, patch.object(ci, "github", return_value=self.run_info) as api:
            ci.process("housegains", {}, self.run_info, self.out)
            execute.assert_not_called()
            self.assertIn("state=failure", api.call_args.args)

    def test_releases_lock_between_devices(self):
        with trial.device_slot(self.out, 0, False):
            with self.assertRaises(BlockingIOError), trial.device_slot(self.out, 0, False):
                pass
        with trial.device_slot(self.out, 0, False):
            pass
        (self.out / "interactive.json").touch()
        with self.assertRaises(RuntimeError), trial.device_slot(self.out, 0, False):
            pass

    def test_failed_attempt_is_preserved_and_never_retried(self):
        attempts = []
        def invoke(cmd, **kwargs):
            if cmd[2] == "trial":
                attempts.append(cmd)
                kwargs["stdout"].write(b"trial\n")
                return SimpleNamespace(returncode=int(len(attempts) == 2))
            self.assertEqual(cmd[2], "qualify")
            self.assertIn("50", cmd)
            kwargs["stdout"].write(b'{"qualified":true}')
            return SimpleNamespace(returncode=0)
        with patch.object(runner, "check_fixture"), patch.object(runner, "verify_app", return_value={
                "executable": {"path": "app"}}), patch.object(runner, "digest", return_value="b"*64), \
                patch.object(runner.subprocess, "run", side_effect=invoke):
            out = self.out / "batch"
            self.assertFalse(runner.batch("cli", "housegains", self.out, out, 50, 10))
            self.assertEqual(len(attempts), 2)
            self.assertEqual(json.loads((out / "progress.json").read_text()), {"attempted": 2, "exit": 1})
            self.assertEqual((out / "batch.log").read_text(), "trial\ntrial\n")

    def test_link_in_staged_assets_refused(self):
        base = self.out / "base.app"
        base.mkdir()
        export = self.out / "export"
        export.mkdir()
        (export / "assets").symlink_to(base)
        with patch.object(runner, "check_fixture"), patch.object(runner, "verify_app"):
            with self.assertRaises(ValueError):
                runner.stage(base, export, self.out / "new.app", {}, "sign")
