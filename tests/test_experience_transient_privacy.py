"""Tests for B07 transient privacy violation evaluation."""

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

from scripts.experience import transient_privacy


def _rich_clean_request() -> dict:
    return {
        "schema": 1,
        "owners": {
            "alias_alpha": ["marker-a1", "marker-a2"],
            "alias_beta": ["marker-b1", "marker-b2"],
        },
        "transitions": [
            {
                "transition_id": "tr-1",
                "from_owner": "alias_alpha",
                "to_owner": "alias_beta",
                "switch_at": 100,
                "settled_at": 300,
            }
        ],
        "sampling": {
            "expected_interval_ms": 100,
            "max_gap_ms": 150,
            "capture_kind": "synthetic",
        },
        "frames": [
            {"frame_id": "f-0", "frame_index": 0, "timestamp_ms": 0, "visible_markers": ["marker-a1"], "owner": "alias_alpha"},
            {"frame_id": "f-1", "frame_index": 1, "timestamp_ms": 100, "visible_markers": [], "transition_event": "switch_to:alias_beta"},
            {"frame_id": "f-2", "frame_index": 2, "timestamp_ms": 200, "visible_markers": ["marker-b1"], "owner": "alias_beta"},
            {"frame_id": "f-3", "frame_index": 3, "timestamp_ms": 300, "visible_markers": ["marker-b1", "marker-b2"], "owner": "alias_beta", "transition_event": "settled"},
        ],
    }


def _rich_leak_request() -> dict:
    req = _rich_clean_request()
    req["frames"][2] = {
        "frame_id": "f-leak",
        "frame_index": 2,
        "timestamp_ms": 200,
        "visible_markers": ["marker-a2"],
        "owner": "alias_alpha",
    }
    return req


