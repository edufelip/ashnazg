import unittest
from scripts.suite_plan import expand

class PlanTests(unittest.TestCase):
    def test_identity_and_count(self):
        cases = [f"flow-{i}" for i in range(8)]
        self.assertEqual(expand(cases, 4, "split"), tuple((c, 0) for c in cases))
        repeated = expand(cases, 4, "repeat")
        self.assertEqual(len(repeated), 32)
        self.assertEqual(set(repeated), {(c, r) for c in cases for r in range(4)})

    def test_bad_manifest_fails_before_launch(self):
        for cases, count, mode in [([], 1, "split"), (["a", "a"], 1, "split"),
                                    (["a"], 0, "split"), (["a"], 4, "other")]:
            with self.assertRaises(ValueError):
                expand(cases, count, mode)

    def test_eight_fixture_and_manifest_limit(self):
        from scripts.suite_plan import freeze
        from scripts.suite_io import encode
        policy = {"platform": "android", "inputs": {"backend": "adb", "mode": "relaunch"}}
        path = "examples/suites/eight"
        a, b = [freeze(path, 4, strategy, **policy) for strategy in ("split", "repeat")]
        self.assertEqual((len(a["entries"]), len(b["entries"])), (8, 32))
        self.assertEqual(a["workload_sha256"], b["workload_sha256"])
        self.assertEqual(encode(a), encode(freeze(path, 4, "split", **policy)))
        for count, workers in ((10_001, 1), (1, 65), (10_000, 11), (1, True)):
            with self.assertRaises(ValueError):
                expand([str(i) for i in range(count)], workers, "repeat")

    def test_unknown_case_cycles_traversal_and_zero_assertions(self):
        import tempfile
        import json
        from pathlib import Path
        from scripts.suite_plan import freeze
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            (path / "case.json").write_bytes(Path("examples/suites/eight/start.json").read_bytes())
            for rules in ({"unknown": {}}, {"fixture.start": {"needs": ["unknown"]}},
                          {"fixture.start": {"needs": ["fixture.start"]}},
                          {"fixture.start": {"locks": ["../escape"]}}):
                (path / "suite.json").write_text(json.dumps(rules))
                with self.assertRaises(ValueError):
                    freeze(path, 1, "split", platform="android", inputs={})
            (path / "suite.json").unlink()
            (path / "case.json").write_text(json.dumps(dict(schema=1, case_id="tap",
                requires=["ui.tap"], steps=[dict(id="start", op="tap", target={"testId": "home"})])))
            with self.assertRaises(ValueError):
                freeze(path, 1, "split", platform="android", inputs={})
