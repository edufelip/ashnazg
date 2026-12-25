"""Explain a verified or imported run in plain text and stable JSON."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..suite_evidence import belongs, check_manifest, verify
from ..suite_io import MIB, decode, read, sha
from .contracts import RECORD_STATUSES, identifier, is_relative_path, validate_record
from .discrepancy import (
    build_candidate,
    next_check_for,
    sanitize_terminal_text,
    select_first_discrepancy,
)
from .external_results import _FAILED, PARSER_VERSION
from .flight_recorder import redact
from .replay import contains_credential_literal

_REQUEST_KEYS = {
    "schema",
    "identity",
    "case_id",
    "provenance",
    "runner",
    "receipt",
    "outcome_report",
    "imported_results",
    "requirements",
    "events",
    "attachments",
    "cleanup",
    "screenshot",
    "image",
    "missing_artifacts",
    "clock_domain",
    "label",
}
_PROVENANCES = {"native_verified", "imported", "fixture_evidence"}
_TESTS_FAILED = {"detox": {1}, "maestro": {1}, "xctest": {1, 65}}  # Exit codes that only say that a test failed.
_REQUIREMENT_STATUSES = {"passed", "failed", "inconclusive"}
_EVENT_KINDS = {"action", "frame", "assertion", "outcome", "network", "cleanup", "imported"}
_EVENT_STATUSES = {
    "passed",
    "failed",
    "inconclusive",
    "incomplete",
    "recovered",
    "missing",
    "changed",
    "observed",
    "verified",
    "same",
}


def _normalize_cleanup(value: Any) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, str):
        if value in {"verified", "failed", "unknown"}:
            return value
        raise ValueError("cleanup must be verified, failed, unknown, or null")
    if isinstance(value, dict) and "verified" in value and type(value["verified"]) is bool:
        return "verified" if value["verified"] else "failed"
    raise ValueError("invalid cleanup state")


def _extract_outcome_candidates(
    outcome_report: dict[str, Any],
    candidates: list[dict[str, Any]],
    missing: list[str],
    seq_start: int,
) -> tuple[str | None, str | None, int]:
    if not isinstance(outcome_report, dict) or type(outcome_report.get("schema")) is not int or outcome_report["schema"] != 1:
        raise ValueError("invalid outcome_report")
    assignment = outcome_report.get("assignment")
    case_id = None
    if isinstance(assignment, dict) and "case_id" in assignment:
        case_id = identifier(assignment["case_id"])
    runner = outcome_report.get("runner")
    if runner is not None and runner not in RECORD_STATUSES:
        raise ValueError("invalid runner status in outcome_report")

    seq = seq_start
    persistence = outcome_report.get("persistence")
    reason = outcome_report.get("reason")
    if persistence == "failed":
        candidates.append(
            build_candidate(
                "persistence.count",
                "requirement_failed",
                "outcome",
                "failed",
                step=1,
                sequence=seq,
                expected=outcome_report.get("expected_count"),
                actual=outcome_report.get("matching_rows"),
                reason_code="dropped_write",
            )
        )
        seq += 1
    elif persistence == "inconclusive":
        missing.append("observer")
        candidates.append(
            build_candidate(
                "persistence.observer",
                "missing_proof",
                "outcome",
                "inconclusive",
                step=1,
                sequence=seq,
                reason_code=reason if isinstance(reason, str) else "unavailable",
            )
        )
        seq += 1

    changes = outcome_report.get("changes")
    if isinstance(changes, dict):
        ch_outcome = changes.get("outcome")
        if ch_outcome == "failed":
            if changes.get("forbidden"):
                candidates.append(
                    build_candidate(
                        "changes.forbidden",
                        "requirement_failed",
                        "changes",
                        "failed",
                        step=2,
                        sequence=seq,
                        expected=0,
                        actual=len(changes["forbidden"]),
                        reason_code="forbidden_changes",
                    )
                )
                seq += 1
            if changes.get("missing"):
                candidates.append(
                    build_candidate(
                        "changes.missing",
                        "requirement_failed",
                        "changes",
                        "failed",
                        step=2,
                        sequence=seq,
                        expected=len(changes["missing"]),
                        actual=0,
                        reason_code="missing_changes",
                    )
                )
                seq += 1
        elif ch_outcome == "inconclusive":
            missing.append("inventory")
            candidates.append(
                build_candidate(
                    "changes.inventory",
                    "missing_proof",
                    "changes",
                    "inconclusive",
                    step=2,
                    sequence=seq,
                    reason_code="incomplete_read",
                )
            )
            seq += 1

    ui = outcome_report.get("ui")
    if ui == "failed":
        candidates.append(
            build_candidate(
                "ui.assertion",
                "assertion_failed",
                "runner",
                "failed",
                step=1,
                sequence=seq,
                reason_code="ui_assertion_failed",
            )
        )
        seq += 1
    elif ui == "inconclusive":
        missing.append("ui_assertion")
        candidates.append(
            build_candidate(
                "ui.assertion",
                "missing_proof",
                "runner",
                "inconclusive",
                step=1,
                sequence=seq,
                reason_code="missing_ui_assertion",
            )
        )
        seq += 1

    return case_id, runner, seq


def _extract_imported_candidates(
    imported: dict[str, Any],
    candidates: list[dict[str, Any]],
    missing: list[str],
    seq_start: int,
    *,
    only_case: str | None = None,
    only_replica: int | None = None,
) -> tuple[str, str, str, int]:
    if not isinstance(imported, dict) or imported.get("schema_version") != 1 or imported.get("provenance") != "imported":
        raise ValueError("invalid imported_results sidecar")
    origin = imported.get("origin")
    if not isinstance(origin, dict) or not isinstance(origin.get("run_id"), str):
        raise ValueError("imported_results missing origin.run_id")
    run_id = identifier(origin["run_id"])
    cleanup = _normalize_cleanup(imported.get("cleanup"))
    exit_code = imported.get("runner_exit_code")
    if type(exit_code) is not int:
        raise ValueError("imported_results missing integer runner_exit_code")
    runner_status = "passed" if exit_code == 0 else "failed"

    seq = seq_start
    replicas = imported.get("replicas", 1)
    if only_case is not None:
        expected_cases = imported.get("expected_cases", [])
        if only_case not in expected_cases:
            raise ValueError("mixed attempt identity on case_id")
        if only_replica is not None and (type(replicas) is not int or only_replica >= replicas):
            raise ValueError("mixed attempt identity on replica")

    def _matches_scope(row_case: str, row_replica: int) -> bool:
        if only_case is not None and row_case != only_case:
            return False
        if only_replica is not None and row_replica != only_replica:
            return False
        return True

    for row in imported.get("cases", []):
        if not isinstance(row, dict):
            continue
        case_name = identifier(row["case"])
        row_replica = row.get("replica", 0)
        if not _matches_scope(case_name, row_replica):
            continue
        label = case_name if replicas == 1 else f"{case_name}#{row_replica}"
        row_outcome = row.get("outcome")
        if row_outcome == "missing":
            missing.append(label)
            candidates.append(
                build_candidate(
                    label.replace("#", "."),
                    "missing_proof",
                    "imported",
                    "incomplete",
                    sequence=seq,
                    reason_code="missing_cases",
                )
            )
            seq += 1
        elif row_outcome == "failed":
            candidates.append(
                build_candidate(
                    case_name,
                    "assertion_failed",
                    "imported",
                    "failed",
                    sequence=seq,
                    reason_code="imported_case_failed",
                )
            )
            seq += 1
        elif row_outcome == "recovered":
            candidates.append(
                build_candidate(
                    case_name,
                    "missing_proof",
                    "imported",
                    "recovered",
                    sequence=seq,
                    reason_code="recovered_retry",
                )
            )
            seq += 1
        elif row_outcome == "skipped":
            missing.append(label)
            candidates.append(
                build_candidate(
                    case_name,
                    "missing_proof",
                    "imported",
                    "incomplete",
                    sequence=seq,
                    reason_code="skipped_cases",
                )
            )
            seq += 1
        elif row_outcome != "passed":  # Also an expected failure, and any result a later version may add.
            candidates.append(
                build_candidate(
                    case_name,
                    "missing_proof",
                    "imported",
                    "inconclusive",
                    sequence=seq,
                    reason_code="imported_case_expected_failure" if row_outcome == "expected_failure"
                    else "imported_case_inconclusive",
                )
            )
            seq += 1

    if only_case is None:
        # Also include any missing entries if cases list was omitted or partial.
        for missing_case in imported.get("missing", []):
            label = str(missing_case)
            if label not in missing:
                missing.append(label)
                candidates.append(
                    build_candidate(
                        label.replace("#", "."),
                        "missing_proof",
                        "imported",
                        "incomplete",
                        sequence=seq,
                        reason_code="missing_cases",
                    )
                )
                seq += 1

    relevant_collisions = [
        col for col in imported.get("collisions", [])
        if isinstance(col, dict) and _matches_scope(str(col.get("case", "")), col.get("replica", 0))
    ]
    if relevant_collisions:
        candidates.append(
            build_candidate(
                "imported.collisions",
                "missing_proof",
                "imported",
                "incomplete",
                sequence=seq,
                reason_code="collisions",
            )
        )
        seq += 1

    for omission in imported.get("omissions", []):
        # These three name their cases above. Any other gap can hide a result of every case.
        if omission not in {"missing_cases", "skipped_cases", "collisions"}:
            candidates.append(
                build_candidate(
                    f"imported.{omission}",
                    "missing_proof",
                    "imported",
                    "incomplete",
                    sequence=seq,
                    reason_code=omission,
                )
            )
            seq += 1

    # Neither list says which planned case it concerns, so one case alone is not failed by it.
    unplanned = imported.get("unexpected_failures", [])
    if unplanned:
        candidates.append(
            build_candidate(
                "imported.unexpected_failures",
                "assertion_failed" if only_case is None else "missing_proof",
                "imported",
                "failed" if only_case is None else "inconclusive",
                sequence=seq,
                expected=0,
                actual=len(unplanned),
                reason_code="unexpected_failures",
            )
        )
        seq += 1
    rows = [row for row in imported.get("cases", []) if isinstance(row, dict)]
    elsewhere = any(row.get("outcome") != "passed" for row in rows if not _matches_scope(row.get("case"), row.get("replica", 0)))
    for name, unclear in (
            ("unconfirmed", bool(imported.get("unconfirmed"))),
            ("retry_history", imported.get("retry_history") == "unknown"),
            # An older version did not record everything that is checked here.
            ("parser_version", origin.get("parser_version") != PARSER_VERSION),
            ("outcome", imported.get("outcome") != "passed" and cleanup == "verified" and exit_code == 0
             and seq == seq_start and not elsewhere)):
        if unclear:
            candidates.append(
                build_candidate(f"imported.{name}", "missing_proof", "imported", "inconclusive", sequence=seq, reason_code=name)
            )
            seq += 1

    # A runner has one exit code for all tests. Another test that failed explains it, and says nothing about this case.
    # Any other code, such as 137 for a killed process, can hide a result of every case.
    failures = [row for row in rows if row.get("outcome") == "failed"]
    # A case that two tests share has no result of its own. Only a failure that no later attempt repaired counts for it.
    collided = {(col.get("case"), col.get("replica", 0)) for col in imported.get("collisions", []) if isinstance(col, dict)}
    shared: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for row in imported.get("attempts", []):
        if isinstance(row, dict) and type(row.get("attempt")) is int and (row.get("case"), row.get("replica", 0)) in collided:
            shared.setdefault((row.get("case"), row.get("replica", 0), row.get("runner_case_id")), []).append(row)
    for tries in shared.values():
        last = max(row["attempt"] for row in tries)
        failures += [row for row in tries if row["attempt"] == last and row.get("status") in _FAILED]
    if only_case is not None and exit_code in _TESTS_FAILED.get(origin.get("runner"), ()) and (
            unplanned or any(not _matches_scope(row.get("case"), row.get("replica", 0)) for row in failures)):
        exit_code, runner_status = 0, "passed"
    if exit_code != 0 and not any(c["category"] == "assertion_failed" for c in candidates):
        candidates.append(
            build_candidate(
                "runner.exit_code",
                "assertion_failed",
                "imported",
                "failed",
                sequence=seq,
                expected=0,
                actual=exit_code,
                reason_code="nonzero_exit",
            )
        )
        seq += 1

    return run_id, runner_status, cleanup, seq


def event_to_candidate(event: dict[str, Any], default_sequence: int) -> dict[str, Any]:
    """Convert one validated timeline/observation event into a discrepancy candidate."""

    kind = event["kind"]
    status = event["status"]
    step = event.get("step")
    seq = event.get("sequence", default_sequence)
    source = event.get("source", kind)
    step_id = event["step_id"]
    reason = event.get("reason_code")

    if kind == "outcome" and status == "failed":
        category = "requirement_failed"
    elif kind in {"assertion", "imported", "action", "network"} and status == "failed":
        category = "assertion_failed"
    elif kind == "cleanup" and status == "failed":
        category = "cleanup_failed"
    elif kind == "frame" and status == "changed":
        category = "visual_change"
    elif status in {"inconclusive", "incomplete", "missing", "recovered"}:
        category = "missing_proof"
    elif status == "failed":
        category = "assertion_failed"
    else:
        category = "visual_change"

    return build_candidate(
        step_id,
        category,
        source,
        status,
        step=step,
        sequence=seq,
        expected=redact(event.get("expected")),
        actual=redact(event.get("actual")),
        reason_code=reason,
    )


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Produce a deterministic, read-only explanation using the shared discrepancy selector."""

    if not isinstance(request, dict) or request.keys() - _REQUEST_KEYS:
        raise ValueError("invalid explain request")
    if type(request.get("schema")) is not int or request["schema"] != 1:
        raise ValueError("explain request requires schema 1")

    candidates: list[dict[str, Any]] = []
    missing: list[str] = []
    seq = 0

    case_id: str | None = None
    runner: str | None = None
    provenance: str | None = request.get("provenance")
    if provenance is not None and provenance not in _PROVENANCES:
        raise ValueError("unsupported provenance")

    identity = request.get("identity")
    if identity is not None:
        if not isinstance(identity, dict) or "case_id" not in identity:
            raise ValueError("identity must include case_id")
        case_id = identifier(identity["case_id"])

    if "case_id" in request and request["case_id"] is not None:
        explicit_case = identifier(request["case_id"])
        if case_id is not None and explicit_case != case_id:
            raise ValueError("conflicting case_id")
        case_id = explicit_case

    if case_id is not None and contains_credential_literal(case_id):
        raise ValueError("credential-like case_id")

    receipt = request.get("receipt")
    if receipt is not None:
        validate_record(receipt)
        if case_id is not None and receipt["case_id"] != case_id:
            raise ValueError("receipt case_id mismatch")
        case_id = receipt["case_id"]
        runner = receipt["status"]
        provenance = provenance or "native_verified"
        for idx, assertion in enumerate(receipt.get("assertions", []), 1):
            if assertion["status"] == "failed":
                candidates.append(
                    build_candidate(
                        assertion["id"],
                        "assertion_failed",
                        "runner",
                        "failed",
                        step=idx,
                        sequence=seq,
                        reason_code="assertion_failed",
                    )
                )
                seq += 1
            elif assertion["status"] in {"inconclusive", "blocked"}:
                candidates.append(
                    build_candidate(
                        assertion["id"],
                        "missing_proof",
                        "runner",
                        "inconclusive",
                        step=idx,
                        sequence=seq,
                        reason_code="assertion_inconclusive",
                    )
                )
                seq += 1

    outcome_report = request.get("outcome_report")
    if outcome_report is not None:
        assignment = outcome_report.get("assignment") if isinstance(outcome_report, dict) else None
        if receipt is not None:
            if not isinstance(assignment, dict) or not belongs(assignment, receipt):
                raise ValueError("outcome_report assignment does not match receipt")
        if identity is not None and isinstance(assignment, dict):
            for field in ("run_id", "case_id", "replica", "attempt", "generation"):
                if field in identity and (
                    field not in assignment
                    or type(assignment[field]) is not type(identity[field])
                    or assignment[field] != identity[field]
                ):
                    raise ValueError(f"outcome_report identity mismatch on {field}")
        out_case, out_runner, seq = _extract_outcome_candidates(outcome_report, candidates, missing, seq)
        if case_id is not None and out_case is not None and out_case != case_id:
            raise ValueError("outcome_report case_id mismatch")
        if case_id is None:
            case_id = out_case
        if runner is None:
            runner = out_runner
        provenance = provenance or "fixture_evidence"

    imported_results = request.get("imported_results")
    imported_cleanup: str | None = None
    if imported_results is not None:
        imp_id, imp_runner, imported_cleanup, seq = _extract_imported_candidates(
            imported_results, candidates, missing, seq
        )
        if case_id is None:
            case_id = imp_id
        if runner is None:
            runner = imp_runner
        provenance = "imported"

    if "runner" in request and request["runner"] is not None:
        if request["runner"] not in RECORD_STATUSES | {"incomplete"}:
            raise ValueError("invalid runner status")
        runner = request["runner"]

    if runner is None:
        raise ValueError("explain request requires a runner status or evidence source")
    if case_id is None:
        raise ValueError("explain request requires a case_id or evidence identity")
    provenance = provenance or "fixture_evidence"

    if "cleanup" in request and imported_cleanup != "failed":  # Nothing in the request can undo a failed cleanup.
        cleanup = _normalize_cleanup(request["cleanup"])
    elif imported_cleanup is not None:
        cleanup = imported_cleanup
    else:
        cleanup = "unknown"

    if imported_cleanup == "unknown" and cleanup == "verified":  # The import itself still did not pass.
        candidates.append(
            build_candidate("imported.cleanup", "missing_proof", "imported", "inconclusive", sequence=seq, reason_code="cleanup"))
        seq += 1
    if cleanup == "failed":
        candidates.append(
            build_candidate(
                "cleanup.verify",
                "cleanup_failed",
                "cleanup",
                "failed",
                sequence=seq,
                reason_code="cleanup_failed",
            )
        )
        seq += 1

    requirements = request.get("requirements")
    if requirements is not None:
        if not isinstance(requirements, list):
            raise ValueError("requirements must be a list")
        for idx, req in enumerate(requirements, 1):
            if not isinstance(req, dict) or "step_id" not in req or "status" not in req:
                raise ValueError("requirement requires step_id and status")
            status = req["status"]
            if status not in _REQUIREMENT_STATUSES:
                raise ValueError("invalid requirement status")
            step = req.get("step", idx)
            if type(step) is not int or step < 0:
                raise ValueError("requirement step must be a non-negative integer")
            category = "requirement_failed" if status == "failed" else "missing_proof"
            candidates.append(
                build_candidate(
                    req["step_id"],
                    category,
                    req.get("source", "outcome"),
                    status,
                    step=step,
                    sequence=seq,
                    expected=redact(req.get("expected")),
                    actual=redact(req.get("actual")),
                    reason_code=req.get("reason_code"),
                )
            )
            seq += 1

    events = request.get("events")
    if events is not None:
        if not isinstance(events, list):
            raise ValueError("events must be a list")
        for event in events:
            if not isinstance(event, dict) or not {"step_id", "kind", "status"} <= event.keys():
                raise ValueError("event requires step_id, kind, and status")
            if event["kind"] not in _EVENT_KINDS or event["status"] not in _EVENT_STATUSES:
                raise ValueError("invalid event kind or status")
            candidates.append(event_to_candidate(event, seq))
            seq += 1

    if "screenshot" in request:
        shot = request["screenshot"]
        if shot is None or shot == "missing":
            missing.append("screenshot")
            candidates.append(
                build_candidate("screenshot", "missing_proof", "frame", "missing", sequence=seq, reason_code="missing_screenshot")
            )
            seq += 1
        elif shot not in {"present", "withheld"} and not is_relative_path(shot):
            raise ValueError("screenshot must be null, present, withheld, missing, or a relative path")

    if "image" in request:
        img = request["image"]
        if img is None or img == "missing":
            missing.append("image")
            candidates.append(
                build_candidate("image", "missing_proof", "frame", "missing", sequence=seq, reason_code="missing_image")
            )
            seq += 1
        elif img not in {"present", "withheld"} and not is_relative_path(img):
            raise ValueError("image must be null, present, withheld, missing, or a relative path")

    extra_missing = request.get("missing_artifacts")
    if extra_missing is not None:
        if not isinstance(extra_missing, list):
            raise ValueError("missing_artifacts must be a list")
        for item in extra_missing:
            safe_item = identifier(item)
            missing.append(safe_item)
            candidates.append(
                build_candidate(safe_item, "missing_proof", "evidence", "missing", sequence=seq, reason_code="missing_artifact")
            )
            seq += 1

    missing = list(dict.fromkeys(missing))
    first, ranked = select_first_discrepancy(candidates)

    has_hard_failure = any(
        c["category"] in {"requirement_failed", "assertion_failed", "cleanup_failed"}
        for c in ranked
    ) or runner in {"failed", "infrastructure_error", "failed_to_record"}
    if has_hard_failure:
        outcome = "failed"
    elif (imported_results is not None and imported_results.get("coverage") != "complete") or runner == "incomplete":
        outcome = "incomplete"
    elif imported_results is not None and imported_results.get("outcome") == "recovered":
        outcome = "recovered"
    elif (
        (imported_results is not None and imported_results.get("outcome") == "inconclusive")
        or missing
        or cleanup != "verified"
        or any(c["category"] == "missing_proof" for c in ranked)
    ):
        outcome = "inconclusive"
    elif runner == "passed" and cleanup == "verified" and (
            imported_results is None or imported_results.get("outcome") == "passed"):
        outcome = "passed"
    else:
        outcome = "inconclusive"

    next_check = next_check_for(first, missing=missing, cleanup=cleanup, outcome=outcome)
    result: dict[str, Any] = {
        "schema": 1,
        "case_id": case_id,
        "provenance": provenance,
        "runner": runner,
        "outcome": outcome,
        "first_discrepancy": first["step_id"] if first else None,
        "first_discrepancy_detail": first,
        "missing": missing,
        "cleanup": cleanup,
        "next_check": next_check,
        "discrepancies": ranked,
        "live_execution": "not_performed",
    }
    if "label" in request and request["label"] is not None:
        if not isinstance(request["label"], str):
            raise ValueError("label must be a string")
        result["label"] = sanitize_terminal_text(redact(request["label"]))
    return result


