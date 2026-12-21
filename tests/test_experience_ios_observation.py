import json
import tempfile
import unittest
from pathlib import Path

from scripts.experience.ios_observation import IosObservationError, produce_ios_observation
from scripts.experience.platform_compare import compare_retained, load_ios_observation
from scripts.suite_io import encode, sha


FLOW = {
    "schema": 1,
    "case_id": "profile.housegains.signed_out",
    "requires": ["ui.tree", "ui.tap"],
    "steps": [
        {"id": "theme-choose.sticker", "op": "assert_visible",
         "target": {"testId": "theme-choose.sticker"}},
        {"id": "housegains.auth.choose_sticker", "op": "tap",
         "target": {"testId": "theme-choose.sticker"}},
        {"id": "housegains.auth.email", "op": "assert_visible",
         "target": {"testId": "housegains.auth.email"}},
        {"id": "housegains.auth.open_forgot", "op": "tap",
         "target": {"testId": "housegains.auth.forgot"}},
        {"id": "housegains.auth.back", "op": "assert_visible",
         "target": {"testId": "housegains.auth.back"}},
        {"id": "housegains.auth.return", "op": "tap",
         "target": {"testId": "housegains.auth.back"}},
        {"id": "housegains.auth.password", "op": "assert_visible",
         "target": {"testId": "housegains.auth.password"}},
    ],
}


def _trial(root: Path, *, mutate=None) -> Path:
    trial = root / "ax0001"
    trial.mkdir()
    rows = []
    for index, step in enumerate(FLOW["steps"]):
        target = step["target"]["testId"]
        if step["op"] == "assert_visible":
            rows.append({"index": index, "action": "assert_visible",
                         "name": f"assert_visible:{target}", "status": "pass",
                         "elapsed_s": 0.01, "details": {"matched": [target]}})
        else:
            rows.append({"index": index, "action": "tap_id",
                         "name": f"tap_id:{target}", "status": "pass",
                         "elapsed_s": 0.01, "details": {"id": target, "ref": f"e{index}"}})
    if mutate:
        mutate(rows)
    result = {
        "schema": 1,
        "device": "ax0001",
        "profile": "housegains",
        "bundle": "com.housegains.app.dev",
        "executable": "HouseGains",
        "sha256": {"HouseGains": "a" * 64, "main.jsbundle": "b" * 64},
        "stages": {
            "preflight": 0.1, "created": 0.2, "booted": 0.3, "services_ready": 0.4,
            "install_requested": 0.5, "installed": 0.6, "launch_requested": 0.7,
            "launch_returned": 0.8, "foreground": 0.9, "test_ready": 1.0,
            "flow_done": 2.0, "stopped": 3.0, "cleaned": 4.0,
        },
        "visible_targets": ["theme-choose.sticker"],
        "last_visible_ids": ["theme-choose.sticker"],
        "result": "pass",
        "journey": rows,
    }
    (trial / "result.json").write_text(json.dumps(result), encoding="utf-8")
    (trial / "journey-evidence.json").write_text(json.dumps({"steps": rows}), encoding="utf-8")
    return trial


class IosObservationTests(unittest.TestCase):
    def test_x86sim_trial_is_projected_to_shared_action_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            record = produce_ios_observation(_trial(Path(directory)), FLOW)
            self.assertEqual(record["status"], "passed")
            self.assertEqual(record["source_kind"], "ios_x86sim_qualification")
            self.assertEqual(record["bundle"], "com.housegains.app.dev")
            self.assertEqual(record["asserted_action_ids"], [
                "theme-choose.sticker", "housegains.auth.email", "housegains.auth.back",
                "housegains.auth.password",
            ])
            self.assertEqual([row["id"] for row in record["actions"]], [step["id"] for step in FLOW["steps"]])
            self.assertEqual(record["actions"][1]["observed"]["id"], "theme-choose.sticker")
            self.assertTrue(record["cleanup_verified"])

    def test_platform_loader_converts_trial_only_with_explicit_flow(self):
        with tempfile.TemporaryDirectory() as directory:
            trial = _trial(Path(directory))
            loaded = load_ios_observation(trial, flow=FLOW)
            self.assertEqual(loaded["asserted_action_ids"], [
                "theme-choose.sticker", "housegains.auth.email", "housegains.auth.back",
                "housegains.auth.password",
            ])
            with self.assertRaises(ValueError):
                load_ios_observation(trial)

    def test_converted_trial_enters_comparison_as_observed_actions(self):
        with tempfile.TemporaryDirectory() as directory:
            trial = _trial(Path(directory))
            ios = load_ios_observation(trial, flow=FLOW)
            android = {
                "platform": "android", "source_kind": "android_suite_artifact",
                "retained_observation": True, "cleanup_verified": True, "status": "passed",
                "case_id": FLOW["case_id"], "flow_sha256": sha(encode(FLOW)),
                "assertions": [{"id": step["id"], "status": "passed"}
                               for step in FLOW["steps"] if step["op"].startswith("assert_")],
            }
            report = compare_retained(android, ios, flow=FLOW)
            self.assertEqual(report["asserted_actions"]["status"], "passed")
            self.assertEqual(report["status"], "inconclusive")
            self.assertIn("missing tree", report["semantic_equivalence"]["reason"])

    def test_truncated_journey_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            trial = _trial(Path(directory), mutate=lambda rows: rows.pop())
            with self.assertRaises(IosObservationError):
                produce_ios_observation(trial, FLOW)

    def test_target_tampering_is_rejected_even_when_status_passes(self):
        def tamper(rows):
            rows[3]["details"]["id"] = "housegains.auth.back"

        with tempfile.TemporaryDirectory() as directory:
            trial = _trial(Path(directory), mutate=tamper)
            with self.assertRaises(IosObservationError):
                produce_ios_observation(trial, FLOW)

    def test_trial_directory_and_device_identity_must_remain_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            trial = _trial(Path(directory))
            result_path = trial / "result.json"
            result = json.loads(result_path.read_text(encoding="utf-8"))
            result["device"] = "ax0002"
            result_path.write_text(json.dumps(result), encoding="utf-8")
            with self.assertRaises(IosObservationError):
                produce_ios_observation(trial, FLOW)

    def test_prior_android_only_comparison_report_is_not_an_ios_receipt(self):
        old_report = Path(__file__).parents[1] / "docs" / "evidence" / "2026-12-21-waves" / "retained-comparison.json"
        with self.assertRaises(ValueError):
            load_ios_observation(old_report, flow=FLOW)


if __name__ == "__main__":
    unittest.main()

