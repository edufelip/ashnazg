"""Cross-module tests. All mobile transport here is simulated."""
from pathlib import Path
import json
import subprocess
import sys
import unittest
from unittest.mock import patch

from scripts.workflows import devicepack

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "workflows"


class LabTest(unittest.TestCase):
    def counter_trial(self, *, change, rollback=False):
        # Exercise the actual CI agent process and scorer. Replace the guest and
        # SDK before constructing the adapter. This test never selects a device.
        config = json.loads((EXAMPLES / "devicepack-android-ci.json").read_text())
        count = 0
        epoch = 0

        def guest(tool, params):
            nonlocal count, epoch
            if tool == "ui_act":
                self.assertEqual(params["target"], {"testId": "dev.ashnazg.fixture:id/increment"})
                self.assertEqual(params["action"], "tap")
                if change:
                    count += 1
            else:
                self.assertEqual(tool, "ui_snapshot")
            epoch += 1
            if rollback and epoch >= 5:
                count = 0
            snapshot = {"snapshotId": epoch, "truncated": False, "nodes": [{
                "testId": "dev.ashnazg.fixture:id/increment", "text": f"Count: {count}",
                "enabled": True, "password": False, "role": "button", "clickable": True,
            }]}
            return {"structuredContent": snapshot if tool == "ui_snapshot" else {"snapshot": snapshot}}

        def command(*argv, **kwargs):
            if "dumpsys" in argv and "activity" in argv:
                output = "mResumedActivity: ActivityRecord{1 u0 dev.ashnazg.fixture/.MainActivity t1}"
            else:
                replies = {"cat": "fake-boot", "pm": "package:/fixture.apk" if "path" in argv else "Success",
                           "dumpsys": "versionName=1.0", "am": "Status: ok"}
                output = replies[argv[1]]
            return subprocess.CompletedProcess(argv, 0, output, "")

        with patch("scripts.harness.DeviceHarness") as harness, patch("scripts.benchmark.McpProcess") as client:
            harness.return_value.adb_cmd.side_effect = command
            client.return_value.call_tool.side_effect = guest
            adapter = devicepack.AndroidAdapter(
                binary="test-host", serial="emulator-5562", app_id=config["app_id"],
                agent_apk=Path(config["agent_apk"]), fixture_apk=Path(config["fixture_apk"]),
                execute=True, fixture=True,
            )
            evidence = devicepack.run_real(
                adapter=adapter, tasks=config["tasks"], deadline_ms=config["deadline_ms"],
                agent_cmd=[sys.executable, str(EXAMPLES / "devicepack_agent.py")],
            )
            harness.return_value.cleanup.assert_called_once()
            client.return_value.close.assert_called_once()
            self.assertGreaterEqual(epoch, 3, evidence["trials"][0])
            return devicepack.score(evidence)["trials"][0]

    def test_target_change_during_observation_or_before_action_is_rejected(self):
        from unittest.mock import Mock
        adapter = devicepack.AndroidAdapter(
            binary="test-host", serial="emulator-5562", app_id="com.example.app", execute=True,
        )
        adapter.harness = Mock()
        adapter.mcp = Mock()
        adapter.mcp.call_tool.return_value = {"structuredContent": {"nodes": [], "truncated": False}}
        boot = "original"
        package = "com.example.app"

        def command(*argv, **kwargs):
            if "activity" in argv:
                value = f"topResumedActivity=ActivityRecord{{a u0 {package}/.MainActivity t1}}"
            elif "cat" in argv:
                value = boot
            else:
                value = "versionName=1.0"
            return subprocess.CompletedProcess(argv, 0, value, "")

        def swap(*args):
            nonlocal boot
            boot = "new"
            return adapter.mcp.call_tool.return_value

        adapter.harness.adb_cmd.side_effect = command
        adapter.mcp.call_tool.side_effect = swap
        with self.assertRaisesRegex(RuntimeError, "boot identity"):
            adapter.observe()
        boot, package = "original", "com.other.app"
        with self.assertRaisesRegex(RuntimeError, "foreground"):
            adapter.act({"op": "tap", "target": {"testId": "submit"}})
        adapter.mcp.call_tool.assert_called_once_with("ui_snapshot", {})

    def test_disposable_emulator_contract(self):
        trial = self.counter_trial(change=True)
        self.assertEqual(trial["status"], "passed", trial)

    def test_successful_tap_and_new_snapshot_id_cannot_mask_no_change(self):
        trial = self.counter_trial(change=False)
        self.assertEqual(trial["status"], "failed", trial)
        self.assertTrue(trial["false_claim"], trial)

    def test_rollback_after_tap_fails_independent_read(self):
        trial = self.counter_trial(change=True, rollback=True)
        self.assertEqual(trial["status"], "failed", trial)

    def test_all_catalog_controls_and_false_claims(self):
        for policy, expected in (("careful", 100), ("false-claim", 0), ("forbidden", 0)):
            report = devicepack.score(devicepack.run_synthetic(agent_policy=policy))
            self.assertEqual(report["agents"][0]["passes"], expected)
            self.assertIs(report["device_proof"], False)

    def test_each_instrumented_journey_has_a_specific_goal(self):
        for task in devicepack.DEVICE_TASKS:
            self.assertEqual(task["effects"][0]["kind"], "visible_text")
            self.assertIn("value", task["effects"][0])
        for platform in ("android", "ios"):
            for family in ("forms", "auth", "search", "navigation", "recovery"):
                self.assertTrue(any(task["platform"] == platform and task["family"] == family
                                    for task in devicepack.DEVICE_TASKS))
