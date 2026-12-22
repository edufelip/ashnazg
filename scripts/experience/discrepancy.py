"""Shared, pure discrepancy ranking and read-only next-check selection for L01 and C01."""

from __future__ import annotations

import re
from typing import Any, Iterable

from .contracts import identifier
from .replay import contains_credential_literal

TIER_RANK: dict[str, int] = {
    "requirement_failed": 0,
    "assertion_failed": 1,
    "cleanup_failed": 2,
    "missing_proof": 3,
    "visual_change": 4,
}

CLEAN_STATUSES = frozenset({"passed", "verified", "observed", "same"})

_ANSI_CSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ANSI_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ANSI_ESC = re.compile(r"\x1b[@-Z\\-_]")
_CONTROL_OR_BIDI = re.compile(r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def sanitize_terminal_text(value: Any) -> str:
    """Strip ANSI escapes, control bytes and bidi overrides for safe terminal output."""

    text = str(value)
    text = _ANSI_OSC.sub("", text)
    text = _ANSI_CSI.sub("", text)
    text = _ANSI_ESC.sub("", text)
    text = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    text = _CONTROL_OR_BIDI.sub("", text)
    return " ".join(text.split())


def build_candidate(
    step_id: str,
    category: str,
    source: str,
    status: str,
    *,
    step: int | None = None,
    sequence: int = 0,
    expected: Any = None,
    actual: Any = None,
    reason_code: str | None = None,
) -> dict[str, Any]:
    """Create a validated, deterministic candidate for first-discrepancy selection."""

    if category not in TIER_RANK:
        raise ValueError(f"unknown discrepancy category: {category}")
    safe_step_id = identifier(step_id)
    safe_source = identifier(source)
    if contains_credential_literal([safe_step_id, safe_source]):
        raise ValueError("credential-like discrepancy identifier")
    if step is not None and (type(step) is not int or step < 0):
        raise ValueError("step must be a non-negative integer")
    if type(sequence) is not int or sequence < 0:
        raise ValueError("sequence must be a non-negative integer")
    safe_reason = None
    if reason_code is not None:
        safe_reason = identifier(reason_code)
        if contains_credential_literal(safe_reason):
            raise ValueError("credential-like reason code")
    return {
        "step_id": safe_step_id,
        "category": category,
        "source": safe_source,
        "status": status,
        "step": step,
        "sequence": sequence,
        "expected": expected,
        "actual": actual,
        "reason_code": safe_reason,
    }


def select_first_discrepancy(
    candidates: Iterable[dict[str, Any]],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Return the highest-priority earliest discrepancy and the full ranked list.

    Failed required predicates always rank ahead of assertion failures, cleanup
    failures, missing proof and cosmetic visual changes. Within a tier, earlier
    planned steps win, then event sequence, then stable identifier tie-breaks.
    """

    discrepant = [
        dict(item)
        for item in candidates
        if item.get("status") not in CLEAN_STATUSES
    ]

    def sort_key(item: dict[str, Any]) -> tuple[Any, ...]:
        step = item.get("step")
        return (
            TIER_RANK[item["category"]],
            step is None,
            0 if step is None else step,
            item.get("sequence", 0),
            item["step_id"],
            item["source"],
            item.get("reason_code") or "",
        )

    ranked = sorted(discrepant, key=sort_key)
    return (ranked[0] if ranked else None), ranked


def next_check_for(
    first: dict[str, Any] | None,
    *,
    missing: list[str],
    cleanup: str,
    outcome: str,
) -> dict[str, Any]:
    """Map a selected discrepancy to a single read-only diagnostic step."""

    if outcome == "passed" and first is None and not missing and cleanup == "verified":
        return {
            "code": "none",
            "action": "No follow-up check needed; verified evidence passed.",
            "read_only": True,
        }

    reason = first.get("reason_code") if first else None
    category = first.get("category") if first else None
    step_id = first.get("step_id") if first else None

    if reason in {"dropped_write", "persistence_mismatch"}:
        return {
            "code": "inspect_reopened_store",
            "action": f"Inspect reopened fixture storage or service log read-only for {step_id}.",
            "read_only": True,
        }
    if reason in {"forbidden_changes", "missing_changes"}:
        return {
            "code": "inspect_inventory_diff",
            "action": f"Inspect the frozen before/after inventory diff for {step_id} without repeating the action.",
            "read_only": True,
        }
    if category == "requirement_failed":
        return {
            "code": "inspect_requirement_evidence",
            "action": f"Inspect independent outcome evidence for {step_id} without re-running the app.",
            "read_only": True,
        }
    if category == "assertion_failed":
        return {
            "code": "inspect_runner_receipt",
            "action": f"Inspect the recorded assertion and event journal for {step_id} read-only.",
            "read_only": True,
        }
    if category == "cleanup_failed" or cleanup == "failed":
        return {
            "code": "inspect_cleanup_receipt",
            "action": "Inspect the teardown receipt and lease release state before reusing the fixture.",
            "read_only": True,
        }
    if reason in {"missing_cases", "skipped_cases", "empty_selection", "empty_report", "collisions"} or outcome == "incomplete":
        return {
            "code": "compare_plan_against_report",
            "action": "Compare the expected case list against the imported runner report to locate omitted or colliding cases.",
            "read_only": True,
        }
    if reason == "recovered_retry" or outcome == "recovered":
        return {
            "code": "inspect_first_attempt_failure",
            "action": f"Inspect attempt 1 evidence for {step_id} to diagnose why a retry was needed.",
            "read_only": True,
        }
    if reason in {"unavailable", "unverified_source", "wrong_revision", "wrong_resource", "wrong_assignment", "incomplete_read"}:
        return {
            "code": "verify_observer_read_only",
            "action": "Verify read-only observer provenance and watermark alignment without re-dispatching the app action.",
            "read_only": True,
        }
    if cleanup == "unknown":
        return {
            "code": "inspect_teardown_evidence",
            "action": "Check whether a teardown record was produced; do not treat missing cleanup as a verified pass.",
            "read_only": True,
        }
    if missing:
        joined = ", ".join(missing)
        return {
            "code": "collect_missing_proof",
            "action": f"Check why required read-only evidence ({joined}) was omitted from the recording.",
            "read_only": True,
        }
    if category == "visual_change":
        return {
            "code": "inspect_frame_metadata",
            "action": f"Compare recorded frame hashes for {step_id} before opting into pixel inspection.",
            "read_only": True,
        }
    return {
        "code": "inspect_evidence_bundle",
        "action": "Inspect the recorded evidence sidecar and manifest read-only.",
        "read_only": True,
    }
