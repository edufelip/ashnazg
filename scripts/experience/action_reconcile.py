"""Reconcile an uncertain action using a read-only observer (B08).

Zero import-time side effects. ``evaluate(request, observer=...)`` is pure
in-memory, never mutates its input, never dispatches a mutation, and performs
no filesystem, network, subprocess, or device I/O. Filesystem access lives
exclusively in ``load_request`` and ``write_report_atomic``.
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from . import effect_count
from .contracts import identifier
from .replay import contains_credential_literal

SCHEMA_VERSION = 1
_MAX_REQUEST_BYTES = 1024 * 1024
_DEFAULT_MAX_RECORDS = 100

_ACK_STATUSES = {"lost", "timeout", "acked", "unknown"}
_DISPATCH_STATUSES = {"unknown", "acknowledged", "not_attempted"}
_RECEIPT_STATUSES = {"committed", "absent", "pending", "failed", "unknown"}

_COMPACT_KEYS = {
    "schema",
    "operation",
    "ack",
    "confirmed_commits",
    "absence_confirmed",
    "actor",
    "app",
    "case_id",
    "mutation_calls",
    "observer_available",
    "observed_at_ms",
    "expires_at_ms",
}

_RICH_KEYS = {
    "schema",
    "dispatch_record",
    "observer_query",
    "observer_receipts",
}

_DISPATCH_KEYS = {
    "operation_id",
    "persisted_before_attempt",
    "actor",
    "app",
    "case_id",
    "ack_status",
    "dispatch_status",
    "mutation_calls",
    "dispatched_at_ms",
}

_QUERY_KEYS = {
    "max_records",
    "now_ms",
    "max_staleness_ms",
    "expires_at_ms",
    "trusted_observer_id",
    "observer_available",
    "window_complete",
}

_RECEIPT_KEYS = {
    "receipt_id",
    "observer_id",
    "trusted",
    "actor",
    "app",
    "case_id",
    "operation_id",
    "commit_id",
    "effect_id",
    "observed_at_ms",
    "expires_at_ms",
    "ledger_fresh",
    "status",
    "committed",
}

_OBSERVER_RESULT_KEYS = {
    "available",
    "window_complete",
    "truncated",
    "observed_at_ms",
    "expires_at_ms",
    "receipts",
}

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

OBSERVER_ALLOWED_METHODS = frozenset({"lookup_operation"})


@runtime_checkable
class ReadOnlyObserver(Protocol):
    """Read-only observer protocol exposing no write, mutate, tap, or dispatch method."""

    def lookup_operation(
        self,
        actor: str | None,
        app: str | None,
        case_id: str | None,
        operation_id: str,
        *,
        max_records: int,
    ) -> dict[str, Any] | list[dict[str, Any]] | None: ...


def _check_no_secrets(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            key_text = str(key).casefold()
            if any(part in key_text for part in _SECRET_KEY_SUBSTRINGS):
                raise ValueError("credential-like key is not allowed in action-reconcile request")
            _check_no_secrets(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_no_secrets(item)
    elif isinstance(value, str):
        if _TOKEN_PREFIX_RE.search(value) is not None:
            raise ValueError("credential token prefix is not allowed in action-reconcile request")
    if contains_credential_literal(value):
        raise ValueError("credential literal is not allowed in action-reconcile request")


def _strict_bool(value: Any, field: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field} must be a boolean")
    return value


def _strict_int(value: Any, field: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{field} must be an integer >= {minimum}")
    return value


def _optional_finite_number(value: Any, field: str, *, minimum: float = 0.0) -> int | float | None:
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value) or value < minimum:
        raise ValueError(f"{field} must be a finite number >= {minimum}")
    return value


def _safe_id(value: Any, field: str) -> str:
    safe = identifier(value)
    if _TOKEN_PREFIX_RE.search(safe) is not None or contains_credential_literal(safe):
        raise ValueError(f"credential-like identifier in {field}")
    return safe


def _optional_id(value: Any, field: str) -> str | None:
    if value is None:
        return None
    return _safe_id(value, field)


def _reject_unknown_keys(obj: dict[str, Any], allowed: set[str], label: str) -> None:
    unknown = set(obj) - allowed
    if unknown:
        raise ValueError(f"{label} contains unknown keys: {', '.join(sorted(unknown))}")


def _preserve_dispatch(ack_status: str, raw_dispatch_status: Any) -> str:
    if raw_dispatch_status is not None and raw_dispatch_status not in _DISPATCH_STATUSES:
        raise ValueError("dispatch_status must be unknown, acknowledged, or not_attempted")
    if ack_status in {"lost", "timeout", "unknown"}:
        if raw_dispatch_status is not None and raw_dispatch_status != "unknown":
            raise ValueError(
                "dispatch_status must remain unknown when ack_status is lost, timeout, or unknown"
            )
        return "unknown"
    return "acknowledged" if raw_dispatch_status is None else raw_dispatch_status


def _ack_to_reply_status(ack_status: str) -> str:
    if ack_status == "acked":
        return "acknowledged"
    return "lost"


def _map_effect(ec_classification: str) -> str:
    if ec_classification == "zero":
        return "absent"
    if ec_classification in {"once", "duplicate"}:
        return ec_classification
    return "unresolved"


def _build_report(
    *,
    operation_id: str,
    ack_status: str,
    dispatch_status: str,
    effect: str,
    ec_classification: str,
    outcome: str,
    reason: str | None,
    mutation_calls: int,
    persisted_before_attempt: bool,
    matched_receipt_ids: list[str],
    matched_commit_ids: list[str],
    ignored_receipts: list[dict[str, str]],
    truncated: bool,
    observed_at_ms: int | float | None,
    expires_at_ms: int | float | None,
) -> dict[str, Any]:
    linked_observation = {
        "operation_id": operation_id,
        "dispatch_preserved": dispatch_status,
        "effect": effect,
        "outcome": outcome,
        "reason": reason,
        "matched_commit_ids": list(matched_commit_ids),
        "observed_at_ms": observed_at_ms,
        "expires_at_ms": expires_at_ms,
    }
    return {
        "schema": SCHEMA_VERSION,
        "operation": operation_id,
        "ack": ack_status,
        "dispatch": dispatch_status,
        "effect": effect,
        "effect_count_classification": ec_classification,
        "outcome": outcome,
        "reason": reason,
        "mutation_calls": mutation_calls,
        "reconciliation_mutations": 0,
        "additional_taps": 0,
        "persisted_before_attempt": persisted_before_attempt,
        "matched_receipt_ids": list(matched_receipt_ids),
        "matched_commit_ids": list(matched_commit_ids),
        "ignored_receipts": list(ignored_receipts),
        "truncated": truncated,
        "observed_at_ms": observed_at_ms,
        "expires_at_ms": expires_at_ms,
        "linked_observation": linked_observation,
        "live_execution": "not_performed",
    }


def _evaluate_compact(request: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown_keys(request, _COMPACT_KEYS, "action-reconcile request")
    operation_id = _safe_id(request.get("operation"), "operation")
    ack_status = request.get("ack", "lost")
    if ack_status not in _ACK_STATUSES:
        raise ValueError("ack must be lost, timeout, acked, or unknown")
    dispatch_status = _preserve_dispatch(ack_status, None)
    mutation_calls = _strict_int(request.get("mutation_calls", 1), "mutation_calls", minimum=0)
    observer_available = _strict_bool(
        request.get("observer_available", True), "observer_available"
    )
    observed_at_ms = _optional_finite_number(request.get("observed_at_ms"), "observed_at_ms")
    expires_at_ms = _optional_finite_number(request.get("expires_at_ms"), "expires_at_ms")
    confirmed = request.get("confirmed_commits")
    if confirmed is not None:
        confirmed = _strict_int(confirmed, "confirmed_commits", minimum=0)
    absence_confirmed = _strict_bool(
        request.get("absence_confirmed", False), "absence_confirmed"
    )

    if not observer_available or confirmed is None:
        return _build_report(
            operation_id=operation_id,
            ack_status=ack_status,
            dispatch_status=dispatch_status,
            effect="unresolved",
            ec_classification="unknown",
            outcome="inconclusive",
            reason="observer_unavailable",
            mutation_calls=mutation_calls,
            persisted_before_attempt=True,
            matched_receipt_ids=[],
            matched_commit_ids=[],
            ignored_receipts=[],
            truncated=False,
            observed_at_ms=observed_at_ms,
            expires_at_ms=expires_at_ms,
        )

    if ack_status in {"timeout", "lost", "unknown"} and confirmed == 0 and not absence_confirmed:
        return _build_report(
            operation_id=operation_id,
            ack_status=ack_status,
            dispatch_status=dispatch_status,
            effect="unresolved",
            ec_classification="unknown",
            outcome="inconclusive",
            reason="no_matching_receipt",
            mutation_calls=mutation_calls,
            persisted_before_attempt=True,
            matched_receipt_ids=[],
            matched_commit_ids=[],
            ignored_receipts=[],
            truncated=False,
            observed_at_ms=observed_at_ms,
            expires_at_ms=expires_at_ms,
        )

    commit_ids = [f"commit-{index}" for index in range(1, confirmed + 1)]
    ec = effect_count.evaluate(
        {
            "schema": 1,
            "operation": operation_id,
            "expected_effects": 1,
            "accepted_attempts": mutation_calls,
            "reply_status": _ack_to_reply_status(ack_status),
            "observer_available": True,
            "window_complete": True,
            "events": commit_ids,
        }
    )
    effect = _map_effect(ec["classification"])
    return _build_report(
        operation_id=operation_id,
        ack_status=ack_status,
        dispatch_status=dispatch_status,
        effect=effect,
        ec_classification=ec["classification"],
        outcome=ec["outcome"],
        reason=ec["reason"],
        mutation_calls=mutation_calls,
        persisted_before_attempt=True,
        matched_receipt_ids=[],
        matched_commit_ids=ec["commit_ids"] or [],
        ignored_receipts=[],
        truncated=False,
        observed_at_ms=observed_at_ms,
        expires_at_ms=expires_at_ms,
    )


def _check_receipt(
    raw: Any,
    index: int,
    *,
    operation_id: str,
    actor: str | None,
    app: str | None,
    case_id: str | None,
    dispatched_at_ms: int | float,
    now_ms: int | float | None,
    max_staleness_ms: int | float | None,
    trusted_observer_id: str | None,
) -> tuple[dict[str, Any] | None, dict[str, str] | None]:
    if not isinstance(raw, dict):
        raise ValueError(f"observer_receipts[{index}] must be an object")
    _reject_unknown_keys(raw, _RECEIPT_KEYS, f"observer_receipts[{index}]")

    receipt_id = (
        _safe_id(raw["receipt_id"], f"observer_receipts[{index}].receipt_id")
        if raw.get("receipt_id") is not None
        else f"receipt-{index}"
    )
    observer_id = _optional_id(raw.get("observer_id"), f"observer_receipts[{index}].observer_id")
    trusted = _strict_bool(raw.get("trusted", False), f"observer_receipts[{index}].trusted")
    r_actor = _optional_id(raw.get("actor"), f"observer_receipts[{index}].actor")
    r_app = _optional_id(raw.get("app"), f"observer_receipts[{index}].app")
    r_case_id = _optional_id(raw.get("case_id"), f"observer_receipts[{index}].case_id")
    r_op = _optional_id(raw.get("operation_id"), f"observer_receipts[{index}].operation_id")

    raw_commit_id = raw.get("commit_id")
    raw_effect_id = raw.get("effect_id")
    if raw_commit_id is not None and raw_effect_id is not None and raw_commit_id != raw_effect_id:
        raise ValueError(f"observer_receipts[{index}] has conflicting commit_id and effect_id")
    commit_id = _optional_id(
        raw_commit_id if raw_commit_id is not None else raw_effect_id,
        f"observer_receipts[{index}].commit_id",
    )

    observed_at_ms = _optional_finite_number(
        raw.get("observed_at_ms"), f"observer_receipts[{index}].observed_at_ms"
    )
    expires_at_ms = _optional_finite_number(
        raw.get("expires_at_ms"), f"observer_receipts[{index}].expires_at_ms"
    )
    ledger_fresh = _strict_bool(
        raw.get("ledger_fresh", True), f"observer_receipts[{index}].ledger_fresh"
    )

    raw_status = raw.get("status")
    raw_committed = raw.get("committed")
    if raw_committed is not None:
        _strict_bool(raw_committed, f"observer_receipts[{index}].committed")
    if raw_status is None:
        status = "committed" if (raw_committed is True or (raw_committed is None and commit_id)) else "unknown"
    else:
        if raw_status not in _RECEIPT_STATUSES:
            raise ValueError(f"observer_receipts[{index}].status is invalid")
        if raw_status == "committed" and raw_committed is False:
            raise ValueError(
                f"observer_receipts[{index}] contradicts status='committed' with committed=False"
            )
        if raw_status in {"absent", "failed", "pending"} and raw_committed is True:
            raise ValueError(
                f"observer_receipts[{index}] contradicts status='{raw_status}' with committed=True"
            )
        status = raw_status

    def reject(reason: str) -> tuple[None, dict[str, str]]:
        return None, {"receipt_id": receipt_id, "reason": reason}

    if not trusted:
        return reject("untrusted_observer")
    if trusted_observer_id is not None and observer_id != trusted_observer_id:
        return reject("observer_id_mismatch")
    if r_op != operation_id:
        return reject("operation_id_mismatch")
    if actor != r_actor:
        return reject("actor_mismatch")
    if app != r_app:
        return reject("app_mismatch")
    if case_id != r_case_id:
        return reject("case_id_mismatch")
    if not ledger_fresh:
        return reject("stale_ledger")
    if observed_at_ms is not None and observed_at_ms < dispatched_at_ms:
        return reject("predates_dispatch")
    if now_ms is not None and expires_at_ms is not None and now_ms >= expires_at_ms:
        return reject("receipt_expired")
    if now_ms is not None and observed_at_ms is not None and observed_at_ms > now_ms:
        return reject("future_observation")
    if now_ms is not None and max_staleness_ms is not None and observed_at_ms is None:
        return reject("missing_observed_at")
    if (
        now_ms is not None
        and max_staleness_ms is not None
        and observed_at_ms is not None
        and now_ms - observed_at_ms > max_staleness_ms
    ):
        return reject("stale_ledger")

    return {
        "receipt_id": receipt_id,
        "observer_id": observer_id,
        "actor": r_actor,
        "app": r_app,
        "case_id": r_case_id,
        "operation_id": r_op,
        "commit_id": commit_id,
        "observed_at_ms": observed_at_ms,
        "expires_at_ms": expires_at_ms,
        "status": status,
    }, None


def _evaluate_rich(
    request: dict[str, Any], *, observer: ReadOnlyObserver | None
) -> dict[str, Any]:
    _reject_unknown_keys(request, _RICH_KEYS, "action-reconcile request")
    dispatch_raw = request.get("dispatch_record")
    if not isinstance(dispatch_raw, dict):
        raise ValueError("dispatch_record must be an object")
    _reject_unknown_keys(dispatch_raw, _DISPATCH_KEYS, "dispatch_record")

    operation_id = _safe_id(dispatch_raw.get("operation_id"), "dispatch_record.operation_id")
    persisted = _strict_bool(
        dispatch_raw.get("persisted_before_attempt"), "dispatch_record.persisted_before_attempt"
    )
    actor = _optional_id(dispatch_raw.get("actor"), "dispatch_record.actor")
    app = _optional_id(dispatch_raw.get("app"), "dispatch_record.app")
    case_id = _optional_id(dispatch_raw.get("case_id"), "dispatch_record.case_id")
    ack_status = dispatch_raw.get("ack_status", "lost")
    if ack_status not in _ACK_STATUSES:
        raise ValueError("dispatch_record.ack_status must be lost, timeout, acked, or unknown")
    dispatch_status = _preserve_dispatch(ack_status, dispatch_raw.get("dispatch_status"))
    mutation_calls = _strict_int(
        dispatch_raw.get("mutation_calls", 1), "dispatch_record.mutation_calls", minimum=0
    )
    dispatched_at_ms = _optional_finite_number(
        dispatch_raw.get("dispatched_at_ms", 0), "dispatch_record.dispatched_at_ms"
    )
    assert dispatched_at_ms is not None

    query_raw = request.get("observer_query") or {}
    if not isinstance(query_raw, dict):
        raise ValueError("observer_query must be an object")
    _reject_unknown_keys(query_raw, _QUERY_KEYS, "observer_query")

    max_records = _strict_int(
        query_raw.get("max_records", _DEFAULT_MAX_RECORDS),
        "observer_query.max_records",
        minimum=1,
    )
    now_ms = _optional_finite_number(query_raw.get("now_ms"), "observer_query.now_ms")
    max_staleness_ms = _optional_finite_number(
        query_raw.get("max_staleness_ms"), "observer_query.max_staleness_ms"
    )
    default_expires_at_ms = _optional_finite_number(
        query_raw.get("expires_at_ms"), "observer_query.expires_at_ms"
    )
    trusted_observer_id = _optional_id(
        query_raw.get("trusted_observer_id"), "observer_query.trusted_observer_id"
    )
    observer_available = _strict_bool(
        query_raw.get("observer_available", True), "observer_query.observer_available"
    )
    window_complete = _strict_bool(
        query_raw.get("window_complete", True), "observer_query.window_complete"
    )

    if not persisted:
        return _build_report(
            operation_id=operation_id,
            ack_status=ack_status,
            dispatch_status=dispatch_status,
            effect="unresolved",
            ec_classification="unknown",
            outcome="inconclusive",
            reason="operation_key_not_persisted",
            mutation_calls=mutation_calls,
            persisted_before_attempt=False,
            matched_receipt_ids=[],
            matched_commit_ids=[],
            ignored_receipts=[],
            truncated=False,
            observed_at_ms=now_ms,
            expires_at_ms=default_expires_at_ms,
        )

    if not observer_available:
        return _build_report(
            operation_id=operation_id,
            ack_status=ack_status,
            dispatch_status=dispatch_status,
            effect="unresolved",
            ec_classification="unknown",
            outcome="inconclusive",
            reason="observer_unavailable",
            mutation_calls=mutation_calls,
            persisted_before_attempt=True,
            matched_receipt_ids=[],
            matched_commit_ids=[],
            ignored_receipts=[],
            truncated=False,
            observed_at_ms=now_ms,
            expires_at_ms=default_expires_at_ms,
        )

    raw_receipts: Any = request.get("observer_receipts", [])
    truncated = False
    observed_at_ms: int | float | None = now_ms
    expires_at_ms: int | float | None = default_expires_at_ms

    if observer is not None:
        lookup = getattr(observer, "lookup_operation", None)
        if not callable(lookup):
            raise ValueError("observer must implement callable lookup_operation")
        try:
            # Call ONLY the read-only lookup method on the observer.
            result = lookup(actor, app, case_id, operation_id, max_records=max_records)
        except (OSError, LookupError, RuntimeError):
            return _build_report(
                operation_id=operation_id,
                ack_status=ack_status,
                dispatch_status=dispatch_status,
                effect="unresolved",
                ec_classification="unknown",
                outcome="inconclusive",
                reason="observer_unavailable",
                mutation_calls=mutation_calls,
                persisted_before_attempt=True,
                matched_receipt_ids=[],
                matched_commit_ids=[],
                ignored_receipts=[],
                truncated=False,
                observed_at_ms=observed_at_ms,
                expires_at_ms=expires_at_ms,
            )
        if result is None:
            return _build_report(
                operation_id=operation_id,
                ack_status=ack_status,
                dispatch_status=dispatch_status,
                effect="unresolved",
                ec_classification="unknown",
                outcome="inconclusive",
                reason="observer_unavailable",
                mutation_calls=mutation_calls,
                persisted_before_attempt=True,
                matched_receipt_ids=[],
                matched_commit_ids=[],
                ignored_receipts=[],
                truncated=False,
                observed_at_ms=observed_at_ms,
                expires_at_ms=expires_at_ms,
            )
        if isinstance(result, dict):
            _reject_unknown_keys(result, _OBSERVER_RESULT_KEYS, "observer result")
            _check_no_secrets(result)
            if not _strict_bool(result.get("available", True), "observer.available"):
                return _build_report(
                    operation_id=operation_id,
                    ack_status=ack_status,
                    dispatch_status=dispatch_status,
                    effect="unresolved",
                    ec_classification="unknown",
                    outcome="inconclusive",
                    reason="observer_unavailable",
                    mutation_calls=mutation_calls,
                    persisted_before_attempt=True,
                    matched_receipt_ids=[],
                    matched_commit_ids=[],
                    ignored_receipts=[],
                    truncated=False,
                    observed_at_ms=observed_at_ms,
                    expires_at_ms=expires_at_ms,
                )
            if "window_complete" in result:
                window_complete = window_complete and _strict_bool(
                    result["window_complete"], "observer.window_complete"
                )
            if "truncated" in result:
                truncated = _strict_bool(result["truncated"], "observer.truncated")
            if "observed_at_ms" in result:
                observed_at_ms = _optional_finite_number(
                    result["observed_at_ms"], "observer.observed_at_ms"
                )
            if "expires_at_ms" in result:
                expires_at_ms = _optional_finite_number(
                    result["expires_at_ms"], "observer.expires_at_ms"
                )
            raw_receipts = result.get("receipts", [])
        elif isinstance(result, list):
            _check_no_secrets(result)
            raw_receipts = result
        else:
            raise ValueError("observer.lookup_operation must return a dict, list, or None")

    if not isinstance(raw_receipts, list):
        raise ValueError("observer_receipts must be a list")

    if len(raw_receipts) > max_records:
        truncated = True
        bounded_receipts = raw_receipts[:max_records]
    else:
        bounded_receipts = raw_receipts

    matched: list[dict[str, Any]] = []
    ignored: list[dict[str, str]] = []
    for index, entry in enumerate(bounded_receipts):
        accepted, rejected = _check_receipt(
            entry,
            index,
            operation_id=operation_id,
            actor=actor,
            app=app,
            case_id=case_id,
            dispatched_at_ms=dispatched_at_ms,
            now_ms=now_ms,
            max_staleness_ms=max_staleness_ms,
            trusted_observer_id=trusted_observer_id,
        )
        if accepted is not None:
            matched.append(accepted)
        elif rejected is not None:
            ignored.append(rejected)

    matched_receipt_ids = [item["receipt_id"] for item in matched]
    matched_observed_times = [
        item["observed_at_ms"] for item in matched if item["observed_at_ms"] is not None
    ]
    matched_expiry_times = [
        item["expires_at_ms"] for item in matched if item["expires_at_ms"] is not None
    ]
    if matched_observed_times:
        observed_at_ms = max(matched_observed_times)
    if matched_expiry_times:
        expires_at_ms = min(matched_expiry_times)

    explicit_absent = any(item["status"] == "absent" for item in matched)
    pending_or_unknown = any(item["status"] in {"pending", "unknown"} for item in matched)

    ec_events: list[dict[str, Any]] = []
    for item in matched:
        if item["status"] == "committed" and item["commit_id"] is not None:
            event: dict[str, Any] = {
                "commit_id": item["commit_id"],
                "operation": operation_id,
                "committed": True,
            }
            if actor is not None:
                event["actor"] = actor
            ec_events.append(event)

    effective_complete = window_complete and not truncated and not pending_or_unknown
    ec = effect_count.evaluate(
        {
            "schema": 1,
            "actor": actor,
            "operation": operation_id,
            "expected_effects": 1,
            "accepted_attempts": mutation_calls,
            "reply_status": _ack_to_reply_status(ack_status),
            "observer_available": True,
            "window_complete": effective_complete,
            "events": ec_events,
        }
    )

    effect = _map_effect(ec["classification"])
    outcome = ec["outcome"]
    reason = ec["reason"]

    if effect == "absent" and not explicit_absent:
        # Never convert a timeout, empty list, unrelated receipts, or stale/untrusted
        # receipts into a confirmed absent/failed write without explicit absence evidence.
        effect = "unresolved"
        outcome = "inconclusive"
        if ignored:
            reason = ignored[0]["reason"]
        else:
            reason = "no_matching_receipt"
    elif effect == "unresolved" and truncated:
        reason = "lookup_truncated"
    elif effect == "unresolved" and pending_or_unknown:
        reason = "pending_observation"

    return _build_report(
        operation_id=operation_id,
        ack_status=ack_status,
        dispatch_status=dispatch_status,
        effect=effect,
        ec_classification=ec["classification"],
        outcome=outcome,
        reason=reason,
        mutation_calls=mutation_calls,
        persisted_before_attempt=True,
        matched_receipt_ids=matched_receipt_ids,
        matched_commit_ids=ec["commit_ids"] or [],
        ignored_receipts=ignored,
        truncated=truncated,
        observed_at_ms=observed_at_ms,
        expires_at_ms=expires_at_ms,
    )


def evaluate(
    request: dict[str, Any], *, observer: ReadOnlyObserver | None = None
) -> dict[str, Any]:
    """Reconcile an uncertain action purely in memory without repeating it."""

    if not isinstance(request, dict):
        raise ValueError("action-reconcile request must be an object")
    _check_no_secrets(request)
    if type(request.get("schema")) is not int or request["schema"] != SCHEMA_VERSION:
        raise ValueError("action-reconcile request requires integer schema 1")

    if "dispatch_record" in request:
        return _evaluate_rich(request, observer=observer)
    if "operation" in request:
        return _evaluate_compact(request)
    raise ValueError("action-reconcile request requires dispatch_record or operation")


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
    """Load an action-reconcile request JSON file safely (no symlinks, <= 1 MiB)."""

    source = Path(path)
    _check_no_symlink_ancestors(source)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(source, flags)
    except OSError as exc:
        raise ValueError(
            f"cannot open action-reconcile request without following symlinks: {source}"
        ) from exc
    fd_open = True
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("action-reconcile request must be a regular file")
        if st.st_size > _MAX_REQUEST_BYTES:
            raise ValueError("action-reconcile request exceeds 1 MiB size limit")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(_MAX_REQUEST_BYTES + 1)
    except BaseException:
        if fd_open:
            os.close(fd)
            fd_open = False
        raise
    finally:
        if fd_open:
            os.close(fd)

    if len(raw) > _MAX_REQUEST_BYTES:
        raise ValueError("action-reconcile request exceeds 1 MiB size limit")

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
        raise ValueError(f"malformed JSON in action-reconcile request: {source}") from exc
    if not isinstance(payload, dict):
        raise ValueError("action-reconcile request JSON must be an object")
    return payload


def write_report_atomic(path: str | Path, report: dict[str, Any]) -> Path:
    """Write an action-reconcile report JSON atomically with mode 0o600."""

    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    target = Path(path)
    _check_no_symlink_ancestors(target)
    if target.is_symlink():
        raise ValueError("action-reconcile report output must not be a symlink")
    if target.exists() and target.is_dir():
        raise ValueError("action-reconcile report output must not be a directory")
    target.parent.mkdir(parents=True, exist_ok=True)
    _check_no_symlink_ancestors(target)

    encoded = (
        json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{target.name}.", suffix=".tmp", dir=target.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            if hasattr(os, "fchmod"):
                os.fchmod(stream.fileno(), 0o600)
            else:
                os.chmod(temporary, 0o600)
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        temporary = None
        return target
    except BaseException:
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
        raise
