"""Portable, offline static PR review walkthroughs with no device authority."""

from __future__ import annotations

import copy
import html
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from ..suite_io import MIB, decode, read
from .contracts import SAFE_ID_RE, SHA256_RE, _safe_parent, is_relative_path, write_json_atomic
from .divergence import build_report, diff_bundles
from .replay import contains_credential_literal

_REQUEST_KEYS = {
    "schema",
    "version",
    "base_digest",
    "candidate_digest",
    "terminal_verdict",
    "events",
    "base_rows",
    "branch_rows",
    "unchanged_cases",
}
_EVENT_KEYS = {"step_id", "kind", "case_id", "assertion_id", "message", "frame"}
_FRAME_KEYS = {
    "state",
    "export_reviewed",
    "path",
    "sha256",
    "data_uri",
    "reason",
    "side",
    "base_data_uri",
    "candidate_data_uri",
}

_TERMINAL_VERDICTS = {"passed", "failed", "blocked", "inconclusive", "unsupported", "canceled"}
_FAILURE_EVENT_KINDS = {"assertion_failed", "status_failed", "crash", "error"}
_VISUAL_EVENT_KINDS = {"color_change", "layout_shift", "frame_diff"}
_EVENT_KINDS = _FAILURE_EVENT_KINDS | _VISUAL_EVENT_KINDS | {"assertion_passed", "log", "action"}
_FRAME_STATES = {"present", "withheld", "missing"}
_FRAME_SIDES = {"base", "candidate", "pair"}

_MAX_MESSAGE_CHARS = 4096
_MAX_REASON_CHARS = 1024
_MAX_DATA_URI_CHARS = 4 * 1024 * 1024
_MAX_REQUEST_BYTES = 16 * MIB

_URL_SCHEME_RE = re.compile(r"(?i)\b(?:https?|wss?|file)://[^\s<>\"')]+")
_LOCALHOST_RE = re.compile(r"(?i)\blocalhost(?::\d+)?(?:/[^\s<>\"')]*)?")
_LOOPBACK_RE = re.compile(r"\b127\.0\.0\.1(?::\d+)?(?:/[^\s<>\"')]*)?")
_IPV6_LOOPBACK_RE = re.compile(r"\[::1\](?::\d+)?(?:/[^\s<>\"')]*)?")
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[^\s,;\"']+")
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)\b(token|password|passwd|secret|authorization|api[-_]?key)\b"
    r"(?:\s*(?:=|:)\s*|\s+)([^&\s,;\"']+)"
)
_DATA_URI_RE = re.compile(r"^data:image/(?:png|webp);base64,[A-Za-z0-9+/=]+\Z")
_ANCHOR_CLEAN_RE = re.compile(r"[^A-Za-z0-9_-]+")
_FORBIDDEN_PATH_SCHEME_RE = re.compile(r"(?i)(?:https?|wss?|file)://")


