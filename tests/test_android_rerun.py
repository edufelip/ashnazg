import unittest
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path

from scripts.android_rerun import validate_pair, rerun
from scripts.suite_io import sha


class RerunTest(unittest.TestCase):
    def setUp(self):
        self.manifest = {"run_id": "old", "workload_sha256": "fixed", "workers": 1,
                         "strategy": "split", "inputs": {"agent": sha(b"a"), "fixture": sha(b"b"),
                         "backend": "adb", "mode": "relaunch", "cleanup_protocol": "adb-v1"}}
        self.rows = [("counter", 0, "failed", [("start", "passed"), ("end", "failed")])]
        self.verdict = {"exit_code": 1, "status": "failed"}
        self.old = self.manifest, self.verdict, {"s"}, {"o"}, self.rows
        self.new = dict(self.manifest, run_id="new"), self.verdict, {"s2"}, {"o2"}, self.rows

    def test_failure_is_preserved_and_same_verdict_is_not_enough(self):
        result = validate_pair(self.old, self.new)
        self.assertTrue(result["assertions_reproduced"])
        self.assertEqual(1, result["suite_exit_code"])
        diff = (*self.new[:4], [("counter", 0, "failed", [("start", "failed")])])
        self.assertFalse(validate_pair(self.old, diff)["assertions_reproduced"])

    def test_clean_recording_requires_a_clean_match(self):
        def clean(record):
            return (record[0], {"exit_code": 0, "status": "passed"}, *record[2:4],
                    [("counter", 0, "passed", [("start", "passed"), ("end", "passed")])])
        self.assertTrue(validate_pair(clean(self.old), clean(self.new))["assertions_reproduced"])
        self.assertFalse(validate_pair(clean(self.old), self.new)["assertions_reproduced"])

    def test_different_inputs_or_reused_lease_cannot_reproduce(self):
        for i in (0, 2, 3):
            altered = list(self.new)
            altered[i] = self.old[i]
            with self.assertRaises(ValueError):
                validate_pair(self.old, altered)
        with self.assertRaises(ValueError):
            validate_pair(self.old, (dict(self.new[0], workload_sha256="changed"), *self.new[1:]))

    @patch("scripts.android_rerun.execute")
    def test_only_explicit_matched_execution_is_allowed(self, execute):
        args = SimpleNamespace(run_id="old", manifest_sha256="pin", source=Path("source"),
                               disposable_serial=["emulator-5554"], suite="case", agent="a",
                               fixture="b", output="out", execute=False)
        with patch("scripts.android_rerun.checked_run", return_value=self.old), \
                patch("scripts.android_rerun.read", side_effect=lambda p, limit: p.encode()), \
                patch("scripts.android_rerun.prepare", return_value=self.new[0]) as prepare:
            self.assertFalse(rerun(args)["executed"])
            args.execute = True
            args.fixture = "changed"
            with self.assertRaisesRegex(ValueError, "APK"):
                rerun(args)
            args.fixture = "b"
            prepare.return_value = dict(self.new[0], workload_sha256="other")
            with self.assertRaisesRegex(ValueError, "approved suite"):
                rerun(args)
            execute.assert_not_called()
