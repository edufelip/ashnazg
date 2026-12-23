"""Offline, zero-network static PR review walkthroughs."""

from __future__ import annotations

import hashlib
import html
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .contracts import (
    RECORD_STATUSES,
    SHA256_RE,
    _safe_parent,
    identifier,
    is_relative_path,
)
from .divergence import build_report as build_divergence_report
from .replay import contains_credential_literal

SCHEMA_VERSION = 1
OFFLINE_LABEL = "OFFLINE STATIC REVIEW"
OFFLINE_BANNER = "OFFLINE STATIC REVIEW — NO LIVE DEVICE OR RUNNER CONNECTION"

_TOP_LEVEL_KEYS = {
    "schema",
    "version",
    "base_digest",
    "candidate_digest",
    "verdict",
    "cases",
    "divergence_rows",
}
_REQUIRED_TOP_LEVEL_KEYS = _TOP_LEVEL_KEYS - {"divergence_rows"}
_VERDICTS = {"passed", "failed", "inconclusive", "blocked"}
_CASE_KEYS = {"case_id", "base_status", "candidate_status", "changed", "events"}
_REQUIRED_CASE_KEYS = {"case_id", "base_status", "candidate_status", "events"}
_EVENT_KEYS = {
    "step_id",
    "kind",
    "status",
    "message",
    "assertion_id",
    "base_frame",
    "candidate_frame",
}
_REQUIRED_EVENT_KEYS = {"step_id", "kind", "status"}
_EVENT_STATUSES = {"passed", "failed", "inconclusive", "observed"}
_VISUAL_KINDS = {"color_change", "frame_change"}
_FRAME_KEYS = {"state", "asset", "sha256", "reason"}
_FRAME_STATES = {"present", "withheld", "missing"}
_DATA_URI_RE = re.compile(r"^data:image/(?:png|svg\+xml);base64,[A-Za-z0-9+/=]+\Z")
_URL_SCHEME_RE = re.compile(r"(?i)^(?:https?|file)://|^//")
_EMBEDDED_URL_RE = re.compile(r"(?i)(?:https?|file)://[^\s\"'<>\\]+")
_PROTO_REL_URL_RE = re.compile(
    r"(?<![A-Za-z0-9:/])//[A-Za-z0-9.-]+(?::\d+)?(?:/[^\s\"'<>\\]*)?"
)
_DQ_STR = r'"(?:\\[\s\S]|[^"\\])*(?:"|\\?$)'
_SQ_STR = r"'(?:\\[\s\S]|[^'\\])*(?:'|\\?$)"
_SECRET_KEYS = r"api[-_]?key|apikey|passwd|password|secret|token|authorization|set-cookie|cookie"
_AUTH_HEADER_RE = re.compile(
    rf"(?i)(?:(?P<q>[\"'])authorization(?P=q)\s*(?:=|:)\s*(?:{_DQ_STR}|{_SQ_STR})"
    rf"|\bauthorization\s*(?:=|:)\s*(?:digest\s+[^\r\n;]+|(?:bearer|basic|token)\s+(?:{_DQ_STR}|{_SQ_STR}|[^\s,;\"'<>]+)))"
)
_BEARER_RE = re.compile(
    rf"(?i)\bbearer\s+(?:{_DQ_STR}|{_SQ_STR}|[^\s,;\"'<>]+)"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_POSIX_PATH_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s(\"'=:,]))/(?:Users|home|tmp|var|private|opt|etc)/[^\s\"'<>),;]+"
)
_WINDOWS_PATH_RE = re.compile(r"\b[A-Za-z]:\\[^\s\"'<>),;]+")
_EXTRA_SECRET_RE = re.compile(
    rf"(?i)(?:(?P<q>[\"'])(?P<k>[A-Za-z0-9._-]*(?:{_SECRET_KEYS})[A-Za-z0-9._-]*)(?P=q)\s*(?:=|:)\s*(?:{_DQ_STR}|{_SQ_STR}|[^&\s,;\"'<>]+)"
    rf"|\b(?P<k2>[A-Za-z0-9_-]*(?:{_SECRET_KEYS})[A-Za-z0-9_-]*)\b\s*(?:=|:)\s*(?:{_DQ_STR}|{_SQ_STR}|[^&\s,;\"'<>]+)"
    rf"|\b(?P<k3>{_SECRET_KEYS})\b\s+(?:{_DQ_STR}|{_SQ_STR}|[^&\s,;\"'<>]+))"
)
_MAX_MESSAGE_CHARS = 2048


def _safe_id(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string identifier")
    cleaned = identifier(value)
    if contains_credential_literal(cleaned):
        raise ValueError(f"{field} must not contain a credential literal")
    return cleaned


def _safe_sha256(value: Any, field: str) -> str:
    if not isinstance(value, str) or SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{field} must be 64 lowercase hexadecimal characters")
    return value


def _scrub_message(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("event message must be a string")
    if len(value) > _MAX_MESSAGE_CHARS:
        raise ValueError("event message exceeds size limit")
    cleaned = _EMBEDDED_URL_RE.sub("<redacted-url>", value)
    cleaned = _PROTO_REL_URL_RE.sub("<redacted-url>", cleaned)
    cleaned = _AUTH_HEADER_RE.sub(
        lambda m: (
            f"{m.group('q')}Authorization{m.group('q')}: {m.group('q')}<redacted>{m.group('q')}"
            if m.group("q")
            else "Authorization=<redacted>"
        ),
        cleaned,
    )
    cleaned = _BEARER_RE.sub("Bearer <redacted>", cleaned)
    cleaned = _EXTRA_SECRET_RE.sub(
        lambda m: (
            f"{m.group('q')}{m.group('k')}{m.group('q')}: {m.group('q')}<redacted>{m.group('q')}"
            if m.group("q")
            else f"{m.group('k2') or m.group('k3')}=<redacted>"
        ),
        cleaned,
    )
    cleaned = _EMAIL_RE.sub("<redacted-email>", cleaned)
    cleaned = _POSIX_PATH_RE.sub("<redacted-path>", cleaned)
    cleaned = _WINDOWS_PATH_RE.sub("<redacted-path>", cleaned)
    return cleaned


def _normalize_frame(value: Any, field: str) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - _FRAME_KEYS:
        raise ValueError(f"{field} must be an object with supported frame keys")
    state = value.get("state")
    if not isinstance(state, str) or state not in _FRAME_STATES:
        raise ValueError(f"{field}.state must be present, withheld, or missing")

    raw_asset = value.get("asset")
    asset: str | None = None
    if raw_asset is not None:
        if not isinstance(raw_asset, str):
            raise ValueError(f"{field}.asset must be a string")
        if _URL_SCHEME_RE.match(raw_asset):
            raise ValueError(f"{field}.asset must not be an external or file URL")
        if state != "present":
            raise ValueError(f"{field}.asset is only allowed when state is present")
        if _DATA_URI_RE.fullmatch(raw_asset) is not None:
            asset = raw_asset
        elif is_relative_path(raw_asset) and not contains_credential_literal(raw_asset):
            asset = raw_asset
        else:
            raise ValueError(
                f"{field}.asset must be a bundled image data URI or safe relative path"
            )

    raw_sha = value.get("sha256")
    digest = _safe_sha256(raw_sha, f"{field}.sha256") if raw_sha is not None else None
    raw_reason = value.get("reason")
    reason = _safe_id(raw_reason, f"{field}.reason") if raw_reason is not None else None

    if state in {"withheld", "missing"}:
        return {
            "state": state,
            "asset": None,
            "sha256": digest,
            "reason": reason,
            "visible_placeholder": state,
        }
    return {
        "state": state,
        "asset": asset,
        "sha256": digest,
        "reason": reason,
        "visible_placeholder": None,
    }


def _select_event_index(events: list[dict[str, Any]]) -> int | None:
    if not events:
        return None
    for idx, ev in enumerate(events):
        if ev["kind"] == "assertion_failed" or ev["status"] == "failed":
            return idx
    for idx, ev in enumerate(events):
        if ev["status"] == "inconclusive":
            return idx
    for idx, ev in enumerate(events):
        if ev["kind"] in _VISUAL_KINDS:
            return idx
    return 0


def _frame_placeholder(event: dict[str, Any] | None) -> str | None:
    if event is None:
        return None
    states = [
        event[side]["state"]
        for side in ("candidate_frame", "base_frame")
        if event.get(side) is not None
    ]
    if "withheld" in states:
        return "withheld"
    if "missing" in states:
        return "missing"
    return None


def _normalize_case(raw_case: Any, seen_case_ids: set[str]) -> dict[str, Any]:
    if not isinstance(raw_case, dict):
        raise ValueError("each case must be an object")
    if set(raw_case) - _CASE_KEYS:
        raise ValueError("case contains unknown keys")
    missing = _REQUIRED_CASE_KEYS - set(raw_case)
    if missing:
        raise ValueError(f"case missing required keys: {', '.join(sorted(missing))}")

    case_id = _safe_id(raw_case["case_id"], "case_id")
    if case_id in seen_case_ids:
        raise ValueError(f"duplicate case_id: {case_id}")
    seen_case_ids.add(case_id)

    base_status = raw_case["base_status"]
    candidate_status = raw_case["candidate_status"]
    if not isinstance(base_status, str) or base_status not in RECORD_STATUSES:
        raise ValueError("base_status must be a valid evidence status")
    if not isinstance(candidate_status, str) or candidate_status not in RECORD_STATUSES:
        raise ValueError("candidate_status must be a valid evidence status")

    raw_events = raw_case["events"]
    if not isinstance(raw_events, list):
        raise ValueError("case events must be a list")

    seen_steps: set[str] = set()
    events: list[dict[str, Any]] = []
    for idx, raw_ev in enumerate(raw_events):
        if not isinstance(raw_ev, dict):
            raise ValueError("each event must be an object")
        if set(raw_ev) - _EVENT_KEYS:
            raise ValueError("event contains unknown keys")
        missing_ev = _REQUIRED_EVENT_KEYS - set(raw_ev)
        if missing_ev:
            raise ValueError(f"event missing required keys: {', '.join(sorted(missing_ev))}")

        step_id = _safe_id(raw_ev["step_id"], "step_id")
        if step_id in seen_steps:
            raise ValueError(f"duplicate step_id in {case_id}: {step_id}")
        seen_steps.add(step_id)

        kind = _safe_id(raw_ev["kind"], "kind")
        status = raw_ev["status"]
        if not isinstance(status, str) or status not in _EVENT_STATUSES:
            raise ValueError("event status must be passed, failed, inconclusive, or observed")

        raw_assertion_id = raw_ev.get("assertion_id")
        assertion_id = (
            _safe_id(raw_assertion_id, "assertion_id")
            if raw_assertion_id is not None
            else None
        )
        message = _scrub_message(raw_ev.get("message"))
        base_frame = _normalize_frame(raw_ev.get("base_frame"), "base_frame")
        candidate_frame = _normalize_frame(raw_ev.get("candidate_frame"), "candidate_frame")

        events.append(
            {
                "index": idx,
                "anchor": f"case-{case_id}-step-{idx}",
                "step_id": step_id,
                "kind": kind,
                "status": status,
                "message": message,
                "assertion_id": assertion_id,
                "base_frame": base_frame,
                "candidate_frame": candidate_frame,
            }
        )

    if "changed" in raw_case:
        changed = raw_case["changed"]
        if type(changed) is not bool:
            raise ValueError("case changed must be a boolean")
    else:
        changed = (
            base_status != candidate_status
            or any(
                ev["status"] in {"failed", "inconclusive"}
                or ev["kind"] in {"assertion_failed", *_VISUAL_KINDS}
                for ev in events
            )
        )

    selected_index = _select_event_index(events)
    selected_event = events[selected_index] if selected_index is not None else None
    has_failed_event = any(
        ev["kind"] == "assertion_failed" or ev["status"] == "failed" for ev in events
    )
    return {
        "case_id": case_id,
        "base_status": base_status,
        "candidate_status": candidate_status,
        "changed": changed,
        "has_failed_event": has_failed_event,
        "selected_index": selected_index,
        "selected_step_id": selected_event["step_id"] if selected_event else None,
        "selected_assertion_id": selected_event["assertion_id"] if selected_event else None,
        "visible_placeholder": _frame_placeholder(selected_event),
        "events": events,
    }


def _outcome_for_verdict(verdict: str) -> str:
    if verdict == "passed":
        return "passed"
    if verdict == "inconclusive":
        return "inconclusive"
    return "failed"


def _synthesize_first_divergence(case: dict[str, Any]) -> dict[str, Any] | None:
    idx = case["selected_index"]
    if idx is None and not case["changed"]:
        return None
    event = case["events"][idx] if idx is not None else None
    return {
        "key": [case["case_id"], 0, event["step_id"] if event else "case"],
        "kind": event["kind"] if event else "status",
        "status": {"base": case["base_status"], "branch": case["candidate_status"]},
        "step_id": event["step_id"] if event else None,
        "assertion_id": event["assertion_id"] if event else None,
        "anchor": event["anchor"] if event else f"case-{case['case_id']}",
    }


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Validate and summarize an offline PR review walkthrough in memory."""

    if not isinstance(request, dict):
        raise ValueError("static review request must be an object")
    if set(request) - _TOP_LEVEL_KEYS:
        raise ValueError("static review request contains unknown keys")
    missing = _REQUIRED_TOP_LEVEL_KEYS - set(request)
    if missing:
        raise ValueError(
            f"static review request missing required keys: {', '.join(sorted(missing))}"
        )

    schema = request["schema"]
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ValueError("static review request requires integer schema 1")

    version = _safe_id(request["version"], "version")
    base_digest = _safe_sha256(request["base_digest"], "base_digest")
    candidate_digest = _safe_sha256(request["candidate_digest"], "candidate_digest")

    verdict = request["verdict"]
    if not isinstance(verdict, str) or verdict not in _VERDICTS:
        raise ValueError("verdict must be passed, failed, inconclusive, or blocked")

    raw_cases = request["cases"]
    if not isinstance(raw_cases, list) or not raw_cases:
        raise ValueError("cases must be a non-empty list")

    seen_case_ids: set[str] = set()
    cases = [_normalize_case(raw_case, seen_case_ids) for raw_case in raw_cases]

    changed_cases = [case["case_id"] for case in cases if case["changed"]]
    unchanged_cases = [case["case_id"] for case in cases if not case["changed"]]

    missing_evidence: list[dict[str, Any]] = []
    for case in cases:
        for ev in case["events"]:
            for side in ("base_frame", "candidate_frame"):
                frame = ev.get(side)
                if frame is not None and frame["state"] in {"withheld", "missing"}:
                    missing_evidence.append(
                        {
                            "case_id": case["case_id"],
                            "step_id": ev["step_id"],
                            "side": "base" if side == "base_frame" else "candidate",
                            "state": frame["state"],
                            "reason": frame["reason"],
                        }
                    )

    primary_case = next(
        (case for case in cases if case["changed"] and case["has_failed_event"]),
        None,
    )
    if primary_case is None:
        primary_case = next((case for case in cases if case["has_failed_event"]), None)
    if primary_case is None:
        primary_case = next((case for case in cases if case["changed"]), None)
    if primary_case is None:
        primary_case = cases[0]

    first_divergence: dict[str, Any] | None = None
    if "divergence_rows" in request and request["divergence_rows"] is not None:
        raw_div = request["divergence_rows"]
        if not isinstance(raw_div, dict) or set(raw_div) != {"base", "branch"}:
            raise ValueError("divergence_rows must be an object with base and branch lists")
        if not isinstance(raw_div["base"], list) or not isinstance(raw_div["branch"], list):
            raise ValueError("divergence_rows base and branch must be lists")
        div_report = build_divergence_report(raw_div["base"], raw_div["branch"])
        first_divergence = div_report["first_divergence"]
    else:
        first_divergence = _synthesize_first_divergence(primary_case)

    report: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "offline_label": OFFLINE_LABEL,
        "version": version,
        "base_digest": base_digest,
        "candidate_digest": candidate_digest,
        "verdict": verdict,
        "selected_case_id": primary_case["case_id"],
        "selected_index": primary_case["selected_index"],
        "selected_step_id": primary_case["selected_step_id"],
        "selected_assertion_id": primary_case["selected_assertion_id"],
        "visible_placeholder": primary_case["visible_placeholder"],
        "first_divergence": first_divergence,
        "changed_cases": changed_cases,
        "unchanged_cases": unchanged_cases,
        "cases": cases,
        "missing_evidence": missing_evidence,
        "outcome": _outcome_for_verdict(verdict),
        "live_execution": "not_performed",
    }
    report["html_sha256"] = hashlib.sha256(render_html(report).encode("utf-8")).hexdigest()
    return report


def _resolve_divergence_anchor(
    first_div: dict[str, Any], cases: list[dict[str, Any]]
) -> str | None:
    case_ids = {str(c["case_id"]) for c in cases}
    step_anchors = {
        (str(c["case_id"]), str(ev["step_id"])): f"case-{c['case_id']}-step-{ev['index']}"
        for c in cases
        for ev in c.get("events", [])
    }
    valid_anchors = set(step_anchors.values()) | {f"case-{cid}" for cid in case_ids}

    raw_anchor = first_div.get("anchor")
    if isinstance(raw_anchor, str) and raw_anchor in valid_anchors:
        return raw_anchor

    key = first_div.get("key")
    if isinstance(key, (list, tuple)) and len(key) >= 3:
        cid, step_id = str(key[0]), str(key[2])
        if (cid, step_id) in step_anchors:
            return step_anchors[(cid, step_id)]
        if cid in case_ids:
            return f"case-{cid}"

    return None


def _render_frame_slot(side: str, frame: dict[str, Any] | None) -> str:
    label = html.escape(side, quote=True)
    if frame is None:
        return (
            f'<div class="frame-slot frame-none">'
            f'<div class="frame-label">{label}</div>'
            f'<div class="frame-placeholder">no frame recorded</div>'
            f"</div>"
        )
    state = frame["state"]
    esc_state = html.escape(state, quote=True)
    sha_html = (
        f'<div class="frame-meta">sha256: <code>{html.escape(frame["sha256"], quote=True)}</code></div>'
        if frame.get("sha256")
        else ""
    )
    reason_html = (
        f'<div class="frame-meta">reason: {html.escape(frame["reason"], quote=True)}</div>'
        if frame.get("reason")
        else ""
    )
    if state in {"withheld", "missing"}:
        return (
            f'<div class="frame-slot frame-{esc_state}">'
            f'<div class="frame-label">{label} · <span class="badge badge-{esc_state}">{esc_state}</span></div>'
            f'<div class="frame-placeholder">frame {esc_state} (offline placeholder)</div>'
            f"{reason_html}{sha_html}"
            f"</div>"
        )
    asset = frame.get("asset")
    if isinstance(asset, str) and _DATA_URI_RE.fullmatch(asset) is not None:
        body = f'<img src="{html.escape(asset, quote=True)}" alt="{label} frame">'
    elif isinstance(asset, str):
        body = f'<div class="frame-placeholder">bundled asset: <code>{html.escape(asset, quote=True)}</code></div>'
    else:
        body = '<div class="frame-placeholder">present (metadata only)</div>'
    return (
        f'<div class="frame-slot frame-present">'
        f'<div class="frame-label">{label} · <span class="badge badge-present">present</span></div>'
        f"{body}{sha_html}{reason_html}"
        f"</div>"
    )


def render_html(report: dict[str, Any]) -> str:
    """Render a self-contained, zero-script, zero-network offline HTML review."""

    if not isinstance(report, dict) or report.get("schema") != SCHEMA_VERSION:
        raise ValueError("invalid static review report")
    cases = report.get("cases")
    if not isinstance(cases, list):
        raise ValueError("invalid static review report cases")

    esc_version = html.escape(str(report["version"]), quote=True)
    esc_verdict = html.escape(str(report["verdict"]), quote=True)
    esc_base = html.escape(str(report["base_digest"]), quote=True)
    esc_cand = html.escape(str(report["candidate_digest"]), quote=True)
    esc_selected_case = html.escape(str(report.get("selected_case_id") or "none"), quote=True)
    esc_selected_step = html.escape(str(report.get("selected_step_id") or "none"), quote=True)
    esc_selected_assertion = html.escape(str(report.get("selected_assertion_id") or "none"), quote=True)
    esc_placeholder = html.escape(str(report.get("visible_placeholder") or "none"), quote=True)

    first_div = report.get("first_divergence")
    if isinstance(first_div, dict):
        div_key = " / ".join(str(part) for part in first_div.get("key", []))
        div_kind = str(first_div.get("kind") or "change")
        div_text = html.escape(f"{div_key} ({div_kind})", quote=True)
        div_anchor = _resolve_divergence_anchor(first_div, cases)
        if div_anchor is not None:
            div_html = f'<a href="#{html.escape(div_anchor, quote=True)}">{div_text}</a>'
        else:
            div_html = div_text
    else:
        div_html = "none"

    changed_list = report.get("changed_cases") or []
    unchanged_list = report.get("unchanged_cases") or []
    missing_list = report.get("missing_evidence") or []

    unchanged_items = "".join(
        f'<li><a href="#case-{html.escape(str(cid), quote=True)}">{html.escape(str(cid), quote=True)}</a></li>'
        for cid in unchanged_list
    ) or "<li>none</li>"

    missing_items = "".join(
        f"<li>{html.escape(str(item.get('case_id')), quote=True)} / "
        f"{html.escape(str(item.get('step_id')), quote=True)} "
        f"({html.escape(str(item.get('side')), quote=True)}: "
        f"{html.escape(str(item.get('state')), quote=True)}"
        f"{', ' + html.escape(str(item.get('reason')), quote=True) if item.get('reason') else ''})</li>"
        for item in missing_list
    ) or "<li>none</li>"

    case_sections: list[str] = []
    for case in cases:
        cid = str(case["case_id"])
        esc_cid = html.escape(cid, quote=True)
        selected_idx = case.get("selected_index")
        tag = "changed" if case.get("changed") else "unchanged"
        steps_html: list[str] = []
        for ev in case.get("events", []):
            ev_idx = ev["index"]
            anchor = html.escape(f"case-{cid}-step-{ev_idx}", quote=True)
            is_selected = selected_idx == ev_idx
            cls = "step step-selected" if is_selected else "step"
            esc_step_id = html.escape(str(ev["step_id"]), quote=True)
            esc_kind = html.escape(str(ev["kind"]), quote=True)
            esc_status = html.escape(str(ev["status"]), quote=True)
            assertion_html = (
                f'<span class="meta">assertion: <code>{html.escape(str(ev["assertion_id"]), quote=True)}</code></span>'
                if ev.get("assertion_id")
                else ""
            )
            msg_html = (
                f'<pre class="log-message">{html.escape(str(ev["message"]), quote=True)}</pre>'
                if ev.get("message") is not None
                else ""
            )
            selected_badge = '<span class="badge badge-selected">selected</span>' if is_selected else ""
            base_slot = _render_frame_slot("base", ev.get("base_frame"))
            cand_slot = _render_frame_slot("candidate", ev.get("candidate_frame"))
            steps_html.append(
                f'<article id="{anchor}" class="{cls}">'
                f'<header class="step-head">'
                f'<strong>#{ev_idx} · {esc_step_id}</strong> '
                f'<span class="badge">{esc_kind}</span> '
                f'<span class="badge badge-{esc_status}">{esc_status}</span> '
                f"{selected_badge}{assertion_html}"
                f"</header>"
                f"{msg_html}"
                f'<div class="frames-grid">{base_slot}{cand_slot}</div>'
                f"</article>"
            )
        steps_body = "".join(steps_html) or '<p class="muted">No events recorded.</p>'
        case_sections.append(
            f'<section id="case-{esc_cid}" class="panel case-{tag}">'
            f"<h2>{esc_cid} "
            f'<span class="badge">{tag}</span> '
            f'<span class="meta">{html.escape(str(case["base_status"]), quote=True)} → '
            f'{html.escape(str(case["candidate_status"]), quote=True)}</span></h2>'
            f"{steps_body}</section>"
        )

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" '
        'content="default-src \'none\'; img-src data:; style-src \'unsafe-inline\'">'
        f"<title>{html.escape(OFFLINE_LABEL, quote=True)} · {esc_version}</title>"
        "<style>"
        "body{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;margin:0;padding:16px;color:#18181b;background:#f4f4f5;line-height:1.45}"
        ".offline-banner{background:#fef3c7;border:2px solid #b45309;color:#78350f;padding:12px 16px;font-weight:700;margin-bottom:16px;letter-spacing:0.02em}"
        ".panel{background:#fff;border:1px solid #d4d4d8;padding:14px 16px;margin-bottom:16px}"
        "h1,h2,h3{margin:0 0 10px 0}"
        "dl{display:grid;grid-template-columns:180px 1fr;gap:4px 12px;margin:0}dt{font-weight:700}dd{margin:0;word-break:break-all}"
        ".step{border:1px solid #e4e4e7;padding:12px;margin-top:12px;background:#fafafa}"
        ".step-selected{border:2px solid #b91c1c;background:#fef2f2}"
        ".step-head{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:8px}"
        ".frames-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:8px}"
        ".frame-slot{border:1px dashed #a1a1aa;padding:10px;background:#fff}"
        ".frame-withheld,.frame-missing{border-color:#b45309;background:#fffbeb}"
        ".frame-label{font-weight:700;font-size:12px;margin-bottom:6px}"
        ".frame-placeholder,.frame-meta{font-size:12px;color:#52525b}"
        ".frame-slot img{max-width:100%;height:auto;display:block;border:1px solid #e4e4e7}"
        ".log-message{white-space:pre-wrap;word-break:break-word;background:#f4f4f5;border:1px solid #e4e4e7;padding:8px;margin:8px 0;font-size:12px}"
        ".badge{display:inline-block;padding:1px 6px;border:1px solid #a1a1aa;font-size:11px;background:#fff}"
        ".badge-failed,.badge-selected{border-color:#b91c1c;color:#991b1b;background:#fee2e2}"
        ".badge-passed,.badge-present{border-color:#15803d;color:#166534;background:#dcfce7}"
        ".badge-withheld,.badge-missing,.badge-inconclusive{border-color:#b45309;color:#92400e;background:#fef3c7}"
        ".meta,.muted{font-size:12px;color:#52525b}"
        "a{color:#1d4ed8}"
        "@media (max-width: 640px){body{padding:10px}dl{grid-template-columns:1fr}.frames-grid{grid-template-columns:1fr}}"
        "</style></head><body>"
        f'<div class="offline-banner" role="alert">{html.escape(OFFLINE_BANNER, quote=True)}</div>'
        '<header class="panel">'
        f"<h1>{html.escape(OFFLINE_LABEL, quote=True)} · {esc_version}</h1>"
        "<dl>"
        f"<dt>Verdict</dt><dd>{esc_verdict}</dd>"
        f"<dt>Base digest</dt><dd><code>{esc_base}</code></dd>"
        f"<dt>Candidate digest</dt><dd><code>{esc_cand}</code></dd>"
        f"<dt>First divergence</dt><dd>{div_html}</dd>"
        f"<dt>Selected case</dt><dd>{esc_selected_case}</dd>"
        f"<dt>Selected step</dt><dd>{esc_selected_step}</dd>"
        f"<dt>Selected assertion</dt><dd>{esc_selected_assertion}</dd>"
        f"<dt>Visible placeholder</dt><dd>{esc_placeholder}</dd>"
        f"<dt>Changed cases</dt><dd>{len(changed_list)}</dd>"
        f"<dt>Unchanged cases</dt><dd>{len(unchanged_list)}</dd>"
        "</dl></header>"
        '<section class="panel" id="missing-evidence"><h2>Missing &amp; withheld evidence</h2>'
        f"<ul>{missing_items}</ul></section>"
        '<section class="panel" id="unchanged-cases"><h2>Unchanged cases</h2>'
        f"<ul>{unchanged_items}</ul></section>"
        f'<main>{"".join(case_sections)}</main>'
        "</body></html>\n"
    )


def write_html_atomic(path: str | Path, html_text: str) -> Path:
    """Write a rendered offline HTML review atomically with mode 0o600."""

    if not isinstance(html_text, str):
        raise ValueError("html_text must be a string")
    target = Path(path)
    parent = _safe_parent(target)
    if target.is_symlink():
        raise ValueError("static review HTML output must not be a symlink")
    data = html_text.encode("utf-8")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{target.name}.", suffix=".tmp", dir=parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            os.chmod(temporary, 0o600)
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
