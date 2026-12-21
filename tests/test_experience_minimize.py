import json
import unittest
from pathlib import Path

from scripts.experience.minimize import minimize_case
from tests.fixtures.experience.support import fixture_predicate


class MinimizeTests(unittest.TestCase):
    def test_minimizer_preserves_failure_and_seed(self):
        case = json.loads(Path("tests/fixtures/experience/failing-case.json").read_text())
        result = minimize_case(case, predicate=fixture_predicate, max_runs=20)
        self.assertEqual(result["seed"], case["seed"])
        self.assertLess(len(result["flow"]["steps"]), len(case["flow"]["steps"]))
        self.assertTrue(fixture_predicate(result))
        self.assertEqual(result["environment"], "disposable-mock")

    def test_minimizer_refuses_live_backend_and_nondeterminism(self):
        case = {"environment": "linux-sim", "flow": {"steps": []}, "seed": 1}
        with self.assertRaisesRegex(ValueError, "disposable"):
            minimize_case(case, predicate=lambda _: True, max_runs=2)
        case = {"environment": "disposable-mock", "flow": {"steps": [{"id": "x"}]}, "seed": 1}
        calls = [0]
        def unstable(_):
            calls[0] += 1
            return calls[0] % 2 == 0
        result = minimize_case(case, predicate=unstable, max_runs=2)
        self.assertEqual(result["status"], "inconclusive")

    def test_minimizer_rejects_credential_keys(self):
        case = {"environment": "disposable-mock", "seed": 1, "token": "secret",
                "flow": {"steps": [{"id": "failure", "op": "assert_visible",
                                      "target": {"testId": "missing"}}]}}
        with self.assertRaisesRegex(ValueError, "credential"):
            minimize_case(case, predicate=lambda _: True, max_runs=2)

