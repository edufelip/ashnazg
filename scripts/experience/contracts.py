"""Versioned, fail-closed contracts shared by experience workflows."""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any


REQUIRED_IDENTITY = (
    "run_id", "manifest_sha256", "case_id", "replica", "attempt", "worker_id",
    "session_id", "generation", "backend", "mode", "status",
)
SCHEMA_VERSION = 1
RECORD_STATUSES = {
    "passed", "failed", "blocked", "inconclusive", "unsupported", "canceled",
    "infrastructure_error", "failed_to_record",
}
ASSERTION_STATUSES = {"passed", "failed", "blocked", "inconclusive"}
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
SAFE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}\Z")
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")


def identifier(value: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError("expected a bounded semantic identifier")
    return value


def resource_key(value: Any) -> int | str:
    """Keep a fixture's numeric and opaque string keys distinct."""
    return value if type(value) is int else identifier(value)


def _is_safe_identifier(value: Any, field: str) -> bool:
    return isinstance(value, str) and SAFE_ID_RE.fullmatch(value) is not None


def is_relative_path(value: Any) -> bool:
    """Return whether *value* is a safe, platform-neutral relative artifact path."""

    if not isinstance(value, str) or not value or "\\" in value:
        return False
    if value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        return False
    try:
        path = PurePosixPath(value)
    except (TypeError, ValueError):
        return False
    return not path.is_absolute() and ".." not in path.parts and "." not in path.parts


def validate_record(record: dict[str, Any]) -> dict[str, Any]:
    """Strictly validate a joined experience receipt and return it unchanged.

    Identity is deliberately separate from display metadata.  In particular, a
    path, PID, friendly name, or branch label cannot stand in for a session ID.
    """

    if not isinstance(record, dict):
        raise ValueError("record must be an object")
    missing = [name for name in REQUIRED_IDENTITY if name not in record]
    if missing:
        raise ValueError(f"missing record fields: {','.join(missing)}")
    if "schema" in record and (type(record["schema"]) is not int or record["schema"] != SCHEMA_VERSION):
        raise ValueError("schema must be integer 1")
    for field in ("run_id", "case_id", "worker_id", "session_id", "backend", "mode"):
        if not _is_safe_identifier(record[field], field):
            raise ValueError(f"{field} must be a non-empty opaque identifier")
    if not isinstance(record["manifest_sha256"], str) or SHA256_RE.fullmatch(record["manifest_sha256"]) is None:
        raise ValueError("manifest_sha256 must be 64 lowercase hexadecimal characters")
    for field, minimum, description in (("replica", 0, "zero-based"), ("attempt", 1, "one-based"), ("generation", 1, "positive")):
        value = record[field]
        if type(value) is not int or value < minimum:
            raise ValueError(f"{field} must be a {description} integer")
    if record["status"] not in RECORD_STATUSES:
        raise ValueError("status is not a recognized evidence status")

    assertions = record.get("assertions", [])
    if not isinstance(assertions, list):
        raise ValueError("assertions must be an array")
    seen_assertions: set[str] = set()
    for assertion in assertions:
        if not isinstance(assertion, dict) or set(assertion) - {"id", "status", "reason"}:
            raise ValueError("assertions must contain id and status")
        assertion_id = assertion.get("id")
        if not _is_safe_identifier(assertion_id, "assertion id") or assertion_id in seen_assertions:
            raise ValueError("assertion IDs must be unique opaque identifiers")
        if assertion.get("status") not in ASSERTION_STATUSES:
            raise ValueError("assertion status must be passed, failed, blocked, or inconclusive")
        seen_assertions.add(assertion_id)
    if record["status"] == "passed":
        if not assertions:
            raise ValueError("passed records require assertions")
        if any(assertion["status"] != "passed" for assertion in assertions):
            raise ValueError("passed records require passing assertions")

    diagnostics = record.get("diagnostics", [])
    if not isinstance(diagnostics, list):
        raise ValueError("diagnostics must be an array")
    seen_diagnostics: set[str] = set()
    for path in diagnostics:
        if not is_relative_path(path) or path in seen_diagnostics:
            raise ValueError("diagnostics must contain unique relative paths")
        seen_diagnostics.add(path)
    return record


def _safe_parent(path: Path) -> Path:
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    # Refuse symlinked final parent components.  This is intentionally bounded
    # to the artifact path rather than trying to police an entire filesystem.
    current = parent
    while current != current.parent:
        if current.is_symlink():
            raise ValueError("artifact parent must not be a symlink")
        current = current.parent
    return parent


def write_json_atomic(path: str | Path, value: Any) -> Path:
    """Write sorted JSON atomically, preserving an existing snapshot on failure."""

    target = Path(path)
    _safe_parent(target)
    if target.is_symlink():
        raise ValueError("artifact target must not be a symlink")
    encoded = (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent,
                                         delete=False) as stream:
            temporary = Path(stream.name)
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


def read_json(path: str | Path) -> Any:
    def reject_constant(value):
        raise ValueError(f"non-finite JSON value: {value}")
    def reject_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"), parse_constant=reject_constant,
                          object_pairs_hook=reject_duplicates)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"malformed JSON: {path}") from exc


