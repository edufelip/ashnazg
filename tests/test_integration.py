import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from scripts.integration import (IntegrationFailure, PRE_INPUT_INVALIDATION, RpcFailure,
                                 _verify_stale_exploration_refusal, assert_sentinel, bundled_preflight,
                                 tap_marked, verify_change_during_snapshot, verify_live_android_exploration,
                                 verify_mcp, verify_native_audit, verify_scoped_counter)


class ScopedCounterTests(unittest.TestCase):
    def test_requires_pre_dispatch_refusal_and_one_confirmed_increment(self):
        package = "dev.ashnazg.fixture"
        def screen(count):
            return {"nodes": [{"testId": f"{package}:id/increment", "text": f"Count: {count}"}]}

        for refusal, final, attempts in (("not_attempted", 3, 1), ("unknown", 3, 0),
                                         ("not_attempted", 4, 1)):
            with self.subTest(refusal=refusal, final=final):
                client = Mock()
                client.response.side_effect = [{"error": {}}, {"error": {
                    "data": {"dispatch": {"outcome": refusal}}}}]
                client.call.side_effect = [
                    {"package": package, "scopeVersion": 1}, screen(2),
                    {"dispatch": {"outcome": "accepted"}}, screen(2), screen(final)]
                with patch("scripts.integration.time.sleep"):
                    if refusal == "not_attempted" and final == 3:
                        verify_scoped_counter(client)
                    else:
                        with self.assertRaises(IntegrationFailure):
                            verify_scoped_counter(client)
                self.assertEqual(sum(call.args[0] == "scoped_ui_act"
                                     for call in client.call.call_args_list), attempts)


class MarkedTapTests(unittest.TestCase):
    def client(self, failures, texts=("Count: 1",) * 4):
        texts, failures, taps = iter(texts), list(failures), []
        captures = iter(range(1, 9))

        def call(method, params=None):
            if method == "ui_snapshot":
                return {"nodes": [{"id": 3, "testId": "button", "text": next(texts)}]}
            if method == "ui_screenshot":
                return {"snapshotId": next(captures), "marks": [{"id": 3}]}
            taps.append(params["target"]["snapshotId"])
            if failures:
                raise RpcFailure(failures.pop(0), method)
            return {"settled": True, "snapshot": {"nodes": []}}

        return Mock(call=call), taps

    def test_only_a_proven_pre_input_refusal_recaptures_and_taps_again(self):
        refused = {"code": -32602, "message": PRE_INPUT_INVALIDATION}
        with patch("scripts.integration.verify_marks"):
            client, taps = self.client([refused])
            _, image = tap_marked(client, "button", "Count: 1")
            self.assertEqual(taps, [1, 2])
            self.assertEqual(image["snapshotId"], 2)
            client, taps = self.client([refused] * 3)
            with self.assertRaises(IntegrationFailure):
                tap_marked(client, "button", "Count: 1")
            self.assertEqual(taps, [1, 2, 3])
            # The control moved on, so another tap could be a duplicate.
            client, taps = self.client([refused], ("Count: 1", "Count: 2"))
            with self.assertRaisesRegex(IntegrationFailure, "without a confirmed tap"):
                tap_marked(client, "button", "Count: 1")
            self.assertEqual(taps, [1])
            for error in ({"code": -32000, "message": PRE_INPUT_INVALIDATION},
                          {"code": -32602, "message": "stale target identity changed since the snapshot"},
                          {"code": -32603, "message": "input dispatch failed"}):
                client, taps = self.client([error])
                with self.assertRaises(IntegrationFailure):
                    tap_marked(client, "button", "Count: 1")
                self.assertEqual(taps, [1], error)


