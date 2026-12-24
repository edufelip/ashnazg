"""Tests for N07 retry-debt tracking (scripts.experience.retry_debt)."""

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

from scripts.experience import retry_debt

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_FIXTURE = REPO_ROOT / "examples" / "ci" / "retry-debt.json"


def _make_rich_request(
    *,
    as_of_date: str = "2026-12-24",
    runs: list[dict] | None = None,
    exceptions: list[dict] | None = None,
    window_days: int = 7,
) -> dict:
    return {
        "schema": 1,
        "as_of_date": as_of_date,
        "window_days": window_days,
        "runs": runs if runs is not None else [],
        "exceptions": exceptions if exceptions is not None else [],
    }


def _attempt(
    attempt_id: str,
    case_id: str,
    *,
    replica_index: int = 0,
    attempt_number: int = 1,
    attempt_kind: str = "initial",
    status: str = "passed",
    observation_ref: str = "runs/r1/a1.json",
) -> dict:
    return {
        "attempt_id": attempt_id,
        "case_id": case_id,
        "replica_index": replica_index,
        "attempt_number": attempt_number,
        "attempt_kind": attempt_kind,
        "status": status,
        "observation_ref": observation_ref,
    }


class RetryDebtWorkedExampleTest(unittest.TestCase):
    def test_compact_given_form(self) -> None:
        request = {
            "schema": 1,
            "given": {"test": "T", "attempts": ["failed", "passed"]},
        }
        snapshot = copy.deepcopy(request)
        report = retry_debt.evaluate(request)
        self.assertEqual(request, snapshot)
        self.assertEqual(report["first_result"], "failed")
        self.assertEqual(report["latest_result"], "passed")
        self.assertEqual(report["recoveries"], 1)
        self.assertEqual(report["test_count"], 1)
        self.assertEqual(report["outcome"], "failed")
        self.assertFalse(report["ci_gates_modified"])
        self.assertFalse(report["skip_policies_modified"])
        self.assertEqual(report["live_execution"], "not_performed")

    def test_compact_top_level_form(self) -> None:
        request = {"schema": 1, "test": "T", "attempts": ["failed", "passed"]}
        report = retry_debt.evaluate(request)
        self.assertEqual(report["first_result"], "failed")
        self.assertEqual(report["recoveries"], 1)
        self.assertEqual(report["test_count"], 1)

    def test_compact_green_all_passed(self) -> None:
        request = {"schema": 1, "test": "T", "attempts": ["passed"]}
        report = retry_debt.evaluate(request)
        self.assertEqual(report["first_result"], "passed")
        self.assertEqual(report["recoveries"], 0)
        self.assertEqual(report["unresolved_debt_count"], 0)
        self.assertEqual(report["outcome"], "passed")


