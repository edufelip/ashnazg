import unittest
from scripts.compare_journeys import decide

class ComparisonTests(unittest.TestCase):
    def test_reference_disagreement(self):
        self.assertEqual(decide("passed", "failed", True), "suspend")
        self.assertEqual(decide("passed", "passed", False), "unmatched")
        self.assertEqual(decide("unsupported", "passed", True), "reference_only")
        self.assertEqual(decide("passed", "passed", True), "candidate")

    def test_gate_checks_each_required_case_and_controls(self):
        from scripts.compare_journeys import compare
        manifest = dict(strategy="split", platform="android", entries=[["a", 0], ["b", 0]],
                        cases={"a": {"flow_sha256": "abc"}, "b": {"flow_sha256": "def"}},
                        inputs={"agent": "a"*64, "fixture": "b"*64, "mode": "fresh",
                                "backend": "avd", "profile": "api-35"})
        other = dict(manifest, inputs=dict(manifest["inputs"], mode="pool", backend="redroid"))
        reference = dict(status="failed", cases={"a#0": "failed", "b#0": "passed"})
        fast = dict(status="failed", cases={"a#0": "passed", "b#0": "failed"})
        self.assertEqual(compare(other, fast, manifest, reference)["decision"], "suspend")
        other["inputs"]["fixture"] = "f"*64
        self.assertEqual(compare(other, fast, manifest, reference)["decision"], "unmatched")

    def test_fast_pass_against_reference_failure_is_suspended_at_assertion_level(self):
        from scripts.compare_journeys import compare

        manifest = dict(
            strategy="split",
            platform="android",
            entries=[["a", 0]],
            cases={"a": {"flow_sha256": "abc"}},
            inputs={"agent": "a" * 64, "fixture": "b" * 64, "profile": "api-35"},
            comparison_id="cmp-1",
        )
        fast = dict(status="passed", cases={"a#0": {"status": "passed", "assertions": {"count": "passed"}}})
        reference = dict(status="failed", cases={"a#0": {"status": "failed", "assertions": {"count": "failed"}}})
        result = compare(manifest, fast, manifest, reference)
        self.assertEqual(result["decision"], "suspend")
        self.assertTrue(result["suspended"])
        self.assertEqual(result["first_divergence"], "a#0")
        self.assertFalse(result["promotion_eligible"])

    def test_first_divergence_names_predicate_when_case_totals_hide_it(self):
        from scripts.compare_journeys import compare

        manifest = dict(
            strategy="split",
            platform="android",
            entries=[["a", 0]],
            cases={"a": {"flow_sha256": "abc"}},
            inputs={"agent": "a" * 64, "fixture": "b" * 64, "profile": "api-35"},
            comparison_id="cmp-2",
        )
        fast = dict(status="passed", cases={"a#0": {"status": "passed", "assertions": {"count": "passed"}}})
        reference = dict(status="passed", cases={"a#0": {"status": "passed", "assertions": {"count": "failed"}}})
        result = compare(manifest, fast, manifest, reference)
        self.assertEqual(result["decision"], "suspend")
        self.assertEqual(result["first_divergence"], "a#0.count")

    def test_legacy_candidate_is_diagnostic_only(self):
        from scripts.compare_journeys import can_promote, compare

        manifest = dict(
            strategy="split",
            platform="android",
            entries=[["a", 0]],
            cases={"a": {"flow_sha256": "abc"}},
            inputs={"agent": "a" * 64, "fixture": "b" * 64, "profile": "api-35"},
        )
        outcome = dict(status="passed", cases={"a#0": "passed"})
        result = compare(manifest, outcome, manifest, outcome)
        self.assertEqual(result["decision"], "candidate")
        self.assertFalse(can_promote(result))
