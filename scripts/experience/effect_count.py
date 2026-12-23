"""Count distinct committed fixture effects after a lost reply."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

from ..suite_io import MIB, decode, encode
from .contracts import identifier
from .replay import contains_credential_literal

MAX_LOG_BYTES = MIB
_REPLY_STATUSES = {"acknowledged", "lost", "failed"}
_REQUEST_KEYS = {
    "schema",
    "actor",
    "operation",
    "expected_effects",
    "accepted_attempts",
    "reply_status",
    "observer_available",
    "window_complete",
    "events",
    "rows",
}
_EVENT_KEYS = {"commit_id", "operation", "actor", "committed"}


def _safe_id(value: Any, name: str) -> str:
    safe = identifier(value)
    if contains_credential_literal(safe):
        raise ValueError(f"credential-like identifier in {name}")
    return safe


def normalize_events(
    raw_events: list[dict[str, Any]],
    *,
    id_field: str,
    op_field: str,
    actor_field: str | None = None,
    committed_field: str | None = None,
) -> list[dict[str, Any]]:
    """Translate an external event log schema into normalized effect records."""

    if not isinstance(raw_events, list):
        raise ValueError("raw_events must be a list")
    normalized: list[dict[str, Any]] = []
    for item in raw_events:
        if not isinstance(item, dict):
            raise ValueError("raw event entry must be an object")
        if id_field not in item or op_field not in item:
            raise ValueError("raw event missing id or operation field")
        committed = True if committed_field is None else item.get(committed_field)
        if type(committed) is not bool:
            raise ValueError("committed flag must be boolean")
        record: dict[str, Any] = {
            "commit_id": _safe_id(item[id_field], id_field),
            "operation": _safe_id(item[op_field], op_field),
            "committed": committed,
        }
        if actor_field is not None:
            if actor_field not in item:
                raise ValueError("raw event missing actor field")
            record["actor"] = _safe_id(item[actor_field], actor_field)
        normalized.append(record)
    return normalized


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Classify committed fixture events as zero, once, duplicate, or unknown."""

    if not isinstance(request, dict) or request.keys() - _REQUEST_KEYS:
        raise ValueError("invalid effect count request")
    if type(request.get("schema")) is not int or request["schema"] != 1:
        raise ValueError("effect count request requires schema 1")

    operation = _safe_id(request.get("operation"), "operation")
    actor = _safe_id(request["actor"], "actor") if request.get("actor") is not None else None

    expected_effects = request.get("expected_effects", 1)
    if type(expected_effects) is not int or expected_effects < 0:
        raise ValueError("expected_effects must be a non-negative integer")

    accepted_attempts = request.get("accepted_attempts", 1)
    if type(accepted_attempts) is not int or accepted_attempts < 0:
        raise ValueError("accepted_attempts must be a non-negative integer")

    reply_status = request.get("reply_status", "lost")
    if reply_status not in _REPLY_STATUSES:
        raise ValueError("reply_status must be acknowledged, lost, or failed")

    observer_available = request.get("observer_available", True)
    if type(observer_available) is not bool:
        raise ValueError("observer_available must be boolean")

    window_complete = request.get("window_complete", True)
    if type(window_complete) is not bool:
        raise ValueError("window_complete must be boolean")

    rows = request.get("rows")
    if rows is not None and (type(rows) is not int or rows < 0):
        raise ValueError("rows must be a non-negative integer or null")

    raw_events = request.get("events")
    if not observer_available or raw_events is None:
        return {
            "schema": 1,
            "actor": actor,
            "operation": operation,
            "accepted_attempts": accepted_attempts,
            "reply_status": reply_status,
            "expected_effects": expected_effects,
            "distinct_effects": None,
            "commit_ids": None,
            "raw_deliveries": None,
            "replayed_deliveries": None,
            "final_rows": rows,
            "window_complete": window_complete,
            "classification": "unknown",
            "outcome": "inconclusive",
            "reason": "observer_unavailable",
            "live_execution": "not_performed",
        }

    if not isinstance(raw_events, list):
        raise ValueError("events must be a list")

    matched_commit_ids: list[str] = []
    for entry in raw_events:
        if isinstance(entry, str):
            matched_commit_ids.append(_safe_id(entry, "event"))
        elif isinstance(entry, dict):
            if not {"commit_id", "operation"} <= entry.keys() or entry.keys() - _EVENT_KEYS:
                raise ValueError("structured event requires commit_id and operation")
            commit_id = _safe_id(entry["commit_id"], "commit_id")
            ev_op = _safe_id(entry["operation"], "operation")
            committed = entry.get("committed", True)
            if type(committed) is not bool:
                raise ValueError("event committed flag must be boolean")
            ev_actor = _safe_id(entry["actor"], "actor") if entry.get("actor") is not None else None
            if ev_actor is not None and actor is None:
                raise ValueError("request must specify actor when events carry actor identity")
            if actor is not None and ev_actor is None:
                raise ValueError("structured event must specify actor when request specifies actor")
            if not committed or ev_op != operation:
                continue
            if actor is not None and ev_actor != actor:
                continue
            matched_commit_ids.append(commit_id)
        else:
            raise ValueError("event entry must be a commit ID string or structured object")

    distinct_commit_ids = list(dict.fromkeys(matched_commit_ids))
    raw_deliveries = len(matched_commit_ids)
    distinct_effects = len(distinct_commit_ids)
    replayed_deliveries = raw_deliveries - distinct_effects

    if distinct_effects > expected_effects:
        classification = "duplicate" if distinct_effects >= 2 else "once"
        outcome = "failed"
        reason: str | None = "duplicate_commit" if distinct_effects >= 2 else "unexpected_commit"
    elif not window_complete:
        classification = "unknown"
        outcome = "inconclusive"
        reason = "incomplete_observation_window"
    else:
        if distinct_effects == 0:
            classification = "zero"
        elif distinct_effects == 1:
            classification = "once"
        else:
            classification = "duplicate"

        if distinct_effects < expected_effects:
            outcome = "failed"
            reason = "missing_commit"
        elif rows is not None and rows != expected_effects:
            outcome = "failed"
            reason = "row_count_mismatch"
        else:
            outcome = "passed"
            reason = None

    return {
        "schema": 1,
        "actor": actor,
        "operation": operation,
        "accepted_attempts": accepted_attempts,
        "reply_status": reply_status,
        "expected_effects": expected_effects,
        "distinct_effects": distinct_effects,
        "commit_ids": distinct_commit_ids,
        "raw_deliveries": raw_deliveries,
        "replayed_deliveries": replayed_deliveries,
        "final_rows": rows,
        "window_complete": window_complete,
        "classification": classification,
        "outcome": outcome,
        "reason": reason,
        "live_execution": "not_performed",
    }