class RetryDebtHistoryAndWeeklyViewTest(unittest.TestCase):
    def test_example_fixture_weekly_view(self) -> None:
        request = retry_debt.load_request(EXAMPLE_FIXTURE)
        report = retry_debt.evaluate(request)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["duplicate_imports_ignored"], 2)
        self.assertEqual(report["planned_replicas"], 1)
        self.assertEqual(report["recovered_assertion_failures"], 1)
        self.assertEqual(report["infra_retries"], 1)
        self.assertEqual(report["recoveries"], 2)
        self.assertEqual(report["expired_exception_count"], 1)
        self.assertEqual(report["unresolved_debt_count"], 3)
        self.assertFalse(report["ci_gates_modified"])
        self.assertFalse(report["skip_policies_modified"])
        self.assertEqual(report["live_execution"], "not_performed")

        by_case = {entry["case_id"]: entry for entry in report["weekly_view"]}

        flaky = by_case["checkout.submit"]
        self.assertEqual(flaky["first_result"], "failed")
        self.assertEqual(flaky["latest_result"], "passed")
        self.assertEqual(flaky["recoveries"], 1)
        self.assertEqual(flaky["recovered_assertion_failures"], 1)
        self.assertEqual(flaky["infra_retries"], 0)
        self.assertEqual(flaky["planned_replicas"], 1)
        self.assertFalse(flaky["never_rerun"])
        self.assertEqual(flaky["age_days"], 6)
        self.assertEqual(flaky["exception_status"], "none")
        self.assertEqual(
            flaky["original_observation_ref"],
            "runs/ci-2026-12-18-01/checkout-submit-a1.json",
        )

        never = by_case["settings.export"]
        self.assertEqual(never["first_result"], "failed")
        self.assertTrue(never["never_rerun"])
        self.assertEqual(never["recoveries"], 0)
        self.assertEqual(
            never["original_observation_ref"],
            "runs/ci-2026-12-18-01/settings-export-a1.json",
        )

        expired = by_case["profile.avatar"]
        self.assertEqual(expired["exception_status"], "expired")
        self.assertEqual(expired["owner_alias"], "team-profile")
        self.assertEqual(expired["expires_on"], "2026-12-24")
        self.assertEqual(expired["age_days"], 6)
        self.assertEqual(
            expired["first_observation_ref"],
            "runs/ci-2026-12-18-01/profile-avatar-a1.json",
        )
        self.assertIn(
            "profile.avatar",
            [e["case_id"] for e in report["expired_exceptions"]],
        )
        self.assertIn(
            "profile.avatar",
            [e["case_id"] for e in report["unresolved_debt"]],
        )

    def test_green_consumer_fixture_passes(self) -> None:
        request = _make_rich_request(
            runs=[
                {
                    "run_id": "green-1",
                    "run_date": "2026-12-23",
                    "build_lineage": "main-1",
                    "attempts": [
                        _attempt("a1", "home.load", status="passed"),
                        _attempt(
                            "a2",
                            "home.load",
                            replica_index=1,
                            attempt_kind="planned_replica",
                            status="passed",
                            observation_ref="runs/green-1/a2.json",
                        ),
                    ],
                }
            ]
        )
        report = retry_debt.evaluate(request)
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["unresolved_debt_count"], 0)
        self.assertEqual(report["expired_exception_count"], 0)
        self.assertEqual(report["planned_replicas"], 1)
        self.assertEqual(report["recoveries"], 0)

    def test_retry_never_erases_first_failure(self) -> None:
        request = _make_rich_request(
            runs=[
                {
                    "run_id": "r1",
                    "run_date": "2026-12-20",
                    "build_lineage": "rel-1",
                    "attempts": [
                        _attempt("a1", "pay.card", status="failed"),
                        _attempt(
                            "a2",
                            "pay.card",
                            attempt_number=2,
                            attempt_kind="assertion_retry",
                            status="passed",
                            observation_ref="runs/r1/a2.json",
                        ),
                    ],
                }
            ]
        )
        report = retry_debt.evaluate(request)
        entry = report["weekly_view"][0]
        self.assertEqual(entry["first_result"], "failed")
        self.assertEqual(entry["latest_result"], "passed")
        self.assertEqual(entry["recoveries"], 1)
        self.assertEqual(entry["recovered_assertion_failures"], 1)
        self.assertEqual(entry["recurrence_count"], 1)
        self.assertFalse(entry["never_rerun"])
        self.assertEqual(report["unrecovered_failures"], [])
        self.assertEqual(report["assertion_retries"], 1)
        self.assertEqual(report["run_count"], 1)
        self.assertEqual(report["outcome"], "failed")

    def test_active_exception_is_not_unresolved_but_stays_in_weekly_view(self) -> None:
        request = _make_rich_request(
            as_of_date="2026-12-20",
            runs=[
                {
                    "run_id": "r1",
                    "run_date": "2026-12-19",
                    "build_lineage": "rel-1",
                    "attempts": [_attempt("a1", "pay.card", status="failed")],
                }
            ],
            exceptions=[
                {
                    "case_id": "pay.card",
                    "build_lineage": "rel-1",
                    "owner_alias": "payments-oncall",
                    "acknowledged_date": "2026-12-19",
                    "expires_on": "2026-12-27",
                    "reason": "Known provider sandbox flap",
                }
            ],
        )
        report = retry_debt.evaluate(request)
        self.assertEqual(report["outcome"], "passed")
        self.assertEqual(report["unresolved_debt_count"], 0)
        self.assertEqual(report["expired_exception_count"], 0)
        self.assertEqual(len(report["weekly_view"]), 1)
        self.assertEqual(report["weekly_view"][0]["exception_status"], "active")
        self.assertEqual(report["weekly_view"][0]["owner_alias"], "payments-oncall")
        self.assertEqual(
            report["weekly_view"][0]["exception_reason"], "Known provider sandbox flap"
        )

    def test_duplicate_import_deduped_and_conflicting_raises(self) -> None:
        attempt_pair = [
            _attempt("a1", "nav.open", status="failed"),
            _attempt(
                "a2",
                "nav.open",
                attempt_number=2,
                attempt_kind="assertion_retry",
                status="passed",
                observation_ref="runs/r1/a2.json",
            ),
        ]
        run = {
            "run_id": "r1",
            "run_date": "2026-12-20",
            "build_lineage": "rel-1",
            "attempts": attempt_pair,
        }
        dup_request = _make_rich_request(runs=[run, copy.deepcopy(run)])
        report = retry_debt.evaluate(dup_request)
        self.assertEqual(report["duplicate_imports_ignored"], 2)
        self.assertEqual(report["recoveries"], 1)
        self.assertEqual(report["weekly_view"][0]["recurrence_count"], 1)

        conflicting_run = copy.deepcopy(run)
        conflicting_run["attempts"][1]["status"] = "failed"
        with self.assertRaises(ValueError):
            retry_debt.evaluate(_make_rich_request(runs=[run, conflicting_run]))

    def test_missing_run_is_not_recovery(self) -> None:
        request = _make_rich_request(
            runs=[
                {
                    "run_id": "r1",
                    "run_date": "2026-12-18",
                    "build_lineage": "rel-1",
                    "attempts": [_attempt("a1", "sync.pull", status="failed")],
                },
                {
                    "run_id": "r2",
                    "run_date": "2026-12-20",
                    "build_lineage": "rel-1",
                    "attempts": [
                        _attempt(
                            "a2",
                            "sync.pull",
                            status="missing",
                            observation_ref="runs/r2/missing.json",
                        )
                    ],
                },
            ]
        )
        report = retry_debt.evaluate(request)
        entry = report["weekly_view"][0]
        self.assertEqual(entry["recoveries"], 0)
        self.assertTrue(entry["never_rerun"])
        self.assertEqual(len(report["unrecovered_failures"]), 1)

    def test_distinguishes_planned_replica_infra_retry_and_assertion_retry(self) -> None:
        request = _make_rich_request(
            runs=[
                {
                    "run_id": "r1",
                    "run_date": "2026-12-20",
                    "build_lineage": "rel-1",
                    "attempts": [
                        _attempt("a1", "cart.add", status="failed"),
                        _attempt(
                            "a2",
                            "cart.add",
                            attempt_number=2,
                            attempt_kind="infra_retry",
                            status="infra_error",
                            observation_ref="runs/r1/a2.json",
                        ),
                        _attempt(
                            "a3",
                            "cart.add",
                            attempt_number=3,
                            attempt_kind="assertion_retry",
                            status="passed",
                            observation_ref="runs/r1/a3.json",
                        ),
                        _attempt(
                            "b1",
                            "cart.add",
                            replica_index=1,
                            attempt_number=1,
                            attempt_kind="planned_replica",
                            status="passed",
                            observation_ref="runs/r1/b1.json",
                        ),
                    ],
                }
            ]
        )
        report = retry_debt.evaluate(request)
        entry = report["weekly_view"][0]
        self.assertEqual(entry["planned_replicas"], 1)
        self.assertEqual(entry["infra_retries"], 1)
        self.assertEqual(entry["assertion_retries"], 1)
        self.assertEqual(entry["recoveries"], 1)
        self.assertEqual(entry["recovered_assertion_failures"], 1)

    def test_project_independence(self) -> None:
        request = _make_rich_request(
            runs=[
                {
                    "run_id": "custom-run-99",
                    "run_date": "2026-12-21",
                    "build_lineage": "release-2026.12",
                    "attempts": [
                        _attempt(
                            "x1",
                            "checkout.pay",
                            status="error",
                            observation_ref="artifacts/checkout-pay-1.json",
                        ),
                        _attempt(
                            "x2",
                            "checkout.pay",
                            attempt_number=2,
                            attempt_kind="infra_retry",
                            status="passed",
                            observation_ref="artifacts/checkout-pay-2.json",
                        ),
                    ],
                }
            ],
            exceptions=[
                {
                    "case_id": "checkout.pay",
                    "build_lineage": "release-2026.12",
                    "owner_alias": "merchant-core",
                    "acknowledged_date": "2026-12-21",
                    "expires_on": "2026-12-24",
                    "reason": "Waiting on upstream sandbox",
                }
            ],
        )
        report = retry_debt.evaluate(request)
        entry = report["weekly_view"][0]
        self.assertEqual(entry["case_id"], "checkout.pay")
        self.assertEqual(entry["build_lineage"], "release-2026.12")
        self.assertEqual(entry["owner_alias"], "merchant-core")
        self.assertEqual(entry["first_result"], "error")
        self.assertEqual(entry["infra_retries"], 1)
        self.assertEqual(entry["recovered_assertion_failures"], 0)
        self.assertEqual(entry["exception_status"], "expired")