def _reject_non_finite(value: Any) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("non-finite float values are not allowed")
    if isinstance(value, dict):
        for item in value.values():
            _reject_non_finite(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _reject_non_finite(item)


def _check_safe_id(value: Any, field: str) -> str:
    if not isinstance(value, str) or SAFE_ID_RE.fullmatch(value) is None:
        raise ValueError(f"{field} must be a safe identifier")
    if contains_credential_literal(value):
        raise ValueError(f"{field} must not contain credential literals")
    return value


def _check_digest(value: Any, field: str) -> str:
    if not isinstance(value, str) or SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{field} must be 64 lowercase hexadecimal characters")
    return value


def _scrub_text(value: Any, *, max_len: int) -> str:
    if not isinstance(value, str):
        raise ValueError("text field must be a string")
    if len(value) > max_len:
        raise ValueError(f"text field exceeds {max_len} characters")
    cleaned = _URL_SCHEME_RE.sub("[REDACTED]", value)
    cleaned = _LOCALHOST_RE.sub("[REDACTED]", cleaned)
    cleaned = _LOOPBACK_RE.sub("[REDACTED]", cleaned)
    cleaned = _IPV6_LOOPBACK_RE.sub("[REDACTED]", cleaned)
    cleaned = _BEARER_RE.sub("Bearer [REDACTED]", cleaned)
    cleaned = _SECRET_ASSIGN_RE.sub(lambda m: f"{m.group(1)}=[REDACTED]", cleaned)
    return cleaned


def _validate_data_uri(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    if len(value) > _MAX_DATA_URI_CHARS:
        raise ValueError(f"{field} exceeds maximum inline image size")
    if _DATA_URI_RE.fullmatch(value) is None:
        raise ValueError(f"{field} must be a bounded inline data:image/png or data:image/webp base64 URI")
    return value


def _safe_anchor(value: str) -> str:
    return _ANCHOR_CLEAN_RE.sub("-", value).strip("-") or "item"


def _normalize_frame(raw: Any, step_id: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"frame for step {step_id} must be an object")
    unknown = set(raw) - _FRAME_KEYS
    if unknown:
        raise ValueError(f"unknown frame keys: {', '.join(sorted(unknown))}")

    state = raw.get("state")
    if state not in _FRAME_STATES:
        raise ValueError("frame state must be present, withheld, or missing")

    export_reviewed = raw.get("export_reviewed")
    if type(export_reviewed) is not bool:
        raise ValueError("frame export_reviewed must be a boolean")

    path = raw.get("path")
    if path is not None:
        if not isinstance(path, str) or _FORBIDDEN_PATH_SCHEME_RE.search(path) or not is_relative_path(path):
            raise ValueError("frame path must be a safe relative path")

    digest = raw.get("sha256")
    if digest is not None:
        digest = _check_digest(digest, "frame.sha256")

    side = raw.get("side")
    if side is not None and side not in _FRAME_SIDES:
        raise ValueError("frame side must be base, candidate, or pair")

    reason: str | None = None
    if raw.get("reason") is not None:
        reason = _scrub_text(raw["reason"], max_len=_MAX_REASON_CHARS)

    # Always validate any supplied data_uri fields so forbidden URLs are rejected
    # even if the frame is later downgraded to withheld/missing.
    validated_uris: dict[str, str] = {}
    for key in ("data_uri", "base_data_uri", "candidate_data_uri"):
        if raw.get(key) is not None:
            validated_uris[key] = _validate_data_uri(raw[key], f"frame.{key}")

    effective_state = state
    if effective_state == "present" and export_reviewed is not True:
        effective_state = "withheld"
        reason = "export_unreviewed"
    elif effective_state == "present" and not validated_uris:
        effective_state = "missing"
        reason = reason or "inline_frame_missing"

    placeholder = effective_state if effective_state in {"withheld", "missing"} else None

    result: dict[str, Any] = {
        "state": effective_state,
        "export_reviewed": export_reviewed,
        "placeholder": placeholder,
        "path": path,
        "sha256": digest,
        "side": side,
        "reason": reason,
    }
    if effective_state == "present":
        for key, uri in validated_uris.items():
            result[key] = uri
    return result


def _normalize_event(raw: Any, idx: int, seen_step_ids: set[str]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("each event must be an object")
    unknown = set(raw) - _EVENT_KEYS
    if unknown:
        raise ValueError(f"unknown event keys: {', '.join(sorted(unknown))}")

    step_id = _check_safe_id(raw.get("step_id"), "event.step_id")
    if step_id in seen_step_ids:
        raise ValueError(f"duplicate event step_id: {step_id}")
    seen_step_ids.add(step_id)

    kind = raw.get("kind")
    if kind not in _EVENT_KINDS:
        raise ValueError(f"unsupported event kind: {kind!r}")

    case_id = _check_safe_id(raw.get("case_id", "default"), "event.case_id")

    assertion_id: str | None = None
    if raw.get("assertion_id") is not None:
        assertion_id = _check_safe_id(raw["assertion_id"], "event.assertion_id")

    message = ""
    if raw.get("message") is not None:
        message = _scrub_text(raw["message"], max_len=_MAX_MESSAGE_CHARS)

    frame: dict[str, Any] | None = None
    if raw.get("frame") is not None:
        frame = _normalize_frame(raw["frame"], step_id)

    step_anchor_id = f"step-{idx}-{_safe_anchor(step_id)}"
    anchor_id = f"assertion-{idx}-{_safe_anchor(assertion_id)}" if assertion_id else step_anchor_id

    return {
        "step_id": step_id,
        "kind": kind,
        "case_id": case_id,
        "assertion_id": assertion_id,
        "message": message,
        "frame": frame,
        "anchor_id": anchor_id,
        "step_anchor_id": step_anchor_id,
    }


def _select_index(events: list[dict[str, Any]]) -> int | None:
    if not events:
        return None
    for idx, event in enumerate(events):
        if event["kind"] in _FAILURE_EVENT_KINDS:
            return idx
    for idx, event in enumerate(events):
        if event["kind"] in _VISUAL_EVENT_KINDS:
            return idx
    return 0


def _collect_unchanged_cases(
    provided: list[str],
    comparison: dict[str, Any] | None,
    events: list[dict[str, Any]] | None = None,
) -> list[str]:
    cases = set(provided)
    failed_event_cases = {
        ev["case_id"]
        for ev in (events or [])
        if ev.get("kind") in _FAILURE_EVENT_KINDS and isinstance(ev.get("case_id"), str)
    }
    changed_or_missing: set[str] = set()
    seen: set[str] = set()
    if comparison is not None:
        for row in comparison.get("rows", []):
            key = row.get("key")
            if not isinstance(key, list) or not key or not isinstance(key[0], str):
                continue
            case_id = key[0]
            seen.add(case_id)
            if row.get("change") != "same" and not (
                row.get("change") == "inconclusive"
                and row.get("status", {}).get("base") == row.get("status", {}).get("branch")
                and row.get("status", {}).get("base") == "passed"
                and row.get("assertions", {}).get("base") == row.get("assertions", {}).get("branch")
                and row.get("steps", {}).get("base") == row.get("steps", {}).get("branch")
            ):
                changed_or_missing.add(case_id)
    cases -= changed_or_missing
    cases -= failed_event_cases
    cases |= seen - changed_or_missing - failed_event_cases
    return sorted(cases)


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Build a pure in-memory offline static PR review report.

    Performs zero filesystem, network, or subprocess operations and never
    mutates *request*.
    """

    if not isinstance(request, dict):
        raise ValueError("static review request must be an object")
    _reject_non_finite(request)

    unknown = set(request) - _REQUEST_KEYS
    if unknown:
        raise ValueError(f"unknown static review request keys: {', '.join(sorted(unknown))}")

    schema = request.get("schema")
    if type(schema) is not int or schema != 1:
        raise ValueError("static review request requires integer schema 1")

    version = _check_safe_id(request.get("version"), "version")
    base_digest = _check_digest(request.get("base_digest"), "base_digest")
    candidate_digest = _check_digest(request.get("candidate_digest"), "candidate_digest")

    terminal_verdict = request.get("terminal_verdict")
    if terminal_verdict not in _TERMINAL_VERDICTS:
        raise ValueError("terminal_verdict must be a recognized verification status")

    raw_events = request.get("events", [])
    if not isinstance(raw_events, list):
        raise ValueError("events must be a list")

    raw_base_rows = request.get("base_rows", [])
    raw_branch_rows = request.get("branch_rows", [])
    if not isinstance(raw_base_rows, list) or not isinstance(raw_branch_rows, list):
        raise ValueError("base_rows and branch_rows must be lists")

    raw_unchanged = request.get("unchanged_cases", [])
    if not isinstance(raw_unchanged, list):
        raise ValueError("unchanged_cases must be a list")
    provided_unchanged = [_check_safe_id(cid, "unchanged_cases[]") for cid in raw_unchanged]

    if not raw_events and not raw_base_rows and not raw_branch_rows:
        raise ValueError("static review request requires at least one event or comparison row")

    seen_step_ids: set[str] = set()
    events = [_normalize_event(item, idx, seen_step_ids) for idx, item in enumerate(raw_events)]

    comparison: dict[str, Any] | None = None
    if raw_base_rows or raw_branch_rows:
        comparison = build_report(copy.deepcopy(raw_base_rows), copy.deepcopy(raw_branch_rows))

    selected_index = _select_index(events)
    selected_step = events[selected_index] if selected_index is not None else None
    visible_placeholder: str | None = None
    if selected_step is not None and selected_step.get("frame") is not None:
        visible_placeholder = selected_step["frame"].get("placeholder")

    missing_evidence: set[str] = set()
    for event in events:
        frame = event.get("frame")
        if frame is not None and frame["state"] in {"withheld", "missing"}:
            missing_evidence.add(f"step:{event['step_id']}:frame_{frame['state']}")

    if comparison is not None:
        for row in comparison.get("rows", []):
            key = row.get("key")
            label = ":".join(str(part) for part in key) if isinstance(key, list) else "unknown"
            if row.get("change") == "missing":
                missing_evidence.add(f"row:{label}:missing_comparison")

    if comparison is not None and comparison.get("first_divergence") is not None:
        first_divergence = comparison["first_divergence"]
    elif selected_step is not None:
        first_divergence = {
            "step_id": selected_step["step_id"],
            "case_id": selected_step["case_id"],
            "kind": selected_step["kind"],
            "assertion_id": selected_step["assertion_id"],
            "anchor_id": selected_step["anchor_id"],
        }
    else:
        first_divergence = None

    has_failure_event = any(ev["kind"] in _FAILURE_EVENT_KINDS for ev in events)
    has_failed_branch_row = bool(
        comparison is not None
        and any(
            row.get("status", {}).get("branch") in {"failed", "infrastructure_error", "failed_to_record"}
            for row in comparison.get("rows", [])
        )
    )
    if terminal_verdict == "failed" or has_failure_event or has_failed_branch_row:
        outcome = "failed"
    elif terminal_verdict in {"inconclusive", "blocked", "unsupported", "canceled"}:
        outcome = "inconclusive"
    else:
        outcome = "passed"

    unchanged_cases = _collect_unchanged_cases(provided_unchanged, comparison, events)

    return {
        "schema": 1,
        "live_execution": "not_performed",
        "offline_only": True,
        "device_authority": False,
        "network_required": False,
        "outcome": outcome,
        "version": version,
        "base_digest": base_digest,
        "candidate_digest": candidate_digest,
        "terminal_verdict": terminal_verdict,
        "selected_index": selected_index,
        "selected_step": selected_step,
        "visible_placeholder": visible_placeholder,
        "first_divergence": first_divergence,
        "events": events,
        "comparison": comparison,
        "unchanged_cases": unchanged_cases,
        "missing_evidence": sorted(missing_evidence),
    }


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _render_frame_html(frame: dict[str, Any] | None) -> str:
    if frame is None:
        return ""
    state = frame.get("state")
    if state == "present":
        base_uri = frame.get("base_data_uri")
        cand_uri = frame.get("candidate_data_uri")
        single_uri = frame.get("data_uri")
        if base_uri or cand_uri:
            parts = ['<div class="frame-pair">']
            for label, uri in (("Base", base_uri), ("Candidate", cand_uri)):
                if uri:
                    parts.append(
                        f'<figure><figcaption>{_esc(label)}</figcaption>'
                        f'<img src="{_esc(uri)}" alt="{_esc(label)} frame"></figure>'
                    )
                else:
                    parts.append(
                        f'<figure><figcaption>{_esc(label)}</figcaption>'
                        '<div class="placeholder">missing</div></figure>'
                    )
            parts.append("</div>")
            return "".join(parts)
        if single_uri:
            side = frame.get("side") or "frame"
            return (
                '<div class="frame-single">'
                f'<figure><figcaption>{_esc(side)}</figcaption>'
                f'<img src="{_esc(single_uri)}" alt="{_esc(side)} frame"></figure>'
                "</div>"
            )
    placeholder = frame.get("placeholder") or state or "missing"
    reason = frame.get("reason")
    extra = f" ({_esc(reason)})" if reason else ""
    return f'<div class="placeholder">{_esc(placeholder)}{extra}</div>'


def render_html(report: dict[str, Any]) -> str:
    """Render a self-contained, zero-network, strictly escaped HTML walkthrough."""

    if not isinstance(report, dict) or type(report.get("schema")) is not int or report["schema"] != 1:
        raise ValueError("invalid static review report")
    events = report.get("events")
    if not isinstance(events, list):
        raise ValueError("invalid static review report events")

    selected_step = report.get("selected_step")
    selected_index = report.get("selected_index")
    jump_html = ""
    if isinstance(selected_step, dict):
        step_fallback = (
            f"step-{selected_index}-{_safe_anchor(str(selected_step.get('step_id', '')))}"
            if selected_index is not None
            else f"step-{_safe_anchor(str(selected_step.get('step_id', '')))}"
        )
        anchor_id = selected_step.get("anchor_id") or selected_step.get("step_anchor_id") or step_fallback
        label = selected_step.get("assertion_id") or selected_step.get("step_id") or "selected step"
        jump_html = f'<a class="jump-link" href="#{_esc(anchor_id)}">Jump to {_esc(label)}</a>'

    steps_html: list[str] = []
    for idx, event in enumerate(events):
        step_id = str(event.get("step_id", ""))
        kind = str(event.get("kind", ""))
        case_id = str(event.get("case_id", "default"))
        assertion_id = event.get("assertion_id")
        message = str(event.get("message", ""))
        is_selected = " selected" if idx == selected_index else ""
        step_anchor_id = event.get("step_anchor_id") or f"step-{idx}-{_safe_anchor(step_id)}"
        assertion_html = ""
        if assertion_id:
            assertion_anchor_id = event.get("anchor_id") or f"assertion-{idx}-{_safe_anchor(str(assertion_id))}"
            assertion_html = (
                f' <span class="badge assertion" id="{_esc(assertion_anchor_id)}">'
                f"assertion: {_esc(assertion_id)}</span>"
            )
        frame_html = _render_frame_html(event.get("frame"))
        steps_html.append(
            f'<article class="step{is_selected}" id="{_esc(step_anchor_id)}">'
            f'<div class="step-header"><strong>{_esc(step_id)}</strong>'
            f' <span class="badge">{_esc(kind)}</span>'
            f' <span class="badge case">{_esc(case_id)}</span>{assertion_html}</div>'
            + (f'<p class="message">{_esc(message)}</p>' if message else "")
            + frame_html
            + "</article>"
        )

    missing_items = report.get("missing_evidence") or []
    missing_html = (
        "".join(f"<li>{_esc(item)}</li>" for item in missing_items)
        if missing_items
        else "<li>None</li>"
    )

    unchanged_items = report.get("unchanged_cases") or []
    unchanged_html = (
        "".join(f"<li>{_esc(item)}</li>" for item in unchanged_items)
        if unchanged_items
        else "<li>None</li>"
    )

    placeholder_text = report.get("visible_placeholder") or "none"
    first_div = report.get("first_divergence")
    first_div_summary = "none"
    if isinstance(first_div, dict):
        if "key" in first_div:
            first_div_summary = f"{' / '.join(str(x) for x in first_div['key'])} ({first_div.get('kind', '')})"
        else:
            first_div_summary = f"{first_div.get('case_id', '')} / {first_div.get('step_id', '')} ({first_div.get('kind', '')})"

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" '
        'content="default-src \'none\'; img-src data:; style-src \'unsafe-inline\';">'
        f"<title>Offline Static Review · {_esc(report.get('version'))}</title>"
        "<style>"
        "*{box-sizing:border-box}"
        "body{font-family:system-ui,-apple-system,sans-serif;margin:0;padding:16px;background:#f8fafc;color:#0f172a;line-height:1.45}"
        ".offline-banner{background:#1e293b;color:#f8fafc;padding:10px 14px;border-radius:8px;font-weight:700;letter-spacing:.03em;margin-bottom:16px}"
        ".card{background:#fff;border:1px solid #cbd5e1;border-radius:8px;padding:14px 16px;margin-bottom:16px}"
        "dl{display:grid;grid-template-columns:160px 1fr;gap:6px 12px;margin:0}"
        "dt{font-weight:600;color:#334155}dd{margin:0;word-break:break-all;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px}"
        ".jump-link{display:inline-block;margin-top:10px;padding:6px 12px;border-radius:6px;background:#b91c1c;color:#fff;text-decoration:none;font-weight:600}"
        ".step{border:1px solid #cbd5e1;border-radius:8px;padding:12px;margin-bottom:12px;background:#fff}"
        ".step.selected{border-color:#b91c1c;border-width:2px;background:#fef2f2}"
        ".step-header{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:6px}"
        ".badge{display:inline-block;font-size:12px;padding:2px 8px;border-radius:999px;background:#e2e8f0;color:#0f172a}"
        ".badge.assertion{background:#fee2e2;color:#991b1b;font-weight:600}"
        ".message{margin:6px 0;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;white-space:pre-wrap;word-break:break-word}"
        ".frame-pair{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:8px}"
        ".frame-pair figure,.frame-single figure{margin:0;border:1px solid #cbd5e1;border-radius:6px;padding:8px;background:#f8fafc}"
        ".frame-pair img,.frame-single img{max-width:100%;height:auto;display:block}"
        ".placeholder{margin-top:8px;padding:14px;border:1px dashed #94a3b8;border-radius:6px;background:#f1f5f9;color:#475569;font-weight:600;text-align:center}"
        "@media (max-width: 640px){body{padding:10px}dl{grid-template-columns:1fr}.frame-pair{grid-template-columns:1fr}}"
        "</style></head><body>"
        '<div class="offline-banner">OFFLINE STATIC REVIEW — NO DEVICE OR RUNNER CONNECTION</div>'
        '<section class="card"><h1>PR Static Review</h1>'
        "<dl>"
        f"<dt>Version</dt><dd>{_esc(report.get('version'))}</dd>"
        f"<dt>Terminal verdict</dt><dd>{_esc(report.get('terminal_verdict'))}</dd>"
        f"<dt>Outcome</dt><dd>{_esc(report.get('outcome'))}</dd>"
        f"<dt>Base digest</dt><dd>{_esc(report.get('base_digest'))}</dd>"
        f"<dt>Candidate digest</dt><dd>{_esc(report.get('candidate_digest'))}</dd>"
        f"<dt>First divergence</dt><dd>{_esc(first_div_summary)}</dd>"
        f"<dt>Selected frame</dt><dd>{_esc(placeholder_text)}</dd>"
        "</dl>"
        f"{jump_html}</section>"
        '<section class="card"><h2>Step walkthrough</h2>'
        f"{''.join(steps_html) or '<p>No step events recorded.</p>'}</section>"
        '<section class="card"><h2>Missing evidence</h2>'
        f"<ul>{missing_html}</ul></section>"
        '<section class="card"><h2>Unchanged cases</h2>'
        f"<ul>{unchanged_html}</ul></section>"
        "</body></html>\n"
    )


def load_review_request(path: str | Path) -> dict[str, Any]:
    """Load and decode a bounded regular JSON review request without following symlinks."""

    source = Path(path)
    if source.is_symlink():
        raise ValueError("review request path must not be a symlink")
    data = decode(read(source, limit=_MAX_REQUEST_BYTES))
    if not isinstance(data, dict):
        raise ValueError("review request must be a JSON object")
    return data


def _side_row_from_diff(row: dict[str, Any], side: str) -> dict[str, Any] | None:
    status = (row.get("status") or {}).get(side)
    if status is None:
        return None
    case_id, replica, step_id = row["key"]
    result: dict[str, Any] = {
        "case_id": case_id,
        "replica": replica,
        "step_id": step_id,
        "status": status,
    }
    assertions = (row.get("assertions") or {}).get(side)
    if assertions is not None:
        result["assertions"] = assertions
    flow_sha = (row.get("flow_sha256") or {}).get(side)
    if flow_sha is not None:
        result["flow_sha256"] = flow_sha
    timing = (row.get("timing") or {}).get(side)
    if timing is not None:
        result["elapsed_ns"] = timing
    frame = (row.get("frames") or {}).get(side)
    if isinstance(frame, dict):
        if frame.get("path") is not None:
            result["frame_path"] = frame["path"]
        if frame.get("sha256") is not None:
            result["frame_sha256"] = frame["sha256"]
        if frame.get("dimensions") is not None:
            result["frame_dimensions"] = frame["dimensions"]
    return result


def evaluate_bundles(
    base_dir: str | Path,
    branch_dir: str | Path,
    *,
    version: str,
    base_digest: str,
    candidate_digest: str,
    terminal_verdict: str | None = None,
) -> dict[str, Any]:
    """Compare two approved local evidence bundles and evaluate a static review report."""

    diff_report = diff_bundles(base_dir, branch_dir)
    base_rows: list[dict[str, Any]] = []
    branch_rows: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    branch_statuses: list[str] = []

    for idx, row in enumerate(diff_report.get("rows", [])):
        b_row = _side_row_from_diff(row, "base")
        c_row = _side_row_from_diff(row, "branch")
        if b_row is not None:
            base_rows.append(b_row)
        if c_row is not None:
            branch_rows.append(c_row)
            branch_statuses.append(str(c_row["status"]))

        case_id, _replica, step_id = row["key"]
        change = row.get("change")
        if change == "same":
            continue
        change_kind = row.get("change_kind")
        if change_kind in {"status", "assertions", "missing"}:
            kind = "assertion_failed" if change_kind == "assertions" else "status_failed"
        elif change_kind == "frame":
            kind = "frame_diff"
        else:
            kind = "log"

        event_step_id = step_id if all(ev["step_id"] != step_id for ev in events) else f"{step_id}.{idx}"
        event: dict[str, Any] = {
            "step_id": event_step_id,
            "kind": kind,
            "case_id": case_id,
            "message": f"bundle diff change={change} kind={change_kind}",
        }
        assertions = (row.get("assertions") or {}).get("branch") or []
        for assertion in assertions:
            if isinstance(assertion, dict) and assertion.get("status") != "passed" and isinstance(assertion.get("id"), str):
                event["assertion_id"] = assertion["id"]
                break
        events.append(event)

    if terminal_verdict is None:
        if any(s in {"failed", "infrastructure_error", "failed_to_record"} for s in branch_statuses):
            derived_verdict = "failed"
        elif any(s == "blocked" for s in branch_statuses):
            derived_verdict = "blocked"
        elif any(s == "canceled" for s in branch_statuses):
            derived_verdict = "canceled"
        elif any(s == "unsupported" for s in branch_statuses):
            derived_verdict = "unsupported"
        elif any(s == "inconclusive" for s in branch_statuses) or any(
            row.get("change") == "missing" for row in diff_report.get("rows", [])
        ):
            derived_verdict = "inconclusive"
        elif branch_statuses and all(s == "passed" for s in branch_statuses):
            derived_verdict = "passed"
        else:
            derived_verdict = "inconclusive"
    else:
        derived_verdict = terminal_verdict

    request: dict[str, Any] = {
        "schema": 1,
        "version": version,
        "base_digest": base_digest,
        "candidate_digest": candidate_digest,
        "terminal_verdict": derived_verdict,
        "events": events,
        "base_rows": base_rows,
        "branch_rows": branch_rows,
    }
    return evaluate(request)


def write_html_atomic(path: str | Path, html_text: str) -> Path:
    """Write a rendered offline HTML document atomically without following symlinks."""

    if not isinstance(html_text, str):
        raise ValueError("html_text must be a string")
    target = Path(path)
    parent = _safe_parent(target)
    if target.is_symlink():
        raise ValueError("HTML output target must not be a symlink")
    data = html_text.encode("utf-8")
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


def write_report(path: str | Path, report: dict[str, Any]) -> Path:
    """Write a static review JSON report atomically."""

    return write_json_atomic(path, report)
