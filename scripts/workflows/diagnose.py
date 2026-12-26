"""Read-only autonomous diagnosis for mobile evidence bundles.

The command deliberately consumes the repository's existing recording shape:
``receipt.json`` plus the ordered ``events.jsonl`` journal and optional
``manifest.json``/source-map metadata.  It never talks to a device or network.
Git attribution is read-only when explicitly requested; bisect is represented
as a command plan and is never started by this module.

The public entry point is ``main(argv) -> int``.  The workflow dispatcher passes
``diagnose`` as argv[0], so it is accepted and stripped for convenience.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping
from urllib.parse import urlsplit

from scripts.experience.contracts import is_relative_path, validate_record
from scripts.experience.discrepancy import sanitize_terminal_text
from scripts.experience.flight_recorder import redact
from scripts.workflows.explore import replay_case


SCHEMA_VERSION = 1
MAX_BYTES = 8 * 1024 * 1024
MAX_EVENTS = 4096
MAX_TEXT = 512
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+/-]{0,255}\Z")
STACK_LOCATION_RE = re.compile(r"(?P<file>(?:[A-Za-z]:)?[^ ()]+\.(?:js|jsx|ts|tsx|java|kt|swift|m|mm|rs|cpp|c|h))(?:[:](?P<line>\d+))?(?:[:](?P<column>\d+))?")
CRASH_RE = re.compile(
    r"(?i)(?:\bsig(?:nal)?(?:segv|abrt|bus)\b|\bsig(?:segv|abrt|bus)\b|"
    r"fatal exception|native crash|uncaught exception|fatal error|segmentation fault|"
    r"androidruntime|libc\.|\bpanic!?)"
)
TIMEOUT_RE = re.compile(r"(?i)timeout|timed?\s*out|deadline|connection reset|network unavailable")
ERROR_RE = re.compile(r"(?i)error|failed|failure|exception|crash|unavailable")


class DiagnoseError(ValueError):
    """Invalid or unsafe diagnostic input."""


def _text(value: Any, limit: int = MAX_TEXT) -> str:
    """Return a bounded, terminal-safe, credential-redacted string."""

    if value is None:
        return ""
    value = redact(value)
    if isinstance(value, (dict, list, tuple)):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    text = sanitize_terminal_text(value)
    # URLs may arrive after recursive redaction as a scalar.
    parts = urlsplit(text)
    if parts.scheme and parts.netloc:
        text = f"{parts.scheme}://{parts.hostname or ''}{':' + str(parts.port) if parts.port else ''}{parts.path}"
    return text[:limit]


def _safe_id(value: Any, fallback: str = "unknown") -> str:
    value = _text(value, 256)
    if ID_RE.fullmatch(value):
        return value
    cleaned = re.sub(r"[^A-Za-z0-9_.:@+/-]", "_", value).strip("_")
    return cleaned[:256] or fallback


def _sha(value: Any) -> str | None:
    if isinstance(value, str) and SHA256_RE.fullmatch(value):
        return value
    return None


def _read_json(path: Path, *, limit: int = MAX_BYTES) -> Any:
    if path.is_symlink() or not path.is_file():
        raise DiagnoseError(f"artifact is not a regular file: {path.name}")
    if path.stat().st_size > limit:
        raise DiagnoseError(f"artifact exceeds bounded size: {path.name}")

    def reject_constant(value: str) -> None:
        raise DiagnoseError(f"non-finite JSON value: {value}")

    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        output: dict[str, Any] = {}
        for key, value in pairs:
            if key in output:
                raise DiagnoseError(f"duplicate JSON key: {key}")
            output[key] = value
        return output

    try:
        return json.loads(path.read_text(encoding="utf-8"), parse_constant=reject_constant,
                          object_pairs_hook=reject_duplicates)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DiagnoseError(f"malformed JSON: {path.name}") from exc


def _read_events(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    if path.is_symlink() or not path.is_file():
        raise DiagnoseError("events.jsonl is not a regular file")
    if path.stat().st_size > MAX_BYTES:
        raise DiagnoseError("events.jsonl exceeds bounded size")
    events: list[dict[str, Any]] = []
    problems: list[str] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise DiagnoseError("events.jsonl cannot be read") from exc
    for index, line in enumerate(lines[:MAX_EVENTS]):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except (json.JSONDecodeError, TypeError, ValueError):
            problems.append(f"events.jsonl malformed at line {index + 1}")
            break
        if not isinstance(item, dict):
            problems.append(f"events.jsonl event {index} is not an object")
            break
        if "index" in item and (type(item["index"]) is not int or item["index"] != len(events)):
            problems.append(f"events.jsonl sequence gap at event {index}")
        events.append(item)
    if len(lines) > MAX_EVENTS:
        problems.append("events.jsonl event budget exceeded")
    return events, problems


def _safe_relative(value: Any) -> str | None:
    if value is None:
        return None
    if not is_relative_path(value):
        return None
    return value


def load_recording(source: str | Path) -> dict[str, Any]:
    """Load a recording directory or JSON request without executing anything."""

    path = Path(source)
    if path.is_symlink():
        raise DiagnoseError("diagnostic source must not be a symlink")
    if path.is_file():
        payload = _read_json(path)
        if not isinstance(payload, dict):
            raise DiagnoseError("diagnostic request must be an object")
        # A standalone joined receipt is a useful shorthand.
        if "case_id" in payload and "status" in payload and "receipt" not in payload:
            payload = {"schema": SCHEMA_VERSION, "receipt": payload}
        return payload
    if not path.is_dir():
        raise DiagnoseError("diagnostic source does not exist")

    request: dict[str, Any] = {"schema": SCHEMA_VERSION}
    problems: list[str] = []
    for name, key in (("manifest.json", "manifest"), ("receipt.json", "receipt"),
                      ("source-map.json", "source_map"), ("git.json", "git"),
                      ("reproduction.json", "reproduction")):
        candidate = path / name
        if not candidate.exists():
            continue
        try:
            request[key] = _read_json(candidate)
        except DiagnoseError as exc:
            problems.append(str(exc))
    events_path = path / "events.jsonl"
    if events_path.exists():
        events, event_problems = _read_events(events_path)
        request["events"] = events
        problems.extend(event_problems)
    elif not request.get("receipt"):
        problems.append("missing receipt.json and events.jsonl")

    manifest = request.get("manifest")
    if isinstance(manifest, dict) and isinstance(manifest.get("source_map"), str):
        rel = _safe_relative(manifest["source_map"])
        if rel is None:
            problems.append("manifest source_map is not a safe relative path")
        elif "source_map" not in request:
            candidate = path / PurePosixPath(rel)
            if candidate.exists():
                try:
                    request["source_map"] = _read_json(candidate)
                except DiagnoseError as exc:
                    problems.append(str(exc))
    if problems:
        request["_load_problems"] = problems
    return request


def _flatten_event(raw: Mapping[str, Any], index: int) -> dict[str, Any]:
    payload = raw.get("payload")
    if isinstance(payload, dict):
        row = dict(payload)
        row.update({key: value for key, value in raw.items() if key != "payload"})
    else:
        row = dict(raw)
    kind = _safe_id(row.get("kind", "event"), "event")
    status = row.get("status")
    if status is None:
        status = row.get("outcome") or row.get("result")
    status = _text(status).casefold() if status is not None else None
    code = row.get("status_code", row.get("http_status", row.get("code")))
    # FlightRecorder records the HTTP code in ``status``.  Keep accepting the
    # more explicit aliases used by imported runners as well.
    if type(code) is not int and type(row.get("status")) is int:
        code = row["status"]
    if kind == "network":
        if type(code) is int:
            status = "failed" if code >= 400 else "passed"
        elif status is None:
            status = "failed" if row.get("error") or row.get("timeout") else "observed"
        elif status in {"timeout", "timed_out", "error", "failed", "failure", "unavailable"}:
            status = "failed"
        if row.get("timeout") is True or (isinstance(row.get("error"), str) and TIMEOUT_RE.search(row["error"])):
            status = "failed"
    elif kind == "frame" and status is None:
        status = "changed" if row.get("changed") is True else "same"
    elif kind == "log" and status is None:
        message = " ".join(str(row.get(key, "")) for key in ("message", "text", "error"))
        status = "failed" if CRASH_RE.search(message) or ERROR_RE.search(message) else "observed"
    elif status is None:
        status = "observed"
    sequence = row.get("sequence", row.get("index", row.get("timestamp_ns", index)))
    if type(sequence) is not int or sequence < 0:
        sequence = index
    step_id = row.get("step_id", row.get("id", row.get("assertion_id", row.get("operation"))))
    if step_id is None:
        step_id = "event-" + str(index)
    reference = row.get("reference") or f"events.jsonl#{row.get('index', index)}"
    return {
        "sequence": sequence,
        "kind": kind,
        "status": _safe_id(status, "observed").casefold(),
        "step_id": _safe_id(step_id, f"event-{index}"),
        "reference": _safe_relative(reference) or _text(reference),
        "request_id": _text(row.get("request_id"), 128) if row.get("request_id") is not None else None,
        "status_code": code if type(code) is int and 100 <= code <= 599 else None,
        "message": _text(row.get("message") or row.get("error") or row.get("text") or row.get("failure_code")),
        "stack": row.get("stack") if isinstance(row.get("stack"), (str, list)) else None,
        "flow_sha256": _sha(row.get("flow_sha256")),
        "source_sha256": _sha(row.get("source_sha256")),
        "raw": row,
    }


def _receipt_rows(receipt: Mapping[str, Any], start: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    assertions = receipt.get("assertions", [])
    if not isinstance(assertions, list):
        return rows
    for index, assertion in enumerate(assertions):
        if not isinstance(assertion, dict):
            continue
        status = assertion.get("status")
        if status not in {"failed", "blocked", "inconclusive", "passed"}:
            continue
        rows.append({
            "sequence": start + index,
            "kind": "assertion",
            "status": status,
            "step_id": _safe_id(assertion.get("id"), f"assertion-{index}"),
            "reference": f"receipt.json#assertions/{index}",
            "request_id": None,
            "status_code": None,
            "message": _text(assertion.get("reason")),
            "stack": assertion.get("stack") if isinstance(assertion.get("stack"), (str, list)) else None,
            "flow_sha256": _sha(assertion.get("flow_sha256")),
            "source_sha256": _sha(assertion.get("source_sha256")),
            "raw": assertion,
        })
    return rows


def _normalize_rows(request: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    rows: list[dict[str, Any]] = []
    problems = [str(item) for item in request.get("_load_problems", []) if isinstance(item, str)]
    raw_events = request.get("events", [])
    if raw_events is not None and not isinstance(raw_events, list):
        problems.append("events must be an array")
        raw_events = []
    for index, raw in enumerate(raw_events or []):
        if not isinstance(raw, dict):
            problems.append(f"event {index} is not an object")
            continue
        rows.append(_flatten_event(raw, index))
    receipt = request.get("receipt")
    if isinstance(receipt, dict):
        try:
            # Existing receipts have a stronger identity contract.  Requests
            # assembled by older/imported runners can still be diagnosed, but
            # the mismatch is retained as uncertainty rather than hidden.
            validate_record(receipt)
        except (TypeError, ValueError) as exc:
            problems.append(f"receipt contract: {type(exc).__name__}")
        rows.extend(_receipt_rows(receipt, max([r["sequence"] for r in rows], default=-1) + 1))
        # A runner outcome is evidence even when it could not emit an
        # assertion. Preserve that outcome as a first-class row so a failed,
        # blocked, canceled, or unsupported run can never become a pass merely
        # because its assertion list is empty.
        record_status = receipt.get("status")
        if record_status in {"failed", "blocked", "inconclusive", "unsupported", "canceled",
                             "infrastructure_error", "failed_to_record"}:
            rows.append({
                "sequence": max([r["sequence"] for r in rows], default=-1) + 1,
                "kind": "outcome", "status": record_status, "step_id": "recording",
                "reference": "receipt.json#status", "request_id": None, "status_code": None,
                "message": _text(receipt.get("failure_code") or record_status),
                "stack": None, "flow_sha256": None, "source_sha256": None, "raw": receipt,
            })
        if not receipt.get("assertions") and not raw_events:
            problems.append("recording receipt contains no assertions or events")
        if receipt.get("status") in {"failed_to_record", "infrastructure_error"}:
            rows.append({
                "sequence": max([r["sequence"] for r in rows], default=-1) + 1,
                "kind": "outcome", "status": "failed", "step_id": "recording",
                "reference": "receipt.json#status", "request_id": None, "status_code": None,
                "message": _text(receipt.get("failure_code") or receipt.get("status")),
                "stack": None, "flow_sha256": None, "source_sha256": None, "raw": receipt,
            })
        cleanup = receipt.get("cleanup")
        if cleanup in {"failed", False, "unknown"}:
            rows.append({
                "sequence": max([r["sequence"] for r in rows], default=-1) + 1,
                "kind": "cleanup", "status": "failed" if cleanup in {"failed", False} else "inconclusive",
                "step_id": "cleanup", "reference": "receipt.json#cleanup", "request_id": None,
                "status_code": None, "message": "cleanup was not verified", "stack": None,
                "flow_sha256": None, "source_sha256": None, "raw": receipt,
            })
    request_cleanup = request.get("cleanup")
    if request_cleanup in {"failed", False, "unknown"} and not any(row.get("kind") == "cleanup" for row in rows):
        rows.append({
            "sequence": max([r["sequence"] for r in rows], default=-1) + 1,
            "kind": "cleanup", "status": "failed" if request_cleanup in {"failed", False} else "inconclusive",
            "step_id": "cleanup", "reference": "request#cleanup", "request_id": None,
            "status_code": None, "message": "cleanup was not verified", "stack": None,
            "flow_sha256": None, "source_sha256": None, "raw": {"cleanup": request_cleanup},
        })
    rows.sort(key=lambda row: (row["sequence"], row["reference"], row["step_id"]))
    return rows, problems


def _is_bad(row: Mapping[str, Any]) -> bool:
    return row.get("status") in {"failed", "blocked", "inconclusive", "unsupported", "canceled",
                                  "infrastructure_error", "failed_to_record", "incomplete", "missing", "changed"}


def _is_visual(row: Mapping[str, Any]) -> bool:
    return row.get("kind") == "frame" or row.get("status") == "visual_change"


def first_divergence(rows: Iterable[Mapping[str, Any]], problems: Iterable[str] = ()) -> dict[str, Any] | None:
    """Select the earliest semantic discrepancy, with visual noise last."""

    ordered = [dict(row) for row in rows]
    semantic = [row for row in ordered if _is_bad(row) and not _is_visual(row)]
    candidates = semantic or [row for row in ordered if _is_bad(row)]
    if not candidates and list(problems):
        return {
            "kind": "missing_proof", "status": "inconclusive", "step_id": "recording",
            "reference": "recording", "sequence": None,
            "reason": "; ".join(_text(item) for item in list(problems)[:4]),
        }
    if not candidates:
        return None
    selected = min(candidates, key=lambda row: (row.get("sequence", 0), row.get("reference", "")))
    return {
        "kind": selected["kind"],
        "status": selected["status"],
        "step_id": selected["step_id"],
        "reference": selected["reference"],
        "sequence": selected.get("sequence"),
        "message": selected.get("message") or None,
    }


def _stack_frames(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for row in rows:
        raw = row.get("stack")
        values = [raw] if isinstance(raw, str) else raw if isinstance(raw, list) else []
        for value in values:
            if not isinstance(value, str):
                continue
            match = STACK_LOCATION_RE.search(value)
            if match:
                frames.append({"frame": _text(value), "file": _text(match.group("file"), 256),
                               "line": int(match.group("line")) if match.group("line") else None,
                               "column": int(match.group("column")) if match.group("column") else None,
                               "reference": row.get("reference")})
            elif value.strip():
                frames.append({"frame": _text(value), "file": None, "line": None, "column": None,
                               "reference": row.get("reference")})
    return frames[:32]


def _map_frame(frame: Mapping[str, Any], source_map: Any, expected_sha: str | None) -> dict[str, Any] | None:
    if not isinstance(source_map, dict):
        return None
    map_sha = _sha(source_map.get("source_sha256") or source_map.get("build_sha256"))
    trusted = bool(map_sha and expected_sha and map_sha == expected_sha)
    if map_sha and expected_sha and map_sha != expected_sha:
        return {"status": "rejected", "reason": "source_map_hash_mismatch"}
    filename = frame.get("file")
    line = frame.get("line")
    keys = []
    if filename and line:
        keys.append(f"{filename}:{line}" + (f":{frame['column']}" if frame.get("column") else ""))
        keys.append(f"{filename}:{line}")
    elif filename:
        keys.append(str(filename))
    if frame.get("frame"):
        keys.append(str(frame["frame"]))
    mappings = source_map.get("mappings")
    if isinstance(mappings, dict):
        for key in keys:
            value = mappings.get(key)
            if isinstance(value, dict):
                return {"status": "trusted" if trusted else "unverified", "source": _text(value.get("source")),
                        "line": value.get("line"), "column": value.get("column"),
                        "function": _text(value.get("function")) if value.get("function") else None}
    mapping_rows = source_map.get("frames")
    if isinstance(mapping_rows, list):
        for value in mapping_rows:
            if not isinstance(value, dict):
                continue
            generated = value.get("generated")
            generated_file = generated_line = generated_column = None
            if isinstance(generated, str):
                location = STACK_LOCATION_RE.search(generated)
                if location:
                    generated_file = location.group("file")
                    generated_line = int(location.group("line")) if location.group("line") else None
                    generated_column = int(location.group("column")) if location.group("column") else None
            value_file = value.get("file") or generated_file
            value_line = value.get("generated_line")
            if type(value_line) is not int:
                value_line = generated_line
            if type(value_line) is not int and generated is None and value.get("file"):
                # In the compact frame-list form, `file` and `line` identify
                # the generated location. The richer form uses `generated`
                # or `generated_line` and leaves `line` for the source target.
                value_line = value.get("line") if type(value.get("line")) is int else None
            value_column = value.get("generated_column")
            if type(value_column) is not int:
                value_column = generated_column
            if filename and value_file != filename:
                continue
            # A generated line is part of the key. A source-map row that only
            # names the bundle file is ambiguous once the stack has a line.
            if line is not None and value_line != line:
                continue
            if line is None and value_line is not None:
                continue
            if frame.get("column") is not None and value_column not in {None, frame["column"]}:
                continue
            if generated in keys or (filename and (value_file == filename) and
                                     ((line is None and value_line is None) or value_line == line)):
                return {"status": "trusted" if trusted else "unverified", "source": _text(value.get("source")),
                        "line": value.get("line"), "column": value.get("column"),
                        "function": _text(value.get("function")) if value.get("function") else None}
    return None


def _identity_signals(request: Mapping[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    manifest = request.get("manifest") if isinstance(request.get("manifest"), dict) else {}
    expected_flow = _sha(manifest.get("flow_sha256") or request.get("flow_sha256"))
    expected_source = _sha(manifest.get("source_sha256") or request.get("source_sha256"))
    signals: list[dict[str, Any]] = []
    flow_values = {row.get("flow_sha256") for row in rows if row.get("flow_sha256")}
    source_values = {row.get("source_sha256") for row in rows if row.get("source_sha256")}
    if expected_flow and flow_values and any(value != expected_flow for value in flow_values):
        signals.append({"family": "stale_bundle", "reference": "manifest.json#flow_sha256",
                        "detail": "recorded flow identity differs from the manifest"})
    if expected_source and source_values and any(value != expected_source for value in source_values):
        signals.append({"family": "stale_bundle", "reference": "manifest.json#source_sha256",
                        "detail": "recorded source identity differs from the manifest"})
    return signals


def _network_signals(rows: list[dict[str, Any]], divergence: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    signals: list[dict[str, Any]] = []
    for row in rows:
        if row.get("kind") != "network" or row.get("status") != "failed":
            continue
        detail = row.get("message") or (f"HTTP {row['status_code']}" if row.get("status_code") else "network request failed")
        signals.append({"family": "network_failure", "reference": row["reference"], "step_id": row["step_id"],
                        "request_id": row.get("request_id"), "sequence": row.get("sequence"), "detail": _text(detail)})
    if signals and any(row.get("kind") == "assertion" and row.get("status") in {"failed", "blocked", "inconclusive"}
                       for row in rows):
        signals.append({"family": "network_failure", "reference": "receipt.json#assertions",
                        "detail": "failed postcondition followed the failed request"})
    return signals


def _crash_signals(rows: list[dict[str, Any]], frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    signals: list[dict[str, Any]] = []
    for row in rows:
        text = " ".join(str(row.get(key) or "") for key in ("message", "step_id"))
        raw = row.get("raw")
        if isinstance(raw, dict):
            text += " " + " ".join(_text(raw.get(key)) for key in ("error", "exception", "message", "failure_code"))
        explicit_crash = row.get("kind") in {"crash", "exception"} or (isinstance(raw, dict) and raw.get("exception") is not None)
        if CRASH_RE.search(text) or explicit_crash:
            native = bool(re.search(r"(?i)sig(?:segv|abrt|bus)|native crash|androidruntime|libc\.|\.so\b|fatal exception", text))
            signals.append({"family": "native_crash" if native else "javascript_crash",
                            "reference": row.get("reference"), "step_id": row.get("step_id"),
                            "detail": _text(text)})
    for frame in frames[:1]:
        if frame.get("file") and re.search(r"(?i)\.(?:so|dylib|framework)/|\.(?:m|mm|cpp|c)$", frame["file"]):
            signals.append({"family": "native_crash", "reference": frame.get("reference"),
                            "detail": "native stack frame observed"})
    return signals


def _attribution(request: Mapping[str, Any], rows: list[dict[str, Any]], divergence: Mapping[str, Any] | None,
                 problems: list[str]) -> dict[str, Any]:
    frames = _stack_frames(rows)
    expected_source = _sha((request.get("manifest") or {}).get("source_sha256")) if isinstance(request.get("manifest"), dict) else _sha(request.get("source_sha256"))
    mapped: list[dict[str, Any]] = []
    for frame in frames:
        item = _map_frame(frame, request.get("source_map"), expected_source)
        if item:
            mapped.append({"frame": frame, "mapping": item})
    signals = _network_signals(rows, divergence)
    crash_signals = _crash_signals(rows, frames)
    signals.extend(crash_signals)
    if crash_signals and frames:
        # A crash marker and its stack are independent observations.
        signals.append({"family": crash_signals[0]["family"], "reference": frames[0].get("reference"),
                        "detail": "stack trace accompanied the crash marker"})
    signals.extend(_identity_signals(request, rows))
    receipt = request.get("receipt") if isinstance(request.get("receipt"), dict) else {}
    if receipt.get("status") == "inconclusive" or problems:
        signals.append({"family": "missing_observer", "reference": "recording", "detail": "required observer evidence is missing or damaged"})
    if receipt.get("status") == "failed" and not signals:
        signals.append({"family": "ui_assertion", "reference": "receipt.json#status", "detail": "runner failed without an independent network or crash signal"})
    if divergence and divergence.get("kind") == "assertion":
        signals.append({"family": "ui_assertion", "reference": divergence.get("reference"), "detail": "assertion postcondition failed"})
    cleanup = receipt.get("cleanup") if isinstance(receipt, dict) else None
    if cleanup in {"failed", False} or request.get("cleanup") in {"failed", False}:
        signals.append({"family": "cleanup_failure", "reference": "receipt.json#cleanup", "detail": "cleanup was not verified"})

    # Contradictory request outcomes are a hard uncertainty boundary.
    by_request: dict[str, set[str]] = {}
    for row in rows:
        if row.get("request_id"):
            by_request.setdefault(row["request_id"], set()).add(row["status"])
    contradictory = [request_id for request_id, statuses in by_request.items()
                     if "failed" in statuses and "passed" in statuses]
    if contradictory:
        problems.append("contradictory outcomes for request " + _text(contradictory[0], 128))

    families: dict[str, list[dict[str, Any]]] = {}
    for signal in signals:
        families.setdefault(signal["family"], []).append(signal)
    # Prefer the family that explains the first divergence, then stable order.
    preferred = None
    if divergence:
        for signal in signals:
            if signal.get("reference") == divergence.get("reference") or signal.get("step_id") == divergence.get("step_id"):
                preferred = signal["family"]
                break
        if preferred is None:
            earlier = [signal for signal in signals
                       if isinstance(signal.get("sequence"), int)
                       and isinstance(divergence.get("sequence"), int)
                       and signal["sequence"] <= divergence["sequence"]]
            if earlier:
                preferred = earlier[0]["family"]
    if preferred is None and families:
        preferred = sorted(families)[0]
    if preferred is None:
        preferred = "unknown"
    evidence_count = len(families.get(preferred, []))
    confidence = "uncertain" if contradictory or preferred == "unknown" or "missing_observer" in families else (
        "likely" if evidence_count >= 2 else "possible")
    if mapped and any(item["mapping"].get("status") == "rejected" for item in mapped):
        confidence = "uncertain"
    candidate_rows = []
    for family in sorted(families):
        evidence = families[family]
        candidate_rows.append({"family": family, "confidence": "likely" if len(evidence) >= 2 else "possible",
                               "evidence": evidence})
    limits = ["live_execution_not_performed", "network_not_replayed", "frame_pixels_not_compared"]
    if request.get("git") or request.get("_git_attribution"):
        limits.append("git_bisect_not_run")
    if frames and not mapped:
        limits.append("stack_source_map_unavailable_or_unmatched")
    if mapped and any(item["mapping"].get("status") == "unverified" for item in mapped):
        limits.append("source_map_hash_not_verified")
    detail = {
        "family": preferred,
        "confidence": confidence,
        "evidence": families.get(preferred, []),
        "mapped_frames": mapped,
        "observed": bool(signals),
        "limits": limits,
    }
    return {"status": confidence, "family": preferred, "confidence": confidence,
            "primary_cause": detail, "candidates": candidate_rows, "evidence_limits": limits,
            "signals": signals}


def _git_command(repo: Path, args: list[str]) -> tuple[int, str, str]:
    env = dict(os.environ)
    env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1", GIT_LITERAL_PATHSPECS="1")
    try:
        process = subprocess.run(["git", *args], cwd=repo, env=env, text=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 timeout=5, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, "", type(exc).__name__
    return process.returncode, process.stdout[:4096], process.stderr[:1024]


def git_attribution(git: Mapping[str, Any] | None, *, repo: str | Path | None = None,
                    bisect: bool = False) -> dict[str, Any]:
    """Collect bounded local blame evidence and/or emit a non-mutating bisect plan."""

    data = dict(git) if isinstance(git, Mapping) else {}
    result: dict[str, Any] = {"status": "not_requested", "blame": None, "bisect": None, "limits": []}
    base = _text(data.get("base") or data.get("good"), 80) if data.get("base") or data.get("good") else None
    candidate = _text(data.get("candidate") or data.get("bad") or "HEAD", 80)
    path = _safe_relative(data.get("path"))
    line = data.get("line")
    if line is not None and (type(line) is not int or line < 1):
        line = None
    # Receipts are untrusted data, including recorded repository locations.
    if any(re.fullmatch(r"(?:HEAD|[0-9a-fA-F]{7,40})", ref) is None
           for ref in (base, candidate) if ref is not None):
        result["limits"].append("invalid_git_revision")
        return result
    if repo is not None and Path(repo).is_dir() and path and line:
        repo_path = Path(repo)
        code, out, err = _git_command(repo_path, ["blame", "--no-textconv", "-L", f"{line},{line}", candidate, "--", path])
        if code == 0 and out.strip():
            commit = out.split()[0].lstrip("^")
            if re.fullmatch(r"[0-9a-fA-F]{7,40}", commit):
                _, detail, _ = _git_command(repo_path, ["show", "-s", "--format=%H%x00%s", commit])
                sha, _, subject = detail.strip().partition("\x00")
                result["blame"] = {"commit": sha or commit, "subject": _text(subject), "path": path, "line": line,
                                   "reference": f"git blame {path}:{line}"}
                result["status"] = "observed"
        else:
            result["limits"].append("git_blame_unavailable")
    elif isinstance(data.get("blame"), dict):
        result["blame"] = {key: _text(data["blame"].get(key)) for key in ("commit", "subject", "path", "line")
                           if data["blame"].get(key) is not None}
        result["status"] = "observed"
    else:
        result["limits"].append("git_blame_requires_local_path_and_line")
    if bisect:
        if not base:
            result["limits"].append("bisect_requires_good_revision")
        else:
            result["bisect"] = {"status": "planned", "base": base, "candidate": candidate,
                                "commands": [
                                    f"git bisect start {candidate} {base}",
                                    "# run the bounded reproduction at each candidate",
                                    "git bisect reset",
                                ]}
            result["status"] = "planned" if result["status"] == "not_requested" else result["status"]
            result["limits"].append("bisect_plan_not_executed_to_preserve_checkout")
    return result


def minimal_reproduction(request: Mapping[str, Any], *, enabled: bool = True, max_runs: int = 32) -> dict[str, Any]:
    fixture = request.get("reproduction") or request.get("minimal_reproduction") or request.get("case")
    if not enabled:
        return {"status": "not_attempted", "reason": "disabled"}
    if not isinstance(fixture, dict):
        return {"status": "not_attempted", "reason": "no_disposable_fixture"}
    if fixture.get("environment") != "disposable-mock":
        return {"status": "not_attempted", "reason": "fixture_is_not_disposable_mock"}
    if type(max_runs) is not int or max_runs < 2 or max_runs > 256:
        return {"status": "inconclusive", "reason": "invalid_run_budget"}
    try:
        reduced = replay_case(fixture, max_runs=max_runs)
        if reduced.get("command_status") != "passed":
            return {"status": "inconclusive", "reason": "failure_not_reproduced"}
    except (TypeError, ValueError, KeyError, RecursionError) as exc:
        return {"status": "inconclusive", "reason": _safe_id(type(exc).__name__, "minimizer_error")}
    safe = redact(reduced)
    if not isinstance(safe, dict):
        return {"status": "inconclusive", "reason": "minimizer_output_invalid"}
    return {"status": safe.get("status", "failed"), "fixture": safe,
            "runs": ((safe.get("minimization") or {}).get("runs") if isinstance(safe.get("minimization"), dict) else None),
            "execution_kind": "deterministic_mock"}


def analyze(request: Mapping[str, Any], *, repo: str | Path | None = None, bisect: bool = False,
            minimize: bool = True, max_repro_runs: int = 32) -> dict[str, Any]:
    """Analyze a loaded request and return a stable, evidence-limited report."""

    if not isinstance(request, Mapping):
        raise DiagnoseError("diagnostic request must be an object")
    if request.get("schema", SCHEMA_VERSION) != SCHEMA_VERSION:
        raise DiagnoseError("diagnostic schema must be 1")
    rows, problems = _normalize_rows(request)
    if not rows and not problems:
        problems.append("recording contains no observable evidence")
    divergence = first_divergence(rows, problems)
    if divergence is None:
        identity = _identity_signals(request, rows)
        if identity:
            divergence = {"kind": "identity", "status": "failed", "step_id": "bundle_identity",
                          "reference": identity[0]["reference"], "sequence": None,
                          "message": identity[0]["detail"]}
    attribution = _attribution(request, rows, divergence, problems)
    git_data = request.get("git") if isinstance(request.get("git"), Mapping) else None
    git_report = git_attribution(git_data, repo=repo, bisect=bisect) if (git_data or repo or bisect) else {
        "status": "not_requested", "blame": None, "bisect": None, "limits": []}
    repro = minimal_reproduction(request, enabled=minimize, max_runs=max_repro_runs)
    report: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "status": (divergence.get("status") if divergence and divergence.get("status") in {
            "failed", "blocked", "inconclusive", "unsupported", "canceled",
            "infrastructure_error", "failed_to_record", "changed"
        } else ("inconclusive" if divergence else "passed")),
        "first_divergence": divergence,
        "causal_attribution": attribution,
        "root_cause": attribution.get("primary_cause"),
        "evidence": {
            "event_count": len(rows),
            "references": [row["reference"] for row in rows[:128]],
            "problems": problems,
            "live_execution": "not_performed",
        },
        "git": git_report,
        "minimal_reproduction": repro,
        "uncertainty": list(dict.fromkeys(problems + attribution.get("evidence_limits", []))),
        "evidence_limits": attribution.get("evidence_limits", []),
    }
    return report


diagnose = analyze
evaluate = analyze
load_bundle = load_recording
diagnose_recording = analyze
find_first_divergence = first_divergence
attribute_cause = _attribution


def render_text(report: Mapping[str, Any]) -> str:
    first = report.get("first_divergence") or {}
    cause = report.get("causal_attribution") or {}
    lines = [f"Status: {_text(report.get('status'))}"]
    if first:
        lines.append(f"First divergence: {_text(first.get('step_id'))} ({_text(first.get('kind'))}/{_text(first.get('status'))})")
        # References are already constrained to safe relative paths.  Do not
        # pass their ``#event`` fragment through URL redaction, which quite
        # correctly strips fragments from arbitrary user strings.
        evidence_ref = sanitize_terminal_text(first.get("reference", ""))
        lines.append(f"Evidence: {evidence_ref}")
    else:
        lines.append("First divergence: none observed")
    lines.append(f"Cause: {_text(cause.get('family'))} ({_text(cause.get('confidence'))})")
    limits = report.get("evidence_limits") or []
    lines.append("Evidence limits: " + (", ".join(_text(item) for item in limits) if limits else "none"))
    repro = report.get("minimal_reproduction") or {}
    lines.append(f"Minimal reproduction: {_text(repro.get('status'))}")
    return "\n".join(lines) + "\n"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="diagnose a local mobile evidence recording")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--recording", type=Path, help="recording directory or request JSON")
    source.add_argument("--request", type=Path, help="request JSON")
    parser.add_argument("--format", choices=("json", "text"), default="json")
    parser.add_argument("--repo", type=Path, help="local repository for read-only blame")
    parser.add_argument("--bisect", action="store_true", help="emit, but never execute, a git bisect plan")
    parser.add_argument("--minimize", dest="minimize", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--max-repro-runs", type=int, default=32)
    parser.add_argument("--output", type=Path, help="write the report to a local file")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "diagnose":
        args = args[1:]
    try:
        parsed = _parser().parse_args(args)
        request = load_recording(parsed.recording or parsed.request)
        report = analyze(request, repo=parsed.repo, bisect=parsed.bisect,
                         minimize=parsed.minimize, max_repro_runs=parsed.max_repro_runs)
        output = render_text(report) if parsed.format == "text" else json.dumps(
            report, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
        if parsed.output:
            if parsed.output.is_symlink():
                raise DiagnoseError("output must not be a symlink")
            parsed.output.parent.mkdir(parents=True, exist_ok=True)
            with parsed.output.open("x", encoding="utf-8") as stream:
                stream.write(output)
        else:
            print(output, end="")
        return 0
    except SystemExit as exc:
        # argparse uses SystemExit for --help and malformed flags; keep the
        # workflow dispatcher contract as a plain integer return value.
        return int(exc.code) if isinstance(exc.code, int) else 2
    except (DiagnoseError, OSError, ValueError, TypeError) as exc:
        print(json.dumps({"schema": SCHEMA_VERSION, "status": "blocked", "reason": _safe_id(type(exc).__name__)}, sort_keys=True))
        return 2


if __name__ == "__main__":  # pragma: no cover - exercised through the dispatcher
    raise SystemExit(main())