class TestTransientPrivacy(unittest.TestCase):
    def test_worked_example_compact_given_form(self) -> None:
        request = {
            "schema": 1,
            "given": {"frames": ["A", "switch_to_B", "A", "B"], "first_frame": 1},
        }
        snapshot = copy.deepcopy(request)
        result = transient_privacy.evaluate(request)
        self.assertEqual(request, snapshot)
        self.assertEqual(result["violations"], [3])
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "transient_privacy_violation")
        self.assertEqual(result["first_offending_frame_index"], 3)
        self.assertEqual(result["first_offending_frame_id"], "frame-3")
        self.assertFalse(result["continuous_safety_proven"])
        self.assertEqual(result["live_execution"], "not_performed")

    def test_worked_example_compact_top_level_form(self) -> None:
        request = {
            "schema": 1,
            "frames": ["A", "switch_to_B", "A", "B"],
            "first_frame": 1,
        }
        result = transient_privacy.evaluate(request)
        self.assertEqual(result["violations"], [3])
        self.assertEqual(result["outcome"], "failed")

    def test_clean_continuous_switch_passes(self) -> None:
        request = _rich_clean_request()
        snapshot = copy.deepcopy(request)
        result = transient_privacy.evaluate(request)
        self.assertEqual(request, snapshot)
        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(result["violations"], [])
        self.assertEqual(result["violation_intervals"], [])
        self.assertIsNone(result["first_offending_frame_id"])
        self.assertIsNone(result["first_offending_frame_index"])
        self.assertEqual(result["observation_gaps"], [])
        self.assertEqual(result["sample_rate_hz"], 10.0)
        self.assertEqual(result["coverage_ratio"], 1.0)
        self.assertTrue(result["continuous_safety_proven"])
        self.assertEqual(result["capture_kind"], "synthetic")
        self.assertEqual(result["live_execution"], "not_performed")

    def test_intermediate_leak_with_clean_final_frame_fails(self) -> None:
        request = _rich_leak_request()
        result = transient_privacy.evaluate(request)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "transient_privacy_violation")
        self.assertEqual(result["violations"], [2])
        self.assertEqual(result["first_offending_frame_id"], "f-leak")
        self.assertEqual(result["first_offending_frame_index"], 2)
        self.assertFalse(result["continuous_safety_proven"])
        self.assertEqual(len(result["violation_intervals"]), 1)
        interval = result["violation_intervals"][0]
        self.assertEqual(interval["transition_id"], "tr-1")
        self.assertEqual(interval["forbidden_owner"], "alias_alpha")
        self.assertEqual(interval["exposed_markers"], ["marker-a2"])
        self.assertEqual(interval["timestamp_ms"], 200)

    def test_missing_middle_segment_produces_gap_and_inconclusive(self) -> None:
        request = {
            "schema": 1,
            "owners": {
                "alias_alpha": ["marker-a1"],
                "alias_beta": ["marker-b1"],
            },
            "transitions": [
                {
                    "transition_id": "tr-gap",
                    "from_owner": "alias_alpha",
                    "to_owner": "alias_beta",
                    "switch_at": 100,
                    "settled_at": 500,
                }
            ],
            "sampling": {
                "expected_interval_ms": 100,
                "max_gap_ms": 150,
            },
            "frames": [
                {"frame_id": "f-0", "frame_index": 0, "timestamp_ms": 0, "visible_markers": ["marker-a1"]},
                {"frame_id": "f-1", "frame_index": 1, "timestamp_ms": 100, "visible_markers": [], "transition_event": "switch_to:alias_beta"},
                {"frame_id": "f-4", "frame_index": 4, "timestamp_ms": 500, "visible_markers": ["marker-b1"], "transition_event": "settled"},
            ],
        }
        result = transient_privacy.evaluate(request)
        self.assertEqual(result["violations"], [])
        self.assertEqual(result["outcome"], "inconclusive")
        self.assertEqual(result["reason"], "observation_gap")
        self.assertFalse(result["continuous_safety_proven"])
        self.assertGreaterEqual(len(result["observation_gaps"]), 1)
        gap = result["observation_gaps"][0]
        self.assertTrue(gap["covers_transition"])
        self.assertEqual(gap["start_ms"], 100)
        self.assertEqual(gap["end_ms"], 500)
        self.assertEqual(gap["duration_ms"], 400)
        self.assertLess(result["coverage_ratio"], 1.0)

    def test_debug_capture_mode_reports_sample_rate_and_coverage(self) -> None:
        request = _rich_leak_request()
        request["sampling"]["capture_kind"] = "debug_capture"
        request["sampling"]["expected_interval_ms"] = 50
        request["sampling"]["max_gap_ms"] = 120
        result = transient_privacy.evaluate(request)
        self.assertEqual(result["capture_kind"], "debug_capture")
        self.assertEqual(result["sample_rate_hz"], 20.0)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["first_offending_frame_id"], "f-leak")
        self.assertGreaterEqual(result["coverage_ratio"], 0.0)
        self.assertLessEqual(result["coverage_ratio"], 1.0)

    def test_project_independence_unrelated_aliases_and_markers(self) -> None:
        request = {
            "schema": 1,
            "accounts": {
                "tenant_north": ["m-901", "shared-hdr"],
                "tenant_south": ["m-902", "shared-hdr"],
            },
            "transitions": [
                {
                    "transition_id": "sw-ns",
                    "from_owner": "tenant_north",
                    "to_owner": "tenant_south",
                    "logout_at": 10,
                    "switch_at": 20,
                    "settled_at": 40,
                }
            ],
            "sampling": {
                "expected_interval_ms": 10,
                "max_gap_ms": 15,
            },
            "frames": [
                {"frame_id": "fn-1", "frame_index": 1, "timestamp_ms": 10, "visible_markers": [], "transition_event": "logout"},
                {"frame_id": "fn-2", "frame_index": 2, "timestamp_ms": 20, "visible_markers": ["shared-hdr"], "transition_event": "switch_to:tenant_south"},
                {"frame_id": "fn-3", "frame_index": 3, "timestamp_ms": 30, "visible_markers": ["shared-hdr", "m-901"]},
                {"frame_id": "fn-4", "frame_index": 4, "timestamp_ms": 40, "visible_markers": ["shared-hdr", "m-902"], "transition_event": "settled"},
            ],
        }
        result = transient_privacy.evaluate(request)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["first_offending_frame_id"], "fn-3")
        self.assertEqual(result["violation_intervals"][0]["exposed_markers"], ["m-901"])
        self.assertEqual(result["violation_intervals"][0]["forbidden_owner"], "tenant_north")

    def test_determinism_unchanged_bytes_and_no_network_or_subprocess(self) -> None:
        example_path = Path(__file__).resolve().parent.parent / "examples" / "outcomes" / "transient-privacy.json"
        raw_bytes = example_path.read_bytes()
        with (
            mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
            mock.patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")),
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")),
            mock.patch.object(subprocess, "run", side_effect=AssertionError("subprocess forbidden")),
        ):
            outputs = []
            for _ in range(2):
                with tempfile.TemporaryDirectory() as tmp:
                    in_path = Path(tmp) / "input.json"
                    out_path = Path(tmp) / "report.json"
                    in_path.write_bytes(raw_bytes)
                    loaded = transient_privacy.load_request(in_path)
                    report = transient_privacy.evaluate(loaded)
                    transient_privacy.write_report_atomic(out_path, report)
                    self.assertEqual(in_path.read_bytes(), raw_bytes)
                    outputs.append(report)
            self.assertEqual(outputs[0], outputs[1])
            self.assertEqual(outputs[0]["outcome"], "failed")
            self.assertEqual(outputs[0]["live_execution"], "not_performed")

    def test_validation_rejects_unknown_keys_and_raw_screen_fields(self) -> None:
        bad = _rich_clean_request()
        bad["raw_screen"] = "<html>secret user profile</html>"
        with self.assertRaises(ValueError):
            transient_privacy.evaluate(bad)

        bad_frame = _rich_clean_request()
        bad_frame["frames"][0]["screenshot_bytes"] = "AAAA"
        with self.assertRaises(ValueError):
            transient_privacy.evaluate(bad_frame)

    def test_validation_rejects_duplicate_frame_ids_and_indices(self) -> None:
        dup_id = _rich_clean_request()
        dup_id["frames"][1]["frame_id"] = "f-0"
        with self.assertRaises(ValueError):
            transient_privacy.evaluate(dup_id)

        dup_idx = _rich_clean_request()
        dup_idx["frames"][1]["frame_index"] = 0
        with self.assertRaises(ValueError):
            transient_privacy.evaluate(dup_idx)

    def test_validation_rejects_non_monotonic_timestamps(self) -> None:
        req = _rich_clean_request()
        req["frames"][2]["timestamp_ms"] = 50
        with self.assertRaises(ValueError):
            transient_privacy.evaluate(req)

    def test_validation_rejects_secrets_but_allows_ordinary_hyphenated_words(self) -> None:
        ok = _rich_clean_request()
        ok["transitions"][0]["transition_id"] = "task-1"
        ok["owners"]["alias_alpha"] = ["disk-full", "marker-a1"]
        ok["frames"][0]["visible_markers"] = ["disk-full"]
        result = transient_privacy.evaluate(ok)
        self.assertEqual(result["outcome"], "passed")

        bad_key = _rich_clean_request()
        bad_key["api_token"] = "something"
        with self.assertRaises(ValueError):
            transient_privacy.evaluate(bad_key)

        bad_prefix = _rich_clean_request()
        bad_prefix["owners"]["alias_alpha"] = ["ghp_1234567890abcdef"]
        with self.assertRaises(ValueError) as ctx:
            transient_privacy.evaluate(bad_prefix)
        self.assertNotIn("ghp_1234567890abcdef", str(ctx.exception))

        bad_literal = _rich_clean_request()
        bad_literal["transitions"][0]["transition_id"] = "password=hunter2"
        with self.assertRaises(ValueError) as ctx2:
            transient_privacy.evaluate(bad_literal)
        self.assertNotIn("hunter2", str(ctx2.exception))

    def test_validation_rejects_bad_schema_and_bool_as_int(self) -> None:
        req = _rich_clean_request()
        req["schema"] = True
        with self.assertRaises(ValueError):
            transient_privacy.evaluate(req)

        req2 = _rich_clean_request()
        req2["frames"][0]["frame_index"] = True
        with self.assertRaises(ValueError):
            transient_privacy.evaluate(req2)

    def test_io_security_rejects_symlinks_dangling_ancestors_and_oversized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real = root / "real.json"
            real.write_text(json.dumps(_rich_clean_request()), encoding="utf-8")

            link = root / "link.json"
            os.symlink(real, link)
            with self.assertRaises(ValueError):
                transient_privacy.load_request(link)

            dangling = root / "dangling.json"
            os.symlink(root / "missing.json", dangling)
            with self.assertRaises(ValueError):
                transient_privacy.load_request(dangling)

            real_dir = root / "real_dir"
            real_dir.mkdir()
            dir_link = root / "dir_link"
            os.symlink(real_dir, dir_link)
            nested = real_dir / "nested.json"
            nested.write_text(json.dumps(_rich_clean_request()), encoding="utf-8")
            with self.assertRaises(ValueError):
                transient_privacy.load_request(dir_link / "nested.json")

            big = root / "big.json"
            big.write_bytes(b" " * (1024 * 1024 + 1))
            with self.assertRaises(ValueError):
                transient_privacy.load_request(big)

            out_link = root / "out_link.json"
            os.symlink(root / "target.json", out_link)
            with self.assertRaises(ValueError):
                transient_privacy.write_report_atomic(out_link, {"schema": 1})

            out_dir = root / "out_dir"
            out_dir.mkdir()
            with self.assertRaises(ValueError):
                transient_privacy.write_report_atomic(out_dir, {"schema": 1})

            out_ok = root / "out_ok.json"
            transient_privacy.write_report_atomic(out_ok, {"schema": 1})
            self.assertEqual(out_ok.stat().st_mode & 0o777, 0o600)

    def test_chained_switch_keeps_earlier_owner_forbidden(self) -> None:
        request = {
            "schema": 1,
            "owners": {
                "owner_a": ["marker-a1", "shared-ab"],
                "owner_b": ["marker-b1", "shared-ab"],
                "owner_c": ["marker-c1"],
            },
            "transitions": [
                {
                    "transition_id": "tr-ab",
                    "from_owner": "owner_a",
                    "to_owner": "owner_b",
                    "switch_at": 100,
                    "settled_at": 200,
                },
                {
                    "transition_id": "tr-bc",
                    "from_owner": "owner_b",
                    "to_owner": "owner_c",
                    "switch_at": 300,
                    "settled_at": 500,
                },
            ],
            "sampling": {
                "expected_interval_ms": 100,
                "max_gap_ms": 150,
            },
            "frames": [
                {"frame_id": "f-0", "frame_index": 0, "timestamp_ms": 0, "visible_markers": ["marker-a1"], "owner": "owner_a"},
                {"frame_id": "f-1", "frame_index": 1, "timestamp_ms": 100, "visible_markers": [], "transition_event": "switch_to:owner_b"},
                {"frame_id": "f-2", "frame_index": 2, "timestamp_ms": 200, "visible_markers": ["marker-b1"], "owner": "owner_b", "transition_event": "settled"},
                {"frame_id": "f-3", "frame_index": 3, "timestamp_ms": 300, "visible_markers": [], "transition_event": "switch_to:owner_c"},
                {"frame_id": "f-4", "frame_index": 4, "timestamp_ms": 400, "visible_markers": ["marker-a1"], "owner": "owner_a"},
                {"frame_id": "f-5", "frame_index": 5, "timestamp_ms": 500, "visible_markers": ["marker-c1"], "owner": "owner_c", "transition_event": "settled"},
            ],
        }
        result = transient_privacy.evaluate(request)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "transient_privacy_violation")
        self.assertEqual(result["violations"], [4])
        self.assertEqual(result["first_offending_frame_id"], "f-4")
        self.assertEqual(result["first_offending_frame_index"], 4)
        self.assertFalse(result["continuous_safety_proven"])
        self.assertEqual(len(result["violation_intervals"]), 1)
        interval = result["violation_intervals"][0]
        self.assertEqual(interval["transition_id"], "tr-bc")
        self.assertEqual(interval["forbidden_owner"], "owner_a")
        self.assertEqual(interval["exposed_markers"], ["marker-a1"])

    def test_switch_event_frame_at_window_start_with_forbidden_marker_fails(self) -> None:
        request = _rich_clean_request()
        request["frames"][1] = {
            "frame_id": "f-1",
            "frame_index": 1,
            "timestamp_ms": 100,
            "visible_markers": ["marker-a1"],
            "owner": "alias_alpha",
            "transition_event": "switch_to:alias_beta",
        }
        result = transient_privacy.evaluate(request)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "transient_privacy_violation")
        self.assertEqual(result["violations"], [1])
        self.assertEqual(result["first_offending_frame_id"], "f-1")
        self.assertEqual(result["first_offending_frame_index"], 1)
        self.assertFalse(result["continuous_safety_proven"])
        self.assertEqual(result["violation_intervals"][0]["forbidden_owner"], "alias_alpha")
        self.assertEqual(result["violation_intervals"][0]["exposed_markers"], ["marker-a1"])

    def test_frame_index_jump_entering_transition_window_reports_gap(self) -> None:
        request = {
            "schema": 1,
            "owners": {
                "alias_alpha": ["marker-a1"],
                "alias_beta": ["marker-b1"],
            },
            "transitions": [
                {
                    "transition_id": "tr-jump",
                    "from_owner": "alias_alpha",
                    "to_owner": "alias_beta",
                    "switch_at": 100,
                    "settled_at": 300,
                }
            ],
            "sampling": {
                "expected_interval_ms": 100,
                "max_gap_ms": 150,
            },
            "frames": [
                {"frame_id": "f-0", "frame_index": 0, "timestamp_ms": 50, "visible_markers": ["marker-a1"], "owner": "alias_alpha"},
                {"frame_id": "f-3", "frame_index": 3, "timestamp_ms": 100, "visible_markers": [], "transition_event": "switch_to:alias_beta"},
                {"frame_id": "f-4", "frame_index": 4, "timestamp_ms": 200, "visible_markers": ["marker-b1"], "owner": "alias_beta"},
                {"frame_id": "f-5", "frame_index": 5, "timestamp_ms": 300, "visible_markers": ["marker-b1"], "owner": "alias_beta", "transition_event": "settled"},
            ],
        }
        result = transient_privacy.evaluate(request)
        self.assertEqual(result["violations"], [])
        self.assertEqual(result["outcome"], "inconclusive")
        self.assertEqual(result["reason"], "observation_gap")
        self.assertFalse(result["continuous_safety_proven"])
        self.assertEqual(len(result["observation_gaps"]), 1)
        gap = result["observation_gaps"][0]
        self.assertEqual(gap["start_ms"], 50)
        self.assertEqual(gap["end_ms"], 100)
        self.assertEqual(gap["between_frames"], ["f-0", "f-3"])
        self.assertTrue(gap["covers_transition"])


if __name__ == "__main__":
    unittest.main()