def render_text(explanation: dict[str, Any]) -> str:
    """Render an explanation as terminal-safe plain text leading with the business failure."""

    if not isinstance(explanation, dict) or explanation.get("schema") != 1:
        raise ValueError("invalid explanation payload")
    outcome = sanitize_terminal_text(explanation["outcome"])
    first = explanation.get("first_discrepancy")
    detail = explanation.get("first_discrepancy_detail")
    case_id = sanitize_terminal_text(explanation["case_id"])
    runner = sanitize_terminal_text(explanation["runner"])
    cleanup = sanitize_terminal_text(explanation["cleanup"])
    missing = [sanitize_terminal_text(item) for item in explanation.get("missing", [])]
    next_check = explanation.get("next_check", {})

    headline = (
        f"Outcome: {outcome} (first discrepancy: {sanitize_terminal_text(first)})"
        if first
        else f"Outcome: {outcome}"
    )
    lines = [
        headline,
        f"Case: {case_id}",
    ]
    if explanation.get("label"):
        lines.append(f"Label: {sanitize_terminal_text(explanation['label'])}")
    if detail:
        parts = [
            f"Discrepancy: {sanitize_terminal_text(detail['step_id'])}",
            f"[{sanitize_terminal_text(detail['category'])}]",
        ]
        if detail.get("expected") is not None or detail.get("actual") is not None:
            parts.append(
                f"expected={sanitize_terminal_text(detail.get('expected'))} "
                f"actual={sanitize_terminal_text(detail.get('actual'))}"
            )
        lines.append(" ".join(parts))
    lines.append(f"Runner: {runner}")
    lines.append(f"Missing: {', '.join(missing) if missing else 'none'}")
    lines.append(f"Cleanup: {cleanup}")
    lines.append(
        f"Next check (read-only): {sanitize_terminal_text(next_check.get('action', ''))}"
    )
    return "\n".join(lines) + "\n"


