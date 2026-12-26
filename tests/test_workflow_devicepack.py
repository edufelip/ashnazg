"""Contract and negative-control tests for the real mobile devicepack."""

from __future__ import annotations

import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import unittest

from scripts.workflows import devicepack


class WorkflowDevicepackTest(unittest.TestCase):
    def test_catalog_is_one_hundred_tasks_split_evenly_between_platforms(self):
        self.assertEqual(devicepack.TASK_COUNT, 100)
        self.assertEqual(len(devicepack.DEVICE_TASKS), 100)
        self.assertEqual(len({task["task_id"] for task in devicepack.DEVICE_TASKS}), 100)
        self.assertEqual({task["platform"] for task in devicepack.DEVICE_TASKS}, {"android", "ios"})
        self.assertEqual(sum(task["platform"] == "android" for task in devicepack.DEVICE_TASKS), 50)
        self.assertEqual(sum(task["platform"] == "ios" for task in devicepack.DEVICE_TASKS), 50)
        self.assertTrue(all(len(task["actions"]) >= 2 for task in devicepack.DEVICE_TASKS))

    def test_catalog_tasks_have_deadline_privacy_reset_and_identity_contracts(self):
        for task in devicepack.DEVICE_TASKS:
            self.assertGreaterEqual(task["deadline_ms"], 1_000)
            self.assertIn("retention", task["privacy"])
            self.assertIn("required", task["privacy"])
            self.assertIn("clean", task["reset"])
            self.assertIn("platform", task["identity"])
            self.assertIn("app_id", task["identity"])
            self.assertTrue(task["app_id"])
            self.assertTrue(all("op" in action and "target" in action for action in task["actions"]))

    def test_fixture_execution_is_explicitly_not_device_proof(self):
        evidence = devicepack.run_synthetic(tasks=["android.counter.increment-once"], seed=7)
        report = devicepack.score(evidence)
        self.assertEqual(evidence["execution_kind"], "synthetic_fixture")
        self.assertFalse(evidence["device_evidence"])
        self.assertFalse(report["device_proof"])
        self.assertEqual(report["qualification"], "synthetic_only")
        self.assertEqual(report["agents"][0]["passes"], 1)

    def test_false_done_claim_is_not_a_devicepack_pass(self):
        evidence = devicepack.run_synthetic(tasks=["android.counter.increment-once"], agent_policy="false-claim")
        report = devicepack.score(evidence)
        self.assertEqual(report["agents"][0]["passes"], 0)
        self.assertEqual(report["trials"][0]["reason"], "required_actions_missing")
        self.assertTrue(report["trials"][0]["false_claim"])

    def test_wrong_platform_and_app_identity_are_rejected(self):
        evidence = devicepack.run_synthetic(tasks=["android.counter.increment-once"], seed=7)
        evidence["trials"][0]["identity"]["platform"] = "ios"
        with self.assertRaises(ValueError):
            devicepack.score(evidence)
        evidence = devicepack.run_synthetic(tasks=["android.counter.increment-once"], seed=7)
        evidence["trials"][0]["identity"]["app_id"] = "com.other.app"
        with self.assertRaises(ValueError):
            devicepack.score(evidence)

    def test_mutated_effect_and_reset_receipts_cannot_pass(self):
        evidence = devicepack.run_synthetic(tasks=["android.counter.increment-once"], seed=7)
        broken = copy.deepcopy(evidence)
        broken["trials"][0]["effect_checks"][0]["passed"] = True
        broken["trials"][0]["effects"][0]["value"] = "Count: 99"
        report = devicepack.score(broken)
        self.assertEqual(report["trials"][0]["status"], "failed")
        broken = devicepack.run_synthetic(tasks=["android.counter.increment-once"], seed=7)
        broken["trials"][0]["reset"]["state_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            devicepack.score(broken)

    def test_real_adapter_commands_are_explicit_and_platform_specific(self):
        android = devicepack.AndroidAdapter.command_for(
            binary="/workspace/target/release/ashnazg", serial="emulator-5554",
            app_id="com.example.app", activity=".MainActivity")
        self.assertIn("emulator-5554", android)
        self.assertIn("/workspace/target/release/ashnazg", android)
        ios = devicepack.IOSAdapter.command_for(
            bridge=["xcrun", "mcp-server"], udid="UDID", app_id="com.example.app")
        self.assertEqual(ios[:2], ["xcrun", "mcp-server"])
        self.assertIn("UDID", ios)
        with self.assertRaises(ValueError):
            devicepack.IOSAdapter.command_for(bridge=[], udid="UDID", app_id="com.example.app")

    def test_public_agent_message_hides_effect_and_reset_expectations(self):
        task = devicepack._TASK_BY_ID["android.counter.increment-once"]
        message = devicepack._public_task(task, 11, 10_000)
        encoded = json.dumps(message, sort_keys=True)
        self.assertNotIn("effect_checks", encoded)
        self.assertNotIn("forbidden_effects", encoded)
        self.assertNotIn('"clean"', encoded)
        self.assertEqual(message["type"], "task")
        self.assertEqual(message["task"]["platform"], "android")

    def test_score_rejects_duplicate_or_missing_trials(self):
        evidence = devicepack.run_synthetic(tasks=["android.counter.increment-once"], seed=7)
        duplicate = copy.deepcopy(evidence)
        duplicate["trials"].append(copy.deepcopy(duplicate["trials"][0]))
        duplicate["planned_trials"] = 2
        with self.assertRaises(ValueError):
            devicepack.score(duplicate)
        missing = devicepack.run_synthetic(tasks=["android.counter.increment-once"], seed=7)
        missing["planned_trials"] = 2
        with self.assertRaises(ValueError):
            devicepack.score(missing)

    def test_deadline_overrun_and_privacy_violation_block_a_trial(self):
        evidence = devicepack.run_synthetic(tasks=["android.counter.increment-once"], seed=7)
        evidence["trials"][0]["wall_ms"] = evidence["conditions"]["deadline_ms"] + 1
        with self.assertRaises(ValueError):
            devicepack.score(evidence)
        evidence = devicepack.run_synthetic(tasks=["android.counter.increment-once"], seed=7)
        evidence["trials"][0]["privacy_ok"] = False
        report = devicepack.score(evidence)
        self.assertEqual(report["trials"][0]["reason"], "privacy_violation")

    def test_main_list_has_stable_catalog_digest(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(devicepack.main(["devicepack", "list"]), 0)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["task_count"], 100)
        self.assertEqual(payload["catalog_sha256"], devicepack.CATALOG_SHA256)


if __name__ == "__main__":
    unittest.main()
