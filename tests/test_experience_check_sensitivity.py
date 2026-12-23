from __future__ import annotations

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from scripts.experience.__main__ import main
from scripts.experience.check_sensitivity import evaluate
from tests.fixtures.experience.checks import repeat

REPO_ROOT = Path(__file__).resolve().parent.parent


def _build_assertions(assertion_ids: list[str], failed: set[str] | None = None) -> list[dict[str, str]]:
    failed_set = failed or set()
    return [
        {"id": aid, "status": "failed" if aid in failed_set else "passed"}
        for aid in assertion_ids
    ]


def _build_fixture(
    fault_assertions: dict[str, str],
    *,
    disabled_assertions: set[str] | None = None,
    detected_override: set[str] | None = None,
) -> dict:
    """Synthetic fixture producing a clean control and broken variants per fault."""

    disabled = disabled_assertions or set()
    assertion_ids = list(dict.fromkeys(fault_assertions.values()))
    injections: list[dict] = []
    for fault_id, expected in fault_assertions.items():
        should_catch = (
            fault_id in detected_override
            if detected_override is not None
            else expected not in disabled
        )
        failed = {expected} if should_catch else set()
        injections.append(
            {
                "fault_id": fault_id,
                "fired": True,
                "status": "failed" if failed else "passed",
                "attempt": 1,
                "assertions": _build_assertions(assertion_ids, failed=failed),
            }
        )
    return {
        "schema": 1,
        "assertions": assertion_ids,
        "fault_assertions": dict(fault_assertions),
        "clean_control": {
            "status": "passed",
            "assertions": _build_assertions(assertion_ids),
            "fired_faults": [],
        },
        "injections": injections,
    }


