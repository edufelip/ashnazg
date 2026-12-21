import unittest
from unittest.mock import MagicMock, patch

from scripts.suite_android import AndroidWorker, COUNTER
from scripts.benchmark import IntegrationFailure, NoActiveWindow


class WorkerChecks(unittest.TestCase):
    def setUp(self):
        self.worker = AndroidWorker(None, None, None, {})
        self.worker._check = MagicMock()
        self.worker.mcp = MagicMock()
        self.snap = {"nodes": [{"testId": COUNTER, "text": "Count: 1"}]}
        self.worker._snapshot = MagicMock(return_value=self.snap)

    @patch("scripts.suite_android.time.sleep")
    @patch("scripts.suite_android.frame_count", return_value=1)
    def test_disappearing_window_rechecks_state_before_another_pixel_read(self, decode, sleep):
        self.worker.mcp.screenshot.side_effect = [NoActiveWindow("transition"), b"frame"]
        self.worker._confirm_counter(self.snap, 1)
        self.worker._snapshot.assert_called_once_with()
        self.assertEqual(self.worker.mcp.screenshot.call_count, 2)
        self.worker.mcp.call_tool.assert_not_called()
        decode.assert_called_once_with(b"frame", self.snap)
        sleep.assert_called_once()

    @patch("scripts.suite_android.time.sleep")
    def test_mismatched_screenshot_reply_is_never_retried(self, sleep):
        self.worker.mcp.screenshot.side_effect = IntegrationFailure("wrong reply")
        with self.assertRaisesRegex(IntegrationFailure, "wrong reply"):
            self.worker._confirm_counter(self.snap, 1)
        self.worker.mcp.screenshot.assert_called_once()
        self.worker._snapshot.assert_not_called()
        sleep.assert_not_called()

    @patch("scripts.suite_android.time.sleep")
    def test_window_retry_is_bounded_and_rechecks_the_lease(self, sleep):
        worker = self.worker
        worker.mcp.call_tool.side_effect = NoActiveWindow("transition")
        with self.assertRaises(NoActiveWindow):
            AndroidWorker._snapshot(worker)
        self.assertEqual(worker.mcp.call_tool.call_count, 5)
        self.assertEqual(worker._check.call_count, 5)
        self.assertEqual(sleep.call_count, 4)
        worker._check.side_effect = [None, RuntimeError("expired lease")]
        with self.assertRaisesRegex(RuntimeError, "expired lease"):
            AndroidWorker._snapshot(worker)
        self.assertEqual(worker.mcp.call_tool.call_count, 6)
        for call in worker.mcp.call_tool.call_args_list:
            self.assertEqual(call.args, ("ui_snapshot", {}))

    def test_guest_disposal_asks_for_teardown_not_for_new_work(self):
        worker = self.worker
        del worker._check
        worker.host, worker.device = MagicMock(), MagicMock(forward_created=False, instrumentation=None)
        worker.host.wait.return_value = 0
        worker.host.poll.return_value = 0
        worker.admitted = True
        worker.lease = dict(session_id="one", generation=1, owner_id="owner", backend="adb", mode="test")
        released = dict(worker.lease, state="released", endpoints=[])
        host, device = worker.host, worker.device
        # An expired lease refuses "check" but still allows its own teardown.
        worker._receive = lambda *_: (released if host.stdin.write.call_args.args[0] == b"released-json\n"
                                      else {"ok": host.stdin.write.call_args.args[0] == b"teardown\n"})
        self.assertTrue(worker.release())
        device.cleanup.assert_called_once()

    def test_authority_can_release_before_device_setup_without_proving_app_cleanup(self):
        worker = self.worker
        worker.host = MagicMock()
        worker.host.wait.return_value = 0
        worker.admitted = True
        worker.lease = dict(session_id="one", generation=1, owner_id="owner", backend="adb", mode="test")
        worker._receive = MagicMock(return_value=dict(worker.lease, state="released", endpoints=[]))
        self.assertTrue(worker.release())
        self.assertEqual(worker.teardown["authority"]["state"], "released")
        self.assertIsNone(worker.teardown["boot_sha256"])
        self.assertNotEqual(worker._cleanup_observation["state"], "clean")

    @patch("scripts.suite_android.frame_count", side_effect=[RuntimeError("transition"), 0, 1])
    def test_waits_only_on_readback_during_transition(self, decoder):
        self.worker._confirm_counter(self.snap, 1)
        self.assertEqual(decoder.call_count, 3)
        self.assertEqual(self.worker._snapshot.call_count, 2)
        self.worker.mcp.call_tool.assert_not_called()

    @patch("scripts.suite_android.frame_count", side_effect=[2, 1])
    def test_an_extra_increment_is_fatal(self, decoder):
        with self.assertRaises(RuntimeError):
            self.worker._confirm_counter(self.snap, 1)
        self.assertEqual(decoder.call_count, 1)

    @patch("scripts.suite_android.frame_count", return_value=0)
    def test_startup_and_local_release_do_not_prove_input_or_pool_refill(self, decoder):
        self.worker._confirm_counter({"nodes": [{"testId": COUNTER, "text": "Count: 0"}]}, 0)
        self.worker._mark("capacity_released")
        timing = self.worker.timing_snapshot()
        self.assertIn("startup_pixels", timing["events"])
        for event in ("confirmed_state", "fresh_pixels", "accepted_reply", "restored_pool_capacity"):
            self.assertIn(event, timing["unmeasured"])

    def test_cannot_read_pixels_for_wrong_semantic_counter(self):
        with self.assertRaises(Exception):
            self.worker._confirm_counter(self.snap, 2)
        self.worker.mcp.screenshot.assert_not_called()

    def test_a_quiet_snapshot_does_not_prove_a_tap_was_accepted(self):
        import threading
        from types import SimpleNamespace
        self.worker._start = MagicMock()
        self.worker._boot_id = MagicMock(return_value="device")
        self.worker.boot_id = "device"
        step = SimpleNamespace(op="tap", id="tap", target={"testId": "item"})
        with (patch("scripts.suite_android.check_steps", return_value=SimpleNamespace(steps=[step])),
              patch("scripts.suite_android.mcp_snapshot_payload", return_value={
                  "settled": True, "dispatch": {"outcome": "unknown"}, "snapshot": self.snap})):
            for event in ("accepted_reply", "confirmed_state", "fresh_pixels"):
                self.worker._mark(event)
            status, _ = self.worker.perform({}, threading.Event())
            self.assertEqual(status, "inconclusive")
            timing = self.worker.timing_snapshot()
            self.assertIn("input_requested", timing["events"])
            self.assertTrue({"accepted_reply", "confirmed_state", "fresh_pixels"} <= set(timing["unmeasured"]))
            self.worker.mcp.call_tool.assert_called_once()

    def test_normalized_status_requires_observed_agent_target(self):
        self.worker.lease = {
            "session_id": "session-1",
            "generation": 1,
            "owner_id": "owner-1",
            "mode": "relaunch",
        }
        self.worker._reserve_observation = {"admitted": True}
        self.worker._cleanup_observation = {"state": "unknown"}
        self.assertIsNone(self.worker.normalized_status())

    def test_normalized_status_uses_actual_readiness_and_cleanup_observations(self):
        self.worker.lease = {
            "session_id": "session-1",
            "generation": 1,
            "owner_id": "owner-1",
            "mode": "relaunch",
        }
        self.worker._reserve_observation = {"admitted": True}
        self.worker._agent_observation = {
            "state": "ready",
            "target": "emulator-5554",
            "checked_at": "123456789",
        }
        self.worker._cleanup_observation = {
            "state": "clean",
            "device_empty": True,
            "helpers_empty": True,
        }
        status = self.worker.normalized_status()
        self.assertEqual(status["session_id"], "session-1")
        self.assertEqual(status["readiness"], {
            "state": "ready", "observed_target": "emulator-5554", "checked_at": "123456789"})
        self.assertEqual(status["reserve"]["admitted"], True)
        self.assertEqual(status["cleanup"]["state"], "clean")

    def test_missing_cleanup_stays_unknown(self):
        self.worker.lease = {
            "session_id": "session-1",
            "generation": 1,
            "owner_id": "owner-1",
            "mode": "relaunch",
        }
        self.worker._reserve_observation = {"admitted": True}
        self.worker._agent_observation = {"state": "ready", "target": "emulator-5554"}
        self.worker._cleanup_observation = {"state": "unknown"}
        self.assertEqual(self.worker.normalized_status()["cleanup"], {"state": "unknown"})

    def test_timing_snapshot_uses_monotonic_events_and_marks_unmeasured_phases(self):
        self.worker._mark("request")
        self.worker._mark("guest_ready")
        timing = self.worker.timing_snapshot()
        self.assertEqual(timing["clock"], "monotonic_ns")
        self.assertIsInstance(timing["events"]["request"], int)
        self.assertIsInstance(timing["events"]["guest_ready"], int)
        self.assertNotIn("request", timing["unmeasured"])
        self.assertIn("install", timing["unmeasured"])

    @patch("scripts.suite_android.select.select", return_value=([], [], []))
    def test_timing_snapshot_records_admission_timeout(self, ready):
        self.worker.host = MagicMock()
        with self.assertRaises(TimeoutError):
            self.worker._receive(seconds=0)
        timing = self.worker.timing_snapshot()
        self.assertEqual(timing["timeouts"][0]["stage"], "acquire")
        self.assertIsInstance(timing["timeouts"][0]["at_ns"], int)


class FrameworkMutation(unittest.TestCase):
    def test_a_timed_out_or_ambiguous_dispatch_is_never_replayed(self):
        from scripts.integration import act, IntegrationFailure
        for accepted, matched in (("accepted",False),("unknown",True),("rejected",True)):
            client = MagicMock()
            client.call.return_value = dict(settled=True, snapshot={"nodes": []},
                dispatch={"outcome": accepted}, postcondition={"matched": matched})
            with self.assertRaises(IntegrationFailure):
                act(client, {"action":"tap", "target":{"testId":"rn-button"},
                    "expect":{"visible":{"text":"React Native count: 1"}}})
            self.assertEqual(client.call.call_count, 1)
