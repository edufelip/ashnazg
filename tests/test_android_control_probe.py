import json
import unittest
from unittest.mock import patch

from scripts import android_control_probe as probe
from scripts.android_generation import verify_delayed


class AndroidControlProbeTest(unittest.TestCase):
    def test_handoff_must_reject_the_generation_not_a_stale_selector(self):
        error = {"code": -32603, "message": "stale_generation"}
        verify_delayed({"error": error})
        for invalid in ({"result": {}, "error": error}, {"error": dict(error, code=-32602)},
                        {"error": dict(error, message="stale target")}, {}):
            with self.assertRaises(RuntimeError):
                verify_delayed(invalid)

    def test_failure_requires_matching_dispatch_code_and_no_success(self):
        failure = {"error": {"code": -32603, "data": {"dispatch": {"outcome": "unknown"}}}}
        probe.check_error(failure, "unknown", -32603)
        for invalid in [dict(failure, result={}), {}, {"error": {"code": -32603}},
                        {"error": dict(failure["error"], code=-32602)}]:
            with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                probe.check_error(invalid, "unknown", -32603)
        with self.assertRaises(RuntimeError):
            probe.check_error(failure, "accepted", -32603)

    def test_only_the_single_fixture_action_can_trigger_the_counter(self):
        request = {"jsonrpc": "2.0", "id": 1, "token": "fixture", "method": "ui_act", "params": probe.tap()}

        def wire(**fields):
            return json.dumps(dict(request, **fields)).encode() + b"\n"

        self.assertEqual(probe.check_request(wire(), "fixture"), request)
        probe.check_request(wire(params=dict(probe.tap(), trace=False)), "fixture")
        for invalid in [wire(token="wrong"), wire(method="ui_wait"), wire(params={"action": "back"}),
                        wire(params=dict(probe.tap(), target={"text": "Count: 0"})),
                        wire()[:-1], wire(extra="x" * 2048)]:
            with self.assertRaises(RuntimeError):
                probe.check_request(invalid, "fixture")

    def test_cannot_acquire_a_phone_or_an_implicit_device(self):
        with patch.object(probe, "AndroidWorker") as worker:
            for serial in ["", "device", "emulator-", "emulator-1\n", "emulator-2,emulator-3"]:
                with self.assertRaises(RuntimeError):
                    probe.run(None, serial, None, None)
            worker.assert_not_called()
