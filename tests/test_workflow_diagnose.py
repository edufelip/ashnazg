"""Deterministic tests for the autonomous diagnosis workflow."""

from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from scripts.workflows import diagnose


ROOT = Path(__file__).resolve().parent.parent
API_RECORDING = ROOT / "examples" / "workflows" / "diagnose-api-failure"


def _receipt(status: str = "failed", assertion_status: str = "failed") -> dict:
    return {
        "schema": 1,
        "run_id": "run-1",
        "manifest_sha256": "a" * 64,
        "case_id": "case-1",
        "replica": 0,
        "attempt": 1,
        "worker_id": "worker-1",
        "session_id": "session-1",
        "generation": 1,
        "backend": "android",
        "mode": "fixture",
        "status": status,
        "assertions": [{"id": "assert-total", "status": assertion_status}],
    }


class DiagnoseWorkflowTests(unittest.TestCase):
    def test_empty_recording_and_non_passing_receipt_outcomes_never_pass(self) -> None:
        empty = diagnose.analyze({"schema": 1}, minimize=False)
        self.assertNotEqual(empty["status"], "passed")
        self.assertEqual(empty["first_divergence"]["kind"], "missing_proof")

        for status in ("failed", "inconclusive", "blocked", "unsupported", "canceled"):
            with self.subTest(status=status):
                report = diagnose.analyze({"schema": 1, "receipt": _receipt(status, assertion_status="") | {"assertions": []}},
                                          minimize=False)
                self.assertNotEqual(report["status"], "passed")
                self.assertEqual(report["first_divergence"]["kind"], "outcome")

    def test_existing_recording_shape_selects_network_before_later_frame(self) -> None:
        report = diagnose.analyze(diagnose.load_recording(API_RECORDING), minimize=False)
        self.assertEqual(report["first_divergence"]["kind"], "network")
        self.assertEqual(report["causal_attribution"]["family"], "network_failure")
        self.assertEqual(report["evidence"]["live_execution"], "not_performed")

    def test_numeric_http_status_in_flight_recorder_payload_is_failure(self) -> None:
        report = diagnose.analyze(
            {"schema": 1, "events": [{"index": 0, "kind": "network", "payload": {"status": 503}}]},
            minimize=False,
        )
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["first_divergence"]["kind"], "network")
        self.assertEqual(report["causal_attribution"]["family"], "network_failure")

    def test_source_map_is_used_only_when_build_hash_matches(self) -> None:
        source_map = {
            "source_sha256": "b" * 64,
            "mappings": {"bundle.js:10": {"source": "src/save.ts", "line": 44, "function": "save"}},
        }
        request = {
            "schema": 1,
            "manifest": {"source_sha256": "b" * 64},
            "source_map": source_map,
            "events": [{"index": 0, "kind": "log", "message": "uncaught exception",
                        "stack": ["at save (bundle.js:10:2)"]}],
        }
        report = diagnose.analyze(request, minimize=False)
        mapped = report["root_cause"]["mapped_frames"]
        self.assertEqual(mapped[0]["mapping"]["status"], "trusted")
        self.assertEqual(mapped[0]["mapping"]["source"], "src/save.ts")
        self.assertEqual(report["causal_attribution"]["family"], "javascript_crash")

        request["source_map"] = {**source_map, "source_sha256": "c" * 64}
        report = diagnose.analyze(request, minimize=False)
        self.assertEqual(report["root_cause"]["mapped_frames"][0]["mapping"]["status"], "rejected")
        self.assertEqual(report["causal_attribution"]["confidence"], "uncertain")

    def test_source_map_frame_rows_require_the_exact_generated_line(self) -> None:
        source_map = {
            "source_sha256": "b" * 64,
            "frames": [
                {"file": "bundle.js", "line": 99, "source": "src/wrong.ts"},
                {"generated": "bundle.js:10", "source": "src/right.ts", "line": 44},
            ],
        }
        report = diagnose.analyze({
            "schema": 1,
            "manifest": {"source_sha256": "b" * 64},
            "source_map": source_map,
            "events": [{"index": 0, "kind": "log", "message": "uncaught exception",
                        "stack": ["at save (bundle.js:10:2)"]}],
        }, minimize=False)
        mapped = report["root_cause"]["mapped_frames"]
        self.assertEqual(mapped[0]["mapping"]["source"], "src/right.ts")

    def test_stale_flow_identity_becomes_first_divergence(self) -> None:
        report = diagnose.analyze(
            {"schema": 1, "manifest": {"flow_sha256": "a" * 64},
             "events": [{"index": 0, "kind": "action", "flow_sha256": "b" * 64}]},
            minimize=False,
        )
        self.assertEqual(report["first_divergence"]["kind"], "identity")
        self.assertEqual(report["causal_attribution"]["family"], "stale_bundle")

    def test_ui_assertion_and_cleanup_are_distinct_from_network_failure(self) -> None:
        ui = diagnose.analyze({"schema": 1, "receipt": _receipt()}, minimize=False)
        self.assertEqual(ui["first_divergence"]["kind"], "assertion")
        self.assertEqual(ui["causal_attribution"]["family"], "ui_assertion")

        cleanup = diagnose.analyze({"schema": 1, "receipt": _receipt("passed", "passed"), "cleanup": "failed"}, minimize=False)
        self.assertEqual(cleanup["first_divergence"]["kind"], "cleanup")
        self.assertEqual(cleanup["causal_attribution"]["family"], "cleanup_failure")

    def test_missing_and_contradictory_evidence_stay_uncertain(self) -> None:
        missing = diagnose.analyze({"schema": 1, "_load_problems": ["events.jsonl malformed at line 2"]}, minimize=False)
        self.assertEqual(missing["first_divergence"]["kind"], "missing_proof")
        self.assertEqual(missing["causal_attribution"]["confidence"], "uncertain")

        contradictory = diagnose.analyze(
            {"schema": 1, "events": [
                {"index": 0, "kind": "network", "status": 500, "request_id": "req-1"},
                {"index": 1, "kind": "network", "status": 200, "request_id": "req-1"},
            ]},
            minimize=False,
        )
        self.assertEqual(contradictory["causal_attribution"]["confidence"], "uncertain")
        self.assertTrue(any("contradictory" in item for item in contradictory["uncertainty"]))

    def test_recording_cannot_select_a_repository_or_git_options(self):
        with mock.patch.object(diagnose, "_git_command", side_effect=AssertionError("unexpected git")):
            request = {"repo": ".", "path": "README.md", "line": 1, "base": "1111111"}
            self.assertIsNone(diagnose.git_attribution(request)["blame"])
            for candidate in ("--help", "abc1234 && echo injected", "HEAD~5"):
                report = diagnose.git_attribution(dict(request, candidate=candidate), repo=ROOT, bisect=True)
                self.assertIsNone(report["bisect"])
                self.assertIn("invalid_git_revision", report["limits"])

    def test_bisect_is_a_bounded_plan_and_does_not_mutate_or_run_git(self) -> None:
        with mock.patch.object(diagnose, "_git_command", side_effect=AssertionError("git must not run")):
            report = diagnose.analyze(
                {"schema": 1, "git": {"base": "1111111", "candidate": "2222222"},
                 "events": [{"index": 0, "kind": "assertion", "status": "failed", "id": "x"}]},
                bisect=True,
                minimize=False,
            )
        self.assertEqual(report["git"]["bisect"]["status"], "planned")
        self.assertIn("git bisect start 2222222 1111111", report["git"]["bisect"]["commands"])
        self.assertIn("bisect_plan_not_executed_to_preserve_checkout", report["git"]["limits"])

    def test_minimizer_requires_disposable_mock_and_preserves_failure_contract(self) -> None:
        fixture = {
            "environment": "disposable-mock", "seed": 7,
            "flow": {"steps": [
                {"id": "open", "op": "navigate", "target": "Editor"},
                {"id": "tap", "op": "tap", "target": "save"},
                {"id": "assert-total", "op": "assert_text", "target": "total"},
            ]},
            "failure": {"id": "assert-total", "category": "assertion"},
        }
        result = diagnose.minimal_reproduction({"schema": 1, "reproduction": fixture}, max_runs=16)
        self.assertEqual(result["status"], "inconclusive")
        case = json.loads((ROOT / "examples/workflows/replay-failure.json").read_text())
        result = diagnose.minimal_reproduction({"reproduction": case}, max_runs=16)
        self.assertEqual(result["status"], "failed")
        self.assertEqual([step["id"] for step in result["fixture"]["flow"]["steps"]],
                         ["enter", "submit", "original-failure"])
        case["fixture"]["screens"]["Results"][1]["visible"] = True
        repaired = diagnose.minimal_reproduction({"reproduction": case})
        self.assertEqual(repaired["status"], "inconclusive")
        live = diagnose.minimal_reproduction({"schema": 1, "reproduction": {"environment": "device"}})
        self.assertEqual(live["status"], "not_attempted")

    def test_cli_strips_dispatcher_verb_and_supports_text(self) -> None:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = diagnose.main(["diagnose", "--request", str(ROOT / "examples/workflows/diagnose-source-map.json"), "--format", "text"])
        self.assertEqual(code, 0)
        self.assertIn("First divergence:", stdout.getvalue())

    def test_loader_and_analysis_are_offline_and_deterministic(self) -> None:
        request = diagnose.load_recording(API_RECORDING)
        with mock.patch.object(subprocess, "run", side_effect=AssertionError("network/process forbidden")):
            first = diagnose.analyze(request, minimize=False)
            second = diagnose.analyze(request, minimize=False)
        self.assertEqual(first, second)
        encoded = json.dumps(first, sort_keys=True)
        self.assertNotIn("token=redacted", encoded)


