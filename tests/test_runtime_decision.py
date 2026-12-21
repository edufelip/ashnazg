import unittest
from scripts.runtime_decision import decision


class RuntimeDecisionTests(unittest.TestCase):
    def test_missing_evidence_does_not_authorize_runtime_work(self):
        gate = dict(recurring=True, both_miss=True, alternatives_exhausted=True, maintainable=True)
        for field in gate:
            for missing in (False, None, 1, "true"):
                self.assertEqual(decision(**{**gate, field: missing}), "defer")
        self.assertEqual(decision(**gate), "prototype_only")
        for ratio in (None, 0, 1.249, True, float("inf"), float("nan")):
            self.assertEqual(decision(**gate, matched=True, equivalent=True, ratio=ratio), "stop")
        self.assertEqual(decision(**gate, matched=False, equivalent=True, ratio=5), "stop")
        self.assertEqual(decision(**gate, matched=True, equivalent=False, ratio=5), "stop")
        self.assertEqual(decision(**gate, matched=True, equivalent=True, ratio=1.25), "review_expansion")
