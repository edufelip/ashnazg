"""Offline checker for transient privacy violations across account switches (B07).

Zero import-time side effects. ``evaluate(request)`` is pure in-memory and
never mutates its input or performs filesystem, network, subprocess, or device
I/O. Filesystem access lives exclusively in ``load_request`` and
``write_report_atomic``.
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any

from .replay import contains_credential_literal

SCHEMA_VERSION = 1
_MAX_REQUEST_BYTES = 1024 * 1024

_COMPACT_TOP_LEVEL_KEYS = {"schema", "frames", "first_frame"}
_GIVEN_WRAPPER_KEYS = {"schema", "given"}
_GIVEN_KEYS = {"frames", "first_frame"}

_RICH_TOP_LEVEL_KEYS = {
    "schema",
    "accounts",
    "owners",
    "transitions",
    "sampling",
    "frames",
    "dropped_intervals",
}

_TRANSITION_KEYS = {
    "transition_id",
    "from_owner",
    "to_owner",
    "logout_at",
    "switch_at",
    "settled_at",
}

_SAMPLING_KEYS = {
    "expected_interval_ms",
    "max_gap_ms",
    "sample_rate_hz",
    "capture_kind",
}

_FRAME_KEYS = {
    "frame_id",
    "frame_index",
    "timestamp_ms",
    "visible_markers",
    "owner",
    "transition_event",
}

_DROPPED_INTERVAL_KEYS = {"start_ms", "end_ms"}

_CAPTURE_KINDS = {"synthetic", "debug_capture"}

_SECRET_KEY_SUBSTRINGS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "api-key",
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
            key_text = str(key).casefold()
            if any(part in key_text for part in _SECRET_KEY_SUBSTRINGS):
                raise ValueError("credential-like key is not allowed in transient-privacy request")
            _check_no_secrets(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_no_secrets(item)
    elif isinstance(value, str):
        if _TOKEN_PREFIX_RE.search(value) is not None:
            raise ValueError("credential token prefix is not allowed in transient-privacy request")
    if contains_credential_literal(value):
        raise ValueError("credential literal is not allowed in transient-privacy request")


def _strict_int(value: Any, field: str, *, minimum: int | None = None) -> int:
    if type(value) is not int:
        raise ValueError(f"{field} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{field} must be >= {minimum}")
    return value


def _strict_number(
    value: Any,
    field: str,
    *,
    minimum: float | None = None,
    strictly_positive: bool = False,
) -> float | int:
    if type(value) is bool or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite number")
    if not math.isfinite(value):
        raise ValueError(f"{field} must be a finite number")
    if strictly_positive and value <= 0:
        raise ValueError(f"{field} must be > 0")
    if minimum is not None and value < minimum:
        raise ValueError(f"{field} must be >= {minimum}")
    return value


def _non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _reject_unknown_keys(obj: dict[str, Any], allowed: set[str], label: str) -> None:
    unknown = set(obj) - allowed
    if unknown:
        raise ValueError(f"{label} contains unknown keys: {', '.join(sorted(unknown))}")


def _evaluate_compact(frames: list[Any], first_frame: int) -> dict[str, Any]:
    if not frames:
        raise ValueError("frames must be a non-empty list")
    parsed_frames: list[str] = []
    for idx, item in enumerate(frames):
        parsed_frames.append(_non_empty_str(item, f"frames[{idx}]"))

    current_owner: str | None = None
    forbidden_owners: set[str] = set()
    active_transition_id: str | None = None
    switch_count = 0
    violations: list[int] = []
    violation_intervals: list[dict[str, Any]] = []

    for offset, token in enumerate(parsed_frames):
        frame_index = first_frame + offset
        frame_id = f"frame-{frame_index}"
        if token.startswith("switch_to_"):
            target = token[len("switch_to_"):]
            if not target:
                raise ValueError(f"frames[{offset}] switch target must be non-empty")
            switch_count += 1
            active_transition_id = f"switch-{switch_count}"
            if current_owner is not None and current_owner != target:
                forbidden_owners.add(current_owner)
            elif current_owner is not None:
                forbidden_owners.discard(target)
            forbidden_owners.discard(target)
            current_owner = target
            continue
        if token == "logout":
            switch_count += 1
            active_transition_id = f"logout-{switch_count}"
            if current_owner is not None:
                forbidden_owners.add(current_owner)
            current_owner = None
            continue

        if token in forbidden_owners:
            violations.append(frame_index)
            violation_intervals.append(
                {
                    "frame_id": frame_id,
                    "frame_index": frame_index,
                    "timestamp_ms": None,
                    "transition_id": active_transition_id,
                    "forbidden_owner": token,
                    "exposed_markers": [token],
                }
            )
        elif active_transition_id is None:
            current_owner = token

    if violations:
        first = violation_intervals[0]
        outcome = "failed"
        reason = "transient_privacy_violation"
        first_offending_frame_id = first["frame_id"]
        first_offending_frame_index = first["frame_index"]
        continuous_safety_proven = False
    else:
        outcome = "passed"
        reason = "no_transient_privacy_violation"
        first_offending_frame_id = None
        first_offending_frame_index = None
        continuous_safety_proven = True

    return {
        "schema": SCHEMA_VERSION,
        "capture_kind": "synthetic",
        "outcome": outcome,
        "reason": reason,
        "violations": violations,
        "violation_intervals": violation_intervals,
        "first_offending_frame_id": first_offending_frame_id,
        "first_offending_frame_index": first_offending_frame_index,
        "observation_gaps": [],
        "sample_rate_hz": None,
        "coverage_ratio": 1.0,
        "continuous_safety_proven": continuous_safety_proven,
        "live_execution": "not_performed",
    }


def _merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted(intervals, key=lambda pair: (pair[0], pair[1]))
    merged: list[tuple[float, float]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _evaluate_rich(request: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown_keys(request, _RICH_TOP_LEVEL_KEYS, "transient-privacy request")

    has_accounts = "accounts" in request
    has_owners = "owners" in request
    if has_accounts and has_owners:
        raise ValueError("specify only one of 'accounts' or 'owners'")
    if not has_accounts and not has_owners:
        raise ValueError("transient-privacy request requires 'owners' or 'accounts'")

    raw_owners = request["owners"] if has_owners else request["accounts"]
    if not isinstance(raw_owners, dict) or not raw_owners:
        raise ValueError("owners must be a non-empty object")
    owners: dict[str, set[str]] = {}
    for alias, raw_markers in raw_owners.items():
        clean_alias = _non_empty_str(alias, "owners key")
        if not isinstance(raw_markers, list) or not raw_markers:
            raise ValueError(f"owners.{clean_alias} must be a non-empty list")
        marker_set: set[str] = set()
        for m_idx, marker in enumerate(raw_markers):
            clean_marker = _non_empty_str(marker, f"owners.{clean_alias}[{m_idx}]")
            if clean_marker in marker_set:
                raise ValueError(f"owners.{clean_alias} contains duplicate marker ID")
            marker_set.add(clean_marker)
        owners[clean_alias] = marker_set

    raw_transitions = request.get("transitions")
    if not isinstance(raw_transitions, list) or not raw_transitions:
        raise ValueError("transitions must be a non-empty list")
    transitions: list[dict[str, Any]] = []
    seen_transition_ids: set[str] = set()
    for t_idx, raw_t in enumerate(raw_transitions):
        if not isinstance(raw_t, dict):
            raise ValueError(f"transitions[{t_idx}] must be an object")
        _reject_unknown_keys(raw_t, _TRANSITION_KEYS, f"transitions[{t_idx}]")
        from_owner = _non_empty_str(raw_t.get("from_owner"), f"transitions[{t_idx}].from_owner")
        to_owner = _non_empty_str(raw_t.get("to_owner"), f"transitions[{t_idx}].to_owner")
        if from_owner not in owners:
            raise ValueError(f"transitions[{t_idx}].from_owner is unknown")
        if to_owner not in owners:
            raise ValueError(f"transitions[{t_idx}].to_owner is unknown")
        if from_owner == to_owner:
            raise ValueError(f"transitions[{t_idx}] from_owner and to_owner must differ")

        has_logout = "logout_at" in raw_t and raw_t["logout_at"] is not None
        has_switch = "switch_at" in raw_t and raw_t["switch_at"] is not None
        if not has_logout and not has_switch:
            raise ValueError(f"transitions[{t_idx}] requires switch_at or logout_at")
        logout_at = (
            _strict_number(raw_t["logout_at"], f"transitions[{t_idx}].logout_at", minimum=0)
            if has_logout
            else None
        )
        switch_at = (
            _strict_number(raw_t["switch_at"], f"transitions[{t_idx}].switch_at", minimum=0)
            if has_switch
            else logout_at
        )
        if logout_at is not None and switch_at is not None and logout_at > switch_at:
            raise ValueError(f"transitions[{t_idx}].logout_at must be <= switch_at")

        window_start = logout_at if logout_at is not None else switch_at
        assert window_start is not None
        if "settled_at" not in raw_t:
            raise ValueError(f"transitions[{t_idx}].settled_at is required")
        settled_at = _strict_number(raw_t["settled_at"], f"transitions[{t_idx}].settled_at", minimum=0)
        if settled_at < switch_at:
            raise ValueError(f"transitions[{t_idx}].settled_at must be >= switch_at")

        raw_tid = raw_t.get("transition_id")
        transition_id = (
            _non_empty_str(raw_tid, f"transitions[{t_idx}].transition_id")
            if raw_tid is not None
            else f"transition-{t_idx}"
        )
        if transition_id in seen_transition_ids:
            raise ValueError(f"duplicate transition_id: {transition_id}")
        seen_transition_ids.add(transition_id)
        transitions.append(
            {
                "transition_id": transition_id,
                "from_owner": from_owner,
                "to_owner": to_owner,
                "logout_at": logout_at,
                "switch_at": switch_at,
                "window_start": window_start,
                "window_end": settled_at,
            }
        )
    transitions.sort(key=lambda t: (t["window_start"], t["window_end"], t["transition_id"]))

    raw_sampling = request.get("sampling")
    if not isinstance(raw_sampling, dict):
        raise ValueError("sampling must be an object")
    _reject_unknown_keys(raw_sampling, _SAMPLING_KEYS, "sampling")
    expected_interval_ms = _strict_number(
        raw_sampling.get("expected_interval_ms"),
        "sampling.expected_interval_ms",
        strictly_positive=True,
    )
    max_gap_ms = (
        _strict_number(raw_sampling["max_gap_ms"], "sampling.max_gap_ms", strictly_positive=True)
        if "max_gap_ms" in raw_sampling and raw_sampling["max_gap_ms"] is not None
        else 2.0 * expected_interval_ms
    )
    sample_rate_hz = (
        round(
            float(
                _strict_number(
                    raw_sampling["sample_rate_hz"],
                    "sampling.sample_rate_hz",
                    strictly_positive=True,
                )
            ),
            6,
        )
        if "sample_rate_hz" in raw_sampling and raw_sampling["sample_rate_hz"] is not None
        else round(1000.0 / float(expected_interval_ms), 6)
    )
    capture_kind = raw_sampling.get("capture_kind", "synthetic")
    if not isinstance(capture_kind, str) or capture_kind not in _CAPTURE_KINDS:
        raise ValueError("sampling.capture_kind must be 'synthetic' or 'debug_capture'")

    raw_frames = request.get("frames")
    if not isinstance(raw_frames, list) or not raw_frames:
        raise ValueError("frames must be a non-empty list")
    frames: list[dict[str, Any]] = []
    seen_frame_ids: set[str] = set()
    seen_frame_indices: set[int] = set()
    prev_ts: float | int | None = None
    prev_idx: int | None = None
    for f_idx, raw_f in enumerate(raw_frames):
        if not isinstance(raw_f, dict):
            raise ValueError(f"frames[{f_idx}] must be an object")
        _reject_unknown_keys(raw_f, _FRAME_KEYS, f"frames[{f_idx}]")
        frame_id = _non_empty_str(raw_f.get("frame_id"), f"frames[{f_idx}].frame_id")
        if frame_id in seen_frame_ids:
            raise ValueError(f"duplicate frame_id: {frame_id}")
        seen_frame_ids.add(frame_id)

        frame_index = _strict_int(raw_f.get("frame_index"), f"frames[{f_idx}].frame_index", minimum=0)
        if frame_index in seen_frame_indices:
            raise ValueError(f"duplicate frame_index: {frame_index}")
        seen_frame_indices.add(frame_index)

        timestamp_ms = _strict_number(
            raw_f.get("timestamp_ms"), f"frames[{f_idx}].timestamp_ms", minimum=0
        )
        if prev_ts is not None and timestamp_ms < prev_ts:
            raise ValueError("frame timestamps must be monotonically non-decreasing")
        if prev_idx is not None and frame_index <= prev_idx:
            raise ValueError("frame indices must be strictly increasing")
        prev_ts = timestamp_ms
        prev_idx = frame_index

        raw_visible = raw_f.get("visible_markers")
        if not isinstance(raw_visible, list):
            raise ValueError(f"frames[{f_idx}].visible_markers must be a list")
        visible_markers = [
            _non_empty_str(m, f"frames[{f_idx}].visible_markers[{m_i}]")
            for m_i, m in enumerate(raw_visible)
        ]
        owner = raw_f.get("owner")
        if owner is not None:
            owner = _non_empty_str(owner, f"frames[{f_idx}].owner")
        transition_event = raw_f.get("transition_event")
        if transition_event is not None:
            transition_event = _non_empty_str(
                transition_event, f"frames[{f_idx}].transition_event"
            )

        frames.append(
            {
                "frame_id": frame_id,
                "frame_index": frame_index,
                "timestamp_ms": timestamp_ms,
                "visible_markers": visible_markers,
                "owner": owner,
                "transition_event": transition_event,
            }
        )

    explicit_drops: list[tuple[float | int, float | int]] = []
    raw_drops = request.get("dropped_intervals")
    if raw_drops is not None:
        if not isinstance(raw_drops, list):
            raise ValueError("dropped_intervals must be a list")
        for d_idx, raw_d in enumerate(raw_drops):
            if not isinstance(raw_d, dict):
                raise ValueError(f"dropped_intervals[{d_idx}] must be an object")
            _reject_unknown_keys(
                raw_d, _DROPPED_INTERVAL_KEYS, f"dropped_intervals[{d_idx}]"
            )
            start_ms = _strict_number(
                raw_d.get("start_ms"), f"dropped_intervals[{d_idx}].start_ms", minimum=0
            )
            end_ms = _strict_number(
                raw_d.get("end_ms"), f"dropped_intervals[{d_idx}].end_ms", minimum=0
            )
            if end_ms <= start_ms:
                raise ValueError(f"dropped_intervals[{d_idx}].end_ms must be > start_ms")
            explicit_drops.append((start_ms, end_ms))

    # 1. Scan every observed frame post-switch for forbidden prior-owner markers.
    violations: list[int] = []
    violation_intervals: list[dict[str, Any]] = []
    seen_violation_indices: set[int] = set()
    forbidden_by_marker: dict[str, str] = {}

    for t_pos, trans in enumerate(transitions):
        window_start = trans["window_start"]
        next_start = (
            transitions[t_pos + 1]["window_start"]
            if t_pos + 1 < len(transitions)
            else None
        )
        from_owner = trans["from_owner"]
        to_owner = trans["to_owner"]
        for marker in owners[from_owner]:
            forbidden_by_marker[marker] = from_owner
        for marker in owners[to_owner]:
            forbidden_by_marker.pop(marker, None)
        for frame in frames:
            ts = frame["timestamp_ms"]
            if ts < window_start:
                continue
            if next_start is not None and ts >= next_start:
                continue
            if ts == window_start and frame["transition_event"] == "logout":
                continue
            exposed_by_owner: dict[str, list[str]] = {}
            for marker in sorted(set(frame["visible_markers"])):
                f_owner = forbidden_by_marker.get(marker)
                if f_owner is not None:
                    exposed_by_owner.setdefault(f_owner, []).append(marker)
            for f_owner in sorted(exposed_by_owner):
                violation_intervals.append(
                    {
                        "frame_id": frame["frame_id"],
                        "frame_index": frame["frame_index"],
                        "timestamp_ms": ts,
                        "transition_id": trans["transition_id"],
                        "forbidden_owner": f_owner,
                        "exposed_markers": exposed_by_owner[f_owner],
                    }
                )
                if frame["frame_index"] not in seen_violation_indices:
                    seen_violation_indices.add(frame["frame_index"])
                    violations.append(frame["frame_index"])

    violation_intervals.sort(key=lambda item: (item["timestamp_ms"], item["frame_index"]))

    # 2. Detect observation gaps inside transition windows and across trace.
    observation_gaps: list[dict[str, Any]] = []
    recorded_gap_keys: set[tuple[float | int, float | int, tuple[str, ...]]] = set()

    def _add_gap(
        start_ms: float | int,
        end_ms: float | int,
        between_frames: list[str],
        covers_transition: bool,
    ) -> None:
        key = (start_ms, end_ms, tuple(between_frames))
        if key in recorded_gap_keys:
            return
        recorded_gap_keys.add(key)
        observation_gaps.append(
            {
                "start_ms": start_ms,
                "end_ms": end_ms,
                "duration_ms": end_ms - start_ms,
                "between_frames": between_frames,
                "covers_transition": covers_transition,
            }
        )

    for trans in transitions:
        w_start = trans["window_start"]
        w_end = trans["window_end"]
        in_window = [f for f in frames if w_start <= f["timestamp_ms"] <= w_end]
        if not in_window:
            _add_gap(w_start, w_end, [], True)
            continue
        if in_window[0]["timestamp_ms"] - w_start > max_gap_ms:
            _add_gap(w_start, in_window[0]["timestamp_ms"], [in_window[0]["frame_id"]], True)
        for prev_f, curr_f in zip(in_window, in_window[1:]):
            if (
                curr_f["timestamp_ms"] - prev_f["timestamp_ms"] > max_gap_ms
                or curr_f["frame_index"] - prev_f["frame_index"] > 1
            ):
                _add_gap(
                    prev_f["timestamp_ms"],
                    curr_f["timestamp_ms"],
                    [prev_f["frame_id"], curr_f["frame_id"]],
                    True,
                )
        if w_end - in_window[-1]["timestamp_ms"] > max_gap_ms:
            _add_gap(in_window[-1]["timestamp_ms"], w_end, [in_window[-1]["frame_id"]], True)

    def _overlaps_any_transition(
        start_ms: float | int,
        end_ms: float | int,
        *,
        inclusive_boundary: bool = False,
    ) -> bool:
        for trans in transitions:
            if inclusive_boundary:
                if start_ms <= trans["window_end"] and end_ms >= trans["window_start"]:
                    return True
            else:
                if start_ms < trans["window_end"] and end_ms > trans["window_start"]:
                    return True
        return False

    for prev_f, curr_f in zip(frames, frames[1:]):
        time_gap = curr_f["timestamp_ms"] - prev_f["timestamp_ms"] > max_gap_ms
        index_jump = curr_f["frame_index"] - prev_f["frame_index"] > 1
        if time_gap or index_jump:
            _add_gap(
                prev_f["timestamp_ms"],
                curr_f["timestamp_ms"],
                [prev_f["frame_id"], curr_f["frame_id"]],
                _overlaps_any_transition(
                    prev_f["timestamp_ms"],
                    curr_f["timestamp_ms"],
                    inclusive_boundary=index_jump,
                ),
            )

    for start_ms, end_ms in explicit_drops:
        _add_gap(start_ms, end_ms, [], _overlaps_any_transition(start_ms, end_ms))

    observation_gaps.sort(key=lambda g: (g["start_ms"], g["end_ms"]))

    # 3. Compute transition coverage ratio.
    total_duration = 0.0
    uncovered_duration = 0.0
    zero_duration_uncovered = False
    for trans in transitions:
        w_start = float(trans["window_start"])
        w_end = float(trans["window_end"])
        dur = w_end - w_start
        if dur <= 0:
            if not any(f["timestamp_ms"] == w_start for f in frames):
                zero_duration_uncovered = True
            continue
        total_duration += dur
        overlaps: list[tuple[float, float]] = []
        for gap in observation_gaps:
            g_start = max(w_start, float(gap["start_ms"]))
            g_end = min(w_end, float(gap["end_ms"]))
            if g_end > g_start:
                overlaps.append((g_start, g_end))
        for m_start, m_end in _merge_intervals(overlaps):
            uncovered_duration += m_end - m_start

    if total_duration > 0:
        coverage_ratio = round(
            max(0.0, min(1.0, (total_duration - uncovered_duration) / total_duration)),
            6,
        )
    else:
        coverage_ratio = 0.0 if (zero_duration_uncovered or observation_gaps) else 1.0

    # 4. Decide outcome.
    if violations:
        first = violation_intervals[0]
        outcome = "failed"
        reason = "transient_privacy_violation"
        first_offending_frame_id = first["frame_id"]
        first_offending_frame_index = first["frame_index"]
        continuous_safety_proven = False
    elif observation_gaps or coverage_ratio < 1.0:
        outcome = "inconclusive"
        reason = "observation_gap"
        first_offending_frame_id = None
        first_offending_frame_index = None
        continuous_safety_proven = False
    else:
        outcome = "passed"
        reason = "no_transient_privacy_violation"
        first_offending_frame_id = None
        first_offending_frame_index = None
        continuous_safety_proven = True

    return {
        "schema": SCHEMA_VERSION,
        "capture_kind": capture_kind,
        "outcome": outcome,
        "reason": reason,
        "violations": violations,
        "violation_intervals": violation_intervals,
        "first_offending_frame_id": first_offending_frame_id,
        "first_offending_frame_index": first_offending_frame_index,
        "observation_gaps": observation_gaps,
        "sample_rate_hz": sample_rate_hz,
        "coverage_ratio": coverage_ratio,
        "continuous_safety_proven": continuous_safety_proven,
        "live_execution": "not_performed",
    }


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate transient privacy violations purely in memory."""

    if not isinstance(request, dict):
        raise ValueError("transient-privacy request must be an object")
    _check_no_secrets(request)

    schema = request.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ValueError("transient-privacy request requires integer schema 1")

    if "given" in request:
        _reject_unknown_keys(request, _GIVEN_WRAPPER_KEYS, "transient-privacy request")
        given = request["given"]
        if not isinstance(given, dict):
            raise ValueError("given must be an object")
        _reject_unknown_keys(given, _GIVEN_KEYS, "given")
        frames = given.get("frames")
        if not isinstance(frames, list):
            raise ValueError("given.frames must be a list")
        first_frame = _strict_int(given.get("first_frame", 1), "given.first_frame", minimum=0)
        return _evaluate_compact(frames, first_frame)

    if (
        "owners" not in request
        and "accounts" not in request
        and "transitions" not in request
        and "sampling" not in request
        and "frames" in request
        and isinstance(request["frames"], list)
        and (not request["frames"] or isinstance(request["frames"][0], str))
    ):
        _reject_unknown_keys(request, _COMPACT_TOP_LEVEL_KEYS, "transient-privacy request")
        first_frame = _strict_int(request.get("first_frame", 1), "first_frame", minimum=0)
        return _evaluate_compact(request["frames"], first_frame)

    return _evaluate_rich(request)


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
            raise ValueError("path ancestor must not be a symlink")


