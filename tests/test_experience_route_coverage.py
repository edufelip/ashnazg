"""Tests for mixed tool and UI route coverage (F07)."""

from __future__ import annotations

import copy
import json
import os
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.experience import route_coverage


FIXTURE_PATH = (
    Path(__file__).resolve().parent.parent / "examples" / "agents" / "route-coverage.json"
)


class RouteCoverageTests(unittest.TestCase):
    def test_worked_example_setup_cannot_prove_ui_save(self) -> None:
        request = {
            "schema": 1,
            "given": {
                "required_route": "ui",
                "inserted_by": "setup",
                "observed": True,
                "actions": [],
            },
        }
        snapshot = copy.deepcopy(request)
        report = route_coverage.evaluate(request)

        self.assertEqual(request, snapshot, "evaluate must not mutate input")
        self.assertEqual(report["schema"], 1)
        self.assertTrue(report["outcome_proven"])
        self.assertFalse(report["route_proven"])
        self.assertFalse(report["verified"])
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["live_execution"], "not_performed")

    def test_worked_example_top_level_compact_form(self) -> None:
        request = {
            "schema": 1,
            "required_route": "ui",
            "inserted_by": "setup",
            "observed": True,
            "actions": [],
        }
        report = route_coverage.evaluate(request)

        self.assertTrue(report["outcome_proven"])
        self.assertFalse(report["route_proven"])
        self.assertFalse(report["verified"])
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["live_execution"], "not_performed")

    def test_acceptance_service_shortcut_vs_real_ui_save_tap(self) -> None:
        request = route_coverage.load_request(FIXTURE_PATH)
        snapshot = copy.deepcopy(request)
        report = route_coverage.evaluate(request)

        self.assertEqual(request, snapshot)
        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["mode"], "comparison")
        self.assertEqual(report["live_execution"], "not_performed")
        self.assertEqual(len(report["runs"]), 2)

        by_id = {run["run_id"]: run for run in report["runs"]}
        shortcut = by_id["service-shortcut"]
        ui_run = by_id["ui-save-tap"]

        # Both reach the same final fixture state, so outcome_proven is True for both.
        self.assertTrue(shortcut["outcome_proven"])
        self.assertTrue(ui_run["outcome_proven"])

        # Only the real UI Save tap proves the required UI route.
        self.assertFalse(shortcut["route_proven"])
        self.assertFalse(shortcut["verified"])
        self.assertEqual(shortcut["outcome"], "failed")
        self.assertEqual(shortcut["goals"][0]["reason"], "shortcut_rejected")
        self.assertEqual(shortcut["coverage"]["service_write"], 1)
        self.assertEqual(shortcut["coverage"]["service_read"], 1)
        self.assertEqual(shortcut["coverage"]["ui"], 0)

        self.assertTrue(ui_run["route_proven"])
        self.assertTrue(ui_run["verified"])
        self.assertEqual(ui_run["outcome"], "passed")
        self.assertEqual(ui_run["coverage"]["ui"], 2)
        self.assertEqual(ui_run["coverage"]["service_write"], 0)

    def test_failure_service_write_with_screenshot_cannot_prove_save_gesture(self) -> None:
        request = {
            "schema": 1,
            "flow": {
                "steps": [
                    {"step_id": "save", "action": "tap:save_btn"},
                    {"step_id": "snap", "action": "screenshot"},
                ]
            },
            "requirements": [
                {
                    "step_id": "save",
                    "goal_id": "g-save",
                    "required_route": "ui",
                    "required_actions": ["tap:save_btn"],
                    "outcome_observed": True,
                }
            ],
            "adapter_events": [
                {
                    "event_id": "e1",
                    "step_id": "save",
                    "goal_id": "g-save",
                    "recorded_by": "adapter_boundary",
                    "route": "service_write",
                    "action": "PATCH /items/1",
                    "is_seeding": False,
                    "observed_effect": True,
                },
                {
                    "event_id": "e2",
                    "step_id": "snap",
                    "goal_id": "g-save",
                    "recorded_by": "adapter_boundary",
                    "route": "ui",
                    "action": "screenshot",
                    "is_seeding": False,
                    "observed_effect": True,
                },
            ],
        }
        report = route_coverage.evaluate(request)
        self.assertTrue(report["outcome_proven"])
        self.assertFalse(report["route_proven"])
        self.assertFalse(report["verified"])
        self.assertEqual(report["goals"][0]["reason"], "shortcut_rejected")

    def test_disallowed_route_fails_even_when_valid_ui_action_also_exists(self) -> None:
        request = {
            "schema": 1,
            "flow": {"steps": [{"step_id": "save", "action": "tap:save"}]},
            "requirements": [
                {
                    "step_id": "save",
                    "goal_id": "g-save",
                    "required_route": "ui",
                    "allowed_routes": ["ui"],
                    "required_actions": ["tap:save"],
                    "outcome_observed": True,
                }
            ],
            "adapter_events": [
                {
                    "event_id": "e1",
                    "step_id": "save",
                    "goal_id": "g-save",
                    "recorded_by": "adapter_boundary",
                    "route": "service_write",
                    "action": "PATCH /items/1",
                    "is_seeding": False,
                    "observed_effect": True,
                },
                {
                    "event_id": "e2",
                    "step_id": "save",
                    "goal_id": "g-save",
                    "recorded_by": "adapter_boundary",
                    "route": "ui",
                    "action": "tap:save",
                    "is_seeding": False,
                    "observed_effect": True,
                },
            ],
        }
        report = route_coverage.evaluate(request)
        self.assertTrue(report["outcome_proven"])
        self.assertFalse(report["route_proven"])
        self.assertFalse(report["verified"])
        self.assertEqual(report["outcome"], "failed")
        goal = report["goals"][0]
        self.assertEqual(goal["reason"], "disallowed_route_observed")
        self.assertEqual(goal["disallowed_routes_observed"], ["service_write"])
        self.assertTrue(goal["outcome_proven"])
        self.assertFalse(goal["route_proven"])
        self.assertFalse(goal["verified"])

    def test_agent_claim_events_are_ignored_for_route_proof(self) -> None:
        request = {
            "schema": 1,
            "flow": {"steps": [{"step_id": "save", "action": "tap:save_btn"}]},
            "requirements": [
                {
                    "step_id": "save",
                    "goal_id": "g-save",
                    "required_route": "ui",
                    "required_actions": ["tap:save_btn"],
                    "outcome_observed": True,
                }
            ],
            "adapter_events": [
                {
                    "event_id": "claim-1",
                    "step_id": "save",
                    "goal_id": "g-save",
                    "recorded_by": "agent_claim",
                    "route": "ui",
                    "action": "tap:save_btn",
                    "is_seeding": False,
                    "observed_effect": True,
                }
            ],
        }
        report = route_coverage.evaluate(request)
        self.assertEqual(report["agent_claims_ignored"], 1)
        self.assertFalse(report["route_proven"])
        self.assertFalse(report["verified"])
        self.assertEqual(report["goals"][0]["reason"], "agent_claim_ignored")
        self.assertEqual(report["coverage"]["ui"], 0)

    def test_missing_route_origin_stays_unverified(self) -> None:
        request = {
            "schema": 1,
            "flow": {"steps": [{"step_id": "save", "action": "tap:save_btn"}]},
            "requirements": [
                {
                    "step_id": "save",
                    "goal_id": "g-save",
                    "required_route": "ui",
                    "outcome_observed": True,
                }
            ],
            "adapter_events": [
                {
                    "event_id": "e1",
                    "step_id": "save",
                    "goal_id": "g-save",
                    "recorded_by": "adapter_boundary",
                    "route": None,
                    "action": "tap:save_btn",
                    "is_seeding": False,
                    "observed_effect": True,
                }
            ],
        }
        report = route_coverage.evaluate(request)
        self.assertEqual(report["unattributed_events"], 1)
        self.assertEqual(report["coverage"]["unattributed"], 1)
        self.assertFalse(report["route_proven"])
        self.assertFalse(report["verified"])
        self.assertEqual(report["goals"][0]["reason"], "missing_route_origin")
        self.assertEqual(report["outcome"], "inconclusive")

    def test_seeding_flag_cannot_satisfy_ui_even_if_labeled_ui(self) -> None:
        request = {
            "schema": 1,
            "flow": {"steps": [{"step_id": "save", "action": "tap:save_btn"}]},
            "requirements": [
                {
                    "step_id": "save",
                    "goal_id": "g-save",
                    "required_route": "ui",
                    "outcome_observed": True,
                }
            ],
            "adapter_events": [
                {
                    "event_id": "seed-1",
                    "step_id": "save",
                    "goal_id": "g-save",
                    "recorded_by": "adapter_boundary",
                    "route": "ui",
                    "action": "seed_item",
                    "is_seeding": True,
                    "observed_effect": True,
                }
            ],
        }
        report = route_coverage.evaluate(request)
        self.assertFalse(report["route_proven"])
        self.assertFalse(report["verified"])
        self.assertEqual(report["goals"][0]["reason"], "seeding_cannot_prove_ui")

    def test_project_independence_custom_action_sequence(self) -> None:
        sequence = ["focus:qty_input", "type:qty_input", "tap:dispatch_order"]
        base = {
            "schema": 1,
            "flow": {"steps": [{"step_id": "dispatch", "action": "dispatch_order"}]},
            "requirements": [
                {
                    "step_id": "dispatch",
                    "goal_id": "g-dispatch",
                    "required_route": "ui",
                    "required_actions": sequence,
                    "outcome_observed": True,
                }
            ],
        }

        setup_only = {
            **base,
            "adapter_events": [
                {
                    "event_id": "s1",
                    "step_id": "dispatch",
                    "goal_id": "g-dispatch",
                    "recorded_by": "adapter_boundary",
                    "route": "fixture_setup",
                    "action": "insert_order",
                    "is_seeding": True,
                    "observed_effect": True,
                }
            ],
        }
        setup_report = route_coverage.evaluate(setup_only)
        self.assertFalse(setup_report["route_proven"])
        self.assertFalse(setup_report["verified"])

        out_of_order = {
            **base,
            "adapter_events": [
                {
                    "event_id": f"u{i}",
                    "step_id": "dispatch",
                    "goal_id": "g-dispatch",
                    "recorded_by": "adapter_boundary",
                    "route": "ui",
                    "action": action,
                    "is_seeding": False,
                    "observed_effect": True,
                }
                for i, action in enumerate(["type:qty_input", "focus:qty_input", "tap:dispatch_order"])
            ],
        }
        ooo_report = route_coverage.evaluate(out_of_order)
        self.assertFalse(ooo_report["route_proven"])
        self.assertEqual(ooo_report["goals"][0]["reason"], "missing_required_actions")

        valid_ui = {
            **base,
            "adapter_events": [
                {
                    "event_id": f"v{i}",
                    "step_id": "dispatch",
                    "goal_id": "g-dispatch",
                    "recorded_by": "adapter_boundary",
                    "route": "ui",
                    "action": action,
                    "is_seeding": False,
                    "observed_effect": True,
                }
                for i, action in enumerate(sequence)
            ],
        }
        valid_report = route_coverage.evaluate(valid_ui)
        self.assertTrue(valid_report["outcome_proven"])
        self.assertTrue(valid_report["route_proven"])
        self.assertTrue(valid_report["verified"])
        self.assertEqual(valid_report["outcome"], "passed")

    def test_unknown_step_id_and_unknown_route_rejected(self) -> None:
        unknown_step = {
            "schema": 1,
            "flow": {"steps": [{"step_id": "step-a", "action": "tap"}]},
            "requirements": [
                {
                    "step_id": "step-missing",
                    "goal_id": "g1",
                    "required_route": "ui",
                    "outcome_observed": True,
                }
            ],
            "adapter_events": [],
        }
        with self.assertRaises(ValueError):
            route_coverage.evaluate(unknown_step)

        unknown_route = {
            "schema": 1,
            "flow": {"steps": [{"step_id": "step-a", "action": "tap"}]},
            "requirements": [
                {
                    "step_id": "step-a",
                    "goal_id": "g1",
                    "required_route": "magic_shortcut",
                    "outcome_observed": True,
                }
            ],
            "adapter_events": [],
        }
        with self.assertRaises(ValueError):
            route_coverage.evaluate(unknown_route)

    def test_validation_rejects_unknown_keys_duplicate_events_and_secrets(self) -> None:
        # Unknown key
        with self.assertRaises(ValueError):
            route_coverage.evaluate({"schema": 1, "extra": True})

        # Duplicate event_id
        dup = {
            "schema": 1,
            "flow": {"steps": [{"step_id": "s1", "action": "tap"}]},
            "requirements": [
                {
                    "step_id": "s1",
                    "goal_id": "g1",
                    "required_route": "ui",
                    "outcome_observed": True,
                }
            ],
            "adapter_events": [
                {
                    "event_id": "dup-1",
                    "step_id": "s1",
                    "goal_id": "g1",
                    "recorded_by": "adapter_boundary",
                    "route": "ui",
                    "action": "tap",
                    "is_seeding": False,
                    "observed_effect": True,
                },
                {
                    "event_id": "dup-1",
                    "step_id": "s1",
                    "goal_id": "g1",
                    "recorded_by": "adapter_boundary",
                    "route": "ui",
                    "action": "tap",
                    "is_seeding": False,
                    "observed_effect": True,
                },
            ],
        }
        with self.assertRaises(ValueError):
            route_coverage.evaluate(dup)

        # Secret-named key
        with self.assertRaises(ValueError):
            route_coverage.evaluate(
                {
                    "schema": 1,
                    "flow": {"steps": [{"step_id": "s1", "action": "tap", "api_key": "abc"}]},
                    "requirements": [],
                    "adapter_events": [],
                }
            )

        # Token prefix literal rejected without echoing value
        secret_tok = "ghp_1234567890abcdef"
        with self.assertRaises(ValueError) as ctx:
            route_coverage.evaluate(
                {
                    "schema": 1,
                    "flow": {"steps": [{"step_id": "s1", "action": secret_tok}]},
                    "requirements": [
                        {
                            "step_id": "s1",
                            "goal_id": "g1",
                            "required_route": "ui",
                            "outcome_observed": True,
                        }
                    ],
                    "adapter_events": [],
                }
            )
        self.assertNotIn(secret_tok, str(ctx.exception))

        # Ordinary hyphenated words allowed
        safe = {
            "schema": 1,
            "flow": {"steps": [{"step_id": "task-1", "action": "disk-full-retry"}]},
            "requirements": [
                {
                    "step_id": "task-1",
                    "goal_id": "disk-full",
                    "required_route": "service_read",
                    "outcome_observed": True,
                }
            ],
            "adapter_events": [
                {
                    "event_id": "evt-1",
                    "step_id": "task-1",
                    "goal_id": "disk-full",
                    "recorded_by": "adapter_boundary",
                    "route": "service_read",
                    "action": "disk-full-retry",
                    "is_seeding": False,
                    "observed_effect": True,
                }
            ],
        }
        self.assertTrue(route_coverage.evaluate(safe)["verified"])

    def test_determinism_unchanged_bytes_and_no_network_or_subprocess(self) -> None:
        raw_bytes = FIXTURE_PATH.read_bytes()
        results = []
        with mock.patch.object(
            socket, "create_connection", side_effect=AssertionError("network forbidden")
        ), mock.patch.object(
            subprocess, "run", side_effect=AssertionError("subprocess forbidden")
        ), mock.patch.object(
            subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")
        ):
            for _ in range(2):
                with tempfile.TemporaryDirectory() as tmp:
                    in_path = Path(tmp) / "input.json"
                    out_path = Path(tmp) / "report.json"
                    in_path.write_bytes(raw_bytes)
                    loaded = route_coverage.load_request(in_path)
                    report = route_coverage.evaluate(loaded)
                    route_coverage.write_report_atomic(out_path, report)
                    self.assertEqual(in_path.read_bytes(), raw_bytes)
                    self.assertEqual(os.stat(out_path).st_mode & 0o777, 0o600)
                    results.append(json.loads(out_path.read_text(encoding="utf-8")))
        self.assertEqual(results[0], results[1])

    def test_io_safety_rejects_symlinks_dirs_duplicates_nan_and_oversized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            real = base / "real.json"
            real.write_text('{"schema": 1}', encoding="utf-8")

            link = base / "link.json"
            link.symlink_to(real)
            with self.assertRaises(ValueError):
                route_coverage.load_request(link)

            dangling = base / "dangling.json"
            dangling.symlink_to(base / "does-not-exist.json")
            with self.assertRaises(ValueError):
                route_coverage.load_request(dangling)

            sub = base / "dir"
            sub.mkdir()
            with self.assertRaises(ValueError):
                route_coverage.load_request(sub)
            with self.assertRaises(ValueError):
                route_coverage.write_report_atomic(sub, {"schema": 1})

            sym_dir = base / "symdir"
            sym_dir.symlink_to(sub)
            with self.assertRaises(ValueError):
                route_coverage.load_request(sym_dir / "file.json")
            with self.assertRaises(ValueError):
                route_coverage.write_report_atomic(sym_dir / "out.json", {"schema": 1})

            dup = base / "dup.json"
            dup.write_text('{"schema": 1, "schema": 1}', encoding="utf-8")
            with self.assertRaises(ValueError):
                route_coverage.load_request(dup)

            nan_file = base / "nan.json"
            nan_file.write_text('{"schema": NaN}', encoding="utf-8")
            with self.assertRaises(ValueError):
                route_coverage.load_request(nan_file)

            big = base / "big.json"
            big.write_bytes(b" " * (1024 * 1024 + 1))
            with self.assertRaises(ValueError):
                route_coverage.load_request(big)


if __name__ == "__main__":
    unittest.main()
