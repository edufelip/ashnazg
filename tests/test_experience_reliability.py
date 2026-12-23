"""Offline tests for F05 repeated reliability grading."""

from __future__ import annotations

import copy
import io
import json
import socket
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from scripts.experience.__main__ import main
from scripts.experience.reliability import evaluate
from tests.fixtures.experience.checks import repeat

EXAMPLE_PATH = Path(__file__).resolve().parents[1] / "examples" / "agents" / "repeated-reliability.json"


def _load_example() -> dict:
    return json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))


class ExperienceReliabilityTest(unittest.TestCase):
    def test_worked_example_from_fixture(self) -> None:
        request = _load_example()
        result = evaluate(request)

        self.assertEqual(result["schema"], 1)
        self.assertEqual(result["planned_tasks"], 2)
        self.assertEqual(result["planned_trials"], 10)
        self.assertEqual(result["first_pass_count"], 9)
        self.assertAlmostEqual(result["first_pass_rate"], 0.9)
        self.assertEqual(result["all_pass_tasks"], 1)
        self.assertAlmostEqual(result["all_pass_rate"], 0.5)
        self.assertEqual(result["duplicate_identical_count"], 0)
        self.assertEqual(len(result["recovered_retries"]), 1)
        self.assertEqual(
            result["recovered_retries"][0],
            {"task_id": "task-b", "replica": 4, "attempt": 2},
        )
        self.assertEqual(
            result["failed_trials"],
            [{"task_id": "task-b", "replica": 4, "status": "failed"}],
        )
        self.assertEqual(result["missing_trials"], [])
        self.assertEqual(result["conflicts"], [])
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "task_unreliable")
        self.assertEqual(result["live_execution"], "not_performed")
        self.assertEqual(
            result["worst_cases"],
            [
                {
                    "task_id": "task-b",
                    "first_pass_rate": 0.8,
                    "first_passes": 4,
                    "planned_trials": 5,
                    "missing_trials": 0,
                    "conflict_trials": 0,
                }
            ],
        )

    def test_acceptance_one_failure_prevents_reliable_and_missing_stays_visible(self) -> None:
        request = _load_example()
        # Keep task-b's failure, drop one of task-a's trials.
        request["trials"] = [
            t for t in request["trials"] if not (t["task_id"] == "task-a" and t["replica"] == 2)
        ]

        result = evaluate(request)

        self.assertEqual(result["planned_trials"], 10)
        self.assertEqual(result["first_pass_count"], 8)
        self.assertAlmostEqual(result["first_pass_rate"], 0.8)
        self.assertEqual(result["all_pass_tasks"], 0)
        self.assertAlmostEqual(result["all_pass_rate"], 0.0)
        self.assertEqual(result["missing_trials"], [{"task_id": "task-a", "replica": 2}])
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "task_unreliable")

    def test_failure_cases_missing_conflicts_and_duplicates(self) -> None:
        # (a) Remove a trial -> denominator stays 10, missing trial reported, task not reliable.
        missing_req = _load_example()
        missing_req["trials"] = [
            t
            for t in missing_req["trials"]
            if not (t["task_id"] == "task-a" and t["replica"] == 0)
            and not (t["task_id"] == "task-b" and t["replica"] == 4)
        ]
        missing_req["trials"].append(
            {"task_id": "task-b", "replica": 4, "attempt": 1, "status": "passed", "seed": 205}
        )
        missing_res = evaluate(missing_req)
        self.assertEqual(missing_res["planned_trials"], 10)
        self.assertEqual(missing_res["first_pass_count"], 9)
        self.assertEqual(missing_res["all_pass_tasks"], 1)
        self.assertEqual(missing_res["missing_trials"], [{"task_id": "task-a", "replica": 0}])
        self.assertEqual(missing_res["outcome"], "inconclusive")
        self.assertEqual(missing_res["reason"], "missing_trials")

        # (b) Add conflicting duplicate for (task_id, replica, attempt) -> conflict, not reliable.
        conflict_req = _load_example()
        conflict_req["trials"].append(
            {"task_id": "task-a", "replica": 1, "attempt": 1, "status": "failed", "seed": 102}
        )
        conflict_res = evaluate(conflict_req)
        self.assertEqual(conflict_res["planned_trials"], 10)
        self.assertEqual(conflict_res["all_pass_tasks"], 0)
        self.assertEqual(
            conflict_res["conflicts"],
            [
                {
                    "task_id": "task-a",
                    "replica": 1,
                    "attempt": 1,
                    "reason": "conflicting_duplicate",
                }
            ],
        )
        self.assertEqual(conflict_res["outcome"], "failed")
        self.assertEqual(conflict_res["reason"], "conflicting_duplicates")

        # (c) Identical duplicate collapses cleanly without double counting.
        dup_req = _load_example()
        dup_req["trials"].append(
            {"task_id": "task-a", "replica": 0, "attempt": 1, "status": "passed", "seed": 101}
        )
        dup_res = evaluate(dup_req)
        self.assertEqual(dup_res["duplicate_identical_count"], 1)
        self.assertEqual(dup_res["first_pass_count"], 9)
        self.assertEqual(dup_res["planned_trials"], 10)
        self.assertEqual(dup_res["conflicts"], [])

        # (d) attempt=2 passed without attempt=1 still records attempt=1 as missing.
        retry_only_req = _load_example()
        retry_only_req["trials"] = [
            t
            for t in retry_only_req["trials"]
            if not (t["task_id"] == "task-b" and t["replica"] == 4 and t["attempt"] == 1)
        ]
        retry_only_res = evaluate(retry_only_req)
        self.assertEqual(retry_only_res["planned_trials"], 10)
        self.assertEqual(retry_only_res["missing_trials"], [{"task_id": "task-b", "replica": 4}])
        self.assertEqual(retry_only_res["recovered_retries"], [])
        self.assertEqual(retry_only_res["first_pass_count"], 9)
        self.assertEqual(retry_only_res["outcome"], "inconclusive")

    def test_seed_mismatch_marks_conflict(self) -> None:
        request = _load_example()
        request["trials"][0]["seed"] = 999
        result = evaluate(request)
        self.assertEqual(
            result["conflicts"],
            [{"task_id": "task-a", "replica": 0, "attempt": 1, "reason": "seed_mismatch"}],
        )
        self.assertEqual(result["all_pass_tasks"], 0)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "conflicting_duplicates")

    def test_seed_missing_marks_conflict(self) -> None:
        # Omitted "seed" key
        omitted_req = _load_example()
        del omitted_req["trials"][0]["seed"]
        omitted_res = evaluate(omitted_req)
        self.assertEqual(
            omitted_res["conflicts"],
            [{"task_id": "task-a", "replica": 0, "attempt": 1, "reason": "seed_missing"}],
        )
        self.assertFalse(omitted_res["tasks"][0]["all_passed"])
        self.assertEqual(omitted_res["outcome"], "failed")
        self.assertEqual(omitted_res["reason"], "conflicting_duplicates")

        # Explicit "seed": None
        none_req = _load_example()
        none_req["trials"][0]["seed"] = None
        none_res = evaluate(none_req)
        self.assertEqual(
            none_res["conflicts"],
            [{"task_id": "task-a", "replica": 0, "attempt": 1, "reason": "seed_missing"}],
        )
        self.assertFalse(none_res["tasks"][0]["all_passed"])
        self.assertEqual(none_res["outcome"], "failed")
        self.assertEqual(none_res["reason"], "conflicting_duplicates")

    def test_conflicting_duplicate_on_retry_fails_task(self) -> None:
        request = {
            "schema": 1,
            "manifest": {"tasks": [{"task_id": "task-a", "replicas": 1}]},
            "trials": [
                {"task_id": "task-a", "replica": 0, "attempt": 1, "status": "passed"},
                {"task_id": "task-a", "replica": 0, "attempt": 2, "status": "passed"},
                {"task_id": "task-a", "replica": 0, "attempt": 2, "status": "failed"},
            ],
        }
        result = evaluate(request)
        self.assertFalse(result["tasks"][0]["all_passed"])
        self.assertEqual(result["tasks"][0]["conflict_trials"], 1)
        self.assertEqual(result["worst_cases"][0]["conflict_trials"], 1)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "conflicting_duplicates")
        self.assertEqual(
            result["conflicts"],
            [{"task_id": "task-a", "replica": 0, "attempt": 2, "reason": "conflicting_duplicate"}],
        )

    def test_differing_seed_duplicates_are_order_independent_and_identical_bad_seed_dedups(self) -> None:
        base_manifest = {"tasks": [{"task_id": "task-a", "replicas": 1, "seeds": [101]}]}
        forward_req = {
            "schema": 1,
            "manifest": base_manifest,
            "trials": [
                {"task_id": "task-a", "replica": 0, "attempt": 1, "status": "passed", "seed": 101},
                {"task_id": "task-a", "replica": 0, "attempt": 1, "status": "passed", "seed": 999},
            ],
        }
        reversed_req = {
            "schema": 1,
            "manifest": base_manifest,
            "trials": list(reversed(forward_req["trials"])),
        }

        forward = evaluate(forward_req)
        backward = evaluate(reversed_req)

        self.assertEqual(
            json.dumps(forward, sort_keys=True),
            json.dumps(backward, sort_keys=True),
        )
        self.assertEqual(
            forward["conflicts"],
            [
                {"task_id": "task-a", "replica": 0, "attempt": 1, "reason": "conflicting_duplicate"},
                {"task_id": "task-a", "replica": 0, "attempt": 1, "reason": "seed_mismatch"},
            ],
        )

        identical_bad_seed_req = {
            "schema": 1,
            "manifest": base_manifest,
            "trials": [
                {"task_id": "task-a", "replica": 0, "attempt": 1, "status": "passed", "seed": 999},
                {"task_id": "task-a", "replica": 0, "attempt": 1, "status": "passed", "seed": 999},
            ],
        }
        bad_seed_res = evaluate(identical_bad_seed_req)
        self.assertEqual(bad_seed_res["duplicate_identical_count"], 1)
        self.assertEqual(
            bad_seed_res["conflicts"],
            [{"task_id": "task-a", "replica": 0, "attempt": 1, "reason": "seed_mismatch"}],
        )

        # 3+ mixed rows for one key must keep duplicate_identical_count permutation-invariant.
        mixed_a = {
            "schema": 1,
            "manifest": base_manifest,
            "trials": [
                {"task_id": "task-a", "replica": 0, "attempt": 1, "status": "passed", "seed": 101},
                {"task_id": "task-a", "replica": 0, "attempt": 1, "status": "failed", "seed": 101},
                {"task_id": "task-a", "replica": 0, "attempt": 1, "status": "passed", "seed": 101},
            ],
        }
        mixed_b = {
            "schema": 1,
            "manifest": base_manifest,
            "trials": [
                {"task_id": "task-a", "replica": 0, "attempt": 1, "status": "failed", "seed": 101},
                {"task_id": "task-a", "replica": 0, "attempt": 1, "status": "passed", "seed": 101},
                {"task_id": "task-a", "replica": 0, "attempt": 1, "status": "passed", "seed": 101},
            ],
        }
        res_a = evaluate(mixed_a)
        res_b = evaluate(mixed_b)
        self.assertEqual(res_a["duplicate_identical_count"], 1)
        self.assertEqual(json.dumps(res_a, sort_keys=True), json.dumps(res_b, sort_keys=True))

    def test_conflicts_sorted_independent_of_trial_order(self) -> None:
        base = _load_example()
        # Trigger multiple conflicts across tasks, replicas, attempts, and reasons.
        base["trials"][0]["seed"] = 999  # task-a, replica 0, attempt 1, seed_mismatch
        del base["trials"][1]["seed"]  # task-a, replica 1, attempt 1, seed_missing
        base["trials"].append(
            {"task_id": "task-b", "replica": 0, "attempt": 1, "status": "failed", "seed": 201}
        )
        base["trials"].append(
            {"task_id": "task-a", "replica": 0, "attempt": 2, "status": "passed", "seed": 101}
        )
        base["trials"].append(
            {"task_id": "task-a", "replica": 0, "attempt": 2, "status": "failed", "seed": 101}
        )

        forward = evaluate(base)
        reversed_req = copy.deepcopy(base)
        reversed_req["trials"].reverse()
        backward = evaluate(reversed_req)

        self.assertEqual(forward["conflicts"], backward["conflicts"])
        self.assertEqual(
            forward["conflicts"],
            sorted(
                forward["conflicts"],
                key=lambda item: (item["task_id"], item["replica"], item["attempt"], item["reason"]),
            ),
        )

    def test_cli_invalid_json_returns_2_without_leaking_secret(self) -> None:
        secret = "SUPER_SECRET_TOKEN_RELIABILITY_98765"
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_path = Path(tmpdir) / "bad.json"
            bad_path.write_text(f'{{"token": "{secret}", broken', encoding="utf-8")
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                code = main(["reliability", str(bad_path)])
        self.assertEqual(code, 2)
        self.assertNotIn(secret, stderr.getvalue())

    def test_project_independence_renamed_tasks_and_varied_replicas(self) -> None:
        request = {
            "schema": 1,
            "manifest": {
                "tasks": [
                    {"task_id": "checkout-smoke", "replicas": 3},
                    {"task_id": "search-filter", "replicas": 7},
                ]
            },
            "trials": [
                {"task_id": "checkout-smoke", "replica": r, "attempt": 1, "status": "passed"}
                for r in range(3)
            ]
            + [
                {"task_id": "search-filter", "replica": r, "attempt": 1, "status": "passed"}
                for r in range(7)
            ],
        }
        result = evaluate(request)
        self.assertEqual(result["planned_tasks"], 2)
        self.assertEqual(result["planned_trials"], 10)
        self.assertEqual(result["first_pass_count"], 10)
        self.assertAlmostEqual(result["first_pass_rate"], 1.0)
        self.assertEqual(result["all_pass_tasks"], 2)
        self.assertAlmostEqual(result["all_pass_rate"], 1.0)
        self.assertEqual(result["outcome"], "passed")
        self.assertIsNone(result["reason"])

    def test_validation_rejects_bad_inputs(self) -> None:
        # Unknown top-level key
        bad_key = _load_example()
        bad_key["extra"] = 1
        with self.assertRaises(ValueError):
            evaluate(bad_key)

        # bool for int (schema, replicas, attempt, seed)
        bad_schema = _load_example()
        bad_schema["schema"] = True
        with self.assertRaises(ValueError):
            evaluate(bad_schema)

        bad_replicas = _load_example()
        bad_replicas["manifest"]["tasks"][0]["replicas"] = True
        with self.assertRaises(ValueError):
            evaluate(bad_replicas)

        bad_attempt = _load_example()
        bad_attempt["trials"][0]["attempt"] = True
        with self.assertRaises(ValueError):
            evaluate(bad_attempt)

        bad_seed = _load_example()
        bad_seed["trials"][0]["seed"] = False
        with self.assertRaises(ValueError):
            evaluate(bad_seed)

        # Credential literal in task_id (use empty trials so the credential guard itself fires)
        cred_req = {
            "schema": 1,
            "manifest": {"tasks": [{"task_id": "token:synthetic-value", "replicas": 1}]},
            "trials": [],
        }
        with self.assertRaisesRegex(ValueError, "credential-like"):
            evaluate(cred_req)

        # Out-of-range replica
        range_req = _load_example()
        range_req["trials"][0]["replica"] = 5
        with self.assertRaises(ValueError):
            evaluate(range_req)

        # Unknown task ID
        unknown_req = _load_example()
        unknown_req["trials"][0]["task_id"] = "does-not-exist"
        with self.assertRaises(ValueError):
            evaluate(unknown_req)

    def test_offline_determinism_and_no_input_mutation(self) -> None:
        request = _load_example()
        snapshot = copy.deepcopy(request)

        with (
            mock.patch.object(socket, "socket", side_effect=AssertionError("network disallowed")),
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess disallowed")),
        ):
            first = evaluate(request)
            second = evaluate(request)

        self.assertEqual(first, second)
        self.assertEqual(request, snapshot)

    def test_cli_is_deterministic_offline_and_preserves_input_bytes(self) -> None:
        fixture = _load_example()
        repeat(self, "reliability", fixture, evaluate, 1)
        clean = {
            "schema": 1,
            "manifest": {"tasks": [{"task_id": "task-a", "replicas": 2}]},
            "trials": [
                {"task_id": "task-a", "replica": 0, "attempt": 1, "status": "passed"},
                {"task_id": "task-a", "replica": 1, "attempt": 1, "status": "passed"},
            ],
        }
        repeat(self, "reliability", clean, evaluate, 0)


if __name__ == "__main__":
    unittest.main()