def write_private_bytes(root: str | Path, relative: str, data: bytes) -> Path:
    """Write bounded private artifact bytes below *root* without following links."""

    if not is_relative_path(relative):
        raise ValueError("artifact path must be relative")
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError("artifact data must be bytes")
    root_path = Path(root)
    root_path.mkdir(parents=True, exist_ok=True)
    if root_path.is_symlink():
        raise ValueError("artifact root must not be a symlink")
    root_path.chmod(0o700)
    target = root_path / relative
    parent = _safe_parent(target)
    parent.chmod(0o700)
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"artifact already exists: {relative}")
    for component in target.relative_to(root_path).parts[:-1]:
        part = root_path.joinpath(*target.relative_to(root_path).parts[:target.relative_to(root_path).parts.index(component) + 1])
        if part.is_symlink():
            raise ValueError("artifact path must not contain symlinks")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix=f".{target.name}.", suffix=".tmp", dir=parent, delete=False) as stream:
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


def read_jsonl(path: str | Path, *, max_bytes: int = 4 * 1024 * 1024,
               max_lines: int = 4096, max_line_bytes: int = 1024 * 1024) -> list[dict[str, Any]]:
    if (type(max_bytes) is not int or max_bytes < 1 or type(max_lines) is not int or max_lines < 1
            or type(max_line_bytes) is not int or max_line_bytes < 1):
        raise ValueError("JSONL limits must be positive integers")
    source = Path(path)
    if source.is_symlink() or not source.is_file():
        raise ValueError("JSONL source must be a regular file")
    try:
        if source.stat().st_size > max_bytes:
            raise ValueError("JSONL source exceeds size limit")
        with source.open("rb") as stream:
            raw = stream.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError("JSONL source exceeds size limit")
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"malformed JSONL: {path}") from exc
    def reject_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result
    result: list[dict[str, Any]] = []
    lines = text.splitlines()
    if len(lines) > max_lines:
        raise ValueError("JSONL source exceeds line limit")
    for line_number, line in enumerate(lines, 1):
        if len(line.encode("utf-8")) > max_line_bytes:
            raise ValueError(f"JSONL line {line_number} exceeds size limit")
        if not line.strip():
            continue
        try:
            value = json.loads(line, parse_constant=lambda constant: (_ for _ in ()).throw(ValueError(constant)),
                              object_pairs_hook=reject_duplicates)
        except json.JSONDecodeError as exc:
            raise ValueError(f"malformed JSONL at line {line_number}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"JSONL line {line_number} must be an object")
        result.append(value)
    return result