class StandaloneBundleTests(unittest.TestCase):
    def test_sentinel_requires_unique_complete_current_observation(self):
        expected = "ashnazg.hermes.v1"
        node = {"testId": "bundle-sentinel", "text": expected}
        assert_sentinel({"nodes": [node], "truncated": False}, expected)
        for nodes, truncated in (([], False), ([node], True), ([node, node], False),
                                 ([dict(node, text="ashnazg.expo.v1")], False),
                                 ([dict(node, testId="title")], False), ([node], None)):
            with self.subTest(nodes=nodes, truncated=truncated), self.assertRaises(IntegrationFailure):
                assert_sentinel({"nodes": nodes, "truncated": truncated}, expected)

    @patch("scripts.integration.check_bundle")
    @patch("scripts.integration.subprocess.run")
    def test_preflight_checks_pin_package_and_abi_coverage(self, doctor, inspect):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            apk = root / "artifacts/fixtures/hermes.apk"
            apk.parent.mkdir(parents=True)
            apk.touch()
            approved = "a" * 64
            report = {"package": "com.ashnazg.fixture.hermes", "sha256": approved,
                      "version_name": "1", "abis": ["x86_64", "arm64-v8a"]}
            for mismatch in ({"sha256": "b" * 64}, {"package": "com.ashnazg.fixture.expo"}):
                doctor.return_value.stdout = json.dumps({**report, **mismatch})
                with self.assertRaises(IntegrationFailure):
                    bundled_preflight("cli", root, "hermes", approved)
            inspect.assert_not_called()
            doctor.return_value.stdout = json.dumps(report)
            for abis, count in ((["x86_64"], 1), (report["abis"], 0), (report["abis"], 2)):
                inspect.return_value = {"abis": abis, "entries": [{"role": "javascript_bundle"}] * count}
                with self.assertRaises(IntegrationFailure):
                    bundled_preflight("cli", root, "hermes", approved)
            inspect.return_value = {"abis": report["abis"], "entries": [{"role": "javascript_bundle"}]}
            path, info = bundled_preflight("cli", root, "hermes", approved)
            self.assertEqual((path, info["sentinel"]), (apk, "ashnazg.hermes.v1"))


class McpIntegrationTests(unittest.TestCase):
    def test_mcp_installs_use_fixture_apk_supplied_by_root(self):
        harness = Mock(token="ci-test-token", serial="127.0.0.1:15555")
        process = Mock()
        process.poll.return_value = None
        requests = []

        def respond(_process, message, response_id=None, *, allow_error=False):
            if response_id is None:
                return None
            requests.append(message)
            params = message.get("params", {})
            if message["id"] == 1:
                result = {"protocolVersion": "2025-03-26"}
            elif message["id"] == 2:
                result = {"tools": [{"name": name} for name in
                           ("ui_snapshot", "ui_act", "ui_screenshot", "app_logs", "app_install")]}
            elif params.get("name") == "ui_screenshot":
                result = {"content": [{"type": "image", "mimeType": "image/png",
                                       "data": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
                                               "AAAADUlEQVQIW2NgYGD4DwABBAEAHnOcQAAAAABJRU5ErkJggg=="}]}
                if "crop" in params["arguments"]:
                    metadata = {"frameId": 1, "cropRect": [4, 2, 5, 3], "width": 1, "height": 1,
                                "trace": {"phases": [{"name": "screenshot.capture"},
                                                     {"name": "screenshot.encode"}]}}
                    result["content"].append({"type": "text", "text": json.dumps(metadata)})
            elif params.get("name") == "app_install" and params["arguments"]["launch"]:
                result = {"structuredContent": {"installed": True, "package": "dev.ashnazg.fixture"}}
            elif params.get("name") == "ui_snapshot":
                result = {"structuredContent": {"nodes": [
                    {"testId": "dev.ashnazg.fixture:id/increment"}, {"text": "Count: 0"}
                ]}}
            elif allow_error:
                return {"id": response_id, "error": {"message": "expected invalid request"}}
            else:
                result = {}
            return {"id": response_id, "result": result}

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture_apk = root / "agent-android/fixture/build/outputs/apk/debug/fixture-debug.apk"
            fixture_apk.parent.mkdir(parents=True)
            fixture_apk.write_bytes(b"root fixture artifact")
            artifact_dir = root / "artifacts"
            with patch("scripts.integration.RpcClient"), \
                 patch("scripts.integration.prepare_native_fixture"), \
                 patch("scripts.integration.subprocess.Popen", return_value=process), \
                 patch("scripts.integration.mcp_send", side_effect=respond):
                verify_mcp("ashnazg", harness, artifact_dir, fixture_apk.resolve())

        install_arguments = [message["params"]["arguments"] for message in requests
                             if message.get("params", {}).get("name") == "app_install"]
        self.assertEqual(install_arguments, [
            {"path": str(fixture_apk.resolve()), "launch": False},
            {"path": str(fixture_apk.resolve()), "launch": True},
        ])
        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=5)