def load_request(path: str | Path) -> dict[str, Any]:
    """Load a transient-privacy request JSON file safely (no symlinks, <= 1 MiB)."""

    source = Path(path)
    _check_no_symlink_ancestors(source)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(source, flags)
    except OSError as exc:
        raise ValueError(
            f"cannot open transient-privacy request without following symlinks: {source}"
        ) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("transient-privacy request must be a regular file")
        if st.st_size > _MAX_REQUEST_BYTES:
            raise ValueError("transient-privacy request exceeds 1 MiB size limit")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(_MAX_REQUEST_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > _MAX_REQUEST_BYTES:
        raise ValueError("transient-privacy request exceeds 1 MiB size limit")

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
        raise ValueError(f"malformed JSON in transient-privacy request: {source}") from exc
    if not isinstance(payload, dict):
        raise ValueError("transient-privacy request JSON must be an object")
    return payload


def write_report_atomic(path: str | Path, report: dict[str, Any]) -> Path:
    """Write a transient-privacy report JSON atomically with mode 0o600."""

    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    target = Path(path)
    _check_no_symlink_ancestors(target)
    if target.is_symlink():
        raise ValueError("transient-privacy report output must not be a symlink")
    if target.exists() and target.is_dir():
        raise ValueError("transient-privacy report output must not be a directory")
    parent = Path(os.path.abspath(str(target))).parent
    parent.mkdir(parents=True, exist_ok=True)
    _check_no_symlink_ancestors(target)

    encoded = (
        json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")
    temporary: Path | None = None
    fd: int | None = None
    fd_open = False
    try:
        fd, raw_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=parent
        )
        fd_open = True
        temporary = Path(raw_name)
        with os.fdopen(fd, "wb", closefd=True) as handle:
            fd_open = False
            os.fchmod(handle.fileno(), 0o600)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        temporary = None
        return target
    except BaseException:
        if fd_open and fd is not None:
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
