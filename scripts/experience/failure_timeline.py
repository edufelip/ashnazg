"""Build one correlated, offline failure timeline joined by attempt and step ID."""

from __future__ import annotations

import html
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ..suite_evidence import belongs, check_manifest, verify
from ..suite_io import MIB, decode, read, sha
from .contracts import RECORD_STATUSES, _safe_parent, identifier, is_relative_path, validate_record
from .discrepancy import (
    build_candidate,
    next_check_for,
    select_first_discrepancy,
)
from .explain_run import (
    _EVENT_KINDS,
    _EVENT_STATUSES,
    _PROVENANCES,
    _extract_imported_candidates,
    _extract_outcome_candidates,
    _normalize_cleanup,
    event_to_candidate,
)
from .flight_recorder import redact
from .replay import contains_credential_literal

ATTEMPT_FIELDS = ("run_id", "case_id", "replica", "attempt", "generation")
_REQUEST_KEYS = {
    "schema",
    "identity",
    "provenance",
    "runner",
    "clock_domain",
    "receipt",
    "outcome_report",
    "imported_results",
    "events",
    "attachments",
    "image",
    "cleanup",
}
_IMAGE_STATES = {"present", "withheld", "missing"}


def _validate_identity(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != set(ATTEMPT_FIELDS):
        raise ValueError("identity must specify run_id, case_id, replica, attempt, and generation")
    run_id = identifier(value["run_id"])
    case_id = identifier(value["case_id"])
    if contains_credential_literal([run_id, case_id]):
        raise ValueError("credential-like attempt identifier")
    replica, attempt, generation = value["replica"], value["attempt"], value["generation"]
    if type(replica) is not int or replica < 0:
        raise ValueError("replica must be a non-negative integer")
    if type(attempt) is not int or attempt < 1:
        raise ValueError("attempt must be a positive integer")
    if type(generation) is not int or generation < 1:
        raise ValueError("generation must be a positive integer")
    return {
        "run_id": run_id,
        "case_id": case_id,
        "replica": replica,
        "attempt": attempt,
        "generation": generation,
    }


def _assert_same_attempt(expected: dict[str, Any], candidate: dict[str, Any], *, partial: bool = False) -> None:
    for field in ATTEMPT_FIELDS:
        if partial and field not in candidate:
            continue
        if field not in candidate or type(candidate[field]) is not type(expected[field]) or candidate[field] != expected[field]:
            raise ValueError(f"mixed attempt identity on {field}")


def _normalize_attachment(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise ValueError("attachment must be an object")
    state = item.get("state")
    if state not in _IMAGE_STATES:
        if item.get("retained") is True:
            state = "present"
        elif item.get("retained") is False:
            state = "withheld"
        else:
            raise ValueError("attachment state must be present, withheld, or missing")
    kind = item.get("kind", "diagnostic")
    if kind not in {"frame", "diagnostic"}:
        raise ValueError("attachment kind must be frame or diagnostic")
    path = item.get("path")
    if path is not None and not is_relative_path(path):
        raise ValueError("attachment path must be a safe relative path")
    digest = item.get("sha256")
    if digest is not None and (not isinstance(digest, str) or len(digest) != 64):
        raise ValueError("attachment sha256 must be 64 hex characters")
    size = item.get("bytes")
    if size is not None and (type(size) is not int or size < 0):
        raise ValueError("attachment bytes must be a non-negative integer")
    return {
        "kind": kind,
        "path": path if state == "present" else None,
        "reported_path": path,
        "state": state,
        "sha256": digest,
        "bytes": size,
    }


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Correlate one attempt's actions, frames, assertions, outcomes and cleanup."""

    if not isinstance(request, dict) or request.keys() - _REQUEST_KEYS:
        raise ValueError("invalid failure timeline request")
    if type(request.get("schema")) is not int or request["schema"] != 1:
        raise ValueError("failure timeline request requires schema 1")

    identity = _validate_identity(request.get("identity"))
    clock_domain = identifier(request.get("clock_domain", "monotonic_ns"))
    provenance = request.get("provenance")
    if provenance is not None and provenance not in _PROVENANCES:
        raise ValueError("unsupported provenance")

    runner: str | None = None
    candidates: list[dict[str, Any]] = []
    missing: list[str] = []
    omitted: list[dict[str, Any]] = []
    normalized_attachments: list[dict[str, Any]] = []
    timeline_events: list[dict[str, Any]] = []
    seq = 0

    receipt = request.get("receipt")
    if receipt is not None:
        validate_record(receipt)
        _assert_same_attempt(identity, receipt)
        runner = receipt["status"]
        provenance = provenance or "native_verified"
        for idx, assertion in enumerate(receipt.get("assertions", []), 1):
            ev = {
                "sequence": seq,
                "step": idx,
                "step_id": assertion["id"],
                "kind": "assertion",
                "source": "runner",
                "status": assertion["status"],
                "timestamp_ns": None,
                "clock_domain": clock_domain,
                "clock_mismatch": False,
                "expected": "passed",
                "actual": assertion["status"],
                "reason_code": None if assertion["status"] == "passed" else "assertion_failed",
                "label": f"Assertion {assertion['id']}: {assertion['status']}",
                "attachment": None,
            }
            timeline_events.append(ev)
            candidates.append(event_to_candidate(ev, seq))
            seq += 1
        for raw_att in receipt.get("attachments", []):
            att = _normalize_attachment(raw_att)
            normalized_attachments.append(att)
            if att["state"] == "withheld":
                omitted.append(att)

    outcome_report = request.get("outcome_report")
    if outcome_report is not None:
        if not isinstance(outcome_report, dict) or not isinstance(outcome_report.get("assignment"), dict):
            raise ValueError("outcome_report requires assignment identity")
        _assert_same_attempt(identity, outcome_report["assignment"])
        prev_len = len(candidates)
        _, out_runner, seq = _extract_outcome_candidates(outcome_report, candidates, missing, seq)
        if runner is None:
            runner = out_runner
        provenance = provenance or "fixture_evidence"
        for cand in candidates[prev_len:]:
            timeline_events.append(
                {
                    "sequence": cand["sequence"],
                    "step": cand["step"] if cand["step"] is not None else len(timeline_events) + 1,
                    "step_id": cand["step_id"],
                    "kind": "outcome",
                    "source": cand["source"],
                    "status": cand["status"],
                    "timestamp_ns": None,
                    "clock_domain": clock_domain,
                    "clock_mismatch": False,
                    "expected": cand["expected"],
                    "actual": cand["actual"],
                    "reason_code": cand["reason_code"],
                    "label": f"{cand['step_id']} ({cand['status']})",
                    "attachment": None,
                }
            )

    imported_results = request.get("imported_results")
    imported_cleanup: str | None = None
    imported_scoped_outcome: str | None = None
    if imported_results is not None:
        if not isinstance(imported_results, dict) or not isinstance(imported_results.get("origin"), dict):
            raise ValueError("invalid imported_results")
        if imported_results["origin"].get("run_id") != identity["run_id"]:
            raise ValueError("mixed attempt identity on run_id")
        held = {row.get("attempt") for row in imported_results.get("attempts", []) if isinstance(row, dict)
                and (row.get("case"), row.get("replica", 0)) == (identity["case_id"], identity["replica"])}
        if held and identity["attempt"] not in held:
            raise ValueError("mixed attempt identity on attempt")
        prev_len = len(candidates)
        _, imp_runner, imported_cleanup, seq = _extract_imported_candidates(
            imported_results,
            candidates,
            missing,
            seq,
            only_case=identity["case_id"],
            only_replica=identity["replica"],
        )
        matching_cases = [
            row for row in imported_results.get("cases", [])
            if isinstance(row, dict)
            and row.get("case") == identity["case_id"]
            and row.get("replica", 0) == identity["replica"]
        ]
        if matching_cases:
            imported_scoped_outcome = matching_cases[0].get("outcome")
        if runner is None:
            runner = imp_runner
        provenance = "imported"
        for cand in candidates[prev_len:]:
            timeline_events.append(
                {
                    "sequence": cand["sequence"],
                    "step": len(timeline_events) + 1,
                    "step_id": cand["step_id"],
                    "kind": "imported",
                    "source": "imported",
                    "status": cand["status"],
                    "timestamp_ns": None,
                    "clock_domain": clock_domain,
                    "clock_mismatch": False,
                    "expected": cand["expected"],
                    "actual": cand["actual"],
                    "reason_code": cand["reason_code"],
                    "label": f"Imported {cand['step_id']} ({cand['status']})",
                    "attachment": None,
                }
            )

    if "runner" in request and request["runner"] is not None:
        if request["runner"] not in RECORD_STATUSES | {"incomplete"}:
            raise ValueError("invalid runner status")
        runner = request["runner"]
    if runner is None:
        raise ValueError("failure timeline requires a runner status or evidence source")
    provenance = provenance or "fixture_evidence"

    raw_cleanup = request.get("cleanup")
    if isinstance(raw_cleanup, dict) and any(k in raw_cleanup for k in ATTEMPT_FIELDS):
        _assert_same_attempt(identity, raw_cleanup, partial=True)
    if "cleanup" in request and imported_cleanup != "failed":  # Nothing in the request can undo a failed cleanup.
        cleanup = _normalize_cleanup(raw_cleanup)
    elif imported_cleanup is not None:
        cleanup = imported_cleanup
    else:
        cleanup = "unknown"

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

    raw_events = request.get("events", [])
    if not isinstance(raw_events, list):
        raise ValueError("events must be a list")
    for raw_ev in raw_events:
        if not isinstance(raw_ev, dict) or not {"step", "step_id", "kind", "status"} <= raw_ev.keys():
            raise ValueError("timeline event requires step, step_id, kind, and status")
        if "identity" in raw_ev and raw_ev["identity"] is not None:
            _assert_same_attempt(identity, _validate_identity(raw_ev["identity"]))
        step = raw_ev["step"]
        if type(step) is not int or step < 0:
            raise ValueError("event step must be a non-negative integer")
        step_id = identifier(raw_ev["step_id"])
        if contains_credential_literal(step_id):
            raise ValueError("credential-like event step_id")
        kind = raw_ev["kind"]
        status = raw_ev["status"]
        if kind not in _EVENT_KINDS or status not in _EVENT_STATUSES:
            raise ValueError("invalid event kind or status")
        source = identifier(raw_ev.get("source", kind))
        ev_seq = raw_ev.get("sequence", seq)
        if type(ev_seq) is not int or ev_seq < 0:
            raise ValueError("event sequence must be a non-negative integer")
        timestamp_ns = raw_ev.get("timestamp_ns")
        if timestamp_ns is not None and (type(timestamp_ns) is not int or timestamp_ns < 0):
            raise ValueError("timestamp_ns must be a non-negative integer")
        ev_clock = identifier(raw_ev.get("clock_domain", clock_domain))
        clock_mismatch = ev_clock != clock_domain
        att = _normalize_attachment(raw_ev["attachment"]) if raw_ev.get("attachment") is not None else None
        if att is not None and att["state"] == "withheld":
            omitted.append(att)
        label = redact(raw_ev.get("label", f"{step_id} ({status})"))
        if not isinstance(label, str):
            label = str(label)
        ev = {
            "sequence": ev_seq,
            "step": step,
            "step_id": step_id,
            "kind": kind,
            "source": source,
            "status": status,
            "timestamp_ns": timestamp_ns,
            "clock_domain": ev_clock,
            "clock_mismatch": clock_mismatch,
            "expected": redact(raw_ev.get("expected")),
            "actual": redact(raw_ev.get("actual")),
            "reason_code": raw_ev.get("reason_code"),
            "label": label,
            "attachment": att,
        }
        timeline_events.append(ev)
        candidates.append(event_to_candidate(ev, ev_seq))
        seq = max(seq, ev_seq) + 1

    attachments = request.get("attachments", [])
    if not isinstance(attachments, list):
        raise ValueError("attachments must be a list")
    for item in attachments:
        att = _normalize_attachment(item)
        normalized_attachments.append(att)
        if att["state"] == "withheld":
            omitted.append(att)

    frame_attachments = [a for a in normalized_attachments if a["kind"] == "frame"] + [
        ev["attachment"]
        for ev in timeline_events
        if ev["attachment"] is not None and ev["attachment"]["kind"] == "frame"
    ]
    if "image" in request:
        raw_img = request["image"]
        if raw_img is None or raw_img == "missing":
            image_state = "missing"
        elif raw_img in _IMAGE_STATES:
            image_state = raw_img
        elif is_relative_path(raw_img):
            image_state = "present"
        else:
            raise ValueError("image must be null, present, withheld, missing, or a relative path")
    elif any(a["state"] == "present" for a in frame_attachments):
        image_state = "present"
    elif any(a["state"] == "withheld" for a in frame_attachments):
        image_state = "withheld"
    else:
        image_state = "missing"

    if image_state == "missing" and "image" in request:
        missing.append("image")
        candidates.append(
            build_candidate("image", "missing_proof", "frame", "missing", sequence=seq, reason_code="missing_image")
        )
        seq += 1

    timeline_events.sort(
        key=lambda ev: (
            ev["step"],
            ev["sequence"],
            ev["timestamp_ns"] is None,
            0 if ev["timestamp_ns"] is None else ev["timestamp_ns"],
            ev["step_id"],
        )
    )

    missing = list(dict.fromkeys(missing))
    first, ranked = select_first_discrepancy(candidates)

    has_hard_failure = any(
        c["category"] in {"requirement_failed", "assertion_failed", "cleanup_failed"}
        for c in ranked
    ) or runner in {"failed", "infrastructure_error", "failed_to_record"}
    if has_hard_failure:
        outcome = "failed"
    elif (imported_scoped_outcome in {"missing", "skipped"}) or runner == "incomplete" or any(
        c["status"] == "incomplete" for c in ranked
    ):
        outcome = "incomplete"
    elif imported_scoped_outcome == "recovered" or any(c["status"] == "recovered" for c in ranked):
        outcome = "recovered"
    elif (
        imported_scoped_outcome == "inconclusive"
        or missing
        or cleanup != "verified"
        or any(c["category"] == "missing_proof" for c in ranked)
    ):
        outcome = "inconclusive"
    elif runner == "passed" and cleanup == "verified" and (imported_results is None or imported_scoped_outcome == "passed"):
        outcome = "passed"
    else:
        outcome = "inconclusive"

    next_check = next_check_for(first, missing=missing, cleanup=cleanup, outcome=outcome)
    return {
        "schema": 1,
        "identity": identity,
        "provenance": provenance,
        "clock_domain": clock_domain,
        "runner": runner,
        "outcome": outcome,
        "cleanup": cleanup,
        "first_discrepancy": first["step_id"] if first else None,
        "step": first["step"] if first else None,
        "first_discrepancy_detail": first,
        "image": image_state,
        "missing": missing,
        "omitted": omitted,
        "events": timeline_events,
        "discrepancies": ranked,
        "next_check": next_check,
        "live_execution": "not_performed",
    }


def _safe_json_for_script(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return (
        encoded.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def write_html_atomic(path: str | Path, document: str) -> Path:
    """Write a rendered offline HTML timeline atomically without following symlinks."""

    target = Path(path)
    parent = _safe_parent(target)
    if target.is_symlink():
        raise ValueError("timeline HTML output must not be a symlink")
    data = document.encode("utf-8")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{target.name}.", suffix=".tmp", dir=parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        temporary = None
        return target
    finally:
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass


def render_html(timeline: dict[str, Any]) -> str:
    """Render an escaped, self-contained, zero-network HTML timeline viewer."""

    if not isinstance(timeline, dict) or timeline.get("schema") != 1 or not isinstance(timeline.get("events"), list):
        raise ValueError("invalid failure timeline")

    identity = timeline["identity"]
    first_id = timeline.get("first_discrepancy")
    first_step = timeline.get("step")
    events = timeline["events"]
    selected_index = 0
    for idx, ev in enumerate(events):
        if first_id is not None and ev["step_id"] == first_id and (first_step is None or ev["step"] == first_step):
            selected_index = idx
            break

    items_html: list[str] = []
    for idx, ev in enumerate(events):
        selected = "true" if idx == selected_index else "false"
        step_label = html.escape(f"Step {ev['step']} · {ev['step_id']}", quote=True)
        meta_label = html.escape(f"{ev['kind']} / {ev['source']} · {ev['status']}", quote=True)
        note_label = html.escape(str(ev.get("label", "")), quote=True)
        items_html.append(
            f'<li><button type="button" class="step-btn" data-index="{idx}" data-selected="{selected}" '
            f'onclick="selectStep({idx})">'
            f'<span class="step-title">{step_label}</span>'
            f'<span class="step-meta">{meta_label}</span>'
            f'<span class="step-label">{note_label}</span>'
            f"</button></li>"
        )

    omitted_html = "".join(
        f"<li>{html.escape(str(item.get('kind')))}: {html.escape(str(item.get('reported_path') or 'unnamed'))} "
        f"({html.escape(str(item.get('state')))})</li>"
        for item in timeline.get("omitted", [])
    ) or "<li>none</li>"
    missing_text = html.escape(", ".join(timeline.get("missing", [])) or "none")
    detail = timeline.get("first_discrepancy_detail") or {}
    detail_summary = html.escape(
        f"{first_id or 'none'} (step={first_step}, expected={detail.get('expected')}, actual={detail.get('actual')})"
    )
    payload_json = _safe_json_for_script(timeline)

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" '
        'content="default-src \'none\'; style-src \'unsafe-inline\'; script-src \'unsafe-inline\'; img-src \'self\' data:;">'
        f"<title>Ashnazg Failure Timeline · {html.escape(identity['case_id'])}</title>"
        "<style>"
        "body{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;margin:20px;color:#111;background:#fafafa}"
        "header{border:1px solid #d4d4d8;background:#fff;padding:12px 16px;margin-bottom:16px}"
        ".grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}"
        ".panel{border:1px solid #d4d4d8;background:#fff;padding:12px 16px}"
        "ul.steps{list-style:none;padding:0;margin:0;display:flex;flex-direction:column;gap:8px}"
        ".step-btn{width:100%;text-align:left;padding:8px 10px;border:1px solid #d4d4d8;background:#fff;cursor:pointer}"
        '.step-btn[data-selected="true"]{border-color:#b91c1c;background:#fef2f2}'
        ".step-title{display:block;font-weight:700}.step-meta,.step-label{display:block;font-size:12px;color:#52525b}"
        "dl{display:grid;grid-template-columns:140px 1fr;gap:4px 12px;margin:0}dt{font-weight:700}dd{margin:0}"
        "</style></head><body>"
        "<header>"
        f"<h1>{html.escape(identity['case_id'])}</h1>"
        "<dl>"
        f"<dt>Outcome</dt><dd>{html.escape(timeline['outcome'])}</dd>"
        f"<dt>Runner</dt><dd>{html.escape(timeline['runner'])}</dd>"
        f"<dt>First discrepancy</dt><dd>{detail_summary}</dd>"
        f"<dt>Cleanup</dt><dd>{html.escape(timeline['cleanup'])}</dd>"
        f"<dt>Image</dt><dd>{html.escape(timeline['image'])}</dd>"
        f"<dt>Missing</dt><dd>{missing_text}</dd>"
        f"<dt>Next check</dt><dd>{html.escape(timeline['next_check']['action'])}</dd>"
        "</dl></header>"
        '<main class="grid">'
        '<section class="panel"><h2>Timeline</h2>'
        f'<ul class="steps" id="step-list">{"".join(items_html)}</ul></section>'
        '<section class="panel">'
        '<h2>Selected step</h2><dl id="pane-evidence"></dl>'
        '<h3>Source &amp; clock</h3><dl id="pane-clock"></dl>'
        '<h3>Attachments &amp; withheld</h3><div id="pane-attachment"></div>'
        f"<h4>Withheld / omitted</h4><ul>{omitted_html}</ul>"
        "</section></main>"
        f'<script id="timeline-data" type="application/json">{payload_json}</script>'
        "<script>"
        "const DATA=JSON.parse(document.getElementById('timeline-data').textContent);"
        "function renderPairs(el,pairs){el.textContent='';for(const[k,v]of pairs){"
        "const dt=document.createElement('dt');dt.textContent=k;"
        "const dd=document.createElement('dd');dd.textContent=v===null||v===undefined?'—':String(v);"
        "el.appendChild(dt);el.appendChild(dd);}}"
        "function selectStep(index){"
        "const ev=DATA.events[index];if(!ev)return;"
        "for(const b of document.querySelectorAll('.step-btn')){"
        "b.setAttribute('data-selected',String(Number(b.dataset.index)===index));}"
        "renderPairs(document.getElementById('pane-evidence'),["
        "['Step',ev.step],['Step ID',ev.step_id],['Kind',ev.kind],['Status',ev.status],"
        "['Expected',ev.expected],['Actual',ev.actual],['Label',ev.label]]);"
        "renderPairs(document.getElementById('pane-clock'),["
        "['Source',ev.source],['Clock domain',ev.clock_domain],['Timestamp (ns)',ev.timestamp_ns],"
        "['Clock mismatch',ev.clock_mismatch],['Sequence',ev.sequence]]);"
        "const attEl=document.getElementById('pane-attachment');attEl.textContent='';"
        "if(ev.attachment){const p=document.createElement('p');"
        "p.textContent=ev.attachment.kind+': '+ev.attachment.state+(ev.attachment.path?' ('+ev.attachment.path+')':'');"
        "attEl.appendChild(p);}else{attEl.textContent='Image state: '+DATA.image;}}"
        f"selectStep({selected_index});"
        "</script></body></html>\n"
    )


def load_native_attempt(
    root: str | Path,
    run_id: str,
    manifest_sha256: str,
    *,
    case_id: str,
    replica: int = 0,
    outcome_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify a native suite bundle read-only and load one attempt's timeline request."""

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
            "identity": {
                "run_id": run_id,
                "case_id": case_id,
                "replica": replica,
                "attempt": assignment.get("attempt", 1),
                "generation": 1,
            },
            "provenance": "native_verified",
            "runner": case_status,
            "cleanup": "unknown",
            "events": [
                {
                    "step": 1,
                    "sequence": 0,
                    "step_id": f"tombstone.{tombstone}",
                    "kind": "assertion",
                    "source": "runner",
                    "status": "failed" if tombstone == "infrastructure_error" else "inconclusive",
                    "reason_code": f"tombstone_{tombstone}",
                    "label": f"Case tombstoned: {tombstone}",
                }
            ],
        }
        if outcome_report is not None:
            req["outcome_report"] = outcome_report
        return req
    result = decode(read(bundle / f"{target_index}.result", 8 * MIB))
    cleanup = decode(read(bundle / f"{target_index}.cleanup", 8 * MIB))
    recording = bundle / "recordings" / str(target_index)
    if recording.is_symlink() or recording.parent.is_symlink():
        raise ValueError("recording directory must not be a symlink")
    for name in ("receipt.json", "events.jsonl", "manifest.json"):
        if sha(read(recording / name, 8 * MIB)) != result["recording"][name]:
            raise ValueError(f"recording hash mismatch: {name}")
    receipt = decode(read(recording / "receipt.json", 8 * MIB))
    if not belongs(assignment, result) or not belongs(assignment, cleanup) or not belongs(assignment, receipt):
        raise ValueError("native bundle attempt identity mismatch")
    events_raw = read(recording / "events.jsonl", 8 * MIB).splitlines()
    events: list[dict[str, Any]] = []
    for idx, line in enumerate(events_raw):
        if not line.strip():
            continue
        item = decode(line)
        if not isinstance(item, dict):
            continue
        kind = item.get("kind", "action")
        safe_kind = kind if kind in _EVENT_KINDS else "action"
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        raw_step_id = payload.get("id")
        try:
            step_id = identifier(raw_step_id)
            if contains_credential_literal(step_id):
                step_id = f"{safe_kind}.{idx}"
        except ValueError:
            step_id = f"{safe_kind}.{idx}"
        events.append(
            {
                "step": idx + 1,
                "sequence": idx,
                "step_id": step_id,
                "kind": safe_kind,
                "source": "recording",
                "status": "observed",
                "timestamp_ns": payload.get("observed_ns"),
                "label": f"{safe_kind}: {step_id}",
            }
        )

    req: dict[str, Any] = {
        "schema": 1,
        "identity": {field: receipt[field] for field in ATTEMPT_FIELDS},
        "provenance": "native_verified",
        "runner": case_status,
        "receipt": receipt,
        "cleanup": "verified" if cleanup.get("verified") is True else "failed",
        "events": events,
    }
    if outcome_report is not None:
        req["outcome_report"] = outcome_report
    return req