def load_native_explanation_request(
    root: str | Path,
    run_id: str,
    manifest_sha256: str,
    *,
    case_id: str,
    replica: int = 0,
    outcome_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify a native suite bundle read-only and build an explain request for one case replica."""

    bundle = Path(root)
    if bundle.is_symlink() or not bundle.is_dir():
        raise ValueError("native bundle must be a regular directory")
    summary = verify(bundle, run_id, manifest_sha256)
    if summary["status"] == "incomplete":
        raise ValueError("native bundle failed verification")
    manifest = check_manifest(read(bundle / "manifest.json", 32 * MIB), manifest_sha256)
    if manifest.get("run_id") != run_id:
        raise ValueError("manifest run_id mismatch")
    target_index = None
    for index, (entry_case, entry_replica) in enumerate(manifest["entries"]):
        if entry_case == case_id and entry_replica == replica:
            target_index = index
            break
    if target_index is None:
        raise ValueError("requested case replica not found in manifest")
    case_status = summary["cases"].get(f"{case_id}#{replica}", "incomplete")
    if case_status == "incomplete":
        raise ValueError("native bundle failed verification for requested case")
    assignment = decode(read(bundle / f"{target_index}.assigned", 8 * MIB))
    if "tombstone" in assignment:
        tombstone = assignment["tombstone"]
        req = {
            "schema": 1,
            "case_id": case_id,
            "provenance": "native_verified",
            "runner": case_status,
            "cleanup": "unknown",
            "requirements": [
                {
                    "step": 1,
                    "step_id": f"tombstone.{tombstone}",
                    "status": "failed" if tombstone == "infrastructure_error" else "inconclusive",
                    "source": "runner",
                    "reason_code": f"tombstone_{tombstone}",
                }
            ],
        }
        if outcome_report is not None:
            req["outcome_report"] = outcome_report
        return req
    result = decode(read(bundle / f"{target_index}.result", 8 * MIB))
    cleanup_data = decode(read(bundle / f"{target_index}.cleanup", 8 * MIB))
    recording = bundle / "recordings" / str(target_index)
    if recording.is_symlink() or recording.parent.is_symlink():
        raise ValueError("recording directory must not be a symlink")
    for name in ("receipt.json", "events.jsonl", "manifest.json"):
        if sha(read(recording / name, 8 * MIB)) != result["recording"][name]:
            raise ValueError(f"recording hash mismatch: {name}")
    receipt = decode(read(recording / "receipt.json", 8 * MIB))
    if not belongs(assignment, result) or not belongs(assignment, cleanup_data) or not belongs(assignment, receipt):
        raise ValueError("native bundle attempt identity mismatch")
    req: dict[str, Any] = {
        "schema": 1,
        "provenance": "native_verified",
        "receipt": receipt,
        "runner": case_status,
        "cleanup": "verified" if cleanup_data.get("verified") is True else "failed",
    }
    if outcome_report is not None:
        req["outcome_report"] = outcome_report
    return req
