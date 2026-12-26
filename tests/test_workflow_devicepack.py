"""Contract and negative-control tests for the real mobile devicepack."""

from __future__ import annotations

import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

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

    def test_receipts_redact_bearer_values_and_bind_foreground_identity(self):
        value = devicepack._safe({
            "model": "Bearer CANARY123",
            "message": "Authorization: Bearer CANARY123",
            "nested": {"authorization": "Bearer CANARY123"},
        })
        self.assertNotIn("CANARY123", json.dumps(value))
        task = devicepack._TASK_BY_ID["android.counter.increment-once"]
        self.assertFalse(devicepack._identity_matches(task, {
            "platform": "android", "app_id": task.app_id, "serial": "emulator-5554",
            "foreground_app_id": "com.other.app", "evidence_source": "adb_mcp",
        }))

    def test_ios_bridge_must_attest_bundle_and_simulator(self):
        adapter = devicepack.IOSAdapter(
            bridge=["bridge"], udid="UDID", app_id="com.example.app", execute=True,
        )
        with self.assertRaisesRegex(RuntimeError, "did not attest"):
            adapter._bridge_identity({"nodes": []})
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            adapter._bridge_identity({"identity": {"bundle_id": "com.other.app", "udid": "UDID"}})
        self.assertEqual(
            adapter._bridge_identity({"identity": {"bundle_id": "com.example.app", "udid": "UDID"}}),
            ("com.example.app", "UDID"),
        )

    def test_public_agent_message_hides_effect_and_reset_expectations(self):
        task = devicepack._TASK_BY_ID["android.counter.increment-once"]
        message = devicepack._public_task(task, 11, 10_000)
        encoded = json.dumps(message, sort_keys=True)
        self.assertNotIn("effect_checks", encoded)
        self.assertNotIn("forbidden_effects", encoded)
        self.assertNotIn('"clean"', encoded)
        self.assertEqual(message["type"], "task")
        self.assertEqual(message["task"]["platform"], "android")

    def test_adapter_source_cannot_disagree_with_run_or_reset(self):
        evidence = devicepack.run_synthetic(tasks=["android.counter.increment-once"])
        mislabeled = copy.deepcopy(evidence)
        mislabeled["adapter"]["evidence_source"] = "adb_mcp"
        with self.assertRaises(ValueError):
            devicepack.score(mislabeled)
        row = evidence["trials"][0]
        for target in (row["identity"], row["reset"]["identity"]):
            target["evidence_source"] = "adb_mcp"
        with self.assertRaises(ValueError):
            devicepack.score(evidence)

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

    def test_score_requires_digest_and_call_observation_provenance(self):
        evidence = devicepack.run_synthetic(tasks=["android.counter.increment-once"], seed=7)
        broken = copy.deepcopy(evidence)
        broken["trials"][0]["observations"][0]["snapshot_sha256"] = None
        self.assertEqual(devicepack.score(broken)["agents"][0]["passes"], 0)

        broken = copy.deepcopy(evidence)
        broken["trials"][0]["observations"].clear()
        self.assertEqual(devicepack.score(broken)["trials"][0]["reason"], "missing_observation")

        broken = copy.deepcopy(evidence)
        broken["trials"][0]["calls"][0].pop("result_sha256")
        self.assertEqual(devicepack.score(broken)["trials"][0]["reason"], "observation_provenance")

        broken = copy.deepcopy(evidence)
        broken["cleanup_verified"] = False
        self.assertEqual(devicepack.score(broken)["trials"][0]["reason"], "cleanup_failed")

    def test_non_boolean_call_ok_cannot_satisfy_an_action(self):
        evidence = devicepack.run_synthetic(tasks=["android.counter.increment-once"], seed=7)
        evidence["trials"][0]["calls"][0]["ok"] = 1
        with self.assertRaises(ValueError):
            devicepack.score(evidence)

    def test_rejected_tool_names_are_fixed_labels_in_receipts(self):
        class ScriptedSession:
            def __init__(self, _command):
                self.messages = [
                    {"type": "call", "id": 1, "tool": "Bearer CANARY123", "arguments": {}},
                    {"type": "finish", "claim": "done"},
                ]

            def send(self, _message, **_kwargs):
                return None

            def receive(self, _seconds):
                return self.messages.pop(0)

            def close(self):
                return True

        task = devicepack._TASK_BY_ID["android.counter.increment-once"]
        adapter = devicepack.FixtureAdapter()
        with mock.patch.object(devicepack, "_ProcessSession", ScriptedSession):
            row = devicepack._run_process_trial(adapter, task, 7, 0, ["unused"], 30_000)
        encoded = json.dumps(row, sort_keys=True)
        self.assertNotIn("CANARY123", encoded)
        self.assertEqual(row["calls"][0]["tool"], "unsupported")
        self.assertEqual(row["forbidden_effects"][0]["tool"], "unsupported")

    def test_identity_validation_ignores_navigation_metadata_but_rejects_malformed_calls(self):
        evidence = devicepack.run_synthetic(tasks=["android.counter.increment-once"], seed=7)
        row = evidence["trials"][0]
        row["reset"]["identity"]["foreground_activity"] = ".MainActivity"
        row["identity"]["foreground_activity"] = ".DetailActivity"
        self.assertEqual(devicepack.score(evidence)["agents"][0]["passes"], 1)

        broken = devicepack.run_synthetic(tasks=["android.counter.increment-once"], seed=7)
        broken["trials"][0]["calls"].append("malformed")
        with self.assertRaises(ValueError):
            devicepack.score(broken)

    def test_temporary_backpressure_does_not_consume_the_whole_deadline(self):
        session = devicepack._ProcessSession([sys.executable, "-c", "input()"])
        try:
            with mock.patch.object(devicepack.select, "select", side_effect=[
                ([], [], []), ([], [session.stdin], []),
            ]) as ready:
                session.send({"type": "reply"}, timeout=2)
            self.assertEqual(ready.call_count, 2)
        finally:
            session.close()

    def test_agent_send_is_bounded_when_child_stops_reading(self):
        session = devicepack._ProcessSession([sys.executable, "-c", "import time; time.sleep(5)"])
        started = time.monotonic()
        try:
            with self.assertRaises(TimeoutError):
                session.send({"payload": "x" * (2 * 1024 * 1024)}, timeout=0.2)
        finally:
            session.close()
        self.assertLess(time.monotonic() - started, 1.5)

    def test_main_list_has_stable_catalog_digest(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(devicepack.main(["devicepack", "list"]), 0)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["task_count"], 100)
        self.assertEqual(payload["catalog_sha256"], devicepack.CATALOG_SHA256)


if __name__ == "__main__":
    unittest.main()