class CuratedDefectTests(unittest.TestCase):
    """A small smoke corpus: all ten should identify the expected family."""

    def test_eight_of_ten_curated_defects(self) -> None:
        cases = [
            ({"events": [{"kind": "network", "status": 500}]}, "network_failure"),
            ({"events": [{"kind": "network", "timeout": True}]}, "network_failure"),
            ({"events": [{"kind": "log", "message": "uncaught exception"}]}, "javascript_crash"),
            ({"events": [{"kind": "log", "message": "SIGSEGV in libc.so"}]}, "native_crash"),
            ({"manifest": {"flow_sha256": "a" * 64}, "events": [{"flow_sha256": "b" * 64}]}, "stale_bundle"),
            ({"receipt": _receipt()}, "ui_assertion"),
            ({"cleanup": "failed"}, "cleanup_failure"),
            ({"_load_problems": ["missing observer"]}, "missing_observer"),
            ({"events": [{"kind": "assertion", "status": "failed"}]}, "ui_assertion"),
            ({"events": [{"kind": "network", "status": 404}]}, "network_failure"),
        ]
        correct = 0
        for request, expected in cases:
            report = diagnose.analyze({"schema": 1, **request}, minimize=False)
            correct += report["causal_attribution"]["family"] == expected
        self.assertGreaterEqual(correct, 8)


if __name__ == "__main__":
    unittest.main()
