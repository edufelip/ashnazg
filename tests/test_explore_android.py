"""The live adapter consumes visible, lease-checked test IDs only."""

from contextlib import redirect_stderr
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from scripts import frontier
from scripts.explore_android import AndroidAdapter, explore, main, validate_plan


PACKAGE = "org.example.store"
HOME = PACKAGE + ":id/title"
OPEN = PACKAGE + ":id/open_item"
PLAN = {
    "schema": 1, "package": PACKAGE,
    "screens": {
        "Shelf": {"marker": HOME, "taps": {"alpha": "settings", "view": OPEN}},
        "Details": {"marker": "detail_panel", "taps": {}},
        "Other": {"marker": "other_panel", "taps": {}},
    },
    "hints": {"Shelf": {"view": "Details"}},
    "changed_screens": ["Details"],
}
ACCEPTED = {"dispatch": {"outcome": "accepted"}, "settled": True}


def node(key, **flags):
    return {"testId": key, "enabled": True, "clickable": True, "password": False, **flags}


def view(*nodes):
    return {"observation": str(uuid4()), "truncated": False,
            "nodes": [node(item) if isinstance(item, str) else item for item in nodes]}


class LiveAdapterTests(unittest.TestCase):
    def test_cli_requires_explicit_live_flag_budget_and_strict_json_before_host(self):
        with tempfile.TemporaryDirectory() as temp, patch("subprocess.run") as host:
            path = Path(temp) / "plan.json"
            args = [str(path), "--ashnazg", sys.executable, "--session-id", "a" * 32,
                    "--generation", "1", "--owner-id", "test", "--proof-file", "proof"]
            path.write_text(json.dumps(PLAN))
            for flags in [["--budget", "0"], ["--liv", "--budget", "1"], ["--live"],
                          ["--live", "--budget", "-1"]]:
                with self.assertRaises(SystemExit) as exit_error, redirect_stderr(StringIO()):
                    main([*args, *flags])
                self.assertEqual(exit_error.exception.code, 2)
            path.write_text('{"schema":1,"private-name":"secret","schema":1}')
            errors = StringIO()
            with self.assertRaises(SystemExit) as exit_error, redirect_stderr(errors):
                main([*args, "--live", "--budget", "1"])
            self.assertEqual(exit_error.exception.code, 2)
            self.assertIn("invalid JSON", errors.getvalue())
            self.assertNotIn("private-name", errors.getvalue())
            host.assert_not_called()

    def test_prefers_hint_but_records_only_observed_marker_and_aliases(self):
        initial = view(HOME, "settings", OPEN, "private-deletion-id")
        fresh = view(OPEN, HOME, "settings")
        step = Mock(side_effect=[initial, fresh, ACCEPTED, view("other_panel")])
        report = explore(PLAN, 2, step)
        self.assertEqual(report["execution_kind"], "live_android_exploration")
        self.assertIs(report["live_backend"], True)
        self.assertEqual(report["path"], ["Shelf", "Other"])
        self.assertEqual(report["stop_reason"], "no_route")
        self.assertEqual(report["unvisited_screens"], ["Details"])
        self.assertEqual(report["frontier"][0]["action"], "tap:alpha")
        edge, = report["graph"]["edges"]
        self.assertEqual((edge["action"], edge["destination"]), ("tap:view", "Other"))
        self.assertEqual([call.args for call in step.call_args_list], [
            (PACKAGE,), (PACKAGE,), (PACKAGE, OPEN, fresh["observation"]), (PACKAGE,)])
        for private in [HOME, OPEN, PACKAGE, "private-deletion-id", "settings", fresh["observation"]]:
            self.assertNotIn(private, json.dumps(report))

    def test_untrusted_or_ambiguous_screen_cannot_grant_a_tap(self):
        duplicate = view(HOME, OPEN, node(OPEN, enabled=False))
        for bad in [view(OPEN), view(HOME, HOME, OPEN), view(HOME, "other_panel", OPEN),
                    view(node(HOME, password=True), OPEN), duplicate, view(node(OPEN, enabled=1), HOME),
                    dict(view(HOME, OPEN), truncated=True), dict(view(HOME, OPEN), truncated=0),
                    dict(view(HOME, OPEN), observation="unsafe"), {"nodes": []}]:
            with self.subTest(keys=list(bad)):
                step = Mock(return_value=bad)
                report = explore(PLAN, 2, step)
                self.assertEqual(report["status"], "inconclusive")
                self.assertIsNone(report["live_backend"])
                self.assertEqual(report["moves"], 0)
                self.assertEqual(report["graph"]["edges"], [])
                step.assert_called_once_with(PACKAGE)

    def test_budget_zero_reads_once_and_ignores_non_actionable_controls(self):
        for flags in [{"enabled": False}, {"clickable": False}, {"password": True}]:
            step = Mock(return_value=view(HOME, "settings", node(OPEN, **flags)))
            report = explore(PLAN, 0, step)
            step.assert_called_once_with(PACKAGE)
            self.assertEqual(report["moves"], 0)
            self.assertEqual(report["next_move"], {"screen": "Shelf", "action": "tap:alpha"})

    def test_stale_preflight_and_reused_observation_stop_before_dispatch(self):
        initial = view(HOME, OPEN)
        for fresh in [initial, view(HOME), view("detail_panel"), view(HOME, OPEN, OPEN)]:
            step = Mock(side_effect=[initial, fresh])
            report = explore(PLAN, 2, step)
            self.assertEqual(step.call_count, 2)
            self.assertEqual(report["status"], "inconclusive")
            self.assertEqual(report["moves"], 0)

    def test_only_a_confirmed_tap_and_new_observation_create_an_edge(self):
        for tail in [
            [TimeoutError("secret device details")], [{}], [dict(ACCEPTED, settled=1)],
            [dict(ACCEPTED, settled=False)], [{"dispatch": {"outcome": "unknown"}, "settled": True}],
            [ACCEPTED, view("unknown_screen")], [ACCEPTED, ValueError("secret UI")],
        ]:
            with self.subTest(count=len(tail)):
                step = Mock(side_effect=[view(HOME, OPEN), view(HOME, OPEN), *tail])
                report = explore(PLAN, 8, step)
                self.assertEqual(report["status"], "inconclusive")
                self.assertEqual(report["moves"], 1)
                self.assertIs(report["live_backend"], True)
                self.assertEqual(report["steps"][0]["status"], "inconclusive")
                self.assertEqual(report["graph"]["edges"], [])
                self.assertEqual(step.call_count, 2 + len(tail))
                self.assertNotIn("secret", json.dumps(report))

    def test_another_package_can_use_unqualified_tags_and_a_cycle_ends(self):
        plan = {"schema": 1, "package": "app.example.music",
                "screens": {"Album": {"marker": "albumTitle", "taps": {"open": "song"}}}}
        step = Mock(side_effect=[view("albumTitle", "song"), view("song", "albumTitle"),
                                 ACCEPTED, view("albumTitle", "song")])
        report = explore(plan, 20, step)
        self.assertEqual(report["path"], ["Album", "Album"])
        self.assertEqual(report["moves"], 1)
        self.assertEqual(report["stop_reason"], "frontier_exhausted")
        self.assertEqual(step.call_args_list[2].args[:2], ("app.example.music", "song"))

    def test_invalid_plans_are_rejected_before_any_observation(self):
        plans = [dict(PLAN, **patch) for patch in [
            {"schema": True}, {"package": "*"}, {"package": "other.app"},
            {"allow_back": True}, {"screens": {}}, {"changed_screens": ["Absent"]},
            {"hints": {"Shelf": {"view": "Missing"}}}, {"binary": "program"},
        ]]
        for patch in [{"marker": "other_panel"}, {"taps": {"a": OPEN, "b": OPEN}},
                      {"taps": {"x": "*"}}, {"taps": {"x": "other.app:id/go"}},
                      {"marker": ""}, {"text": "action"}, {"taps": {"x": ["press"]}}]:
            plan = deepcopy(PLAN)
            plan["screens"]["Shelf"].update(patch)
            plans.append(plan)
        for plan in plans:
            with self.subTest(plan=plan):
                step = Mock()
                with self.assertRaises(ValueError):
                    explore(plan, 1, step)
                step.assert_not_called()
        for budget in [-1, 257, True]:
            with self.assertRaises(ValueError):
                validate_plan(PLAN, budget)

    def test_plan_is_copied_and_offline_command_refuses_live_adapter(self):
        plan = deepcopy(PLAN)
        step = Mock(side_effect=[view(HOME, OPEN), ACCEPTED])
        adapter = AndroidAdapter(validate_plan(plan, 1), step)
        with self.assertRaises(ValueError):
            frontier.run({"budget": 0, "allowed": {}}, adapter)
        step.assert_not_called()
        plan["screens"]["Shelf"]["taps"]["view"] = "private"
        adapter.observe()
        adapter.tap("view")
        self.assertEqual(step.call_args_list[1].args[1], OPEN)
        with self.assertRaises(ValueError):
            adapter.tap("view")
        self.assertEqual(step.call_count, 2)

    def test_lost_reply_invalidates_the_approval_even_with_budget_left(self):
        step = Mock(side_effect=[view(HOME, OPEN), TimeoutError()])
        adapter = AndroidAdapter(validate_plan(PLAN, 2), step)
        adapter.observe()
        with self.assertRaises(TimeoutError):
            adapter.tap("view")
        with self.assertRaises(ValueError):
            adapter.tap("view")
        with self.assertRaises(ValueError):
            adapter.back()
        self.assertEqual(step.call_count, 2)