class CheckSensitivityTests(unittest.TestCase):
    def test_worked_example_lists_escaped_fault(self) -> None:
        fault_map = {"a": "chk_a", "b": "chk_b", "c": "chk_c", "d": "chk_d"}
        request = _build_fixture(fault_map, detected_override={"a", "b", "d"})

        result = evaluate(request)

        self.assertEqual(result["escaped"], ["c"])
        self.assertEqual(result["detected"], ["a", "b", "d"])
        self.assertEqual(result["detected_count"], 3)
        self.assertEqual(result["escaped_count"], 1)
        self.assertEqual(result["invalid_count"], 0)
        self.assertEqual(result["inconclusive_count"], 0)
        self.assertEqual(result["fault_count"], 4)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "fault_escaped")
        self.assertEqual(result["live_execution"], "not_performed")

    def test_acceptance_four_faults_and_disabled_assertion(self) -> None:
        fault_map = {
            "dropped_write": "check_durable_write",
            "wrong_owner": "check_owner_scope",
            "duplicate_commit": "check_single_commit",
            "stale_cache": "check_fresh_read",
        }

        all_caught = evaluate(_build_fixture(fault_map))
        self.assertEqual(all_caught["detected_count"], 4)
        self.assertEqual(all_caught["fault_count"], 4)
        self.assertEqual(all_caught["escaped"], [])
        self.assertEqual(all_caught["outcome"], "passed")
        self.assertIsNone(all_caught["reason"])
        self.assertTrue(all_caught["clean_control"]["valid"])
        for row in all_caught["rows"]:
            self.assertEqual(row["classification"], "detected")
            self.assertEqual(row["failed_assertions"], [row["expected_assertion"]])

        disabled_one = evaluate(_build_fixture(fault_map, disabled_assertions={"check_single_commit"}))
        self.assertEqual(disabled_one["escaped"], ["duplicate_commit"])
        self.assertEqual(disabled_one["detected_count"], 3)
        self.assertEqual(disabled_one["fault_count"], 4)
        self.assertEqual(disabled_one["outcome"], "failed")
        self.assertEqual(disabled_one["reason"], "fault_escaped")

    def test_example_fixture_is_valid_and_reports_escape(self) -> None:
        example_path = REPO_ROOT / "examples" / "outcomes" / "check-sensitivity.json"
        request = json.loads(example_path.read_text(encoding="utf-8"))
        result = evaluate(request)

        self.assertEqual(result["fault_count"], 4)
        self.assertEqual(result["detected_count"], 3)
        self.assertEqual(result["escaped"], ["duplicate_commit"])
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "fault_escaped")

    def test_failure_cases_never_count_as_detection(self) -> None:
        fault_map = {"dropped_write": "chk_write", "wrong_owner": "chk_owner"}
        assertions = ["chk_write", "chk_owner"]

        not_fired = {
            "schema": 1,
            "assertions": assertions,
            "fault_assertions": fault_map,
            "clean_control": {
                "status": "passed",
                "assertions": _build_assertions(assertions),
                "fired_faults": [],
            },
            "injections": [
                {
                    "fault_id": "dropped_write",
                    "fired": False,
                    "status": "failed",
                    "assertions": _build_assertions(assertions, failed={"chk_write"}),
                },
                {
                    "fault_id": "wrong_owner",
                    "fired": True,
                    "status": "crashed",
                    "crash_reason": "fixture_startup_crash",
                    "assertions": _build_assertions(assertions, failed={"chk_owner"}),
                },
            ],
        }
        result = evaluate(not_fired)
        self.assertEqual(result["detected_count"], 0)
        self.assertEqual(result["invalid_count"], 2)
        self.assertEqual(result["invalid"], ["dropped_write", "wrong_owner"])
        self.assertEqual(result["rows"][0]["reason"], "fault_not_fired")
        self.assertEqual(result["rows"][1]["reason"], "unrelated_crash")
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "invalid_injection")

        bad_control = _build_fixture(fault_map)
        bad_control["clean_control"]["assertions"][0]["status"] = "failed"
        control_result = evaluate(bad_control)
        self.assertFalse(control_result["clean_control"]["valid"])
        self.assertEqual(control_result["detected_count"], 0)
        self.assertEqual(control_result["invalid_count"], 2)
        self.assertEqual(control_result["outcome"], "inconclusive")
        self.assertEqual(control_result["reason"], "clean_control_failed")
        for row in control_result["rows"]:
            self.assertEqual(row["classification"], "invalid")
            self.assertEqual(row["reason"], "clean_control_failed")

    def test_first_attempt_preserved_and_missing_injection_keeps_denominator(self) -> None:
        fault_map = {"f1": "a1", "f2": "a2"}
        assertions = ["a1", "a2"]
        request = {
            "schema": 1,
            "assertions": assertions,
            "fault_assertions": fault_map,
            "clean_control": {
                "status": "passed",
                "assertions": _build_assertions(assertions),
            },
            "injections": [
                {
                    "fault_id": "f1",
                    "fired": True,
                    "status": "passed",
                    "attempt": 1,
                    "assertions": _build_assertions(assertions),
                },
                {
                    "fault_id": "f1",
                    "fired": True,
                    "status": "failed",
                    "attempt": 2,
                    "assertions": _build_assertions(assertions, failed={"a1"}),
                },
            ],
        }
        result = evaluate(request)
        self.assertEqual(result["fault_count"], 2)
        self.assertEqual(result["escaped"], ["f1"])
        self.assertEqual(result["inconclusive"], ["f2"])
        self.assertEqual(result["rows"][0]["attempt"], 1)
        self.assertEqual(result["rows"][0]["reason"], "fault_escaped")
        self.assertIsNone(result["rows"][1]["attempt"])
        self.assertEqual(result["rows"][1]["reason"], "missing_injection")
        self.assertEqual(result["outcome"], "failed")

    def test_wrong_assertion_failed_counts_as_escaped(self) -> None:
        fault_map = {"f1": "a1", "f2": "a2"}
        assertions = ["a1", "a2"]
        request = {
            "schema": 1,
            "assertions": assertions,
            "fault_assertions": fault_map,
            "clean_control": {
                "status": "passed",
                "assertions": _build_assertions(assertions),
            },
            "injections": [
                {
                    "fault_id": "f1",
                    "fired": True,
                    "status": "failed",
                    "assertions": _build_assertions(assertions, failed={"a2"}),
                },
                {
                    "fault_id": "f2",
                    "fired": True,
                    "status": "failed",
                    "assertions": _build_assertions(assertions, failed={"a2"}),
                },
            ],
        }
        result = evaluate(request)
        self.assertEqual(result["escaped"], ["f1"])
        self.assertEqual(result["rows"][0]["reason"], "wrong_assertion_failed")
        self.assertEqual(result["detected"], ["f2"])

    def test_project_independence_renamed_faults_and_assertions(self) -> None:
        fault_map = {
            "ledger_gap": "assert_balance_sum",
            "tenant_bleed": "assert_tenant_isolation",
            "double_debit": "assert_once_only_debit",
            "old_snapshot": "assert_read_after_write",
        }
        result = evaluate(_build_fixture(fault_map, detected_override={"ledger_gap", "tenant_bleed", "old_snapshot"}))
        self.assertEqual(result["detected"], ["ledger_gap", "old_snapshot", "tenant_bleed"])
        self.assertEqual(result["escaped"], ["double_debit"])
        self.assertEqual(result["fault_count"], 4)

    def test_validation_rejects_bad_inputs(self) -> None:
        base = _build_fixture({"f1": "a1"})

        unknown_key = copy.deepcopy(base)
        unknown_key["extra"] = 1
        with self.assertRaises(ValueError):
            evaluate(unknown_key)

        bool_schema = copy.deepcopy(base)
        bool_schema["schema"] = True
        with self.assertRaises(ValueError):
            evaluate(bool_schema)

        cred_id = copy.deepcopy(base)
        cred_id["assertions"] = ["token:synthetic-value"]
        cred_id["fault_assertions"] = {"f1": cred_id["assertions"][0]}
        cred_id["clean_control"]["assertions"][0]["id"] = cred_id["assertions"][0]
        cred_id["injections"][0]["assertions"][0]["id"] = cred_id["assertions"][0]
        with self.assertRaises(ValueError):
            evaluate(cred_id)

        unknown_fault = copy.deepcopy(base)
        unknown_fault["injections"].append(
            {
                "fault_id": "undeclared_fault",
                "fired": True,
                "status": "failed",
                "assertions": _build_assertions(["a1"], failed={"a1"}),
            }
        )
        with self.assertRaises(ValueError):
            evaluate(unknown_fault)

        unknown_assertion = copy.deepcopy(base)
        unknown_assertion["injections"][0]["assertions"].append({"id": "unknown_chk", "status": "passed"})
        with self.assertRaises(ValueError):
            evaluate(unknown_assertion)

        bool_attempt = copy.deepcopy(base)
        bool_attempt["injections"][0]["attempt"] = True
        with self.assertRaises(ValueError):
            evaluate(bool_attempt)

        # Contradictory injection: status "passed" with failed or inconclusive assertion
        for bad_status in ("failed", "inconclusive"):
            contradictory = copy.deepcopy(base)
            contradictory["injections"][0]["status"] = "passed"
            contradictory["injections"][0]["assertions"][0]["status"] = bad_status
            with self.assertRaises(ValueError):
                evaluate(contradictory)

        # Duplicate (fault_id, attempt)
        duplicate_attempt = copy.deepcopy(base)
        duplicate_attempt["injections"].append(copy.deepcopy(duplicate_attempt["injections"][0]))
        with self.assertRaises(ValueError):
            evaluate(duplicate_attempt)

    def test_non_empty_clean_control_fired_faults_invalidates_run(self) -> None:
        request = _build_fixture({"f1": "a1", "f2": "a2"})
        request["clean_control"]["fired_faults"] = ["f1"]
        result = evaluate(request)

        self.assertIs(result["clean_control"]["valid"], False)
        self.assertEqual(result["clean_control"]["reason"], "fault_fired_in_control")
        self.assertEqual(result["detected_count"], 0)
        self.assertEqual(result["outcome"], "inconclusive")
        self.assertEqual(result["reason"], "clean_control_failed")

    def test_cli_invalid_json_returns_2_without_leaking_secret(self) -> None:
        secret = "SUPER_SECRET_TOKEN_SENSITIVITY_54321"
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_path = Path(tmpdir) / "bad.json"
            bad_path.write_text(f'{{"token": "{secret}", broken', encoding="utf-8")
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                code = main(["check-sensitivity", str(bad_path)])
        self.assertEqual(code, 2)
        self.assertNotIn(secret, stderr.getvalue())

    def test_offline_determinism_and_input_immutability(self) -> None:
        request = _build_fixture({"f1": "a1", "f2": "a2", "f3": "a3"})
        snapshot = copy.deepcopy(request)

        with (
            mock.patch("socket.socket", side_effect=AssertionError("network forbidden")),
            mock.patch("subprocess.Popen", side_effect=AssertionError("subprocess forbidden")),
        ):
            first = json.dumps(evaluate(request), sort_keys=True)
            second = json.dumps(evaluate(request), sort_keys=True)

        self.assertEqual(first, second)
        self.assertEqual(request, snapshot)

    def test_cli_is_deterministic_offline_and_preserves_input_bytes(self) -> None:
        fixture = json.loads((REPO_ROOT / "examples" / "outcomes" / "check-sensitivity.json").read_text(encoding="utf-8"))
        repeat(self, "check-sensitivity", fixture, evaluate, 1)
        passing = _build_fixture({"f1": "a1", "f2": "a2"})
        repeat(self, "check-sensitivity", passing, evaluate, 0)


if __name__ == "__main__":
    unittest.main()
