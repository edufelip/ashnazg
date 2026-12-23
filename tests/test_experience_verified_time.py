"""Unit tests for K01 verified time-to-work evaluation."""

from __future__ import annotations

import copy
import io
import json
import os
import socket
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from scripts.experience import __main__ as cli_main
from scripts.experience import verified_time


REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_FIXTURE = REPO_ROOT / "examples" / "performance" / "verified-time.json"


def _full_phases(start_s: float, *, enqueue: float = 2.0, admission: float = 1.0,
                 provisioning: float = 2.0, build: float = 1.0, first_frame: float = 1.0,
                 action: float = 10.0, verification: float = 10.0,
                 cleanup: float | None = 3.0) -> dict[str, dict[str, float | None]]:
    cursor = start_s
    phases: dict[str, dict[str, float | None]] = {}
    for name, duration in (
        ("enqueue", enqueue),
        ("admission", admission),
        ("provisioning", provisioning),
        ("build", build),
        ("first_frame", first_frame),
        ("action", action),
        ("independent_verification", verification),
    ):
        phases[name] = {"start_s": cursor, "end_s": cursor + duration}
        cursor += duration
    if cleanup is None:
        phases["cleanup"] = {"start_s": cursor, "end_s": None}
    else:
        phases["cleanup"] = {"start_s": cursor, "end_s": cursor + cleanup}
    return phases


def _base_request(trials: list[dict], planned_cases: list[dict] | None = None, **extra) -> dict:
    if planned_cases is None:
        seen = set()
        planned_cases = []
        for trial in trials:
            key = (trial["case_id"], trial["seed"])
            if key not in seen:
                seen.add(key)
                planned_cases.append({"case_id": trial["case_id"], "seed": trial["seed"]})
    payload = {
        "schema": 1,
        "workload_id": "goal-check-bench",
        "device_class": "emulator-medium",
        "starting_state": "cold_boot",
        "synthetic": True,
        "host_conditions": {"os_family": "linux", "runner_slots": 2},
        "planned_cases": planned_cases,
        "trials": trials,
    }
    payload.update(extra)
    return payload