class RetryDebtHiddenDebtTest(unittest.TestCase):
    @staticmethod
    def _run(run_id: str, run_date: str, attempts: list[dict], lineage: str = "rel-1") -> dict:
        return {
            "run_id": run_id,
            "run_date": run_date,
            "build_lineage": lineage,
            "attempts": attempts,
        }

    @staticmethod
    def _exception(**overrides: str) -> dict:
        return {
            "case_id": "pay.card",
            "build_lineage": "rel-1",
            "owner_alias": "payments-oncall",
            "acknowledged_date": "2026-12-01",
            "expires_on": "2026-12-10",
            "reason": "Known provider sandbox flap",
            **overrides,
        }

    def _entry(self, report: dict, case_id: str) -> dict:
        return next(e for e in report["weekly_view"] if e["case_id"] == case_id)

    def test_expired_exception_without_any_run_is_not_omitted(self) -> None:
        report = retry_debt.evaluate(
            _make_rich_request(
                runs=[self._run("r1", "2026-12-20", [_attempt("a1", "other.case")])],
                exceptions=[self._exception()],
            )
        )
        entry = self._entry(report, "pay.card")
        self.assertEqual(entry["first_result"], "missing")
        self.assertEqual(entry["latest_result"], "missing")
        self.assertEqual(entry["exception_status"], "expired")
        self.assertIsNone(entry["original_observation_ref"])
        self.assertEqual(report["expired_exception_count"], 1)
        self.assertEqual(report["unresolved_debt_count"], 1)
        self.assertEqual(report["outcome"], "failed")

    def test_active_exception_without_any_run_stays_visible(self) -> None:
        report = retry_debt.evaluate(
            _make_rich_request(exceptions=[self._exception(expires_on="2027-01-10")])
        )
        self.assertEqual(self._entry(report, "pay.card")["exception_status"], "active")
        self.assertEqual(report["unresolved_debt_count"], 0)
        # Nothing ran at all, so there is nothing to call passed.
        self.assertEqual(report["outcome"], "inconclusive")

    def test_retry_without_its_first_attempt_is_debt_not_a_clean_pass(self) -> None:
        report = retry_debt.evaluate(
            _make_rich_request(
                runs=[
                    self._run(
                        "r1",
                        "2026-12-20",
                        [
                            _attempt(
                                "a2",
                                "pay.card",
                                attempt_number=2,
                                attempt_kind="assertion_retry",
                                status="passed",
                            )
                        ],
                    )
                ]
            )
        )
        entry = self._entry(report, "pay.card")
        self.assertEqual(entry["first_result"], "missing")
        self.assertEqual(entry["missing_attempts"], 1)
        self.assertEqual(entry["assertion_retries"], 1)
        self.assertEqual(entry["recoveries"], 0)
        # The first observation was never imported, but the entry still links the retry.
        self.assertIsNone(entry["first_observation_ref"])
        self.assertEqual(entry["original_observation_ref"], "runs/r1/a1.json")
        self.assertEqual(report["outcome"], "failed")

    def test_gap_in_the_middle_of_the_attempts_is_counted(self) -> None:
        third = _attempt("a3", "pay.card", attempt_number=3, attempt_kind="assertion_retry")
        report = retry_debt.evaluate(
            _make_rich_request(
                runs=[
                    self._run(
                        "r1", "2026-12-20", [_attempt("a1", "pay.card", status="failed"), third]
                    )
                ]
            )
        )
        self.assertEqual(self._entry(report, "pay.card")["missing_attempts"], 1)

    def test_passing_replica_does_not_hide_an_unrecovered_replica(self) -> None:
        report = retry_debt.evaluate(
            _make_rich_request(
                runs=[
                    self._run(
                        "r1",
                        "2026-12-20",
                        [
                            _attempt("a1", "pay.card", status="failed"),
                            _attempt(
                                "a2",
                                "pay.card",
                                attempt_number=2,
                                attempt_kind="assertion_retry",
                                status="failed",
                            ),
                            _attempt(
                                "b1",
                                "pay.card",
                                replica_index=1,
                                attempt_kind="planned_replica",
                                status="passed",
                            ),
                        ],
                    )
                ]
            )
        )
        self.assertEqual(self._entry(report, "pay.card")["latest_result"], "failed")
        self.assertEqual(len(report["unrecovered_failures"]), 1)

    def test_no_executed_evidence_is_inconclusive(self) -> None:
        self.assertEqual(retry_debt.evaluate(_make_rich_request())["outcome"], "inconclusive")
        with self.assertRaises(ValueError):
            retry_debt.evaluate(_make_rich_request(runs=[self._run("r1", "2026-12-20", [])]))

    def test_compact_retry_does_not_erase_a_missing_or_skipped_first_result(self) -> None:
        for first in ("missing", "skipped"):
            with self.subTest(first=first):
                report = retry_debt.evaluate(
                    {"schema": 1, "test": "T", "attempts": [first, "passed"]}
                )
                self.assertEqual(report["first_result"], first)
                self.assertEqual(report["unresolved_debt_count"], 1)
                self.assertEqual(report["outcome"], "failed")

    def test_partial_import_that_drops_a_replica_is_debt(self) -> None:
        def replica(index: int) -> dict:
            return _attempt(
                f"r{index}", "pay.card", replica_index=index, attempt_kind="planned_replica"
            )

        for indexes, missing in (([1], 1), ([0, 2], 1), ([0, 1, 2], 0)):
            with self.subTest(indexes=indexes):
                report = retry_debt.evaluate(
                    _make_rich_request(
                        runs=[self._run("r1", "2026-12-20", [replica(i) for i in indexes])]
                    )
                )
                entry = self._entry(report, "pay.card")
                self.assertEqual(entry["missing_attempts"], missing)
                expected = "missing" if missing else "passed"
                self.assertEqual(entry["first_result"], expected)
                self.assertEqual(entry["latest_result"], expected)
                self.assertEqual(entry["first_observation_ref"] is None, bool(missing))
                self.assertEqual(report["outcome"], "failed" if missing else "passed")

    def test_old_replica_gap_stays_debt_without_changing_the_latest_result(self) -> None:
        gap = _attempt("b1", "pay.card", replica_index=1, attempt_kind="planned_replica")
        report = retry_debt.evaluate(
            _make_rich_request(
                runs=[
                    self._run("r1", "2026-12-01", [gap]),
                    self._run("r2", "2026-12-20", [_attempt("a1", "pay.card")]),
                ]
            )
        )
        entry = self._entry(report, "pay.card")
        self.assertEqual(entry["latest_result"], "passed")
        self.assertEqual(entry["age_days"], 23)
        self.assertEqual(report["unresolved_debt_count"], 1)
        self.assertEqual(report["outcome"], "failed")

    def test_skip_after_a_recovery_does_not_reopen_the_failure(self) -> None:
        report = self._single_execution(
            ("initial", "failed"), ("assertion_retry", "passed"), ("assertion_retry", "skipped")
        )
        self.assertEqual(report["recoveries"], 1)
        self.assertEqual(report["unrecovered_failures"], [])

    def test_original_observation_links_the_worst_first_result_without_a_failure(self) -> None:
        def run(run_id: str, status: str) -> dict:
            attempt = _attempt("a1", "pay.card", status=status, observation_ref=f"runs/{status}.json")
            return self._run(run_id, "2026-12-20", [attempt])

        for names in (("1", "2"), ("2", "1")):
            with self.subTest(names=names):
                runs = [run(names[0], "passed"), run(names[1], "skipped")]
                entry = self._entry(
                    retry_debt.evaluate(_make_rich_request(runs=runs)), "pay.card"
                )
                self.assertEqual(entry["first_result"], "skipped")
                self.assertEqual(entry["original_observation_ref"], "runs/skipped.json")

    def test_same_day_first_result_does_not_depend_on_run_names(self) -> None:
        for failed_id, passed_id in (("8", "9"), ("9", "10")):
            with self.subTest(failed_id=failed_id):
                report = retry_debt.evaluate(
                    _make_rich_request(
                        runs=[
                            self._run(
                                failed_id,
                                "2026-12-20",
                                [
                                    _attempt(
                                        "a1",
                                        "pay.card",
                                        status="failed",
                                        observation_ref="runs/fail.json",
                                    )
                                ],
                            ),
                            self._run(passed_id, "2026-12-20", [_attempt("a1", "pay.card")]),
                        ]
                    )
                )
                entry = self._entry(report, "pay.card")
                self.assertEqual(entry["first_result"], "failed")
                self.assertEqual(entry["first_observation_ref"], "runs/fail.json")

    def _single_execution(self, *steps: tuple[str, str]) -> dict:
        attempts = [
            _attempt(
                f"a{number}", "pay.card", attempt_number=number, attempt_kind=kind, status=status
            )
            for number, (kind, status) in enumerate(steps, start=1)
        ]
        return retry_debt.evaluate(
            _make_rich_request(runs=[self._run("r1", "2026-12-20", attempts)])
        )

    def test_recovered_assertion_follows_the_failure_not_the_retry_label(self) -> None:
        assertion = self._single_execution(
            ("initial", "failed"), ("assertion_retry", "infra_error"), ("infra_retry", "passed")
        )
        self.assertEqual(assertion["recovered_assertion_failures"], 1)
        infrastructure = self._single_execution(
            ("initial", "infra_error"), ("assertion_retry", "passed")
        )
        self.assertEqual(infrastructure["recoveries"], 1)
        self.assertEqual(infrastructure["recovered_assertion_failures"], 0)

    def test_every_recovery_in_one_execution_is_counted(self) -> None:
        for steps, recoveries, assertions in (
            (("infra_error", "passed", "failed", "passed"), 2, 1),
            (("failed", "passed", "failed", "passed"), 2, 2),
            (("failed", "passed", "failed"), 1, 1),
        ):
            with self.subTest(steps=steps):
                kinds = ["initial"] + ["assertion_retry"] * (len(steps) - 1)
                report = self._single_execution(*zip(kinds, steps))
                self.assertEqual(report["recoveries"], recoveries)
                self.assertEqual(report["recovered_assertion_failures"], assertions)
                self.assertEqual(len(report["unrecovered_failures"]), int(steps[-1] == "failed"))
                compact = retry_debt.evaluate({"schema": 1, "test": "T", "attempts": list(steps)})
                self.assertEqual(compact["recoveries"], recoveries)

    def test_repeated_pass_is_a_retry_in_both_forms(self) -> None:
        history = self._single_execution(("initial", "passed"), ("infra_retry", "passed"))
        compact = retry_debt.evaluate(
            {"schema": 1, "test": "T", "attempts": ["passed", "passed"]}
        )
        for report in (history, compact):
            self.assertEqual(report["unresolved_debt_count"], 1)
            self.assertEqual(report["outcome"], "failed")

    def test_retry_that_never_executed_is_not_a_rerun(self) -> None:
        for status in ("missing", "skipped"):
            with self.subTest(status=status):
                report = self._single_execution(
                    ("initial", "failed"), ("assertion_retry", status)
                )
                self.assertTrue(self._entry(report, "pay.card")["never_rerun"])
                self.assertEqual(len(report["unrecovered_failures"]), 1)

    def test_debt_without_a_failure_still_has_an_age(self) -> None:
        def skip(run_id: str, date: str) -> dict:
            return self._run(run_id, date, [_attempt("a1", "pay.card", status="skipped")])

        report = retry_debt.evaluate(
            _make_rich_request(
                runs=[
                    skip("r1", "2026-10-01"),
                    self._run("r2", "2026-11-01", [_attempt("a1", "pay.card")]),
                    skip("r3", "2026-12-14"),
                    skip("r4", "2026-12-20"),
                    self._run("r5", "2026-12-20", [_attempt("a1", "green.case")]),
                ],
                exceptions=[self._exception(case_id="never.ran")],
            )
        )
        self.assertEqual(self._entry(report, "pay.card")["age_days"], 10)
        self.assertEqual(self._entry(report, "never.ran")["age_days"], 23)
        self.assertIsNone(self._entry(report, "green.case")["age_days"])

    def test_age_follows_the_debt_that_is_still_open(self) -> None:
        def orphan(run_id: str, date: str) -> dict:
            attempt = _attempt(
                "a2", "pay.card", attempt_number=2, attempt_kind="assertion_retry"
            )
            return self._run(run_id, date, [attempt])

        def single(run_id: str, date: str, status: str) -> dict:
            return self._run(run_id, date, [_attempt("a1", "pay.card", status=status)])

        def gap(run_id: str, date: str) -> dict:
            attempt = _attempt(
                "b1", "pay.card", replica_index=1, attempt_kind="planned_replica"
            )
            return self._run(run_id, date, [attempt])

        clean = single("r2", "2026-11-10", "passed")
        for name, runs, age in (
            ("retry", [orphan("r1", "2026-11-01"), clean], 53),
            ("later skip", [orphan("r1", "2026-11-01"), clean, single("r3", "2026-12-20", "skipped")], 53),
            ("settled skip", [single("r1", "2026-11-01", "skipped"), clean, orphan("r3", "2026-12-20")], 4),
            ("dropped replica", [clean, gap("r3", "2026-12-20")], 4),
            ("retry, then failure", [orphan("r1", "2026-11-01"), clean, single("r3", "2026-12-20", "failed")], 53),
            ("replica, then failure", [gap("r1", "2026-11-01"), clean, single("r3", "2026-12-20", "failed")], 53),
            ("open skip, then failure", [single("r1", "2026-11-01", "skipped"), single("r3", "2026-12-20", "failed")], 53),
            ("settled skip, then failure", [single("r1", "2026-11-01", "skipped"), clean, single("r3", "2026-12-20", "failed")], 4),
            ("same-day skip", [clean, single("r3", "2026-11-10", "skipped")], 44),
        ):
            with self.subTest(name=name):
                report = retry_debt.evaluate(_make_rich_request(runs=runs))
                self.assertEqual(self._entry(report, "pay.card")["age_days"], age)

    def test_pending_exception_without_runs_has_no_age(self) -> None:
        report = retry_debt.evaluate(
            _make_rich_request(
                exceptions=[
                    self._exception(acknowledged_date="2026-12-30", expires_on="2027-02-01")
                ]
            )
        )
        self.assertIsNone(self._entry(report, "pay.card")["age_days"])
        self.assertEqual(report["outcome"], "failed")

    def test_second_exception_cannot_extend_the_first(self) -> None:
        with self.assertRaises(ValueError):
            retry_debt.evaluate(
                _make_rich_request(
                    exceptions=[self._exception(), self._exception(expires_on="2027-12-10")]
                )
            )

    def test_expired_exception_on_a_clean_case_still_fails(self) -> None:
        report = retry_debt.evaluate(
            _make_rich_request(
                runs=[self._run("r1", "2026-12-20", [_attempt("a1", "pay.card")])],
                exceptions=[self._exception()],
            )
        )
        self.assertEqual(report["unresolved_debt_count"], 0)
        self.assertEqual(report["expired_exception_count"], 1)
        self.assertEqual(report["outcome"], "failed")

    def test_failure_recovers_only_on_a_later_date(self) -> None:
        failed = self._run("r1", "2026-12-19", [_attempt("a1", "pay.card", status="failed")])
        for date, unrecovered in (("2026-12-19", 1), ("2026-12-20", 0)):
            with self.subTest(date=date):
                report = retry_debt.evaluate(
                    _make_rich_request(
                        runs=[failed, self._run("r2", date, [_attempt("a1", "pay.card")])]
                    )
                )
                self.assertEqual(len(report["unrecovered_failures"]), unrecovered)
                self.assertEqual(self._entry(report, "pay.card")["latest_run_date"], date)

    def test_each_retry_kind_alone_is_debt(self) -> None:
        for kind in ("infra_retry", "assertion_retry"):
            with self.subTest(kind=kind):
                report = self._single_execution(("initial", "skipped"), (kind, "passed"))
                self.assertEqual(report["unresolved_debt_count"], 1)

    def test_recovered_failure_is_debt_but_not_unrecovered(self) -> None:
        recovered = [
            _attempt("a1", "pay.card", status="failed"),
            _attempt("a2", "pay.card", attempt_number=2, attempt_kind="assertion_retry"),
        ]
        runs = [
            self._run("r3", "2026-12-20", [_attempt("a1", "pay.card", status="skipped")]),
            self._run("r1", "2026-12-18", recovered[::-1]),
            self._run("r2", "2026-12-19", [_attempt("a1", "pay.card")]),
        ]
        report = retry_debt.evaluate(_make_rich_request(runs=runs))
        self.assertEqual(report["unrecovered_failures"], [])
        self.assertEqual(report["unresolved_debt_count"], 1)
        # Import order carries no meaning, for runs or for attempts.
        ordered = [runs[1], runs[2], runs[0]]
        ordered[0] = {**ordered[0], "attempts": recovered}
        self.assertEqual(report, retry_debt.evaluate(_make_rich_request(runs=ordered)))

    def test_retry_alone_is_debt(self) -> None:
        report = self._single_execution(("initial", "missing"), ("infra_retry", "passed"))
        self.assertEqual(self._entry(report, "pay.card")["recurrence_count"], 0)
        self.assertEqual(report["unresolved_debt_count"], 1)

    def test_one_attempt_cannot_be_imported_under_two_numbers(self) -> None:
        def retry(number: int) -> dict:
            return _attempt(
                "a2", "pay.card", attempt_number=number, attempt_kind="assertion_retry"
            )

        first = _attempt("a1", "pay.card", status="failed")
        with self.assertRaises(ValueError):
            retry_debt.evaluate(
                _make_rich_request(
                    runs=[
                        self._run("r1", "2026-12-20", [first, retry(2)]),
                        self._run("r1", "2026-12-20", [retry(3)]),
                    ]
                )
            )

    def test_failure_that_failed_again_later_was_rerun(self) -> None:
        report = retry_debt.evaluate(
            _make_rich_request(
                runs=[
                    self._run("r1", "2026-12-19", [_attempt("a1", "pay.card", status="failed")]),
                    self._run("r2", "2026-12-20", [_attempt("a1", "pay.card", status="failed")]),
                ]
            )
        )
        entry = self._entry(report, "pay.card")
        self.assertFalse(entry["never_rerun"])
        self.assertEqual(entry["recurrence_count"], 2)
        self.assertEqual(len(report["unrecovered_failures"]), 1)

    def test_same_day_run_means_never_rerun_cannot_be_claimed(self) -> None:
        def run(run_id: str, status: str, **attempt: object) -> dict:
            return self._run(
                run_id, "2026-12-20", [_attempt("a1", "pay.card", status=status, **attempt)]
            )

        failed = run("r1", "failed")
        retry = run("r2", "passed", attempt_number=2, attempt_kind="assertion_retry")
        for name, second, never_rerun in (
            ("failed again", run("r2", "failed"), False),
            ("passed", run("r2", "passed"), False),
            ("retry under its own run", retry, False),
            ("skipped", run("r2", "skipped"), True),
        ):
            with self.subTest(name=name):
                report = retry_debt.evaluate(_make_rich_request(runs=[failed, second]))
                self.assertEqual(self._entry(report, "pay.card")["never_rerun"], never_rerun)
        # Another replica of the same run is not a rerun of the one that failed.
        replica = _attempt("b1", "pay.card", replica_index=1, attempt_kind="planned_replica")
        failed["attempts"].append(replica)
        report = retry_debt.evaluate(_make_rich_request(runs=[failed]))
        self.assertTrue(self._entry(report, "pay.card")["never_rerun"])

    def test_unacknowledged_skip_is_a_coverage_gap(self) -> None:
        report = retry_debt.evaluate(
            _make_rich_request(
                runs=[self._run("r1", "2026-12-20", [_attempt("a1", "pay.card", status="skipped")])]
            )
        )
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["unresolved_debt_count"], 1)
        compact = retry_debt.evaluate({"schema": 1, "test": "T", "attempts": ["skipped"]})
        self.assertEqual(compact["outcome"], "failed")

    def test_first_result_keeps_the_actual_initial_status(self) -> None:
        report = retry_debt.evaluate(
            _make_rich_request(
                runs=[
                    self._run(
                        "r1",
                        "2026-12-18",
                        [_attempt("a1", "pay.card", observation_ref="runs/r1/pass.json")],
                    ),
                    self._run(
                        "r2",
                        "2026-12-20",
                        [
                            _attempt(
                                "a1",
                                "pay.card",
                                status="failed",
                                observation_ref="runs/r2/fail.json",
                            )
                        ],
                    ),
                ]
            )
        )
        entry = self._entry(report, "pay.card")
        self.assertEqual(entry["first_result"], "passed")
        self.assertEqual(entry["first_observation_ref"], "runs/r1/pass.json")
        self.assertEqual(entry["first_failure_result"], "failed")
        self.assertEqual(entry["original_observation_ref"], "runs/r2/fail.json")
        self.assertEqual(entry["age_days"], 4)

    def test_future_evidence_and_inverted_exception_dates_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            retry_debt.evaluate(
                _make_rich_request(
                    runs=[self._run("r1", "2026-12-25", [_attempt("a1", "pay.card")])]
                )
            )
        with self.assertRaises(ValueError):
            retry_debt.evaluate(
                _make_rich_request(
                    exceptions=[
                        self._exception(acknowledged_date="2026-12-20", expires_on="2026-12-10")
                    ]
                )
            )

    def test_exception_acknowledged_in_the_future_does_not_mask_debt(self) -> None:
        report = retry_debt.evaluate(
            _make_rich_request(
                runs=[self._run("r1", "2026-12-20", [_attempt("a1", "pay.card", status="failed")])],
                exceptions=[
                    self._exception(acknowledged_date="2027-01-01", expires_on="2027-02-01")
                ],
            )
        )
        self.assertEqual(self._entry(report, "pay.card")["exception_status"], "pending")
        self.assertEqual(report["unresolved_debt_count"], 1)
        self.assertEqual(report["outcome"], "failed")

    def test_one_run_id_cannot_carry_two_identities(self) -> None:
        first = self._run("r1", "2026-12-18", [_attempt("a1", "pay.card")])
        for second in (
            self._run("r1", "2026-12-20", [_attempt("a1", "cart.add")]),
            self._run("r1", "2026-12-18", [_attempt("a1", "cart.add")], lineage="rel-2"),
        ):
            with self.assertRaises(ValueError):
                retry_debt.evaluate(_make_rich_request(runs=[first, second]))

    def test_window_separates_recent_from_older_failures_without_hiding_either(self) -> None:
        runs = [
            self._run("r1", "2026-12-01", [_attempt("a1", "old.case", status="failed")]),
            self._run("r2", "2026-12-17", [_attempt("a1", "edge.case", status="failed")]),
            self._run("r3", "2026-12-20", [_attempt("a1", "new.case", status="failed")]),
        ]
        report = retry_debt.evaluate(_make_rich_request(runs=runs))
        self.assertEqual(report["window_start"], "2026-12-17")
        self.assertEqual(
            {e["case_id"]: e["failed_in_window"] for e in report["weekly_view"]},
            {"old.case": False, "edge.case": True, "new.case": True},
        )
        self.assertEqual(report["failed_in_window_count"], 2)
        again = [*runs, self._run("r4", "2026-12-21", [_attempt("a1", "old.case", status="failed")])]
        recurred = self._entry(retry_debt.evaluate(_make_rich_request(runs=again)), "old.case")
        self.assertEqual(recurred["last_failure_date"], "2026-12-21")
        self.assertTrue(recurred["failed_in_window"])
        self.assertEqual(recurred["age_days"], 23)
        self.assertEqual(report["unresolved_debt_count"], 3)
        for bad in (10**400, 5000):
            with self.assertRaises(ValueError):
                retry_debt.evaluate(_make_rich_request(window_days=bad))


