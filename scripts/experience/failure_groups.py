"""Offline failure grouping by normalized cause (C04).

Zero import-time side effects. ``evaluate(request)`` is pure in-memory and
never mutates its input or performs filesystem, network, subprocess, or device
I/O. Filesystem access lives exclusively in ``load_request`` and
``write_report_atomic``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any

from .contracts import _safe_parent, identifier, is_relative_path
from .replay import contains_credential_literal

SCHEMA_VERSION = 1
SIGNATURE_VERSION = 1
_MAX_REQUEST_BYTES = 1024 * 1024

_TOP_LEVEL_KEYS = {
    "schema",
    "namespace",
    "compare_namespaces",
    "failures",
}

_FAILURE_KEYS = {
    "case_id",
    "attempt",
    "is_recovery",
    "attempt_ref",
    "artifact_ref",
    "locale",
    "namespace",
    "stage",
    "screen",
    "assertion_id",
    "error_key",
    "message",
    "exception_class",
    "stack",
    "stack_symbol",
    "symbolicated",
    "build_family",
    "endpoint",
    "route",
    "request_id",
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

_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_NUMERIC_SEGMENT_RE = re.compile(r"(?<=/)\d+(?=/|\?|$)")
_QUERY_VALUE_RE = re.compile(r"([?&][^=&\s]+)=([^&\s]*)")
_DIGIT_RUN_RE = re.compile(r"\d+")
_HEX_ADDR_RE = re.compile(r"\b0x[0-9a-fA-F]{4,}\b")
_LINE_COL_RE = re.compile(r"(?<=[^\s:]):\d+(?::\d+)?(?=\s|$|\))")
_UNIX_BUILD_ROOT_RE = re.compile(
    r"/(?:Users|home|workspace|builds?|runner|tmp|var/folders|private/var)/[^\s:]+"
)
_WIN_BUILD_ROOT_RE = re.compile(r"[A-Za-z]:\\[^\s:]+")
_SOURCE_ANCHOR_RE = re.compile(r"/(src|lib|app|packages|tests|modules)/(.+)$")
_UNSYMBOLICATED_RE = re.compile(r"(?:\b0x[0-9a-fA-F]{4,}\b|<unknown>|\bframe_\d+\b)")


def _check_no_secrets(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            key_text = str(key).casefold()
            if any(part in key_text for part in _SECRET_KEY_SUBSTRINGS):
                raise ValueError(f"credential-like key is not allowed: {key}")
            _check_no_secrets(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_no_secrets(item)
    elif isinstance(value, str):
        if _TOKEN_PREFIX_RE.search(value) is not None:
            raise ValueError("credential token prefix is not allowed in failure-groups request")
    if contains_credential_literal(value):
        raise ValueError("credential literal is not allowed in failure-groups request")


def _strict_int(value: Any, field: str, *, minimum: int | None = None) -> int:
    if type(value) is not int:
        raise ValueError(f"{field} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{field} must be >= {minimum}")
    return value


def _strict_bool(value: Any, field: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field} must be a boolean")
    return value


def _optional_str(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string or null")
    stripped = value.strip()
    return stripped if stripped else None


def _normalize_build_path(token: str) -> str:
    posix = token.replace("\\", "/")
    match = _SOURCE_ANCHOR_RE.search(posix)
    if match is not None:
        return f"<build>/{match.group(1)}/{match.group(2)}"
    return f"<build>/{posix.rsplit('/', 1)[-1]}"


def _normalize_frame(raw: str) -> str:
    frame = _LINE_COL_RE.sub("", raw.strip())
    frame = _HEX_ADDR_RE.sub("<addr>", frame)
    frame = _WIN_BUILD_ROOT_RE.sub(lambda m: _normalize_build_path(m.group(0)), frame)
    frame = _UNIX_BUILD_ROOT_RE.sub(lambda m: _normalize_build_path(m.group(0)), frame)
    return " ".join(frame.split())


def _normalize_endpoint(raw: str | None) -> str | None:
    if raw is None:
        return None
    endpoint = _UUID_RE.sub("{uuid}", raw.strip())
    endpoint = _NUMERIC_SEGMENT_RE.sub("{id}", endpoint)
    endpoint = _QUERY_VALUE_RE.sub(r"\1={val}", endpoint)
    return endpoint


def _normalize_request_id(raw: str | None) -> str | None:
    if raw is None:
        return None
    value = _UUID_RE.sub("{uuid}", raw.strip())
    value = _DIGIT_RUN_RE.sub("{num}", value)
    return value


def _infer_build_family(
    explicit: str | None,
    symbolicated: bool | None,
    normalized_stack: list[str],
) -> str:
    if explicit is not None:
        return explicit
    if symbolicated is True:
        return "symbolicated"
    if symbolicated is False:
        return "unsymbolicated"
    if not normalized_stack:
        return "unknown"
    if any(_UNSYMBOLICATED_RE.search(frame) is not None for frame in normalized_stack):
        return "unsymbolicated"
    return "symbolicated"


def _validate_ref(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{field} must be a safe relative path")
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in value):
        raise ValueError(f"{field} must be a safe relative path")
    if "\\" in value or value.startswith("/") or ".." in value.split("/"):
        raise ValueError(f"{field} must be a safe relative path")
    if "://" in value or ":" in value.split("/", 1)[0]:
        raise ValueError(f"{field} must be a safe relative path")
    if not is_relative_path(value):
        raise ValueError(f"{field} must be a safe relative path")
    return value


def _normalize_failure(
    raw: Any,
    index: int,
    default_namespace: str | None,
) -> dict[str, Any]:
    if isinstance(raw, (list, tuple)):
        if len(raw) != 3:
            raise ValueError(
                f"failures[{index}] compact form must be [locale, assertion_id, stack_symbol]"
            )
        locale = _optional_str(raw[0], f"failures[{index}][0]")
        assertion_id = _optional_str(raw[1], f"failures[{index}][1]")
        stack_symbol = _optional_str(raw[2], f"failures[{index}][2]")
        case_id = f"case-{index}"
        attempt = 1
        is_recovery = False
        attempt_ref = f"attempts/{case_id}/attempt-{attempt}"
        artifact_ref = None
        namespace = default_namespace
        stage = None
        screen = None
        error_key = None
        message = None
        exception_class = None
        raw_stack = [stack_symbol] if stack_symbol is not None else []
        symbolicated = None
        explicit_build_family = None
        endpoint = None
        request_id = None
    elif isinstance(raw, dict):
        unknown = set(raw) - _FAILURE_KEYS
        if unknown:
            raise ValueError(f"failures[{index}] contains unknown keys: {', '.join(sorted(unknown))}")
        raw_case_id = raw.get("case_id")
        case_id = identifier(raw_case_id) if raw_case_id is not None else f"case-{index}"
        attempt = _strict_int(raw.get("attempt", 1), f"failures[{index}].attempt", minimum=1)
        is_recovery = (
            _strict_bool(raw["is_recovery"], f"failures[{index}].is_recovery")
            if "is_recovery" in raw
            else attempt > 1
        )
        attempt_ref = (
            _validate_ref(raw.get("attempt_ref"), f"failures[{index}].attempt_ref")
            or f"attempts/{case_id}/attempt-{attempt}"
        )
        artifact_ref = _validate_ref(raw.get("artifact_ref"), f"failures[{index}].artifact_ref")
        locale = _optional_str(raw.get("locale"), f"failures[{index}].locale")
        raw_ns = raw.get("namespace")
        namespace = identifier(raw_ns) if raw_ns is not None else default_namespace
        stage = _optional_str(raw.get("stage"), f"failures[{index}].stage")
        screen = _optional_str(raw.get("screen"), f"failures[{index}].screen")
        assertion_id = _optional_str(raw.get("assertion_id"), f"failures[{index}].assertion_id")
        error_key = _optional_str(raw.get("error_key"), f"failures[{index}].error_key")
        message = _optional_str(raw.get("message"), f"failures[{index}].message")
        exception_class = _optional_str(raw.get("exception_class"), f"failures[{index}].exception_class")
        symbolicated = (
            _strict_bool(raw["symbolicated"], f"failures[{index}].symbolicated")
            if "symbolicated" in raw and raw["symbolicated"] is not None
            else None
        )
        explicit_build_family = _optional_str(
            raw.get("build_family"), f"failures[{index}].build_family"
        )
        raw_endpoint = raw.get("endpoint")
        raw_route = raw.get("route")
        if raw_endpoint is not None and raw_route is not None:
            raise ValueError(f"failures[{index}] must not specify both endpoint and route")
        endpoint = _optional_str(
            raw_endpoint if raw_endpoint is not None else raw_route,
            f"failures[{index}].endpoint",
        )
        request_id = _optional_str(raw.get("request_id"), f"failures[{index}].request_id")

        raw_stack_field = raw.get("stack")
        raw_symbol_field = _optional_str(raw.get("stack_symbol"), f"failures[{index}].stack_symbol")
        if raw_stack_field is not None:
            if not isinstance(raw_stack_field, list) or any(
                not isinstance(item, str) for item in raw_stack_field
            ):
                raise ValueError(f"failures[{index}].stack must be a list of strings")
            raw_stack = [item for item in raw_stack_field if item.strip()]
            if raw_symbol_field is not None and raw_symbol_field not in raw_stack:
                raw_stack.append(raw_symbol_field)
        elif raw_symbol_field is not None:
            raw_stack = [raw_symbol_field]
        else:
            raw_stack = []
    else:
        raise ValueError(f"failures[{index}] must be an object or 3-element array")

    normalized_stack = [_normalize_frame(frame) for frame in raw_stack]
    normalized_stack = [frame for frame in normalized_stack if frame]
    build_family = _infer_build_family(explicit_build_family, symbolicated, normalized_stack)
    endpoint_template = _normalize_endpoint(endpoint)
    request_class = _normalize_request_id(request_id)

    has_typed_key = assertion_id is not None or error_key is not None
    signature_known = bool(
        normalized_stack or has_typed_key or endpoint_template is not None
    )

    return {
        "record_index": index,
        "case_id": case_id,
        "attempt": attempt,
        "is_recovery": is_recovery,
        "attempt_ref": attempt_ref,
        "artifact_ref": artifact_ref,
        "locale": locale,
        "namespace": namespace,
        "stage": stage,
        "screen": screen,
        "assertion_id": assertion_id,
        "error_key": error_key,
        "message": message,
        "exception_class": exception_class,
        "stack": normalized_stack,
        "build_family": build_family,
        "endpoint_template": endpoint_template,
        "request_class": request_class,
        "signature_known": signature_known,
    }


def _signature_payload(record: dict[str, Any], *, compare_namespaces: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "v": SIGNATURE_VERSION,
        "signature_known": record["signature_known"],
        "build_family": record["build_family"],
        "stage": record["stage"],
        "assertion_id": record["assertion_id"],
        "error_key": record["error_key"],
        "exception_class": record["exception_class"],
        "stack": record["stack"],
        "endpoint_template": record["endpoint_template"],
        "request_class": record["request_class"],
    }
    if not compare_namespaces and record["namespace"] is not None:
        payload["namespace"] = record["namespace"]
    has_typed_key = record["assertion_id"] is not None or record["error_key"] is not None
    if not has_typed_key and record["message"] is not None:
        payload["message"] = record["message"]
    if not record["signature_known"]:
        # Unknown signatures must never collapse into a shared bucket.
        payload["unknown_attempt"] = [
            record["case_id"],
            record["attempt"],
            record["record_index"],
        ]
    return payload


def _cluster_key(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"fg-v{SIGNATURE_VERSION}-{digest[:16]}"


def _build_summary_lines(groups: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for group in groups:
        sig = group["signature"]
        label = sig["assertion_id"] or sig["error_key"] or sig["exception_class"] or "unknown"
        lines.append(
            f"{group['cluster_key']} [{label}] size={len(group['members'])} "
            f"first={group['first_attempt_count']} recovery={group['recovery_count']} "
            f"build_family={sig['build_family']}"
        )
        for member in group["members"]:
            kind = "recovery" if member["is_recovery"] else "first"
            locale = member["locale"] or "-"
            lines.append(
                f"  - {member['case_id']} attempt={member['attempt']} ({kind}, locale={locale}) "
                f"ref={member['attempt_ref']}"
            )
    return lines


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Group repeated failures by normalized deterministic cause purely in memory."""

    if not isinstance(request, dict):
        raise ValueError("failure-groups request must be an object")
    unknown = set(request) - _TOP_LEVEL_KEYS
    if unknown:
        raise ValueError(f"failure-groups request contains unknown keys: {', '.join(sorted(unknown))}")
    _check_no_secrets(request)

    schema = request.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ValueError("failure-groups request requires integer schema 1")

    raw_ns = request.get("namespace")
    default_namespace = identifier(raw_ns) if raw_ns is not None else None
    compare_namespaces = _strict_bool(
        request.get("compare_namespaces", False), "compare_namespaces"
    )

    raw_failures = request.get("failures")
    if not isinstance(raw_failures, list):
        raise ValueError("failures must be a list")

    records = [
        _normalize_failure(item, index, default_namespace)
        for index, item in enumerate(raw_failures)
    ]

    buckets: dict[str, dict[str, Any]] = {}
    for record in records:
        sig_payload = _signature_payload(record, compare_namespaces=compare_namespaces)
        key = _cluster_key(sig_payload)
        member = {
            "record_index": record["record_index"],
            "case_id": record["case_id"],
            "attempt": record["attempt"],
            "is_recovery": record["is_recovery"],
            "attempt_ref": record["attempt_ref"],
            "artifact_ref": record["artifact_ref"],
            "locale": record["locale"],
            "namespace": record["namespace"],
            "screen": record["screen"],
            "stage": record["stage"],
            "assertion_id": record["assertion_id"],
        }
        if key not in buckets:
            buckets[key] = {
                "cluster_key": key,
                "signature_known": record["signature_known"],
                "signature": {
                    "version": SIGNATURE_VERSION,
                    "namespace": None if compare_namespaces else record["namespace"],
                    "build_family": record["build_family"],
                    "stage": record["stage"],
                    "assertion_id": record["assertion_id"],
                    "error_key": record["error_key"],
                    "exception_class": record["exception_class"],
                    "stack": list(record["stack"]),
                    "endpoint_template": record["endpoint_template"],
                    "request_class": record["request_class"],
                },
                "members": [],
            }
        buckets[key]["members"].append(member)

    groups: list[dict[str, Any]] = []
    total_first = 0
    total_recovery = 0
    for key in buckets:
        group = buckets[key]
        group["members"].sort(key=lambda m: (m["attempt"], m["case_id"], m["record_index"]))
        first_count = sum(1 for m in group["members"] if not m["is_recovery"])
        recovery_count = sum(1 for m in group["members"] if m["is_recovery"])
        group["first_attempt_count"] = first_count
        group["recovery_count"] = recovery_count
        total_first += first_count
        total_recovery += recovery_count
        groups.append(group)

    groups.sort(key=lambda g: (-len(g["members"]), g["cluster_key"]))
    summary_lines = _build_summary_lines(groups)

    return {
        "schema": SCHEMA_VERSION,
        "signature_version": SIGNATURE_VERSION,
        "compare_namespaces": compare_namespaces,
        "group_sizes": [len(g["members"]) for g in groups],
        "groups": groups,
        "totals": {
            "failures": len(records),
            "groups": len(groups),
            "first_attempts": total_first,
            "recoveries": total_recovery,
        },
        "summary_lines": summary_lines,
        "live_execution": "not_performed",
    }


