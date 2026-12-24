"""Offline retry-debt tracking and weekly debt view (N07).

Zero import-time side effects. ``evaluate(request)`` is pure in-memory and
never mutates its input or performs filesystem, network, subprocess, or device
I/O. It never modifies skip policies or existing CI gates. Filesystem access
lives exclusively in ``load_request`` and ``write_report_atomic``.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any

from .replay import contains_credential_literal

SCHEMA_VERSION = 1
MAX_WINDOW_DAYS = 3650
_MAX_REQUEST_BYTES = 1024 * 1024

_COMPACT_GIVEN_KEYS = frozenset({"test", "attempts"})
_COMPACT_WRAPPER_KEYS = frozenset({"schema", "given"})
_COMPACT_TOP_KEYS = frozenset({"schema", "test", "attempts"})
_RICH_TOP_KEYS = frozenset({"schema", "as_of_date", "window_days", "runs", "exceptions"})
_RUN_KEYS = frozenset({"run_id", "run_date", "build_lineage", "attempts"})
_ATTEMPT_KEYS = frozenset({
    "attempt_id",
    "case_id",
    "replica_index",
    "attempt_number",
    "attempt_kind",
    "status",
    "observation_ref",
})
_EXCEPTION_KEYS = frozenset({
    "case_id",
    "build_lineage",
    "owner_alias",
    "acknowledged_date",
    "expires_on",
    "reason",
})

_VALID_STATUSES = frozenset({
    "passed",
    "failed",
    "error",
    "infra_error",
    "skipped",
    "missing",
})
_FAILURE_STATUSES = frozenset({"failed", "error", "infra_error"})
# Statuses that leave the case without a real result.
_NOT_EXECUTED_STATUSES = frozenset({"skipped", "missing"})
# Worst first: one failing replica must not hide behind a passing sibling.
_STATUS_SEVERITY = ("failed", "error", "infra_error", "missing", "skipped", "passed")
_VALID_ATTEMPT_KINDS = frozenset({
    "initial",
    "planned_replica",
    "infra_retry",
    "assertion_retry",
})

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")

_SECRET_KEY_SUBSTRINGS = (
    "api_key",
    "apikey",
    "api-key",
    "password",
    "passwd",
    "secret",
    "token",
    "authorization",
    "cookie",
)

_TOKEN_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:ghp_[A-Za-z0-9]{8,}|gho_[A-Za-z0-9]{8,}|ghs_[A-Za-z0-9]{8,}|"
    r"ghu_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,}|sk-[A-Za-z0-9_-]{12,}|"
    r"xox[baprs]-[A-Za-z0-9-]{8,}|AIza[0-9A-Za-z_-]{8,}|AKIA[0-9A-Z]{8,})"
)


def _check_no_secrets(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            key_str = str(key)
            key_text = key_str.casefold()
            if any(part in key_text for part in _SECRET_KEY_SUBSTRINGS):
                raise ValueError("credential-like key is not allowed in retry-debt request")
            if _TOKEN_PREFIX_RE.search(key_str) is not None:
                raise ValueError("credential token prefix is not allowed in retry-debt request")
            if contains_credential_literal(key_str):
                raise ValueError("credential literal is not allowed in retry-debt request")
            _check_no_secrets(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_no_secrets(item)
    elif isinstance(value, str):
        if _TOKEN_PREFIX_RE.search(value) is not None:
            raise ValueError("credential token prefix is not allowed in retry-debt request")
        if contains_credential_literal(value):
            raise ValueError("credential literal is not allowed in retry-debt request")


def _strict_int(value: Any, field: str, *, minimum: int = 0) -> int:
    if type(value) is not int:
        raise ValueError(f"{field} must be an integer")
    if value < minimum:
        raise ValueError(f"{field} must be >= {minimum}")
    return value


def _non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{field} must be a non-empty string without outer whitespace")
    return value


def _parse_date(value: Any, field: str) -> _dt.date:
    text = _non_empty_str(value, field)
    if _DATE_RE.fullmatch(text) is None:
        raise ValueError(f"{field} must be a valid YYYY-MM-DD date")
    try:
        return _dt.date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{field} must be a valid YYYY-MM-DD date") from exc


def _validate_observation_ref(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{field} must be a safe relative path")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{field} must not contain control characters")
    if value.startswith("/"):
        raise ValueError(f"{field} must be a relative path")
    if "\\" in value:
        raise ValueError(f"{field} must not contain backslashes")
    if "://" in value:
        raise ValueError(f"{field} must not contain a URI scheme")
    first_slash = value.find("/")
    colon_pos = value.find(":")
    if colon_pos != -1 and (first_slash == -1 or colon_pos < first_slash):
        raise ValueError(f"{field} must not contain a URI scheme")
    if any(segment == ".." for segment in value.split("/")):
        raise ValueError(f"{field} must not contain '..' traversal segments")
    return value


def _reject_unknown_keys(mapping: dict[str, Any], allowed: frozenset[str], label: str) -> None:
    unknown = set(mapping) - allowed
    if unknown:
        raise ValueError(f"{label} contains unknown keys: {', '.join(sorted(unknown))}")


def _base_flags() -> dict[str, Any]:
    return {
        "ci_gates_modified": False,
        "skip_policies_modified": False,
        "live_execution": "not_performed",
    }


def _recoveries(statuses: list[str]) -> tuple[int, int, bool]:
    """Count recovered failure streaks in attempt order.

    Returns the recoveries, how many of them recovered an assertion failure, and
    whether a failure is still open at the end. The statuses decide, because a
    retry label only describes intent.
    """

    recoveries = 0
    assertion_recoveries = 0
    streak: set[str] = set()
    for status in statuses:
        if status in _FAILURE_STATUSES:
            streak.add(status)
        elif status == "passed" and streak:
            recoveries += 1
            assertion_recoveries += "failed" in streak
            streak = set()
    return recoveries, assertion_recoveries, bool(streak)


def _evaluate_compact(test_name: str, raw_attempts: Any) -> dict[str, Any]:
    test_id = _non_empty_str(test_name, "test")
    if not isinstance(raw_attempts, list) or not raw_attempts:
        raise ValueError("attempts must be a non-empty list of statuses")
    statuses: list[str] = []
    for index, status in enumerate(raw_attempts):
        if not isinstance(status, str) or status not in _VALID_STATUSES:
            raise ValueError(
                f"attempts[{index}] must be one of {sorted(_VALID_STATUSES)}"
            )
        statuses.append(status)

    first_result = statuses[0]
    latest_result = statuses[-1]
    recoveries, _, _ = _recoveries(statuses)
    # As in the history form, any retry is debt, whatever it retried.
    unresolved_debt_count = 0 if statuses == ["passed"] else 1
    outcome = "passed" if unresolved_debt_count == 0 else "failed"
    return {
        "schema": SCHEMA_VERSION,
        "mode": "compact",
        "outcome": outcome,
        "test": test_id,
        "first_result": first_result,
        "latest_result": latest_result,
        "recoveries": recoveries,
        "test_count": 1,
        "unresolved_debt_count": unresolved_debt_count,
        "expired_exception_count": 0,
        **_base_flags(),
    }


def _parse_attempt(raw: Any, label: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"{label} must be an object")
    _reject_unknown_keys(raw, _ATTEMPT_KEYS, label)
    for req in (
        "attempt_id",
        "case_id",
        "replica_index",
        "attempt_number",
        "attempt_kind",
        "status",
        "observation_ref",
    ):
        if req not in raw:
            raise ValueError(f"{label}.{req} is required")
    attempt_id = _non_empty_str(raw["attempt_id"], f"{label}.attempt_id")
    case_id = _non_empty_str(raw["case_id"], f"{label}.case_id")
    replica_index = _strict_int(raw["replica_index"], f"{label}.replica_index", minimum=0)
    attempt_number = _strict_int(raw["attempt_number"], f"{label}.attempt_number", minimum=1)
    attempt_kind = _non_empty_str(raw["attempt_kind"], f"{label}.attempt_kind")
    if attempt_kind not in _VALID_ATTEMPT_KINDS:
        raise ValueError(
            f"{label}.attempt_kind must be one of {sorted(_VALID_ATTEMPT_KINDS)}"
        )
    status = _non_empty_str(raw["status"], f"{label}.status")
    if status not in _VALID_STATUSES:
        raise ValueError(f"{label}.status must be one of {sorted(_VALID_STATUSES)}")
    observation_ref = _validate_observation_ref(
        raw["observation_ref"], f"{label}.observation_ref"
    )
    if attempt_kind in ("initial", "planned_replica") and attempt_number != 1:
        raise ValueError(
            f"{label}.attempt_number must be 1 for attempt_kind={attempt_kind!r}"
        )
    if attempt_kind in ("infra_retry", "assertion_retry") and attempt_number < 2:
        raise ValueError(
            f"{label}.attempt_number must be >= 2 for attempt_kind={attempt_kind!r}"
        )
    return {
        "attempt_id": attempt_id,
        "case_id": case_id,
        "replica_index": replica_index,
        "attempt_number": attempt_number,
        "attempt_kind": attempt_kind,
        "status": status,
        "observation_ref": observation_ref,
    }


def _parse_exception(raw: Any, index: int) -> dict[str, Any]:
    label = f"exceptions[{index}]"
    if not isinstance(raw, dict):
        raise ValueError(f"{label} must be an object")
    _reject_unknown_keys(raw, _EXCEPTION_KEYS, label)
    for req in (
        "case_id",
        "build_lineage",
        "owner_alias",
        "acknowledged_date",
        "expires_on",
        "reason",
    ):
        if req not in raw:
            raise ValueError(f"{label}.{req} is required")
    case_id = _non_empty_str(raw["case_id"], f"{label}.case_id")
    build_lineage = _non_empty_str(raw["build_lineage"], f"{label}.build_lineage")
    owner_alias = _non_empty_str(raw["owner_alias"], f"{label}.owner_alias")
    acknowledged_date = _parse_date(raw["acknowledged_date"], f"{label}.acknowledged_date")
    expires_on = _parse_date(raw["expires_on"], f"{label}.expires_on")
    if expires_on < acknowledged_date:
        raise ValueError(f"{label}.expires_on must not be before acknowledged_date")
    reason = _non_empty_str(raw["reason"], f"{label}.reason")
    return {
        "case_id": case_id,
        "build_lineage": build_lineage,
        "owner_alias": owner_alias,
        "acknowledged_date": acknowledged_date,
        "expires_on": expires_on,
        "reason": reason,
    }


def _summarize_case(executions: list[list[dict[str, Any]]]) -> dict[str, Any]:
    """Summarize one case and lineage from date-ordered executions.

    Each execution holds the attempts of one run and replica in attempt order.
    Runs carry a date but no time, so only a strictly later date counts as
    "after" another run, and same-day results are reported worst first.
    """

    failures: list[dict[str, Any]] = []
    failing_run_ids: set[str] = set()
    unrecovered_dates: list[_dt.date] = []
    lasting_debt_dates: list[_dt.date] = []
    unexecuted_dates: list[_dt.date] = []
    replicas_by_run: dict[str, set[int]] = {}
    failure_was_retried = False
    recoveries = 0
    recovered_assertion_failures = 0
    infra_retries = 0
    assertion_retries = 0
    planned_replicas = 0
    missing_attempts = 0

    for records in executions:
        first = records[0]
        replicas_by_run.setdefault(first["run_id"], set()).add(first["replica_index"])
        if first["attempt_kind"] == "planned_replica" or first["replica_index"] > 0:
            planned_replicas += 1
        missing_attempts += records[-1]["attempt_number"] - len(records)
        infra_retries += sum(1 for r in records if r["attempt_kind"] == "infra_retry")
        assertion_retries += sum(1 for r in records if r["attempt_kind"] == "assertion_retry")
        if len(records) > 1 or first["attempt_number"] != 1:
            lasting_debt_dates.append(first["run_date"])
        if records[-1]["status"] in _NOT_EXECUTED_STATUSES:
            unexecuted_dates.append(first["run_date"])

        first_position = next(
            (i for i, r in enumerate(records) if r["status"] in _FAILURE_STATUSES), None
        )
        if first_position is None:
            continue
        failing_run_ids.add(first["run_id"])
        failures.append(records[first_position])
        if any(r["status"] not in _NOT_EXECUTED_STATUSES for r in records[first_position + 1:]):
            failure_was_retried = True
        recovered, recovered_assertions, still_open = _recoveries([r["status"] for r in records])
        recoveries += recovered
        recovered_assertion_failures += recovered_assertions
        if still_open:
            unrecovered_dates.append(first["run_date"])

    # Replicas are numbered from 0, so a gap means part of the run was not imported.
    run_dates = {records[0]["run_id"]: records[0]["run_date"] for records in executions}
    replica_gap_dates: set[_dt.date] = set()
    for run_id, replicas in replicas_by_run.items():
        absent = max(replicas) + 1 - len(replicas)
        if absent:
            missing_attempts += absent
            replica_gap_dates.add(run_dates[run_id])
    lasting_debt_dates.extend(replica_gap_dates)

    last_pass_date = max(
        (records[0]["run_date"] for records in executions if records[-1]["status"] == "passed"),
        default=None,
    )
    has_unrecovered_failure = any(
        last_pass_date is None or last_pass_date <= failed for failed in unrecovered_dates
    )
    first_failure = min(
        failures,
        key=lambda r: (r["run_date"], _STATUS_SEVERITY.index(r["status"])),
        default=None,
    )
    # Another run on the same day may have come after the failure, so it rules out "never".
    may_have_rerun = first_failure is not None and any(
        records[0]["run_id"] != first_failure["run_id"]
        and records[0]["run_date"] >= first_failure["run_date"]
        and any(r["status"] not in _NOT_EXECUTED_STATUSES for r in records)
        for records in executions
    )

    latest_result = "missing"
    first_result = "missing"
    first_observation_ref: str | None = None
    if executions:

        def worst(
            candidates: list[tuple[str, str | None]], date: _dt.date
        ) -> tuple[str, str | None]:
            # A replica that was not imported is a missing result for that day.
            if date in replica_gap_dates:
                candidates.append(("missing", None))
            return min(candidates, key=lambda item: _STATUS_SEVERITY.index(item[0]))

        latest_date = executions[-1][0]["run_date"]
        latest_result, _ = worst(
            [(r[-1]["status"], None) for r in executions if r[0]["run_date"] == latest_date],
            latest_date,
        )
        first_date = executions[0][0]["run_date"]
        first_result, first_observation_ref = worst(
            [
                # A retry whose first attempt was not imported cannot stand in for it.
                (r[0]["status"], r[0]["observation_ref"])
                if r[0]["attempt_number"] == 1
                else ("missing", None)
                for r in executions
                if r[0]["run_date"] == first_date
            ],
            first_date,
        )

    # Failures, retries and incomplete imports stay debt, so the oldest one sets the age.
    # Only a skipped or missing case is settled by a later pass.
    open_skips = [d for d in unexecuted_dates if last_pass_date is None or d >= last_pass_date]
    failure_dates = [r["run_date"] for r in failures]
    issue_date = min(failure_dates + lasting_debt_dates + open_skips, default=None)

    # Link the original failure, or else the earliest observation that was imported.
    original_observation_ref = first_observation_ref
    if first_failure is not None:
        original_observation_ref = first_failure["observation_ref"]
    elif first_observation_ref is None and executions:
        original_observation_ref = executions[0][0]["observation_ref"]
    return {
        "original_observation_ref": original_observation_ref,
        "first_observation_ref": first_observation_ref,
        "last_failure_date": max(failure_dates, default=None),
        "issue_date": issue_date,
        "has_unrecovered_failure": has_unrecovered_failure,
        "first_result": first_result,
        "first_failure_result": None if first_failure is None else first_failure["status"],
        "latest_result": latest_result,
        "latest_run_date": (
            executions[-1][0]["run_date"].isoformat() if executions else None
        ),
        "recoveries": recoveries,
        "recovered_assertion_failures": recovered_assertion_failures,
        "infra_retries": infra_retries,
        "assertion_retries": assertion_retries,
        "planned_replicas": planned_replicas,
        "missing_attempts": missing_attempts,
        "never_rerun": (
            first_failure is not None and not failure_was_retried and not may_have_rerun
        ),
        "recurrence_count": len(failing_run_ids),
    }


def _evaluate_history(request: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown_keys(request, _RICH_TOP_KEYS, "retry-debt request")
    if "as_of_date" not in request:
        raise ValueError("as_of_date is required")
    as_of_date = _parse_date(request["as_of_date"], "as_of_date")
    window_days = (
        _strict_int(request["window_days"], "window_days", minimum=1)
        if "window_days" in request
        else 7
    )
    if window_days > MAX_WINDOW_DAYS:
        raise ValueError(f"window_days must be <= {MAX_WINDOW_DAYS}")
    try:
        window_start = as_of_date - _dt.timedelta(days=window_days)
    except OverflowError as exc:
        raise ValueError("window_days reaches before the earliest supported date") from exc
    raw_runs = request.get("runs")
    if not isinstance(raw_runs, list):
        raise ValueError("runs must be a list")
    raw_exceptions = request.get("exceptions", [])
    if not isinstance(raw_exceptions, list):
        raise ValueError("exceptions must be a list")

    exceptions_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for index, raw_exc in enumerate(raw_exceptions):
        exc = _parse_exception(raw_exc, index)
        key = (exc["case_id"], exc["build_lineage"])
        if key in exceptions_by_key:
            raise ValueError(
                f"duplicate exception for ({exc['case_id']}, {exc['build_lineage']})"
            )
        exceptions_by_key[key] = exc

    seen_imports: dict[tuple[str, str, int, int], tuple[Any, ...]] = {}
    deduped_records: list[dict[str, Any]] = []
    run_identities: dict[str, tuple[_dt.date, str]] = {}
    attempt_numbers: dict[tuple[str, str, int, str], int] = {}
    duplicate_imports_ignored = 0

    for run_index, raw_run in enumerate(raw_runs):
        run_label = f"runs[{run_index}]"
        if not isinstance(raw_run, dict):
            raise ValueError(f"{run_label} must be an object")
        _reject_unknown_keys(raw_run, _RUN_KEYS, run_label)
        for req in ("run_id", "run_date", "build_lineage", "attempts"):
            if req not in raw_run:
                raise ValueError(f"{run_label}.{req} is required")
        run_id = _non_empty_str(raw_run["run_id"], f"{run_label}.run_id")
        run_date = _parse_date(raw_run["run_date"], f"{run_label}.run_date")
        if run_date > as_of_date:
            raise ValueError(f"{run_label}.run_date must not be after as_of_date")
        build_lineage = _non_empty_str(
            raw_run["build_lineage"], f"{run_label}.build_lineage"
        )
        raw_attempts = raw_run["attempts"]
        if not isinstance(raw_attempts, list) or not raw_attempts:
            raise ValueError(f"{run_label}.attempts must be a non-empty list")
        if run_identities.setdefault(run_id, (run_date, build_lineage)) != (
            run_date,
            build_lineage,
        ):
            raise ValueError(f"run_id {run_id} has conflicting dates or build lineages")
        for att_index, raw_att in enumerate(raw_attempts):
            att = _parse_attempt(raw_att, f"{run_label}.attempts[{att_index}]")
            import_key = (
                run_id,
                att["case_id"],
                att["replica_index"],
                att["attempt_number"],
            )
            signature = (
                run_date.isoformat(),
                build_lineage,
                att["attempt_id"],
                att["attempt_kind"],
                att["status"],
                att["observation_ref"],
            )
            if import_key in seen_imports:
                if seen_imports[import_key] != signature:
                    raise ValueError(
                        "conflicting duplicate import for "
                        f"({run_id}, {att['case_id']}, r{att['replica_index']}, a{att['attempt_number']})"
                    )
                duplicate_imports_ignored += 1
                continue
            seen_imports[import_key] = signature
            attempt_key = (run_id, att["case_id"], att["replica_index"], att["attempt_id"])
            if attempt_numbers.setdefault(attempt_key, att["attempt_number"]) != att["attempt_number"]:
                raise ValueError(
                    f"attempt_id {att['attempt_id']} in run {run_id} has several attempt numbers"
                )
            deduped_records.append({
                "run_id": run_id,
                "run_date": run_date,
                "build_lineage": build_lineage,
                **att,
            })

    # Group into planned executions: (case_id, build_lineage, run_id, replica_index)
    executions_by_case: dict[tuple[str, str], dict[tuple[str, int], list[dict[str, Any]]]] = {}
    for rec in deduped_records:
        case_key = (rec["case_id"], rec["build_lineage"])
        exec_key = (rec["run_id"], rec["replica_index"])
        executions_by_case.setdefault(case_key, {}).setdefault(exec_key, []).append(rec)

    weekly_view: list[dict[str, Any]] = []
    unresolved_debt: list[dict[str, Any]] = []
    unrecovered_failures: list[dict[str, Any]] = []
    expired_exceptions: list[dict[str, Any]] = []

    total_recoveries = 0
    total_recovered_assertion = 0
    total_infra_retries = 0
    total_assertion_retries = 0
    total_planned_replicas = 0

    # An exception with no matching run still names a case nobody has executed.
    for case_key in sorted(set(executions_by_case) | set(exceptions_by_key)):
        case_id, build_lineage = case_key
        executions = sorted(
            (
                sorted(records, key=lambda r: r["attempt_number"])
                for records in executions_by_case.get(case_key, {}).values()
            ),
            key=lambda records: (
                records[0]["run_date"],
                records[0]["run_id"],
                records[0]["replica_index"],
            ),
        )
        summary = _summarize_case(executions)
        has_unrecovered_failure = summary.pop("has_unrecovered_failure")
        latest_result = summary["latest_result"]
        recurrence_count = summary["recurrence_count"]

        exc = exceptions_by_key.get(case_key)
        if exc is None:
            exception_status = "none"
        elif exc["expires_on"] <= as_of_date:
            exception_status = "expired"
        elif exc["acknowledged_date"] > as_of_date:
            exception_status = "pending"
        else:
            exception_status = "active"

        has_debt = (
            recurrence_count > 0
            or summary["infra_retries"] > 0
            or summary["assertion_retries"] > 0
            or summary["missing_attempts"] > 0
            or latest_result in _NOT_EXECUTED_STATUSES
        )
        last_failure_date = summary.pop("last_failure_date")
        issue_date = summary.pop("issue_date")
        if exc is not None and not executions and exception_status != "pending":
            issue_date = exc["acknowledged_date"]
        entry = {
            "case_id": case_id,
            "build_lineage": build_lineage,
            **summary,
            "age_days": (as_of_date - issue_date).days if has_debt and issue_date else None,
            "last_failure_date": (
                None if last_failure_date is None else last_failure_date.isoformat()
            ),
            "failed_in_window": (
                last_failure_date is not None and last_failure_date >= window_start
            ),
            "owner_alias": None if exc is None else exc["owner_alias"],
            "exception_status": exception_status,
            "exception_reason": None if exc is None else exc["reason"],
            "expires_on": None if exc is None else exc["expires_on"].isoformat(),
        }
        weekly_view.append(entry)

        total_recoveries += summary["recoveries"]
        total_recovered_assertion += summary["recovered_assertion_failures"]
        total_infra_retries += summary["infra_retries"]
        total_assertion_retries += summary["assertion_retries"]
        total_planned_replicas += summary["planned_replicas"]

        if exception_status == "expired":
            expired_exceptions.append(entry)
        if has_unrecovered_failure:
            unrecovered_failures.append(entry)
        if has_debt and exception_status != "active":
            unresolved_debt.append(entry)

    if unresolved_debt or expired_exceptions:
        outcome = "failed"
    elif not run_identities:
        # Active exceptions, or nothing at all: no run supports a passing result.
        outcome = "inconclusive"
    else:
        outcome = "passed"
    return {
        "schema": SCHEMA_VERSION,
        "mode": "history",
        "as_of_date": as_of_date.isoformat(),
        "window_days": window_days,
        "window_start": window_start.isoformat(),
        "failed_in_window_count": sum(1 for e in weekly_view if e["failed_in_window"]),
        "outcome": outcome,
        "test_count": len(weekly_view),
        "run_count": len(run_identities),
        "duplicate_imports_ignored": duplicate_imports_ignored,
        "recoveries": total_recoveries,
        "recovered_assertion_failures": total_recovered_assertion,
        "infra_retries": total_infra_retries,
        "assertion_retries": total_assertion_retries,
        "planned_replicas": total_planned_replicas,
        "unresolved_debt_count": len(unresolved_debt),
        "expired_exception_count": len(expired_exceptions),
        "weekly_view": weekly_view,
        "unresolved_debt": unresolved_debt,
        "unrecovered_failures": unrecovered_failures,
        "expired_exceptions": expired_exceptions,
        **_base_flags(),
    }


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate retry debt and weekly view purely in memory."""

    if not isinstance(request, dict):
        raise ValueError("retry-debt request must be an object")
    _check_no_secrets(request)

    schema = request.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ValueError("retry-debt request requires integer schema 1")

    keys = set(request)
    if "given" in keys:
        _reject_unknown_keys(request, _COMPACT_WRAPPER_KEYS, "retry-debt request")
        given = request["given"]
        if not isinstance(given, dict):
            raise ValueError("given must be an object")
        _reject_unknown_keys(given, _COMPACT_GIVEN_KEYS, "given")
        if "test" not in given or "attempts" not in given:
            raise ValueError("given requires test and attempts")
        return _evaluate_compact(given["test"], given["attempts"])

    if "test" in keys or "attempts" in keys:
        _reject_unknown_keys(request, _COMPACT_TOP_KEYS, "retry-debt request")
        if "test" not in request or "attempts" not in request:
            raise ValueError("compact retry-debt request requires test and attempts")
        return _evaluate_compact(request["test"], request["attempts"])

    return _evaluate_history(request)