class TestVerifiedTime(unittest.TestCase):
    def test_worked_example_interval_union_same_host(self):
        request = _base_request([
            {
                "trial_id": "t1",
                "host_id": "host1",
                "case_id": "c1",
                "seed": 1,
                "attempt": 1,
                "status": "passed",
                "clock_domain": "host_monotonic_s",
                "occupied_start_s": 0.0,
                "occupied_end_s": 60.0,
                "phases": _full_phases(0.0, action=25.0, verification=20.0, cleanup=8.0),
            },
            {
                "trial_id": "t2",
                "host_id": "host1",
                "case_id": "c2",
                "seed": 2,
                "attempt": 1,
                "status": "passed",
                "clock_domain": "host_monotonic_s",
                "occupied_start_s": 30.0,
                "occupied_end_s": 90.0,
                "phases": _full_phases(30.0, action=25.0, verification=20.0, cleanup=8.0),
            },
        ])
        result = verified_time.evaluate(request)
        self.assertEqual(result["occupied_host_seconds"], 90.0)
        self.assertEqual(result["per_host_occupancy"]["host1"]["merged_intervals"], [[0.0, 90.0]])
        self.assertEqual(result["verified_work_per_occupied_hour"], 80.0)
        self.assertEqual(result["denominators"]["verified_first_attempt_cases"], 2)
        self.assertEqual(result["denominators"]["planned_cases"], 2)
        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(result["live_execution"], "not_performed")
        self.assertTrue(result["synthetic_arithmetic_only"])

    def test_worked_example_interval_union_separate_hosts(self):
        request = _base_request([
            {
                "trial_id": "t1",
                "host_id": "host1",
                "case_id": "c1",
                "seed": 1,
                "attempt": 1,
                "status": "passed",
                "clock_domain": "host_monotonic_s",
                "occupied_start_s": 0.0,
                "occupied_end_s": 60.0,
                "phases": _full_phases(0.0, action=25.0, verification=20.0, cleanup=8.0),
            },
            {
                "trial_id": "t2",
                "host_id": "host2",
                "case_id": "c2",
                "seed": 2,
                "attempt": 1,
                "status": "passed",
                "clock_domain": "host_monotonic_s",
                "occupied_start_s": 30.0,
                "occupied_end_s": 90.0,
                "phases": _full_phases(30.0, action=25.0, verification=20.0, cleanup=8.0),
            },
        ])
        result = verified_time.evaluate(request)
        self.assertEqual(result["occupied_host_seconds"], 120.0)
        self.assertEqual(result["verified_work_per_occupied_hour"], 60.0)
        self.assertEqual(result["per_host_occupancy"]["host1"]["occupied_seconds"], 60.0)
        self.assertEqual(result["per_host_occupancy"]["host2"]["occupied_seconds"], 60.0)

    def test_failed_first_attempt_and_passing_retry(self):
        request = _base_request(
            trials=[
                {
                    "trial_id": "t1",
                    "host_id": "host1",
                    "case_id": "c1",
                    "seed": 1,
                    "attempt": 1,
                    "status": "passed",
                    "clock_domain": "host_monotonic_s",
                    "occupied_start_s": 0.0,
                    "occupied_end_s": 60.0,
                    "phases": _full_phases(0.0, action=25.0, verification=20.0, cleanup=8.0),
                },
                {
                    "trial_id": "t2-fail",
                    "host_id": "host1",
                    "case_id": "c2",
                    "seed": 2,
                    "attempt": 1,
                    "status": "failed",
                    "clock_domain": "host_monotonic_s",
                    "occupied_start_s": 30.0,
                    "occupied_end_s": 90.0,
                    "phases": _full_phases(30.0, action=25.0, verification=20.0, cleanup=8.0),
                },
                {
                    "trial_id": "t2-retry",
                    "host_id": "host1",
                    "case_id": "c2",
                    "seed": 2,
                    "attempt": 2,
                    "status": "passed",
                    "clock_domain": "host_monotonic_s",
                    "occupied_start_s": 60.0,
                    "occupied_end_s": 90.0,
                    "phases": _full_phases(60.0, action=10.0, verification=10.0, cleanup=3.0),
                },
            ],
            planned_cases=[
                {"case_id": "c1", "seed": 1},
                {"case_id": "c2", "seed": 2},
            ],
        )
        result = verified_time.evaluate(request)
        self.assertEqual(result["occupied_host_seconds"], 90.0)
        self.assertEqual(result["denominators"]["verified_first_attempt_cases"], 1)
        self.assertEqual(result["verified_work_per_occupied_hour"], 40.0)
        retry_exclusions = [e for e in result["exclusions"] if e["trial_id"] == "t2-retry"]
        self.assertEqual(len(retry_exclusions), 1)
        self.assertEqual(retry_exclusions[0]["reason"], "retry_attempt")

    def test_faster_launch_slower_verification_is_regression(self):
        # Launch = 0.5 + 0.5 + 0.5 + 0.5 = 2.0s; enqueue = 2.0s; action = 20.0s;
        # verification = 22.0s; cleanup = 4.0s -> end_to_end = 50.0s
        request = _base_request(
            trials=[
                {
                    "trial_id": "cand-1",
                    "host_id": "host1",
                    "case_id": "c1",
                    "seed": 1,
                    "attempt": 1,
                    "status": "passed",
                    "clock_domain": "host_monotonic_s",
                    "occupied_start_s": 0.0,
                    "occupied_end_s": 50.0,
                    "phases": _full_phases(
                        0.0,
                        enqueue=2.0,
                        admission=0.5,
                        provisioning=0.5,
                        build=0.5,
                        first_frame=0.5,
                        action=20.0,
                        verification=22.0,
                        cleanup=4.0,
                    ),
                }
            ],
            baseline={
                "first_frame_seconds": 5.0,
                "end_to_end_seconds": 40.0,
                "verified_work_per_occupied_hour": 90.0,
            },
        )
        result = verified_time.evaluate(request)
        self.assertEqual(result["launch_to_first_frame_seconds"]["median_seconds"], 2.0)
        self.assertEqual(result["end_to_end_seconds"]["median_seconds"], 50.0)
        self.assertTrue(result["comparison"]["first_frame_improved"])
        self.assertFalse(result["comparison"]["end_to_end_improved"])
        self.assertEqual(result["comparison"]["verdict"], "regression")
        self.assertEqual(result["outcome"], "failed")

    def test_unobserved_teardown_missing_cleanup_phase(self):
        phases = _full_phases(0.0)
        del phases["cleanup"]
        request = _base_request([
            {
                "trial_id": "t-noclean",
                "host_id": "host1",
                "case_id": "c1",
                "seed": 1,
                "attempt": 1,
                "status": "passed",
                "clock_domain": "host_monotonic_s",
                "occupied_start_s": 0.0,
                "occupied_end_s": 40.0,
                "phases": phases,
            }
        ])
        result = verified_time.evaluate(request)
        self.assertEqual(result["end_to_end_seconds"]["count"], 0)
        self.assertIn("trial:t-noclean:unobserved_cleanup", result["missing_measurements"])
        self.assertEqual(result["outcome"], "inconclusive")

    def test_unobserved_teardown_null_cleanup_end_and_incomplete_occupancy(self):
        request = _base_request([
            {
                "trial_id": "t-open",
                "host_id": "host1",
                "case_id": "c1",
                "seed": 1,
                "attempt": 1,
                "status": "passed",
                "clock_domain": "host_monotonic_s",
                "occupied_start_s": 10.0,
                "occupied_end_s": None,
                "phases": _full_phases(10.0, cleanup=None),
            }
        ])
        result = verified_time.evaluate(request)
        self.assertEqual(result["end_to_end_seconds"]["count"], 0)
        self.assertIn("trial:t-open:unobserved_cleanup", result["missing_measurements"])
        self.assertIn("trial:t-open:incomplete_occupancy", result["missing_measurements"])
        self.assertEqual(len(result["incomplete_intervals"]), 1)
        self.assertEqual(result["incomplete_intervals"][0]["trial_id"], "t-open")
        self.assertIsNone(result["incomplete_intervals"][0]["occupied_end_s"])
        self.assertEqual(result["outcome"], "inconclusive")

    def test_mixed_clocks_rejected_without_calibration(self):
        request = _base_request([
            {
                "trial_id": "t1",
                "host_id": "host1",
                "case_id": "c1",
                "seed": 1,
                "attempt": 1,
                "status": "passed",
                "clock_domain": "clock_a",
                "occupied_start_s": 0.0,
                "occupied_end_s": 60.0,
                "phases": _full_phases(0.0),
            },
            {
                "trial_id": "t2",
                "host_id": "host1",
                "case_id": "c2",
                "seed": 2,
                "attempt": 1,
                "status": "passed",
                "clock_domain": "clock_b",
                "occupied_start_s": 0.0,
                "occupied_end_s": 60.0,
                "phases": _full_phases(0.0),
            },
        ])
        with self.assertRaisesRegex(ValueError, "clock_calibration"):
            verified_time.evaluate(request)

    def test_mixed_clocks_normalized_with_calibration(self):
        # clock_b lags clock_a by -30s (add +30s to align to clock_a)
        request = _base_request(
            trials=[
                {
                    "trial_id": "t1",
                    "host_id": "host1",
                    "case_id": "c1",
                    "seed": 1,
                    "attempt": 1,
                    "status": "passed",
                    "clock_domain": "clock_a",
                    "occupied_start_s": 0.0,
                    "occupied_end_s": 60.0,
                    "phases": _full_phases(0.0),
                },
                {
                    "trial_id": "t2",
                    "host_id": "host1",
                    "case_id": "c2",
                    "seed": 2,
                    "attempt": 1,
                    "status": "passed",
                    "clock_domain": "clock_b",
                    "occupied_start_s": 0.0,
                    "occupied_end_s": 60.0,
                    "phases": _full_phases(0.0),
                },
            ],
            clock_calibration={
                "reference_domain": "clock_a",
                "offsets_seconds": {"clock_a": 0.0, "clock_b": 30.0},
                "max_skew_seconds": 0.5,
            },
        )
        result = verified_time.evaluate(request)
        self.assertEqual(result["occupied_host_seconds"], 90.0)
        self.assertEqual(result["verified_work_per_occupied_hour"], 80.0)
        self.assertEqual(result["per_host_occupancy"]["host1"]["merged_intervals"], [[0.0, 90.0]])

    def test_project_independence_different_ids_and_hosts(self):
        request = {
            "schema": 1,
            "workload_id": "parcel-sync-bench",
            "device_class": "tablet-xl",
            "starting_state": "warm_cache",
            "synthetic": True,
            "planned_cases": [
                {"case_id": "parcel-01", "seed": 7},
                {"case_id": "parcel-02", "seed": 8},
                {"case_id": "parcel-03", "seed": 9},
            ],
            "trials": [
                {
                    "trial_id": "p1",
                    "host_id": "rack-west-7",
                    "case_id": "parcel-01",
                    "seed": 7,
                    "attempt": 1,
                    "status": "passed",
                    "clock_domain": "rack_mono",
                    "occupied_start_s": 100.0,
                    "occupied_end_s": 140.0,
                    "phases": _full_phases(100.0, cleanup=3.0),
                },
                {
                    "trial_id": "p2",
                    "host_id": "rack-west-7",
                    "case_id": "parcel-02",
                    "seed": 8,
                    "attempt": 1,
                    "status": "passed",
                    "clock_domain": "rack_mono",
                    "occupied_start_s": 120.0,
                    "occupied_end_s": 160.0,
                    "phases": _full_phases(120.0, cleanup=3.0),
                },
                {
                    "trial_id": "p3",
                    "host_id": "rack-east-2",
                    "case_id": "parcel-03",
                    "seed": 9,
                    "attempt": 1,
                    "status": "passed",
                    "clock_domain": "rack_mono",
                    "occupied_start_s": 100.0,
                    "occupied_end_s": 130.0,
                    "phases": _full_phases(100.0, action=5.0, verification=5.0, cleanup=3.0),
                },
            ],
        }
        result = verified_time.evaluate(request)
        self.assertEqual(result["workload_id"], "parcel-sync-bench")
        self.assertEqual(result["per_host_occupancy"]["rack-west-7"]["occupied_seconds"], 60.0)
        self.assertEqual(result["per_host_occupancy"]["rack-east-2"]["occupied_seconds"], 30.0)
        self.assertEqual(result["occupied_host_seconds"], 90.0)
        self.assertEqual(result["verified_work_per_occupied_hour"], 120.0)

    def test_offline_determinism_and_no_network_or_subprocess(self):
        raw_bytes = EXAMPLE_FIXTURE.read_bytes()
        outputs: list[bytes] = []
        with (
            mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden")),
            mock.patch.object(subprocess, "run", side_effect=AssertionError("subprocess forbidden")),
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")),
        ):
            for _ in range(2):
                with tempfile.TemporaryDirectory() as tmp:
                    in_path = Path(tmp) / "input.json"
                    out_path = Path(tmp) / "report.json"
                    in_path.write_bytes(raw_bytes)
                    loaded = verified_time.load_request(in_path)
                    snapshot = copy.deepcopy(loaded)
                    report = verified_time.evaluate(loaded)
                    self.assertEqual(loaded, snapshot)
                    verified_time.write_report(out_path, report)
                    self.assertEqual(in_path.read_bytes(), raw_bytes)
                    outputs.append(out_path.read_bytes())
        self.assertEqual(outputs[0], outputs[1])

    def test_strict_validation_errors(self):
        valid = _base_request([
            {
                "trial_id": "t1",
                "host_id": "host1",
                "case_id": "c1",
                "seed": 1,
                "attempt": 1,
                "status": "passed",
                "clock_domain": "host_monotonic_s",
                "occupied_start_s": 0.0,
                "occupied_end_s": 30.0,
                "phases": _full_phases(0.0),
            }
        ])

        bad_unknown = copy.deepcopy(valid)
        bad_unknown["unexpected"] = True
        with self.assertRaises(ValueError):
            verified_time.evaluate(bad_unknown)

        bad_schema_bool = copy.deepcopy(valid)
        bad_schema_bool["schema"] = True
        with self.assertRaises(ValueError):
            verified_time.evaluate(bad_schema_bool)

        bad_inverted = copy.deepcopy(valid)
        bad_inverted["trials"][0]["occupied_start_s"] = 40.0
        bad_inverted["trials"][0]["occupied_end_s"] = 10.0
        with self.assertRaises(ValueError):
            verified_time.evaluate(bad_inverted)

        bad_nan = copy.deepcopy(valid)
        bad_nan["trials"][0]["occupied_end_s"] = float("nan")
        with self.assertRaises(ValueError):
            verified_time.evaluate(bad_nan)

        bad_cred = copy.deepcopy(valid)
        bad_cred["workload_id"] = "token:abc123"
        with self.assertRaises(ValueError):
            verified_time.evaluate(bad_cred)

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "real.json"
            target.write_text(json.dumps(valid), encoding="utf-8")
            link = Path(tmp) / "link.json"
            os.symlink(target, link)
            with self.assertRaises(ValueError):
                verified_time.load_request(link)

            oversized = Path(tmp) / "big.json"
            oversized.write_bytes(b" " * (1024 * 1024 + 10))
            with self.assertRaises(ValueError):
                verified_time.load_request(oversized)

    def test_example_fixture_evaluates_cleanly(self):
        loaded = verified_time.load_request(EXAMPLE_FIXTURE)
        result = verified_time.evaluate(loaded)
        self.assertEqual(result["occupied_host_seconds"], 90.0)
        self.assertEqual(result["verified_work_per_occupied_hour"], 80.0)
        self.assertEqual(result["outcome"], "passed")
        self.assertEqual(result["incomplete_intervals"], [])
        self.assertEqual(result["missing_measurements"], [])
        self.assertEqual(result["queue_latency_seconds"]["count"], 2)
        self.assertIsNone(result["clock_calibration"])

    def test_incomplete_occupancy_excludes_trial_and_nulls_throughput(self):
        request = _base_request([
            {
                "trial_id": "t1",
                "host_id": "host1",
                "case_id": "c1",
                "seed": 1,
                "attempt": 1,
                "status": "passed",
                "clock_domain": "host_monotonic_s",
                "occupied_start_s": 0.0,
                "occupied_end_s": 60.0,
                "phases": _full_phases(0.0, action=25.0, verification=20.0, cleanup=8.0),
            },
            {
                "trial_id": "t2-open",
                "host_id": "host1",
                "case_id": "c2",
                "seed": 2,
                "attempt": 1,
                "status": "passed",
                "clock_domain": "host_monotonic_s",
                "occupied_start_s": 60.0,
                "occupied_end_s": None,
                "phases": _full_phases(60.0, action=25.0, verification=20.0, cleanup=8.0),
            },
        ])
        result = verified_time.evaluate(request)
        self.assertIsNone(result["verified_work_per_occupied_hour"])
        self.assertEqual(result["denominators"]["verified_first_attempt_cases"], 1)
        open_exclusions = [e for e in result["exclusions"] if e["trial_id"] == "t2-open"]
        self.assertEqual(len(open_exclusions), 1)
        self.assertEqual(open_exclusions[0]["reason"], "incomplete_trial")
        self.assertEqual(result["outcome"], "inconclusive")

    def test_failed_and_retry_trials_excluded_from_latency_medians(self):
        # Passing first attempt has e2e = 2+1+2+1+1+20+20+3 = 50s (slower than 40s baseline).
        # Fast failing attempt=1 (e2e = 10s) and fast passing retry attempt=2 (e2e = 10s)
        # must NOT pull down median_seconds or mask the regression.
        request = _base_request(
            trials=[
                {
                    "trial_id": "t1-slow-pass",
                    "host_id": "host1",
                    "case_id": "c1",
                    "seed": 1,
                    "attempt": 1,
                    "status": "passed",
                    "clock_domain": "host_monotonic_s",
                    "occupied_start_s": 0.0,
                    "occupied_end_s": 50.0,
                    "phases": _full_phases(0.0, action=20.0, verification=20.0, cleanup=3.0),
                },
                {
                    "trial_id": "t2-fast-fail",
                    "host_id": "host1",
                    "case_id": "c2",
                    "seed": 2,
                    "attempt": 1,
                    "status": "failed",
                    "clock_domain": "host_monotonic_s",
                    "occupied_start_s": 50.0,
                    "occupied_end_s": 60.0,
                    "phases": _full_phases(
                        50.0,
                        enqueue=1.0,
                        admission=0.5,
                        provisioning=0.5,
                        build=0.5,
                        first_frame=0.5,
                        action=3.0,
                        verification=3.0,
                        cleanup=1.0,
                    ),
                },
                {
                    "trial_id": "t2-fast-retry",
                    "host_id": "host1",
                    "case_id": "c2",
                    "seed": 2,
                    "attempt": 2,
                    "status": "passed",
                    "clock_domain": "host_monotonic_s",
                    "occupied_start_s": 60.0,
                    "occupied_end_s": 70.0,
                    "phases": _full_phases(
                        60.0,
                        enqueue=1.0,
                        admission=0.5,
                        provisioning=0.5,
                        build=0.5,
                        first_frame=0.5,
                        action=3.0,
                        verification=3.0,
                        cleanup=1.0,
                    ),
                },
            ],
            planned_cases=[
                {"case_id": "c1", "seed": 1},
                {"case_id": "c2", "seed": 2},
            ],
            baseline={
                "first_frame_seconds": 5.0,
                "end_to_end_seconds": 40.0,
                "verified_work_per_occupied_hour": 60.0,
            },
        )
        result = verified_time.evaluate(request)
        self.assertEqual(result["end_to_end_seconds"]["count"], 1)
        self.assertEqual(result["end_to_end_seconds"]["median_seconds"], 50.0)
        self.assertEqual(result["comparison"]["verdict"], "regression")
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(len(result["raw_samples"]), 3)
        self.assertEqual(result["occupied_host_seconds"], 70.0)

    def test_compare_reports_rejects_invalid_numeric_inputs(self):
        good = {
            "first_frame_seconds": 5.0,
            "end_to_end_seconds": 40.0,
            "verified_work_per_occupied_hour": 80.0,
        }
        for bad_value in (float("nan"), float("inf"), float("-inf"), -1.0, True, False):
            for key in (
                "first_frame_seconds",
                "end_to_end_seconds",
                "verified_work_per_occupied_hour",
            ):
                bad = dict(good)
                bad[key] = bad_value
                with self.assertRaises(ValueError):
                    verified_time.compare_reports(bad, good)
                with self.assertRaises(ValueError):
                    verified_time.compare_reports(good, bad)

    def test_clock_calibration_reference_domain_validation_and_emission(self):
        base = _base_request(
            trials=[
                {
                    "trial_id": "t1",
                    "host_id": "host1",
                    "case_id": "c1",
                    "seed": 1,
                    "attempt": 1,
                    "status": "passed",
                    "clock_domain": "clock_a",
                    "occupied_start_s": 0.0,
                    "occupied_end_s": 60.0,
                    "phases": _full_phases(0.0),
                },
                {
                    "trial_id": "t2",
                    "host_id": "host1",
                    "case_id": "c2",
                    "seed": 2,
                    "attempt": 1,
                    "status": "passed",
                    "clock_domain": "clock_b",
                    "occupied_start_s": 0.0,
                    "occupied_end_s": 60.0,
                    "phases": _full_phases(0.0),
                },
            ]
        )

        missing_ref = copy.deepcopy(base)
        missing_ref["clock_calibration"] = {
            "reference_domain": "clock_ref",
            "offsets_seconds": {"clock_a": 0.0, "clock_b": 30.0},
            "max_skew_seconds": 0.5,
        }
        with self.assertRaisesRegex(ValueError, "reference_domain"):
            verified_time.evaluate(missing_ref)

        nonzero_ref = copy.deepcopy(base)
        nonzero_ref["clock_calibration"] = {
            "reference_domain": "clock_a",
            "offsets_seconds": {"clock_a": 1.0, "clock_b": 30.0},
            "max_skew_seconds": 0.5,
        }
        with self.assertRaisesRegex(ValueError, "0.0"):
            verified_time.evaluate(nonzero_ref)

        valid = copy.deepcopy(base)
        valid["clock_calibration"] = {
            "reference_domain": "clock_a",
            "offsets_seconds": {"clock_b": 30.0, "clock_a": 0.0},
            "max_skew_seconds": 0.5,
        }
        result = verified_time.evaluate(valid)
        self.assertEqual(
            result["clock_calibration"],
            {
                "reference_domain": "clock_a",
                "offsets_seconds": {"clock_a": 0.0, "clock_b": 30.0},
                "max_skew_seconds": 0.5,
            },
        )

    def test_cli_verified_time_exit_codes(self):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main.main(["verified-time", str(EXAMPLE_FIXTURE)])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["outcome"], "passed")
        self.assertEqual(payload["verified_work_per_occupied_hour"], 80.0)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            regression = _base_request(
                trials=[
                    {
                        "trial_id": "t-reg",
                        "host_id": "host1",
                        "case_id": "c1",
                        "seed": 1,
                        "attempt": 1,
                        "status": "passed",
                        "clock_domain": "host_monotonic_s",
                        "occupied_start_s": 0.0,
                        "occupied_end_s": 50.0,
                        "phases": _full_phases(0.0, action=20.0, verification=20.0, cleanup=3.0),
                    }
                ],
                baseline={
                    "first_frame_seconds": 5.0,
                    "end_to_end_seconds": 40.0,
                    "verified_work_per_occupied_hour": 80.0,
                },
            )
            reg_path = tmp_path / "regression.json"
            reg_path.write_text(json.dumps(regression), encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli_main.main(["verified-time", str(reg_path)])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out.getvalue())["outcome"], "failed")

            phases = _full_phases(0.0)
            del phases["cleanup"]
            unobserved = _base_request([
                {
                    "trial_id": "t-noclean",
                    "host_id": "host1",
                    "case_id": "c1",
                    "seed": 1,
                    "attempt": 1,
                    "status": "passed",
                    "clock_domain": "host_monotonic_s",
                    "occupied_start_s": 0.0,
                    "occupied_end_s": 40.0,
                    "phases": phases,
                }
            ])
            unobs_path = tmp_path / "unobserved.json"
            unobs_path.write_text(json.dumps(unobserved), encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli_main.main(["verified-time", str(unobs_path)])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out.getvalue())["outcome"], "inconclusive")

            bad_json_path = tmp_path / "bad.json"
            bad_json_path.write_text("{not valid json", encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli_main.main(["verified-time", str(bad_json_path)])
            self.assertEqual(code, 2)

            bad_schema_path = tmp_path / "bad_schema.json"
            bad_schema_path.write_text(json.dumps({"schema": 99}), encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli_main.main(["verified-time", str(bad_schema_path)])
            self.assertEqual(code, 2)

            link_path = tmp_path / "link.json"
            os.symlink(EXAMPLE_FIXTURE, link_path)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli_main.main(["verified-time", str(link_path)])
            self.assertEqual(code, 2)

    def test_trial_order_permutation_invariance(self):
        phases_complete = _full_phases(0.0, action=20.0, verification=15.0, cleanup=3.0)
        phases_no_cleanup = _full_phases(0.0, action=10.0, verification=10.0, cleanup=3.0)
        del phases_no_cleanup["cleanup"]
        trial_a = {
            "trial_id": "t-a",
            "host_id": "host1",
            "case_id": "c1",
            "seed": 1,
            "attempt": 1,
            "status": "passed",
            "clock_domain": "host_monotonic_s",
            "occupied_start_s": 0.0,
            "occupied_end_s": 50.0,
            "phases": phases_complete,
        }
        trial_b = {
            "trial_id": "t-b",
            "host_id": "host1",
            "case_id": "c1",
            "seed": 1,
            "attempt": 1,
            "status": "passed",
            "clock_domain": "host_monotonic_s",
            "occupied_start_s": 10.0,
            "occupied_end_s": 60.0,
            "phases": phases_no_cleanup,
        }
        res_ba = verified_time.evaluate(_base_request([copy.deepcopy(trial_b), copy.deepcopy(trial_a)]))
        res_ab = verified_time.evaluate(_base_request([copy.deepcopy(trial_a), copy.deepcopy(trial_b)]))
        self.assertEqual(
            json.dumps(res_ba, sort_keys=True),
            json.dumps(res_ab, sort_keys=True),
        )

    def test_compare_reports_rejects_malformed_payloads_with_value_error(self):
        good = {
            "first_frame_seconds": 5.0,
            "end_to_end_seconds": 40.0,
            "verified_work_per_occupied_hour": 80.0,
        }
        malformed_cases = (
            None,
            {"launch_to_first_frame_seconds": {"median_seconds": 5.0}},
            {
                "launch_to_first_frame_seconds": {"median_seconds": 5.0},
                "end_to_end_seconds": None,
            },
        )
        for bad in malformed_cases:
            with self.assertRaises(ValueError):
                verified_time.compare_reports(bad, good)
            with self.assertRaises(ValueError):
                verified_time.compare_reports(good, bad)

    def test_conflicting_first_attempt_excludes_all_trials_in_group(self):
        request = _base_request([
            {
                "trial_id": "t-pass",
                "host_id": "host1",
                "case_id": "c1",
                "seed": 1,
                "attempt": 1,
                "status": "passed",
                "clock_domain": "host_monotonic_s",
                "occupied_start_s": 0.0,
                "occupied_end_s": 40.0,
                "phases": _full_phases(0.0),
            },
            {
                "trial_id": "t-fail",
                "host_id": "host1",
                "case_id": "c1",
                "seed": 1,
                "attempt": 1,
                "status": "failed",
                "clock_domain": "host_monotonic_s",
                "occupied_start_s": 40.0,
                "occupied_end_s": 80.0,
                "phases": _full_phases(40.0),
            },
        ])
        result = verified_time.evaluate(request)
        self.assertEqual(result["denominators"]["verified_first_attempt_cases"], 0)
        exclusions = {e["trial_id"]: e["reason"] for e in result["exclusions"]}
        self.assertEqual(exclusions, {"t-fail": "conflicting_first_attempt", "t-pass": "conflicting_first_attempt"})

    def test_compare_reports_ignores_float_ulp_noise(self):
        result = verified_time.compare_reports(
            {"first_frame_seconds": 1.0, "end_to_end_seconds": 0.3},
            {"first_frame_seconds": 1.0, "end_to_end_seconds": 0.1 + 0.2},
        )
        self.assertEqual(result["verdict"], "unchanged")
        self.assertFalse(result["end_to_end_improved"])


if __name__ == "__main__":
    unittest.main()