def render_summary(report: dict[str, Any]) -> str:
    """Render a deterministic plain-text summary with attempt links and counts."""

    if not isinstance(report, dict) or report.get("schema") != SCHEMA_VERSION:
        raise ValueError("invalid failure-groups report")
    groups = report.get("groups")
    if not isinstance(groups, list):
        raise ValueError("invalid failure-groups report groups")
    totals = report.get("totals")
    if not isinstance(totals, dict):
        raise ValueError("invalid failure-groups report totals")
    header = (
        f"Failure groups: {totals.get('groups', 0)} groups across "
        f"{totals.get('failures', 0)} failures "
        f"(first={totals.get('first_attempts', 0)}, recovery={totals.get('recoveries', 0)})"
    )
    lines = [header, *_build_summary_lines(groups)]
    return "\n".join(lines) + "\n"


def _check_no_symlink_ancestors(path: Path) -> None:
    current = Path(os.path.abspath(str(path))).parent
    while current != current.parent:
        if current.is_symlink():
            raise ValueError("input parent must not be a symlink")
        current = current.parent


def load_request(path: str | Path) -> dict[str, Any]:
    """Load a failure-groups request JSON file safely (no symlinks, <= 1 MiB)."""

    source = Path(path)
    _check_no_symlink_ancestors(source)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(source, flags)
    except OSError as exc:
        raise ValueError(
            f"cannot open failure-groups request without following symlinks: {source}"
        ) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("failure-groups request must be a regular file")
        if st.st_size > _MAX_REQUEST_BYTES:
            raise ValueError("failure-groups request exceeds 1 MiB size limit")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(_MAX_REQUEST_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > _MAX_REQUEST_BYTES:
        raise ValueError("failure-groups request exceeds 1 MiB size limit")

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
        raise ValueError(f"malformed JSON in failure-groups request: {source}") from exc
    if not isinstance(payload, dict):
        raise ValueError("failure-groups request JSON must be an object")
    return payload


def write_report_atomic(path: str | Path, report: dict[str, Any]) -> Path:
    """Write a failure-groups report JSON atomically with mode 0o600."""

    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    target = Path(path)
    parent = _safe_parent(target)
    if target.is_symlink():
        raise ValueError("failure-groups report output must not be a symlink")
    if target.exists() and target.is_dir():
        raise ValueError("failure-groups report output must not be a directory")
    encoded = (
        json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{target.name}.", suffix=".tmp", dir=parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            os.chmod(temporary, 0o600)
            stream.write(encoded)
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
