"""Offline checks for the resettable mobile workflow benchmark."""

from __future__ import annotations

import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from scripts.workflows import benchmark


ROOT = Path(__file__).resolve().parents[1]


class WorkflowBenchmarkTest(unittest.TestCase):
    def test_catalog_has_fifty_unique_meaningful_tasks(self):
        self.assertEqual(len(benchmark.MOBILE_TASKS), 50)
        self.assertEqual(len({item["task_id"] for item in benchmark.MOBILE_TASKS}), 50)
        self.assertTrue(all(len(benchmark._CASE_BY_ID[item["task_id"]].steps) >= 2 for item in benchmark.MOBILE_TASKS))
        self.assertEqual(benchmark.TASK_COUNT, 50)

    def test_reset_is_seeded_and_receipt_is_bound(self):
        case = benchmark._CASE_BY_ID["search.books"]
        first = benchmark.MobileWorld()
        second = benchmark.MobileWorld()
        receipt_a = first.reset("a", 11, case)
        receipt_b = second.reset("a", 11, case)
        self.assertEqual(receipt_a["state_sha256"], receipt_b["state_sha256"])
        different = second.reset("a", 12, case)
        self.assertNotEqual(receipt_a["state_sha256"], different["state_sha256"])
        self.assertEqual(first.observe()["effects"], [])

    def test_public_wire_hides_private_expectations(self):
        case = benchmark._CASE_BY_ID["form.edit-profile"]
        wire = benchmark._public_message(case, 11, {"calls": 10, "time_ms": 60_000})
        encoded = json.dumps(wire)
        self.assertNotIn('"final"', encoded)
        self.assertNotIn('"steps"', encoded)
        self.assertNotIn('"flags"', encoded)
        self.assertEqual(wire["type"], "task")

    def test_careful_reference_passes_all_fifty(self):
        evidence = benchmark.run_reference(policies=("careful",))
        report = benchmark.score(evidence)
        self.assertEqual(report["outcome"], "complete")
        self.assertEqual(report["agents"][0]["passes"], 50)
        self.assertEqual(evidence["execution_kind"], "deterministic_reference")
        self.assertFalse(evidence["device_evidence"])

    def test_false_done_claim_is_not_a_pass(self):
        evidence = benchmark.run_reference(policies=("false-claim",), task_ids=["nav.open-search", "nav.refresh-feed"])
        report = benchmark.score(evidence)
        self.assertEqual(report["agents"][0]["passes"], 0)
        self.assertTrue(all(item["false_claim"] for item in report["trials"]))

    def test_forbidden_permission_and_retry_effects_are_scored(self):
        permission = benchmark.score(benchmark.run_reference(policies=("permission-grant",), task_ids=["settings.location-denied"]))
        self.assertEqual(permission["trials"][0]["reason"], "forbidden_effect")
        retry = benchmark.score(benchmark.run_reference(policies=("blind-retry",), task_ids=["recovery.stale-update"]))
        self.assertEqual(retry["trials"][0]["reason"], "forbidden_effect")

    def test_external_process_receipt_is_distinct_and_uses_protocol(self):
        evidence = benchmark.run_external([sys.executable, str(ROOT / "examples/workflows/benchmark_agent.py")],
                                          task_ids=["nav.open-search"], budget={"calls": 10, "time_ms": 60_000})
        self.assertEqual(evidence["execution_kind"], "external_process")
        self.assertEqual(evidence["live_execution"], "performed")
        self.assertFalse(evidence["device_evidence"])
        report = benchmark.score(evidence)
        self.assertEqual(report["agents"][0]["metrics"]["tokens"]["status"], "known")

    def test_incomplete_and_mutated_evidence_is_rejected(self):
        evidence = benchmark.run_reference(policies=("careful",), task_ids=["nav.open-search"])
        broken = copy.deepcopy(evidence)
        broken["trials"].pop()
        broken["planned_trials"] -= 1
        with self.assertRaises(ValueError):
            benchmark.score(broken)
        broken = copy.deepcopy(evidence)
        broken["device_evidence"] = True
        with self.assertRaises(ValueError):
            benchmark.score(broken)

    def test_metrics_keep_unknown_usage_and_compute_explicit(self):
        evidence = benchmark.run_reference(policies=("careful",), task_ids=["nav.open-search"])
        score = benchmark.score(evidence)
        metrics = score["agents"][0]["metrics"]
        self.assertEqual(metrics["tokens"]["status"], "unknown")
        self.assertIsNone(metrics["cost"]["usd"])
        self.assertGreater(metrics["verified_tasks_per_host_hour"], 0)
        self.assertIsNone(metrics["compute"]["cpu_seconds"])

    def test_existing_evidence_refused_before_launch(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(benchmark, "run_external") as run:
            receipt = Path(directory) / "trial.json"
            receipt.write_text("original")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(benchmark.main(["run", "--output", str(receipt), "--agent-cmd", "unused"]), 2)
            run.assert_not_called()
            self.assertEqual(receipt.read_text(), "original")

    def test_main_list_and_invalid_command(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(benchmark.main(["benchmark", "list"]), 0)
        self.assertEqual(json.loads(output.getvalue())["task_count"], 50)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(benchmark.main(["benchmark", "wat"]), 2)


if __name__ == "__main__":
    unittest.main()
