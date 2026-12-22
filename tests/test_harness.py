import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts.harness import DeviceHarness, HarnessError
from scripts.integration import (FIXTURE_LOG_TAG, IntegrationFailure, artifact_evidence,
                                 assert_button_label, require_tagged_log_evidence, safe_snapshot,
                                 verify_preinstalled_apks,
                                 wait_for_framework_ready)


class ReadinessClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, duration):
        self.now += duration


class DeviceOwnershipTests(unittest.TestCase):
    def test_preinstalled_apks_require_system_paths_and_matching_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            apks = [root / "agent.apk", root / "fixture.apk"]
            for path, value in zip(apks, (b"agent build", b"fixture build")):
                path.write_bytes(value)
            class ApkHarness:
                def __init__(self, wrong=False, absent=False):
                    self.wrong, self.absent = wrong, absent
                def adb_cmd(self, *args, **kwargs):
                    if args[:3] == ("shell", "pm", "path"):
                        if self.absent:
                            return subprocess.CompletedProcess([], 0, "", "")
                        package = args[3]
                        name = "agent" if package.endswith("agent") else "fixture"
                        return subprocess.CompletedProcess([], 0, f"package:/system/app/{name}/{name}.apk\n", "")
                    target = Path(args[-1])
                    value = b"wrong APK" if self.wrong else (b"agent build" if "agent" in args[-2] else b"fixture build")
                    target.write_bytes(value)
                    return subprocess.CompletedProcess([], 0, "", "")
            verified = verify_preinstalled_apks(ApkHarness(), *apks)
            self.assertEqual(len(verified), 2)
            with self.assertRaisesRegex(IntegrationFailure, "not a preinstalled"):
                verify_preinstalled_apks(ApkHarness(absent=True), *apks)
            with self.assertRaisesRegex(IntegrationFailure, "hash"):
                verify_preinstalled_apks(ApkHarness(wrong=True), *apks)

    @staticmethod
    def bare_harness(token="ci-test-secret-token"):
        harness = DeviceHarness.__new__(DeviceHarness)
        harness.token = token
        harness.serial = "emulator-5554"
        return harness

    def settle(self, start, changes, *, output=None):
        """Drive the boot gate with a guest whose configuration changes at given uptimes."""
        now = [float(start)]
        harness = self.bare_harness()

        def adb(*args, **_kwargs):
            text = f"{now[0]} 1.0\n"
            if "dumpsys" in args[1]:
                sequence = 8 + sum(now[0] >= at for at in changes)
                text += (output if output is not None else
                         f"  mGlobalConfiguration={{1.0 310mcc260mnc [en_US] winConfig={{ mRotation=ROTATION_0}} "
                         f"s.{sequence} fontWeightAdjustment=0}}\n")
            return subprocess.CompletedProcess(args, 0, text, "")

        harness.adb_cmd = Mock(side_effect=adb)
        with patch("scripts.harness.time.monotonic", side_effect=lambda: now[0]), \
             patch("scripts.harness.time.sleep", side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds)):
            harness.wait_for_stable_configuration()
        return now[0], harness.adb_cmd.call_count

    def test_fresh_guest_is_not_ready_until_boot_configuration_settles(self):
        # Uptimes observed on an API 35 guest that already reported boot_completed.
        self.assertEqual(self.settle(21.5, (27.5, 28.5, 36.5, 43.5, 44))[0], 64)
        # A loaded host left 13 quiet seconds before the last change.
        self.assertEqual(self.settle(24, (35, 48))[0], 68)
        self.assertEqual(self.settle(500, (501,)), (500, 1))
        with self.assertRaisesRegex(HarnessError, "did not settle"):
            self.settle(10, range(10, 400, 5))
        for unknown in ("", "  mGlobalConfiguration={1.0 no sequence}\n"):
            with self.assertRaisesRegex(HarnessError, "could not be observed"):
                self.settle(10, (), output=unknown)

    def test_forward_collision_refuses_before_install_and_cleanup(self):
        devices = subprocess.CompletedProcess([], 0, "List of devices attached\nemulator-5554 device\n", "")
        forwards = subprocess.CompletedProcess([], 0, "emulator-5556 tcp:7777 tcp:8888\n", "")
        with patch("scripts.harness.adb_path", return_value="adb"), \
             patch("scripts.harness.subprocess.run", side_effect=[devices, forwards]) as run, \
             patch.dict(os.environ, {"ANDROID_SERIAL": ""}):
            harness = DeviceHarness()
            try:
                with self.assertRaisesRegex(HarnessError, "already forwarded"):
                    harness.start("missing-agent.apk", "missing-fixture.apk")
            finally:
                harness.cleanup()
            self.assertEqual(run.call_count, 2)
            self.assertEqual(run.call_args_list[1].args[0], ["adb", "forward", "--list"])

    def test_failure_snapshot_keeps_fixture_state_and_redacts_password_node(self):
        safe = safe_snapshot({"snapshotId": 7, "nodes": [
            {"id": 1, "testId": "count", "role": "button", "text": "Count: 1", "rect": [0, 0, 10, 10]},
            {"id": 2, "testId": "app:id/password", "role": "password", "text": "do-not-save", "rect": [0, 10, 10, 20]},
        ]})
        rendered = str(safe)
        self.assertIn("Count: 1", rendered)
        self.assertNotIn("do-not-save", rendered)
        self.assertNotIn("password", rendered)

    def test_log_evidence_uses_fixture_tag_and_rejects_wrong_tag(self):
        lines = ["I AshnazgFixture: count=1", "I AshnazgFixture: count=2"]
        require_tagged_log_evidence(lines, FIXTURE_LOG_TAG, "count=2")
        with self.assertRaises(IntegrationFailure):
            require_tagged_log_evidence(["I AshnazgAgent: count=2"], FIXTURE_LOG_TAG, "count=2")

    def test_artifact_manifest_includes_only_current_run_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            old = base / "run-old"
            current = base / "run-current"
            old.mkdir()
            current.mkdir()
            (old / "compose.png").write_bytes(b"old")
            (old / "failure-snapshot.json").write_text("{}")
            (current / "fixture-overlay.png").write_bytes(b"current")
            (current / "failure-logs.json").write_text("[]")
            screenshots, diagnostics = artifact_evidence(current)
            self.assertEqual([Path(p).name for p in screenshots], ["fixture-overlay.png"])
            self.assertEqual([Path(p).name for p in diagnostics], ["failure-logs.json"])

    def test_failure_diagnostics_are_disabled_without_explicit_opt_in(self):
        harness = self.bare_harness()
        with tempfile.TemporaryDirectory() as temporary, \
             patch.dict(os.environ, {"ASHNAZG_CI_DIAGNOSTICS": "0"}), \
             patch.object(harness, "adb_cmd") as adb:
            output = Path(temporary) / "diagnostics"
            self.assertIsNone(harness.collect_failure_diagnostics(output))
            self.assertFalse(output.exists())
            adb.assert_not_called()

    def test_opted_in_failure_diagnostics_are_bounded_and_token_redacted(self):
        token = "private-ci-session-token"
        harness = self.bare_harness(token)
        fake = subprocess.CompletedProcess([], 0, "x" * 100_000 + token + "tail",
                                           "e" * 10_000 + token + "stderr-tail")
        timeout = subprocess.TimeoutExpired(["adb", "logcat"], 20,
                                            output="timeout-start " + token + " timeout-end",
                                            stderr="timeout-stderr " + token)
        with tempfile.TemporaryDirectory() as temporary, \
             patch.dict(os.environ, {"ASHNAZG_CI_DIAGNOSTICS": "1"}), \
             patch.object(harness, "adb_cmd", side_effect=[timeout] + [fake] * 6) as adb:
            path = harness.collect_failure_diagnostics(Path(temporary))
            self.assertEqual(adb.call_count, 7)
            self.assertIsNotNone(path)
            content = path.read_text()
            diagnostic = json.loads(content)["diagnostics"]
            self.assertNotIn(token, content)
            self.assertIn("<redacted>", content)
            self.assertIn("activity_last_anr", content)
            self.assertIn("logcat_tail", content)
            self.assertIn("agent_meminfo", content)
            self.assertIn("<redacted>", diagnostic["activity_last_anr"]["stdout"])
            self.assertIn("<redacted>", diagnostic["activity_last_anr"]["stderr"])
            self.assertLessEqual(len(diagnostic["logcat_tail"]["stdout"]), 64_000)
            self.assertLessEqual(len(diagnostic["logcat_tail"]["stderr"]), 4_000)
            self.assertLessEqual(len(diagnostic["activity_last_anr"]["stderr"]), 4_000)

    def test_button_state_label_is_bound_to_test_id_not_globally_unique_text(self):
        snapshot = {"nodes": [
            {"id": 1, "testId": "rn-button", "role": "button", "text": "", "rect": [10, 10, 100, 50]},
            {"id": 2, "role": "text", "text": "React Native count: 1", "rect": [20, 20, 90, 40]},
            {"id": 3, "role": "text", "text": "React Native count: 1", "rect": [0, 60, 80, 80]},
        ]}
        assert_button_label(snapshot, "rn-button", "React Native count: 1")
        with self.assertRaisesRegex(IntegrationFailure, "expected state label"):
            assert_button_label(snapshot, "rn-button", "React Native count: 2")

    def test_framework_readiness_waits_for_valid_button_label_association(self):
        class FakeClient:
            def __init__(self):
                self.snapshots = [
                    {"nodes": [
                        {"testId": "compose-button", "enabled": True, "rect": [63, 192, 486, 318]},
                        {"text": "Compose count: 0", "rect": [126, 281, 423, 334]},
                    ]},
                    {"nodes": [
                        {"testId": "compose-button", "enabled": True, "rect": [63, 192, 486, 360]},
                        {"text": "Compose count: 0", "rect": [126, 240, 423, 293]},
                    ]},
                ]
                self.calls = 0

            def call(self, method):
                self.assert_snapshot_method(method)
                snapshot = self.snapshots[self.calls]
                self.calls += 1
                return snapshot

            @staticmethod
            def assert_snapshot_method(method):
                if method != "ui_snapshot":
                    raise AssertionError(f"unexpected client call: {method}")

        client = FakeClient()
        clock = ReadinessClock()
        with patch("scripts.integration.time.monotonic", clock.monotonic), \
             patch("scripts.integration.time.sleep", clock.sleep):
            ready = wait_for_framework_ready(client, "compose-button", "Compose count: 0")
        self.assertEqual(client.calls, 2)
        self.assertEqual(ready["nodes"][0]["testId"], "compose-button")

    def test_framework_readiness_times_out_if_button_label_never_matches(self):
        class FakeClient:
            def __init__(self):
                self.calls = 0

            def call(self, method):
                self.calls += 1
                return {"nodes": [
                    {"testId": "compose-button", "enabled": True, "rect": [63, 192, 486, 318]},
                    {"text": "Compose count: 0", "rect": [126, 281, 423, 334]},
                ]}

        client = FakeClient()
        clock = ReadinessClock()
        with patch("scripts.integration.time.monotonic", clock.monotonic), \
             patch("scripts.integration.time.sleep", clock.sleep), \
             self.assertRaisesRegex(IntegrationFailure, "did not become ready"):
            wait_for_framework_ready(client, "compose-button", "Compose count: 0",
                                     timeout_seconds=0.003, poll_interval_seconds=0.001)
        self.assertGreaterEqual(client.calls, 2)

    def test_framework_readiness_requires_enabled_button(self):
        class FakeClient:
            def call(self, method):
                return {"nodes": [
                    {"testId": "compose-button", "enabled": False, "rect": [63, 192, 486, 360]},
                    {"text": "Compose count: 0", "rect": [126, 240, 423, 293]},
                ]}

        clock = ReadinessClock()
        with patch("scripts.integration.time.monotonic", clock.monotonic), \
             patch("scripts.integration.time.sleep", clock.sleep), \
             self.assertRaisesRegex(IntegrationFailure, "did not become ready"):
            wait_for_framework_ready(FakeClient(), "compose-button", "Compose count: 0",
                                     timeout_seconds=0.003, poll_interval_seconds=0.001)

    def test_framework_readiness_propagates_rpc_failures(self):
        class FakeClient:
            calls = 0

            def call(self, method):
                self.calls += 1
                raise IntegrationFailure("guest closed the RPC connection")

        client = FakeClient()
        with self.assertRaisesRegex(IntegrationFailure, "guest closed the RPC connection"):
            wait_for_framework_ready(client, "compose-button", "Compose count: 0",
                                     timeout_seconds=1, poll_interval_seconds=0.001)
        self.assertEqual(client.calls, 1)


if __name__ == "__main__":
    unittest.main()


class AutomaticForwardTests(unittest.TestCase):
    def test_two_serials_keep_distinct_endpoints_and_remove_only_owned_ports(self):
        from unittest.mock import Mock

        with patch("scripts.harness.adb_path", return_value="adb"), \
             patch("scripts.harness.select_device", side_effect=["guest-a", "guest-b"]):
            first, second = DeviceHarness(local_port=0), DeviceHarness(local_port=0)
        for harness, port in [(first, 23451), (second, 23452)]:
            harness.adb_cmd = Mock(return_value=subprocess.CompletedProcess([], 0, str(port), ""))
            harness.open_forward()
            harness.adb_cmd.assert_called_once_with("forward", "--no-rebind", "tcp:0", "tcp:7777")
            self.assertEqual(harness.agent_addr, f"127.0.0.1:{port}")
            harness.cleanup()
            harness.adb_cmd.assert_called_with("forward", "--remove", f"tcp:{port}", check=False)