class RetryDebtDeterminismAndSecurityTest(unittest.TestCase):
    def test_determinism_and_no_network_or_subprocess(self) -> None:
        raw_bytes = EXAMPLE_FIXTURE.read_bytes()
        with (
            mock.patch.object(socket, "create_connection", side_effect=AssertionError("network")),
            mock.patch.object(socket, "socket", side_effect=AssertionError("socket")),
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess")),
            mock.patch.object(subprocess, "run", side_effect=AssertionError("subprocess")),
        ):
            with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
                in1 = Path(d1) / "in.json"
                in2 = Path(d2) / "in.json"
                in1.write_bytes(raw_bytes)
                in2.write_bytes(raw_bytes)
                r1 = retry_debt.evaluate(retry_debt.load_request(in1))
                r2 = retry_debt.evaluate(retry_debt.load_request(in2))
                out1 = retry_debt.write_report_atomic(Path(d1) / "out.json", r1)
                out2 = retry_debt.write_report_atomic(Path(d2) / "out.json", r2)
                self.assertEqual(r1, r2)
                self.assertEqual(in1.read_bytes(), raw_bytes)
                self.assertEqual(in2.read_bytes(), raw_bytes)
                self.assertEqual(out1.read_bytes(), out2.read_bytes())
                self.assertEqual(out1.stat().st_mode & 0o777, 0o600)

    def test_validation_rejects_bad_schema_dates_enums_and_unknown_keys(self) -> None:
        with self.assertRaises(ValueError):
            retry_debt.evaluate({"schema": True, "test": "T", "attempts": ["passed"]})
        with self.assertRaises(ValueError):
            retry_debt.evaluate({"schema": 2, "test": "T", "attempts": ["passed"]})
        with self.assertRaises(ValueError):
            retry_debt.evaluate(
                {"schema": 1, "test": "T", "attempts": ["passed"], "extra": 1}
            )
        with self.assertRaises(ValueError):
            retry_debt.evaluate(_make_rich_request(as_of_date="2026-02-30"))
        with self.assertRaises(ValueError):
            retry_debt.evaluate(_make_rich_request(window_days=True))
        with self.assertRaises(ValueError):
            retry_debt.evaluate(
                _make_rich_request(
                    runs=[
                        {
                            "run_id": "r1",
                            "run_date": "2026-12-20",
                            "build_lineage": "b1",
                            "attempts": [_attempt("a1", "c1", status="unknown")],
                        }
                    ]
                )
            )
        with self.assertRaises(ValueError):
            retry_debt.evaluate(
                _make_rich_request(
                    runs=[
                        {
                            "run_id": "r1",
                            "run_date": "2026-12-20",
                            "build_lineage": "b1",
                            "attempts": [_attempt("a1", "c1", attempt_kind="bogus")],
                        }
                    ]
                )
            )

    def test_observation_ref_validation(self) -> None:
        bad_refs = [
            "/abs/path.json",
            "../escape.json",
            "a/../b.json",
            "a\\b.json",
            "https://example.com/a.json",
            "file:a/b.json",
            " lead.json",
            "trail.json ",
            "bad\nline.json",
        ]
        for ref in bad_refs:
            with self.subTest(ref=ref):
                with self.assertRaises(ValueError):
                    retry_debt.evaluate(
                        _make_rich_request(
                            runs=[
                                {
                                    "run_id": "r1",
                                    "run_date": "2026-12-20",
                                    "build_lineage": "b1",
                                    "attempts": [
                                        _attempt("a1", "c1", observation_ref=ref)
                                    ],
                                }
                            ]
                        )
                    )

    def test_secret_rejection_and_ordinary_hyphens_allowed(self) -> None:
        with self.assertRaises(ValueError):
            retry_debt.evaluate(
                {"schema": 1, "test": "T", "attempts": ["passed"], "api_key": "nope"}
            )
        with self.assertRaises(ValueError):
            retry_debt.evaluate(
                {
                    "schema": 1,
                    "test": "ghp_1234567890abcdef",
                    "attempts": ["passed"],
                }
            )
        with self.assertRaises(ValueError):
            retry_debt.evaluate(
                {
                    "schema": 1,
                    "test": "sk-1234567890abcdef",
                    "attempts": ["passed"],
                }
            )
        report = retry_debt.evaluate(
            _make_rich_request(
                runs=[
                    {
                        "run_id": "task-1",
                        "run_date": "2026-12-20",
                        "build_lineage": "disk-full",
                        "attempts": [_attempt("a1", "task-1", status="passed")],
                    }
                ]
            )
        )
        self.assertEqual(report["outcome"], "passed")

    def test_io_security_symlinks_traversal_dir_and_oversized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            real_dir = base / "real"
            real_dir.mkdir()
            good = real_dir / "req.json"
            good.write_text(
                json.dumps({"schema": 1, "test": "T", "attempts": ["passed"]}),
                encoding="utf-8",
            )
            link_file = base / "link.json"
            link_file.symlink_to(good)
            dangling = base / "dangling.json"
            dangling.symlink_to(base / "missing.json")
            link_dir = base / "linkdir"
            link_dir.symlink_to(real_dir)
            big = base / "big.json"
            big.write_bytes(b" " * (1024 * 1024 + 1))

            with self.assertRaises(ValueError):
                retry_debt.load_request(link_file)
            with self.assertRaises(ValueError):
                retry_debt.load_request(dangling)
            with self.assertRaises(ValueError):
                retry_debt.load_request(real_dir)
            with self.assertRaises(ValueError):
                retry_debt.load_request(link_dir / "req.json")
            with self.assertRaises(ValueError):
                retry_debt.load_request(link_dir / ".." / "real" / "req.json")
            with self.assertRaises(ValueError):
                retry_debt.load_request(big)

            with self.assertRaises(ValueError):
                retry_debt.write_report_atomic(link_file, {"ok": True})
            with self.assertRaises(ValueError):
                retry_debt.write_report_atomic(dangling, {"ok": True})
            with self.assertRaises(ValueError):
                retry_debt.write_report_atomic(real_dir, {"ok": True})
            with self.assertRaises(ValueError):
                retry_debt.write_report_atomic(
                    link_dir / ".." / "newdir" / "out.json", {"ok": True}
                )
            self.assertFalse((base / "newdir").exists())

            dup = base / "dup.json"
            dup.write_text('{"schema": 1, "schema": 1}', encoding="utf-8")
            with self.assertRaises(ValueError):
                retry_debt.load_request(dup)

            nan_file = base / "nan.json"
            nan_file.write_text('{"schema": NaN}', encoding="utf-8")
            with self.assertRaises(ValueError):
                retry_debt.load_request(nan_file)


if __name__ == "__main__":
    unittest.main()
