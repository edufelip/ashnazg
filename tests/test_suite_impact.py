import unittest
from scripts.suite_impact import select

class ImpactTests(unittest.TestCase):
    def test_uncertain_changes_run_every_case(self):
        all_cases = {"rpc", "ui"}
        mapped = {"fixtures/counter": {"ui"}, "src/guest.rs": all_cases}
        self.assertEqual(select({"fixtures/counter"}, mapped, all_cases), {"ui"})
        for paths in ({"unknown"}, set(), {"src/guest.rs"}, {"fixtures/counter", "unknown"}):
            self.assertEqual(select(paths, mapped, all_cases), all_cases)

    def test_verified_shadow_forces_full_after_missing_a_failure(self):
        import tempfile
        from pathlib import Path
        import threading
        from scripts.suite_impact import shadow, next_coverage
        from scripts.suite_runner import run_suite
        from tests.test_suite_runner import Worker, suite
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "out"
            worker = Worker(dict(mutex=threading.Lock(), calls=[], busy=set()), "failure")
            plan = suite(2, 2)
            result = run_suite(plan, root, [worker])
            coverage = dict(schema=1, workload_sha256=plan["workload_sha256"],
                            coverage={"fixture/name": ["case0"]})
            args = (root, result["run_id"], result["manifest_sha256"])
            report = shadow(*args, coverage, ["fixture/name"], 1)
            self.assertEqual(report["missed"], ["case1#0", "case1#1"])
            self.assertEqual(report["add_to_coverage"], ["case1"])
            self.assertTrue(report["require_full"])
            updated = next_coverage(coverage, ["fixture/name"], report)
            self.assertEqual(updated["smoke"], ["case1"])
            self.assertEqual(coverage["coverage"]["fixture/name"], ["case0"])
            rechecked = shadow(*args, updated, ["fixture/name"], 2)
            self.assertEqual(rechecked["missed"], [])
            self.assertEqual(len(rechecked["selected"]), 4)
            self.assertNotEqual(rechecked["selection_sha256"], report["selection_sha256"])
            for mapping, index in ((coverage, 10), ({}, 1)):
                report = shadow(*args, mapping, ["fixture/name"], index)
                self.assertEqual(len(report["selected"]), 4)
                self.assertEqual(report["missed"], [])
            (root / "0.result").unlink()
            with self.assertRaises(ValueError):
                shadow(*args, coverage, ["fixture/name"], 1)
