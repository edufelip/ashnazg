import unittest

from scripts.display_governor import ActivityGovernor, GovernorError, verify_acceptance_receipt
from scripts.display_governor_acceptance import verify_offline


class Display:
    def __init__(self, acknowledge=True):
        self.requests = []
        self.acknowledge = acknowledge

    def request_config(self, config):
        self.requests.append(config)
        if not self.acknowledge:
            return None
        return {"acknowledged": True, "selected_config": config, "sequence": len(self.requests)}


class DisplayGovernorTests(unittest.TestCase):
    def test_action_burst_requests_active_once_then_settles_idle(self):
        clock = [0]
        display = Display()
        governor = ActivityGovernor(display, clock=lambda: clock[0], enabled=True)
        action = "00000000-0000-0000-0000-000000000001"
        self.assertTrue(governor.action_started(action))
        self.assertFalse(governor.action_started(action))
        self.assertEqual(display.requests, [1])
        self.assertTrue(governor.action_settled(action))
        clock[0] = 2_000_000_000
        self.assertTrue(governor.tick())
        self.assertEqual(display.requests, [1, 0])

    def test_snapshot_and_foreign_tokens_do_not_change_mode(self):
        clock = [0]
        display = Display()
        governor = ActivityGovernor(display, clock=lambda: clock[0], enabled=True)
        self.assertFalse(governor.action_started("snapshot"))
        self.assertFalse(governor.action_settled("00000000-0000-0000-0000-000000000002"))
        self.assertEqual(display.requests, [])

    def test_failed_action_releases_its_lease_and_invalid_id_is_rejected(self):
        display = Display()
        governor = ActivityGovernor(display, enabled=True)
        with self.assertRaises(GovernorError):
            governor.action_started("not-a-uuid")
        action = "00000000-0000-0000-0000-000000000003"
        self.assertTrue(governor.action_started(action))
        self.assertTrue(governor.action_failed(action))
        self.assertFalse(governor.action_failed(action))

    def test_default_off_is_a_noop_until_explicitly_enabled(self):
        clock = [0]
        display = Display()
        governor = ActivityGovernor(display, clock=lambda: clock[0])
        self.assertFalse(governor.action_started("00000000-0000-0000-0000-000000000004"))
        self.assertEqual(display.requests, [])

    def test_missing_ack_fails_closed_without_synthesizing_selection(self):
        clock = [0]
        display = Display(acknowledge=False)
        governor = ActivityGovernor(display, clock=lambda: clock[0], enabled=True)
        self.assertFalse(governor.action_started("00000000-0000-0000-0000-000000000005"))
        self.assertEqual(governor.selected_config, 0)
        self.assertFalse(governor.available)
        display.acknowledge = True
        clock[0] = 2_000_000_000
        self.assertFalse(governor.tick())
        self.assertEqual(display.requests, [1])

    def test_expired_and_foreign_tokens_are_ignored(self):
        clock = [0]
        display = Display()
        governor = ActivityGovernor(display, clock=lambda: clock[0], enabled=True)
        action = "00000000-0000-0000-0000-000000000006"
        self.assertTrue(governor.action_started(action))
        self.assertFalse(governor.action_started("00000000-0000-0000-0000-000000000009"))
        clock[0] = 30_000_000_000
        self.assertEqual(governor.active_count, 0)
        self.assertFalse(governor.action_started(action))
        self.assertFalse(governor.action_settled("00000000-0000-0000-0000-000000000007"))
        self.assertEqual(display.requests, [1])

    def test_acceptance_never_promotes_missing_ack_or_neutrality_violating_evidence(self):
        incomplete = verify_acceptance_receipt({"complete": True})
        self.assertFalse(incomplete["complete"])
        receipt = {"before": {"selected_config": 0}, "during": {"selected_config": 1},
                   "after": {"selected_config": 0}, "pool": {"state": "ready"},
                   "complete": True, "ui_snapshot": {"mode_changed": True}}
        self.assertFalse(verify_acceptance_receipt(receipt)["complete"])

    def test_acceptance_requires_explicit_mode_acknowledgements(self):
        receipt = {"before": {"selected_config": 0}, "during": {"selected_config": 1, "acknowledged": False},
                   "after": {"selected_config": 0, "acknowledged": True},
                   "pool": {"state": "ready"}, "complete": True}
        self.assertEqual(verify_acceptance_receipt(receipt)["missing"], ["active_ack"])

    def test_offline_formatter_rejects_malformed_snapshot_evidence(self):
        receipt = {"before": {"selected_config": 0}, "during": {"selected_config": 1, "acknowledged": True},
                   "after": {"selected_config": 0, "acknowledged": True},
                   "pool": {"state": "ready"}, "complete": True, "ui_snapshot": "missing"}
        result = verify_offline(receipt)
        self.assertFalse(result["complete"])
        self.assertEqual(result["missing"], ["snapshot_shape"])

    def test_malformed_ack_sequence_fails_closed(self):
        class MalformedDisplay(Display):
            def request_config(self, config):
                self.requests.append(config)
                return {"acknowledged": True, "selected_config": config, "sequence": 0}

        display = MalformedDisplay()
        governor = ActivityGovernor(display, enabled=True)
        self.assertFalse(governor.action_started("00000000-0000-0000-0000-000000000008"))
        self.assertFalse(governor.available)
        self.assertEqual(governor.selected_config, 0)


if __name__ == "__main__":
    unittest.main()
