"""Safety and boundedness checks for the offline E01 explorer.

These tests deliberately use a tiny adapter instead of an app.  They define the
contract that a future adapter must satisfy while keeping the exploration
policy testable without a device, process, network, or project repository.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest

from scripts.frontier import run


def snapshot(screen: str, *nodes: dict) -> dict:
    """Build a semantic snapshot accepted by the existing Graph."""

    return {"screen": screen, "nodes": [
        {
            "role": "button",
            "visible": True,
            "enabled": True,
            "clickable": True,
            "destructive": False,
            **node,
        }
        for node in nodes
    ]}


class RecordingAdapter:
    """An inert adapter with explicit observations and call recording."""

    offline_only = True

    def __init__(self, initial, *, transitions=None, observations=None):
        self.current = copy.deepcopy(initial)
        self.transitions = dict(transitions or {})
        self.observation_sequence = [copy.deepcopy(item) for item in observations or ()]
        self.observe_calls = 0
        self.tap_calls = []
        self.back_calls = 0

    def observe(self):
        self.observe_calls += 1
        if self.observation_sequence:
            return copy.deepcopy(self.observation_sequence.pop(0))
        return copy.deepcopy(self.current)

    def tap(self, test_id):
        self.tap_calls.append(test_id)
        screen = self.current["screen"]
        self.current = copy.deepcopy(self.transitions.get((screen, test_id), self.current))

    def back(self):
        self.back_calls += 1


class FailingTapAdapter(RecordingAdapter):
    def tap(self, test_id):
        self.tap_calls.append(test_id)
        raise RuntimeError("fixture SECRET-should-not-escape")


class FailingObserveAdapter(RecordingAdapter):
    def observe(self):
        self.observe_calls += 1
        raise RuntimeError("fixture SECRET-observe-should-not-escape")


class NonOfflineAdapter(RecordingAdapter):
    offline_only = False


class FrontierPolicyTests(unittest.TestCase):
    def test_safe_explicit_action_records_only_confirmed_transition(self):
        adapter = RecordingAdapter(
            snapshot("Home", {"testId": "open-search"}),
            transitions={("Home", "open-search"): snapshot("Search")},
        )

        result = run({"budget": 1, "allowed": {"Home": ["open-search"]}}, adapter)

        self.assertEqual(result["path"], ["Home", "Search"])
        self.assertEqual(result["moves"], 1)
        self.assertEqual(adapter.tap_calls, ["open-search"])
        self.assertEqual(len(result["graph"]["edges"]), 1)
        edge = result["graph"]["edges"][0]
        self.assertEqual((edge["source"], edge["action"], edge["destination"]),
                         ("Home", "tap:open-search", "Search"))

    def test_hidden_disabled_destructive_and_unapproved_controls_are_never_dispatched(self):
        adapter = RecordingAdapter(snapshot(
            "Home",
            {"testId": "safe"},
            {"testId": "hidden", "visible": False},
            {"testId": "disabled", "enabled": False},
            {"testId": "danger", "destructive": True},
            {"testId": "unapproved"},
        ))
        request = {"budget": 8, "allowed": {
            "Home": ["safe", "hidden", "disabled", "danger"],
        }}

        result = run(request, adapter)

        self.assertEqual(adapter.tap_calls, ["safe"])
        self.assertEqual(result["stop_reason"], "frontier_exhausted")
        self.assertEqual([e["action"] for e in result["graph"]["edges"]], ["tap:safe"])
        self.assertEqual(result["frontier"], [])

    def test_reobserve_before_dispatch_prevents_stale_action(self):
        first = snapshot("Home", {"testId": "open-search"})
        second = snapshot("Home")
        adapter = RecordingAdapter(first, observations=[first, second])

        result = run({"budget": 1, "allowed": {"Home": ["open-search"]}}, adapter)

        self.assertEqual(adapter.observe_calls, 2)
        self.assertEqual(adapter.tap_calls, [])
        self.assertEqual(result["graph"]["edges"], [])
        self.assertEqual(result["stop_reason"], "stale_observation")

    def test_ambiguous_snapshot_never_dispatches_and_returns_a_report(self):
        for flags in ({}, {"enabled": False}, {"visible": False}, {"clickable": False}):
            with self.subTest(flags=flags):
                adapter = RecordingAdapter(snapshot("Home", {"testId": "same", **flags},
                                                    {"testId": "same"}))
                result = run({"budget": 1, "allowed": {"Home": ["same"]}}, adapter)
                self.assertEqual(adapter.tap_calls, [])
                self.assertEqual(result["graph"]["edges"], [])
                self.assertEqual(result["stop_reason"], "observation_failed")

    def test_budget_caps_a_cycle_and_does_not_invent_back(self):
        home = snapshot("Home", {"testId": "loop"})
        adapter = RecordingAdapter(home, transitions={("Home", "loop"): home})

        result = run({"budget": 2, "allowed": {"Home": ["loop"]}}, adapter)

        self.assertLessEqual(result["moves"], 2)
        self.assertLessEqual(len(adapter.tap_calls), 2)
        self.assertEqual(adapter.back_calls, 0)
        self.assertNotIn("back", adapter.tap_calls)

    def test_invalid_requests_and_live_adapters_fail_before_dispatch(self):
        cases = [
            {"budget": -1, "allowed": {}},
            {"budget": True, "allowed": {}},
            {"budget": 1, "allowed": {}, "allow_back": 1},
            {"budget": 1, "allowed": {}, "hints": {"Desk": {"x": "Goal"}}},
            {"budget": 1, "allowed": {"Desk": ["x", "x"]}},
            {"budget": 257, "allowed": {}},
            {"budget": 1, "allowed": {"Home": ["*"]}},
            {"budget": 1, "allowed": {"bad screen": ["safe"]}},
            {"budget": 1, "allowed": {"Home": ["bad id"]}},
        ]
        for request in cases:
            with self.subTest(request=request):
                adapter = RecordingAdapter(snapshot("Home", {"testId": "safe"}))
                with self.assertRaises(ValueError):
                    run(request, adapter)
                self.assertEqual(adapter.observe_calls, 0)
                self.assertEqual(adapter.tap_calls, [])

        adapter = NonOfflineAdapter(snapshot("Home", {"testId": "safe"}))
        with self.assertRaises(ValueError):
            run({"budget": 1, "allowed": {"Home": ["safe"]}}, adapter)
        self.assertEqual(adapter.observe_calls, 0)
        self.assertEqual(adapter.tap_calls, [])

    def test_adapter_failures_are_incomplete_sanitized_reports_without_retries(self):
        tap_adapter = FailingTapAdapter(snapshot("Home", {"testId": "safe"}))
        tap_result = run({"budget": 1, "allowed": {"Home": ["safe"]}}, tap_adapter)
        self.assertEqual(tap_adapter.tap_calls, ["safe"])
        self.assertEqual(len(tap_result["graph"]["edges"]), 0)
        self.assertEqual(tap_result["stop_reason"], "dispatch_uncertain")
        self.assertEqual(tap_result["status"], "inconclusive")
        self.assertEqual(tap_result["moves"], 1)
        self.assertNotIn("SECRET-should-not-escape", json.dumps(tap_result))

        observe_adapter = FailingObserveAdapter(snapshot("Home"))
        observe_result = run({"budget": 1, "allowed": {}}, observe_adapter)
        self.assertEqual(observe_adapter.observe_calls, 1)
        self.assertEqual(observe_result["graph"]["edges"], [])
        self.assertEqual(observe_result["stop_reason"], "observation_failed")
        self.assertNotIn("SECRET-observe-should-not-escape", json.dumps(observe_result))

    def test_failure_after_dispatch_charges_attempt_without_confirming_an_edge(self):
        class LostReply(RecordingAdapter):
            def tap(self, test_id):
                super().tap(test_id)
                (Path(owned) / "sent").write_text(test_id, encoding="utf-8")

            def observe(self):
                state = super().observe()
                if self.tap_calls:
                    raise RuntimeError("private fixture details")
                return state

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sentinel = root / "unrelated"
            sentinel.write_text("keep", encoding="utf-8")
            with tempfile.TemporaryDirectory(dir=root) as owned:
                adapter = LostReply(snapshot("Desk", {"testId": "x"}))
                result = run({"budget": 9, "allowed": {"Desk": ["x"]}}, adapter)
                self.assertEqual((Path(owned) / "sent").read_text(encoding="utf-8"), "x")
            self.assertFalse(Path(owned).exists())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")
        self.assertEqual((adapter.observe_calls, adapter.tap_calls, adapter.back_calls), (3, ["x"], 0))
        self.assertEqual(result["moves"], 1)
        self.assertEqual(result["steps"][0]["status"], "inconclusive")
        self.assertEqual(result["stop_reason"], "observation_failed")
        self.assertEqual(result["graph"]["edges"], [])
        self.assertNotIn("private fixture", json.dumps(result))

    def test_two_screen_cycle_never_dispatches_disabled_destructive_control(self):
        a = snapshot("Shelf", {"testId": "open"}, {"testId": "delete", "enabled": False,
                                                     "destructive": True})
        b = snapshot("Volume", {"testId": "close"})
        adapter = RecordingAdapter(a, transitions={("Shelf", "open"): b, ("Volume", "close"): a})
        result = run({"budget": 9, "allowed": {"Shelf": ["open", "delete"], "Volume": ["close"]}}, adapter)
        self.assertEqual(adapter.tap_calls, ["open", "close"])
        self.assertEqual(result["moves"], 2)
        self.assertEqual(result["frontier"], [])

    def test_policy_is_frozen_before_first_observation(self):
        request = {"budget": 1, "allowed": {"Desk": ["ok"]}}

        class MutatingAdapter(RecordingAdapter):
            def observe(self):
                request["allowed"]["Desk"].append("added")
                return super().observe()

        adapter = MutatingAdapter(snapshot("Desk", {"testId": "ok"}, {"testId": "added"}))
        run(request, adapter)
        self.assertEqual(adapter.tap_calls, ["ok"])

    def test_contradictory_offline_claims_fail_before_observation(self):
        for field, value in (("live_backend", True), ("network_calls", 1)):
            adapter = RecordingAdapter(snapshot("Desk", {"testId": "open"}))
            setattr(adapter, field, value)
            with self.assertRaises(ValueError):
                run({"budget": 1, "allowed": {"Desk": ["open"]}}, adapter)
            self.assertEqual(adapter.observe_calls, 0)

    def test_invalid_observations_cannot_certify_frontier_exhaustion(self):
        for item in ({"enabled": "yes"}, {"destructive": 0}, {"visible": None}):
            adapter = RecordingAdapter(snapshot("Desk", {"testId": "ok", **item}))
            result = run({"budget": 1, "allowed": {"Desk": ["ok"]}}, adapter)
            self.assertEqual(result["status"], "inconclusive")
            self.assertEqual(adapter.tap_calls, [])

    def test_scope_loss_during_dispatch_cannot_certify_an_offline_run(self):
        class Drift(RecordingAdapter):
            def tap(self, test_id):
                super().tap(test_id)
                self.live_backend = True

        adapter = Drift(snapshot("Desk", {"testId": "ok"}))
        result = run({"budget": 3, "allowed": {"Desk": ["ok"]}}, adapter)
        self.assertEqual(adapter.observe_calls, 2)
        self.assertEqual(adapter.tap_calls, ["ok"])
        self.assertEqual(result["status"], "inconclusive")
        self.assertIsNot(result["live_backend"], False)
        self.assertEqual(result["graph"]["edges"], [])