def append_event(log_path: str | Path, event: dict[str, Any]) -> None:
    """Append one validated event record to a private append-only JSONL log."""

    if not isinstance(event, dict) or not {"commit_id", "operation"} <= event.keys() or event.keys() - _EVENT_KEYS:
        raise ValueError("invalid effect event")
    _safe_id(event["commit_id"], "commit_id")
    _safe_id(event["operation"], "operation")
    if event.get("actor") is not None:
        _safe_id(event["actor"], "actor")
    if "committed" in event and type(event["committed"]) is not bool:
        raise ValueError("committed must be boolean")

    target = Path(log_path)
    if target.is_symlink():
        raise ValueError("event log path must not be a symlink")
    data = encode(event)
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_APPEND
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    fd = os.open(target, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("event log must be a regular file")
        if info.st_size + len(data) > MAX_LOG_BYTES:
            raise ValueError("event log exceeds size limit")
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("short event log write")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


def read_event_log(log_path: str | Path) -> list[dict[str, Any]]:
    """Read a bounded append-only JSONL event log without following symlinks."""

    target = Path(log_path)
    fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_LOG_BYTES:
            raise ValueError("event log must be a bounded regular file")
        raw = stream.read(MAX_LOG_BYTES + 1)
        if len(raw) > MAX_LOG_BYTES:
            raise ValueError("event log exceeds size limit")
    events: list[dict[str, Any]] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        item = decode(line)
        if not isinstance(item, dict):
            raise ValueError("event log line must be a JSON object")
        events.append(item)
    return events
