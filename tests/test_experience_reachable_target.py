"""Tests for offline target reachability evaluation (U02)."""

from __future__ import annotations

import json
import math
import os
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.experience import reachable_target


def _base_request(**overrides):
    request = {
        "schema": 1,
        "viewport": {"width": 400, "height": 800, "rotation_deg": 0, "scale": 1.0},
        "target": {
            "id": "submit_btn",
            "bounds": [20, 700, 380, 750],
            "z_order": 0,
            "enabled": True,
            "visible_in_tree": True,
        },
        "keyboard": {"visible": True, "bounds": [0, 680, 400, 800]},
    }
    request.update(overrides)
    return request


class ReachableTargetTests(unittest.TestCase):
    def test_worked_example_keyboard_covers_and_hides(self) -> None:
        covered = reachable_target.evaluate(_base_request())
        self.assertEqual(covered["schema"], 1)
        self.assertEqual(covered["target_id"], "submit_btn")
        self.assertEqual(covered["visible_height"], 0)
        self.assertEqual(covered["visible_width"], 0)
        self.assertEqual(covered["visible_area"], 0)
        self.assertEqual(covered["target_area"], 360 * 50)
        self.assertIs(covered["reachable"], False)
        self.assertIs(covered["geometry_reachable"], False)
        self.assertIs(covered["touchability_proven"], False)
        self.assertEqual(covered["status"], "fully_covered")
        self.assertEqual(covered["outcome"], "failed")
        self.assertIsNone(covered["suggested_tap_point"])
        self.assertIs(covered["advice_only"], True)
        self.assertIs(covered["automatic_input_sent"], False)
        self.assertEqual(covered["live_execution"], "not_performed")

        visible = reachable_target.evaluate(
            _base_request(keyboard={"visible": False, "bounds": [0, 680, 400, 800]})
        )
        self.assertEqual(visible["visible_height"], 50)
        self.assertEqual(visible["visible_width"], 360)
        self.assertEqual(visible["visible_area"], 360 * 50)
        self.assertIs(visible["reachable"], True)
        self.assertIs(visible["geometry_reachable"], True)
        self.assertIs(visible["touchability_proven"], False)
        self.assertEqual(visible["status"], "visible")
        self.assertEqual(visible["outcome"], "passed")
        self.assertEqual(visible["suggested_tap_point"], {"x": 200, "y": 725})
        self.assertIs(visible["advice_only"], True)
        self.assertIs(visible["automatic_input_sent"], False)

    def test_partial_coverage_returns_exact_remaining_region_and_tap_point(self) -> None:
        request = _base_request(
            keyboard={"visible": False, "bounds": [0, 680, 400, 800]},
            overlays=[
                {
                    "id": "toast_banner",
                    "bounds": [0, 720, 400, 780],
                    "z_order": 1,
                    "opacity": "opaque",
                    "touch_behavior": "blocks",
                },
                {
                    "id": "bg_card",
                    "bounds": [0, 0, 400, 800],
                    "z_order": 0,
                    "opacity": "opaque",
                    "touch_behavior": "blocks",
                },
            ],
        )
        report = reachable_target.evaluate(request)
        self.assertEqual(report["status"], "partly_covered")
        self.assertIs(report["reachable"], True)
        self.assertIs(report["geometry_reachable"], True)
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["visible_height"], 20)
        self.assertEqual(report["visible_width"], 360)
        self.assertEqual(report["visible_area"], 360 * 20)
        self.assertEqual(report["unobstructed_regions"], [[20, 700, 380, 720]])
        self.assertEqual(report["suggested_tap_point"], {"x": 200, "y": 710})

    def test_disabled_or_invisible_node_fails_even_when_visible(self) -> None:
        for field in ("enabled", "visible_in_tree"):
            target = {
                "id": "save_btn",
                "bounds": [20, 100, 220, 160],
                "z_order": 0,
                "enabled": field != "enabled",
                "visible_in_tree": field != "visible_in_tree",
            }
            report = reachable_target.evaluate(
                _base_request(target=target, keyboard={"visible": False, "bounds": [0, 680, 400, 800]})
            )
            self.assertEqual(report["status"], "visible")
            self.assertIs(report["geometry_reachable"], True)
            self.assertIs(report["reachable"], False)
            self.assertIs(report["touchability_proven"], False)
            self.assertEqual(report["outcome"], "failed")
            self.assertEqual(report["reason"], "target_disabled_or_invisible_in_tree")

    def test_action_probe_separates_geometry_from_touchability(self) -> None:
        proven = reachable_target.evaluate(
            _base_request(
                keyboard={"visible": False, "bounds": [0, 680, 400, 800]},
                action_probe={
                    "permitted": True,
                    "fresh_action_issued": True,
                    "expected_ui_change_observed": True,
                },
            )
        )
        self.assertEqual(proven["status"], "visible")
        self.assertIs(proven["geometry_reachable"], True)
        self.assertIs(proven["touchability_proven"], True)
        self.assertIs(proven["reachable"], True)
        self.assertIs(proven["advice_only"], False)
        self.assertIs(proven["automatic_input_sent"], True)
        self.assertEqual(proven["outcome"], "passed")

        failed_probe = reachable_target.evaluate(
            _base_request(
                keyboard={"visible": False, "bounds": [0, 680, 400, 800]},
                action_probe={
                    "permitted": True,
                    "fresh_action_issued": True,
                    "expected_ui_change_observed": False,
                },
            )
        )
        self.assertEqual(failed_probe["status"], "visible")
        self.assertIs(failed_probe["geometry_reachable"], True)
        self.assertIs(failed_probe["touchability_proven"], False)
        self.assertIs(failed_probe["reachable"], False)
        self.assertIs(failed_probe["advice_only"], False)
        self.assertIs(failed_probe["automatic_input_sent"], True)
        self.assertEqual(failed_probe["outcome"], "failed")
        self.assertEqual(failed_probe["reason"], "action_failed_to_change_ui")

    def test_stale_geometry_discards_point_and_requests_refresh(self) -> None:
        stale_cases = [
            {
                "sampled_generation": 1,
                "current_generation": 2,
                "sampled_frame_id": "f1",
                "current_frame_id": "f1",
                "keyboard_moved_after_sample": False,
            },
            {
                "sampled_generation": 3,
                "current_generation": 3,
                "sampled_frame_id": "f10",
                "current_frame_id": "f11",
                "keyboard_moved_after_sample": False,
            },
            {
                "sampled_generation": 4,
                "current_generation": 4,
                "sampled_frame_id": "f20",
                "current_frame_id": "f20",
                "keyboard_moved_after_sample": True,
            },
        ]
        for state in stale_cases:
            report = reachable_target.evaluate(
                _base_request(
                    keyboard={"visible": False, "bounds": [0, 680, 400, 800]},
                    geometry_state=state,
                )
            )
            self.assertEqual(report["status"], "unknown")
            self.assertIs(report["reachable"], False)
            self.assertIs(report["geometry_stale"], True)
            self.assertIs(report["needs_fresh_geometry"], True)
            self.assertIsNone(report["suggested_tap_point"])
            self.assertEqual(report["outcome"], "inconclusive")
            self.assertEqual(report["reason"], "stale_geometry_after_change")

    def test_translucent_overlay_with_unknown_touch_is_inconclusive(self) -> None:
        report = reachable_target.evaluate(
            _base_request(
                keyboard={"visible": False, "bounds": [0, 680, 400, 800]},
                overlays=[
                    {
                        "id": "scrim",
                        "bounds": [0, 710, 400, 760],
                        "z_order": 5,
                        "opacity": "translucent",
                        "touch_behavior": "unknown",
                    }
                ],
            )
        )
        self.assertEqual(report["status"], "unknown")
        self.assertIs(report["reachable"], False)
        self.assertEqual(report["outcome"], "inconclusive")
        self.assertEqual(report["reason"], "translucent_overlay_unknown_touch")
        self.assertIsNone(report["suggested_tap_point"])

        passthrough = reachable_target.evaluate(
            _base_request(
                keyboard={"visible": False, "bounds": [0, 680, 400, 800]},
                overlays=[
                    {
                        "id": "hud_hint",
                        "bounds": [0, 710, 400, 760],
                        "z_order": 5,
                        "opacity": "translucent",
                        "touch_behavior": "passthrough",
                    }
                ],
            )
        )
        self.assertEqual(passthrough["status"], "visible")
        self.assertIs(passthrough["reachable"], True)
        self.assertEqual(passthrough["outcome"], "passed")

    def test_split_screen_insets_rotation_and_scale_normalization(self) -> None:
        split = reachable_target.evaluate(
            {
                "schema": 1,
                "viewport": {"width": 400, "height": 800, "rotation_deg": 0, "scale": 1.0},
                "app_window": [0, 0, 400, 400],
                "insets": {"top": 20, "bottom": 10, "left": 0, "right": 0},
                "target": {
                    "id": "clipped_btn",
                    "bounds": [20, 360, 220, 420],
                    "z_order": 0,
                    "enabled": True,
                    "visible_in_tree": True,
                },
            }
        )
        self.assertEqual(split["status"], "partly_covered")
        self.assertEqual(split["unobstructed_regions"], [[20, 360, 220, 390]])
        self.assertEqual(split["visible_height"], 30)
        self.assertEqual(split["visible_area"], 200 * 30)
        self.assertEqual(split["suggested_tap_point"], {"x": 120, "y": 375})

        for rotation in (90, 180, 270):
            rotated = reachable_target.evaluate(
                {
                    "schema": 1,
                    "viewport": {"width": 200, "height": 400, "rotation_deg": rotation, "scale": 2.0},
                    "target": {
                        "id": "rot_btn",
                        "bounds": [10, 20, 60, 50],
                        "z_order": 0,
                        "enabled": True,
                        "visible_in_tree": True,
                    },
                    "keyboard": {"visible": False, "bounds": [0, 300, 200, 400]},
                }
            )
            self.assertEqual(rotated["status"], "visible")
            self.assertIs(rotated["reachable"], True)
            self.assertEqual(rotated["target_area"], 100 * 60)
            self.assertEqual(rotated["visible_area"], 100 * 60)
            if rotation == 90:
                self.assertEqual(rotated["unobstructed_regions"], [[700, 20, 760, 120]])
            elif rotation == 180:
                self.assertEqual(rotated["unobstructed_regions"], [[280, 700, 380, 760]])
            else:
                self.assertEqual(rotated["unobstructed_regions"], [[40, 280, 100, 380]])

    def test_project_independence_second_layout_and_keyboard(self) -> None:
        second = reachable_target.evaluate(
            {
                "schema": 1,
                "viewport": {"width": 1080, "height": 2400, "rotation_deg": 0, "scale": 1.0},
                "target": {
                    "id": "checkout_primary_cta",
                    "bounds": [80, 1600, 1000, 1740],
                    "z_order": 2,
                    "enabled": True,
                    "visible_in_tree": True,
                },
                "keyboard": {"visible": True, "bounds": [0, 1650, 1080, 2400]},
            }
        )
        self.assertEqual(second["target_id"], "checkout_primary_cta")
        self.assertEqual(second["status"], "partly_covered")
        self.assertEqual(second["visible_height"], 50)
        self.assertEqual(second["visible_area"], 920 * 50)
        self.assertEqual(second["suggested_tap_point"], {"x": 540, "y": 1625})

    def test_strict_validation_and_secret_rejection(self) -> None:
        bad_requests = [
            _base_request(extra_field=1),
            _base_request(viewport={"width": True, "height": 800}),
            _base_request(viewport={"width": 400, "height": math.nan}),
            _base_request(viewport={"width": 400, "height": math.inf}),
            _base_request(
                target={
                    "id": "bad_rect",
                    "bounds": [100, 200, 100, 250],
                    "z_order": 0,
                    "enabled": True,
                    "visible_in_tree": True,
                }
            ),
            _base_request(
                target={
                    "id": "bool_z",
                    "bounds": [10, 20, 100, 50],
                    "z_order": True,
                    "enabled": True,
                    "visible_in_tree": True,
                }
            ),
            _base_request(api_key="dummy"),
        ]
        for bad in bad_requests:
            with self.assertRaises(ValueError):
                reachable_target.evaluate(bad)

        gh_prefix = "gh" + "p_"
        sk_prefix = "s" + "k-"
        for token_value in (gh_prefix + "a" * 24, sk_prefix + "b" * 24):
            with self.assertRaises(ValueError):
                reachable_target.evaluate(
                    _base_request(
                        target={
                            "id": token_value,
                            "bounds": [10, 20, 100, 50],
                            "z_order": 0,
                            "enabled": True,
                            "visible_in_tree": True,
                        }
                    )
                )

    def test_file_helpers_symlink_guards_repeatability_and_no_io(self) -> None:
        example_path = Path("examples/accessibility/reachable-target.json")
        raw_bytes = example_path.read_bytes()
        with tempfile.TemporaryDirectory() as dir_a, tempfile.TemporaryDirectory() as dir_b:
            path_a = Path(dir_a) / "request.json"
            path_b = Path(dir_b) / "request.json"
            path_a.write_bytes(raw_bytes)
            path_b.write_bytes(raw_bytes)

            with (
                mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")),
            ):
                req_a = reachable_target.load_request(path_a)
                req_b = reachable_target.load_request(path_b)
                rep_a = reachable_target.evaluate(req_a)
                rep_b = reachable_target.evaluate(req_b)

            self.assertEqual(rep_a, rep_b)
            self.assertEqual(rep_a["status"], "fully_covered")
            self.assertEqual(rep_a["visible_height"], 0)
            self.assertIs(rep_a["reachable"], False)
            self.assertEqual(rep_a["outcome"], "failed")
            self.assertEqual(path_a.read_bytes(), raw_bytes)
            self.assertEqual(path_b.read_bytes(), raw_bytes)

            out_path = Path(dir_a) / "report.json"
            reachable_target.write_report_atomic(out_path, rep_a)
            self.assertEqual(os.stat(out_path).st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(out_path.read_text(encoding="utf-8")), rep_a)

            symlink_req = Path(dir_a) / "link.json"
            symlink_req.symlink_to(path_a)
            with self.assertRaises(ValueError):
                reachable_target.load_request(symlink_req)

            symlink_out = Path(dir_a) / "out_link.json"
            symlink_out.symlink_to(out_path)
            with self.assertRaises(ValueError):
                reachable_target.write_report_atomic(symlink_out, rep_a)

            symlink_dir = Path(dir_a) / "dir_link"
            symlink_dir.symlink_to(Path(dir_b))
            with self.assertRaises(ValueError):
                reachable_target.load_request(symlink_dir / "request.json")
            with self.assertRaises(ValueError):
                reachable_target.write_report_atomic(symlink_dir / "report.json", rep_a)

            with self.assertRaises(ValueError):
                reachable_target.write_report_atomic(Path(dir_b), rep_a)

            with self.assertRaises(ValueError):
                reachable_target.load_request(Path(dir_b))

    def test_l_shaped_unobstructed_region_reports_full_contiguous_spans(self) -> None:
        request = _base_request(
            viewport={"width": 200, "height": 200, "rotation_deg": 0, "scale": 1.0},
            target={
                "id": "l_target",
                "bounds": [0, 0, 100, 100],
                "z_order": 0,
                "enabled": True,
                "visible_in_tree": True,
            },
            keyboard={"visible": False, "bounds": [0, 150, 200, 200]},
            overlays=[
                {
                    "id": "corner_badge",
                    "bounds": [0, 0, 50, 50],
                    "z_order": 1,
                    "opacity": "opaque",
                    "touch_behavior": "blocks",
                }
            ],
        )
        report = reachable_target.evaluate(request)
        self.assertEqual(report["status"], "partly_covered")
        self.assertEqual(report["visible_width"], 100)
        self.assertEqual(report["visible_height"], 100)
        self.assertEqual(report["visible_area"], 7500)

    def test_unpermitted_action_probe_cannot_issue_fresh_action(self) -> None:
        request = _base_request(
            keyboard={"visible": False, "bounds": [0, 680, 400, 800]},
            action_probe={
                "permitted": False,
                "fresh_action_issued": True,
                "expected_ui_change_observed": False,
            },
        )
        with self.assertRaisesRegex(
            ValueError,
            "fresh_action_issued cannot be true when action_probe.permitted is false",
        ):
            reachable_target.evaluate(request)

    def test_relative_path_with_symlinked_ancestor_is_rejected(self) -> None:
        example_path = Path("examples/accessibility/reachable-target.json")
        raw_bytes = example_path.read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            real_dir = Path(tmp) / "real"
            real_dir.mkdir()
            req_file = real_dir / "request.json"
            req_file.write_bytes(raw_bytes)
            link_dir = Path(tmp) / "link"
            link_dir.symlink_to(real_dir)
            with mock.patch(
                "scripts.experience.reachable_target.os.getcwd",
                return_value=str(link_dir),
            ):
                with self.assertRaisesRegex(ValueError, "input parent must not be a symlink"):
                    reachable_target.load_request(Path("request.json"))


if __name__ == "__main__":
    unittest.main()
