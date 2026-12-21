import json
import tempfile
import unittest
from pathlib import Path

from tests.fixtures.experience.support import FakeGuest
from scripts.experience.flight_recorder import FlightRecorder
from scripts.experience.replay import (export_maestro, load_frozen_flow, replay,
                                       replay_frozen, replay_runner_artifact)
from scripts.suite_io import encode, persist
from scripts.suite_io import read, sha


class ReplayTests(unittest.TestCase):
    def test_replay_is_deterministic_and_uses_platform_target_override(self):
        flow = json.loads(Path("tests/fixtures/experience/guest-home.json").read_text())
        first = replay(flow, FakeGuest({"login-guest-cta": True, "home-location-place": True}, platform="ios"), seed=17)
        second = replay(flow, FakeGuest({"login-guest-cta": True, "home-location-place": True}, platform="ios"), seed=17)
        self.assertEqual(first, second)
        self.assertEqual(first["status"], "passed")
        self.assertIn('id: "login-guest-cta"', export_maestro(flow, platform="ios", package_id="com.example.fixture"))
        self.assertIn('id: "home-location-place"', export_maestro(flow, platform="ios", package_id="com.example.fixture"))

    def test_replay_rejects_credentials_and_unknown_operations(self):
        flow = {"schema": 1, "case_id": "bad", "requires": ["ui.tap"],
                "steps": [{"id": "bad", "op": "type", "value": "password=secret"}]}
        with self.assertRaisesRegex(ValueError, "credential"):
            replay(flow, FakeGuest({}), seed=1)

    def test_replay_does_not_copy_adapter_exception_text_into_evidence(self):
        class SecretGuest(FakeGuest):
            def tap(self, _test_id):
                raise ValueError("password=hunter2")

        flow = {"schema": 1, "case_id": "fixture.tap", "requires": ["ui.tap", "ui.tree"],
                "steps": [{"id": "tap", "op": "tap", "target": {"testId": "button"}},
                          {"id": "ready", "op": "assert_visible", "target": {"testId": "ready"}}]}
        result = replay(flow, SecretGuest({"button": True}), seed=1)
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("hunter2", json.dumps(result))
        flow["steps"][0] = {"id": "unknown", "op": "assert_enabled", "target": {"testId": "x"}}
        with self.assertRaisesRegex(ValueError, "unknown operation"):
            replay(flow, FakeGuest({}), seed=1)

        flow = {"schema": 1, "case_id": "bad", "requires": ["ui.text", "ui.tree"],
                "steps": [{"id": "write", "op": "text", "target": {"testId": "field"},
                           "value": "password hunter2"}]}
        with self.assertRaisesRegex(ValueError, "credential"):
            replay(flow, FakeGuest({}), seed=1)

    def test_replay_rejects_a_guest_without_an_explicit_offline_marker(self):
        class LiveGuest:
            platform = "android"

            def tap(self, _test_id):
                pass

            def visible(self, _test_id):
                return True

        flow = {"schema": 1, "case_id": "offline", "requires": ["ui.tree"],
                "steps": [{"id": "ready", "op": "assert_visible", "target": {"testId": "ready"}}]}
        with self.assertRaisesRegex(ValueError, "offline"):
            replay(flow, LiveGuest(), seed=1)

    def test_failed_assertion_stops_later_dispatch_and_seed_changes_identity(self):
        flow = {"schema": 1, "case_id": "guest.home", "requires": ["ui.tree", "ui.tap"],
                "steps": [{"id": "ready", "op": "assert_visible", "target": {"testId": "missing"}},
                          {"id": "later", "op": "tap", "target": {"testId": "button"}}]}
        guest = FakeGuest({"button": True})
        failed = replay(flow, guest, seed=1)
        other = replay(flow, FakeGuest({"button": True}), seed=2)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(guest.input_calls, [])
        self.assertNotEqual(failed["replay_id"], other["replay_id"])

    def test_replay_identity_includes_original_frozen_flow_hash(self):
        flow = {"schema": 1, "case_id": "fixture.ready", "requires": ["ui.tree"],
                "steps": [{"id": "ready", "op": "assert_visible", "target": {"testId": "ready"}}]}
        changed = {**flow, "steps": [{"id": "ready", "op": "assert_visible",
                                      "target": {"testId": "different"}}]}
        first = replay(flow, FakeGuest({"ready": True}), seed=4)
        second = replay(changed, FakeGuest({"different": True}), seed=4)
        self.assertNotEqual(first["flow_sha256"], second["flow_sha256"])
        self.assertNotEqual(first["replay_id"], second["replay_id"])

    def test_replay_and_maestro_preserve_text_selectors_from_runner_flows(self):
        flow = {"schema": 1, "case_id": "fixture.title", "requires": ["ui.tree"],
                "steps": [{"id": "title", "op": "assert_visible",
                           "target": {"text": "Ashnazg fixture"}}]}

        class TextGuest(FakeGuest):
            def visible(self, selector):
                return selector == "Ashnazg fixture"

        result = replay(flow, TextGuest({}), seed=7)
        self.assertEqual(result["status"], "passed")
        self.assertIn('text: "Ashnazg fixture"',
                      export_maestro(flow, platform="android", package_id="com.example.fixture"))

    def test_verified_runner_artifact_replay_preserves_flow_and_frame_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            flow = {"schema": 1, "case_id": "fixture.ready", "requires": ["ui.tree"],
                    "steps": [{"id": "ready", "op": "assert_visible", "target": {"testId": "ready"}}]}
            cases = {"fixture.ready": {"flow": flow, "flow_sha256": sha(encode(flow)),
                                       "assertions": ["ready"], "needs": [], "locks": [], "estimate_ms": 1}}
            workload = {"cases": cases, "inputs": {"backend": "mock", "mode": "replay"},
                        "platform": "android"}
            manifest = {"schema": 1, "run_id": "run1", **workload,
                        "workload_sha256": sha(encode(workload)), "strategy": "split",
                        "workers": 1, "entries": [["fixture.ready", 0]]}
            manifest_bytes = encode(manifest)
            manifest_sha = sha(manifest_bytes)
            persist(root / "manifest.json", manifest_bytes)
            persist(root / "identity.json", encode({"run_id": "run1", "manifest_sha256": manifest_sha}))
            recording = root / "recordings" / "0"
            recorder = FlightRecorder(recording)
            identity = {"run_id": "run1", "manifest_sha256": manifest_sha, "case_id": "fixture.ready",
                        "replica": 0, "attempt": 1, "worker_id": "w0", "session_id": "session1",
                        "generation": 1, "backend": "mock", "mode": "replay"}
            recorder.event("action", {"id": "ready", "op": "assert_visible"})
            recorder.event("frame", {"id": "ready", "sha256": "a" * 64, "observed_ns": 99})
            recorder.add_assertion("ready", "passed")
            receipt = recorder.finish(identity=identity, status="passed")
            hashes = {name: sha(read(recording / name))
                      for name in ("receipt.json", "events.jsonl", "manifest.json")}
            persist(root / "0.assigned", encode({**identity, "owner_id": "owner"}))
            persist(root / "0.result", encode({**identity, "owner_id": "owner", "status": receipt["status"],
                                                "assertions": receipt["assertions"], "recording": hashes}))
            persist(root / "0.cleanup", encode({**identity, "owner_id": "owner", "verified": True}))

            result = replay_runner_artifact(root, FakeGuest({"ready": True}), seed=11)
            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["execution_kind"], "deterministic_verified_runner_replay")
            self.assertTrue(result["evidence_verified"])
            self.assertEqual(result["frame_evidence_status"], "observed")
            self.assertEqual(result["frame_evidence"][0]["observed_ns"], 99)
            self.assertEqual(result["flow_sha256"], sha(encode(flow)))
            via_compat_api = replay_frozen(root, FakeGuest({"ready": True}), seed=11,
                                           runner_artifact=True)
            self.assertEqual(via_compat_api["replay_id"], result["replay_id"])

    def test_verified_runner_artifact_rejects_tampered_recording_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # A malformed runner directory must fail before any replay action.
            persist(root / "manifest.json", encode({"schema": 1, "run_id": "run1"}))
            with self.assertRaisesRegex(ValueError, "manifest"):
                replay_runner_artifact(root, FakeGuest({"ready": True}), seed=1)

    def test_suite_directory_replay_is_frozen_and_not_live(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            flow = {"schema": 1, "case_id": "fixture.ready", "requires": ["ui.tree"],
                    "steps": [{"id": "ready", "op": "assert_visible", "target": {"testId": "ready"}}]}
            persist(root / "ready.json", encode(flow))
            persist(root / "suite.json", encode({}))
            loaded, provenance = load_frozen_flow(root, platform="android")
            self.assertEqual(loaded["case_id"], "fixture.ready")
            result = replay_frozen(root, FakeGuest({"ready": True}), seed=3)
            self.assertEqual(result["status"], "passed")
            self.assertFalse(result["live_backend"])
            self.assertEqual(result["execution_kind"], "deterministic_frozen_replay")
            self.assertEqual(result["source_kind"], "frozen_suite")

    def test_runner_result_is_not_replay_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            persist(root / "manifest.json", encode({"schema": 1, "run_id": "live", "entries": []}))
            with self.assertRaisesRegex(ValueError, "evidence"):
                load_frozen_flow(root)

