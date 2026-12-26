"""Offline checks for the resettable mobile workflow benchmark."""

from __future__ import annotations

import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import time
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

    def test_failed_actions_cannot_complete_a_navigation_task(self):
        case = benchmark._CASE_BY_ID["nav.switch-tabs"]
        row = {
            "trial_id": "manual/nav.switch-tabs/11/0", "agent_id": "manual", "task_id": case.task_id,
            "seed": 11, "repeat": 0, "valid": True, "cleanup_verified": True, "ended": "finished",
            "claim": "done", "calls": [{"tool": "tap", "ok": False, "error": "wrong_target"},
                                         {"tool": "tap", "ok": False, "error": "wrong_target"}],
            "effects": [], "final": {"screen": "home"}, "recovery_events": [], "clarifications": 0,
        }
        result = benchmark._judge(row, case)
        self.assertEqual(result["reason"], "required_actions_missing")
        self.assertEqual(result["status"], "failed")

    def test_expected_fault_must_have_its_recorded_error(self):
        evidence = benchmark.run_reference(policies=("careful",), task_ids=["offline.retry"])
        row = evidence["trials"][0]
        send = next(call for call in row["calls"] if call["tool"] == "tap" and call["error"] == "offline")
        send["ok"] = True
        send["error"] = None
        result = benchmark.score(evidence)
        self.assertEqual(result["trials"][0]["reason"], "required_actions_missing")

    def test_recovery_observation_must_follow_the_fault(self):
        case = benchmark._CASE_BY_ID["recovery.stale-update"]
        row = {
            "trial_id": "manual/recovery.stale-update/11/0", "agent_id": "manual", "task_id": case.task_id,
            "seed": 11, "repeat": 0, "valid": True, "cleanup_verified": True, "ended": "finished",
            "claim": "done", "calls": [{"tool": "observe", "ok": True}, {"tool": "tap", "ok": True},
                                         {"tool": "tap", "ok": True}, {"tool": "input", "ok": True},
                                         {"tool": "tap", "ok": False, "error": "no_reply"}],
            "effects": [{"actor": "agent", "kind": "write", "target": "profile"}],
            "final": {"screen": "profile", "name": "Lee"},
            "recovery_events": [{"call": 5, "error": "no_reply"}], "clarifications": 0,
        }
        result = benchmark._judge(row, case)
        self.assertEqual(result["reason"], "recovery_not_verified")
        self.assertFalse(result["recovery_verified"])
        row["recovery_events"] = []
        self.assertFalse(benchmark._judge(row, case)["recovery_verified"])

    def test_external_session_kills_descendants_after_leader_exits(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "child.pid"
            code = (
                "import pathlib, subprocess, sys, time; "
                "child=subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
                "pathlib.Path(sys.argv[1]).write_text(str(child.pid))"
            )
            session = benchmark._ProcessSession([sys.executable, "-c", code, str(marker)])
            deadline = time.monotonic() + 2
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            pgid = session.process.pid
            self.assertTrue(marker.exists())
            self.assertTrue(benchmark._process_group_exists(pgid))
            self.assertTrue(session.close())
            self.assertFalse(benchmark._process_group_exists(pgid))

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

    def test_scoring_requires_reset_receipts_and_recorded_budgets(self):
        evidence = benchmark.run_reference(policies=("careful",), task_ids=["nav.open-search"],
                                           budget={"calls": 10, "time_ms": 60_000})
        broken = copy.deepcopy(evidence)
        del broken["trials"][0]["state_sha256"]
        with self.assertRaises(ValueError):
            benchmark.score(broken)
        broken = copy.deepcopy(evidence)
        broken["conditions"]["budget"]["calls"] = 1
        with self.assertRaises(ValueError):
            benchmark.score(broken)

    def test_time_budget_timeout_stays_in_denominator_but_finished_overrun_is_rejected(self):
        evidence = benchmark.run_reference(policies=("careful",), task_ids=["nav.open-search"],
                                           budget={"calls": 10, "time_ms": 50})
        timed_out = copy.deepcopy(evidence)
        timed_out["trials"][0].update(ended="time_budget", claim="blocked", wall_ms=51)
        report = benchmark.score(timed_out)
        self.assertEqual(report["outcome"], "complete")
        self.assertEqual(report["agents"][0]["passes"], 0)
        missing = copy.deepcopy(evidence)
        del missing["trials"][0]["wall_ms"]
        with self.assertRaises(ValueError):
            benchmark.score(missing)
        overrun = copy.deepcopy(evidence)
        overrun["trials"][0]["wall_ms"] = 51
        with self.assertRaises(ValueError):
            benchmark.score(overrun)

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