class LiveAndroidIntegrationTests(unittest.TestCase):
    package = "dev.ashnazg.fixture"

    def home(self, token):
        return {"observation": token, "truncated": False,
                "nodes": [{"testId": f"{self.package}:id/explore_home"},
                          {"testId": f"{self.package}:id/explore_open_details", "clickable": True,
                           "enabled": True, "password": False}]}

    @patch("scripts.integration.time.sleep")
    def test_startup_waits_for_scoped_home_and_sends_stale_probe_only_once(self, sleep):
        client = Mock()
        window_missing = RpcFailure({"code": -32000, "message": "scoped operation failed"},
                                    "scoped_explore_snapshot")
        client.call.side_effect = [
            window_missing, {"observation": "loading", "truncated": False, "nodes": []},
            self.home("interrupted"), window_missing, self.home("old"), self.home("fresh"),
        ]
        client.response.return_value = {"error": {"data": {"dispatch": {"outcome": "not_attempted"}}}}
        _verify_stale_exploration_refusal(client, self.package)
        self.assertEqual(client.call.call_args_list, [
            call("scoped_explore_snapshot", {"package": self.package, "params": {}})] * 6)
        self.assertEqual(sleep.call_count, 3)
        client.send.assert_called_once()
        self.assertEqual(client.send.call_args.args[1]["params"]["observation"], "old")

    @patch("scripts.integration.time.sleep")
    def test_scoped_readiness_timeout_never_attempts_a_tap(self, sleep):
        client = Mock()
        client.call.side_effect = RpcFailure({"code": -32000, "message": "scoped operation failed"},
                                             "scoped_explore_snapshot")
        with patch("scripts.integration.time.monotonic", side_effect=[0, 0, 16]):
            with self.assertRaisesRegex(IntegrationFailure, "scoped Home"):
                _verify_stale_exploration_refusal(client, self.package)
        client.send.assert_not_called()

    def test_stale_probe_requires_distinct_complete_observations(self):
        for second in [self.home("old"), dict(self.home("fresh"), truncated=True)]:
            with self.subTest(second=second):
                client = Mock()
                client.call.side_effect = [self.home("old"), second]
                with self.assertRaises(IntegrationFailure):
                    _verify_stale_exploration_refusal(client, self.package)
                client.send.assert_not_called()

    def test_scoped_setup_does_not_retry_authentication_or_uncertain_taps(self):
        client = Mock()
        client.call.side_effect = RpcFailure({"code": -32001, "message": "unauthenticated"},
                                             "scoped_explore_snapshot")
        with self.assertRaises(RpcFailure):
            _verify_stale_exploration_refusal(client, self.package)
        client.call.assert_called_once()
        client.send.assert_not_called()
        client.call.side_effect = [self.home("old"), self.home("fresh")]
        client.response.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            _verify_stale_exploration_refusal(client, self.package)
        client.send.assert_called_once()

    @patch("scripts.integration._run_live_session_command")
    def test_owned_fixture_journey_drains_and_releases_its_private_lease(self, run_command):
        harness = Mock(token="ci-test-token", serial="emulator-owned", agent_addr="127.0.0.1:7777")
        harness.adb_cmd.return_value = Mock(returncode=0)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifact_dir = root / "artifacts"
            calls = []
            client = Mock()
            client.call.side_effect = [
                self.home("old"), self.home("fresh"),
                {"nodes": [{"testId": "dev.ashnazg.fixture:id/explore_empty"}]},
            ]
            client.response.return_value = {"error": {"data": {"dispatch": {"outcome": "not_attempted"}}}}

            def command(command, env, *, label, timeout=45.0):
                calls.append((command, env, label, timeout))
                if label == "lease start":
                    proof = Path(command[command.index("--proof-out") + 1])
                    proof.write_bytes(b"private-proof")
                    return json.dumps({"session_id": "session-1", "generation": 1,
                                       "owner_id": command[command.index("--owner-id") + 1]})
                proof = Path(command[command.index("--proof-file") + 1])
                self.assertEqual(proof.read_bytes(), b"private-proof")
                if label == "exploration":
                    return json.dumps({"schema": 1, "execution_kind": "live_android_exploration",
                                       "status": "observed", "live_backend": True, "moves": 2,
                                       "path": ["Home", "Details", "Empty"], "steps": [],
                                       "graph": {}, "frontier": [{"screen": "Home", "action": "tap:safe"}]})
                return "{}"

            run_command.side_effect = command
            report = verify_live_android_exploration("ashnazg", harness, root, artifact_dir, client=client)
            self.assertEqual(client.send.call_args.args[1]["params"]["observation"], "old")
            self.assertFalse(Path(calls[0][1]["ASHNAZG_STATE_ROOT"]).exists())
            self.assertTrue((artifact_dir / "live-exploration.json").is_file())

        self.assertEqual(report["path"], ["Home", "Details", "Empty"])
        labels = [item[2] for item in calls]
        self.assertEqual(labels, ["lease start", "exploration", "lease drain", "lease release"])
        start = calls[0][0]
        self.assertIn("--action-scope", start)
        self.assertEqual(start[start.index("--action-scope") + 1], "fixture")
        self.assertEqual(start[start.index("--allow-package") + 1], "dev.ashnazg.fixture")
        self.assertEqual(start[start.index("--allow-operation") + 1], "tap")
        self.assertIn("--owner-pid", start)
        launch_args = harness.adb_cmd.call_args_list[1].args
        self.assertIn("--ez", launch_args)
        self.assertIn("ashnazgExplore", launch_args)

    AUDIT_APK = "agent-android/fixture/build/outputs/apk/androidTest/debug/fixture-debug-androidTest.apk"
    REQUEST = "examples/accessibility/native-audit-live.json"

    def audit(self, root, cleanup="verified", **changes):
        """Run the audit step with a scripted report. The two seeded labels are the healthy result."""
        findings = [{"screen": screen, "state": "missing_label", "rule": "SpeakableTextPresentCheck", "target": target}
                    for screen, target in (("notes", "audit_notes_save"), ("queue", "audit_queue_retry"))]
        report = {"outcome": "issues_found", "coverage": "complete", "issues": 2, "uncovered": [], "findings": findings,
                  "platforms": [{"status": "issues", "reason": None, "cleanup": cleanup}], **changes}
        harness = Mock(serial="emulator-owned", adb="adb")
        with patch("scripts.native_audit.run", return_value=report) as run:
            try:
                return verify_native_audit(harness, root, root / "artifacts"), run, harness
            finally:
                if run.called:
                    self.assertEqual(harness.adb_cmd.call_args.args, ("uninstall", "dev.ashnazg.fixture.test"))

    def test_native_audit_needs_exactly_the_seeded_problems(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with self.assertRaisesRegex(IntegrationFailure, "test APK is missing"):
                self.audit(root)
            for name, content in ((self.AUDIT_APK, "apk"), (self.REQUEST, '{"platforms": ["android", "ios"]}')):
                (root / name).parent.mkdir(parents=True)
                (root / name).write_text(content)
            result, run, harness = self.audit(root)
            self.assertEqual(result, {"outcome": "issues_found", "coverage": "complete", "issues": 2, "cleanup": "verified"})
            with self.assertRaisesRegex(IntegrationFailure, "both of its apps ended"):
                self.audit(root, cleanup="failed")
            self.assertEqual((run.call_args.args[0]["platforms"], run.call_args.kwargs), (["android"], {"live": True}))
            self.assertTrue((root / "artifacts/native-audit-android.json").is_file())
            extra = {"screen": "notes", "state": "corrected", "rule": "SpeakableTextPresentCheck", "target": "audit_notes_save"}
            for changes in ({"findings": []}, {"findings": [extra]}, {"uncovered": ["android"]}):
                with self.subTest(changes=changes), self.assertRaisesRegex(IntegrationFailure, "exactly the two"):
                    self.audit(root, **changes)


class ChangeDuringSnapshotTests(unittest.TestCase):
    @patch("scripts.integration.time.sleep")
    def test_both_waits_must_see_most_messages(self, sleep):
        for expect, wait, passes in ((5, 5, True), (3, 3, True), (2, 5, False), (5, 2, False)):
            with self.subTest(expect=expect, wait=wait):
                hits = {"expect": expect, "ui_wait": wait}

                def respond(method, params):
                    kind = "ui_wait" if method == "ui_wait" else "expect" if "expect" in params else None
                    if kind is None:
                        return {}
                    hits[kind] -= 1
                    result = {"matched": hits[kind] >= 0}
                    return result if kind == "ui_wait" else {"postcondition": result}

                client = Mock()
                client.call.side_effect = respond
                if passes:
                    self.assertEqual(verify_change_during_snapshot(client, Mock()), {"expect": expect, "ui_wait": wait})
                else:
                    with self.assertRaisesRegex(IntegrationFailure, "missed a message"):
                        verify_change_during_snapshot(client, Mock())


if __name__ == "__main__":
    unittest.main()