def _check_no_symlink_ancestors(path: Path) -> None:
    raw = Path(path) if path.is_absolute() else Path(os.getcwd()) / path
    parts = raw.parts
    if not parts:
        return
    current = Path(parts[0])
    for part in parts[1:-1]:
        if part == ".":
            continue
        if part == "..":
            current = current.parent
            continue
        current = current / part
        if current.is_symlink():
            raise ValueError("path parent must not be a symlink")


def load_request(path: str | Path) -> dict[str, Any]:
    """Load a retry-debt request JSON file safely (no symlinks, <= 1 MiB)."""

    source = Path(path)
    _check_no_symlink_ancestors(source)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(source, flags)
    except OSError as exc:
        raise ValueError(
            f"cannot open retry-debt request without following symlinks: {source}"
        ) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("retry-debt request must be a regular file")
        if st.st_size > _MAX_REQUEST_BYTES:
            raise ValueError("retry-debt request exceeds 1 MiB size limit")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(_MAX_REQUEST_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > _MAX_REQUEST_BYTES:
        raise ValueError("retry-debt request exceeds 1 MiB size limit")

    def reject_constant(value: str) -> Any:
        raise ValueError(f"non-finite JSON value: {value}")

    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        payload = json.loads(
            raw.decode("utf-8"),
            parse_constant=reject_constant,
            object_pairs_hook=reject_duplicates,
        )
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"malformed JSON in retry-debt request: {source}") from exc
    if not isinstance(payload, dict):
        raise ValueError("retry-debt request JSON must be an object")
    return payload


def write_report_atomic(path: str | Path, report: dict[str, Any]) -> Path:
    """Write a retry-debt report JSON atomically with mode 0o600."""

    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    target = Path(path)
    _check_no_symlink_ancestors(target)
    if target.is_symlink():
        raise ValueError("retry-debt report output must not be a symlink")
    if target.exists() and target.is_dir():
        raise ValueError("retry-debt report output must not be a directory")
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    _check_no_symlink_ancestors(target)
    encoded = (
        json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")
    temporary: Path | None = None
    fd_open = False
    fd = -1
    try:
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=parent
        )
        fd_open = True
        temporary = Path(temp_name)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb", closefd=True) as stream:
            fd_open = False
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        temporary = None
        return target
    except BaseException:
        if fd_open and fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
        raise
