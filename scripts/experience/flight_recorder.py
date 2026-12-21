"""Bounded, redacted local flight recorder and failure bundle writer."""

from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import tempfile
import zlib
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .contracts import is_relative_path, read_json, validate_record, write_json_atomic, write_private_bytes


SECRET_KEYS = {"authorization", "cookie", "set-cookie", "token", "password", "secret", "api-key", "apikey"}
_SECRET_VALUE = re.compile(
    r"(?i)\b(token|password|passwd|secret|authorization|api[-_]?key)\b"
    r"(?:\s*(?:=|:)\s*|\s+)([^&\s,;]+)"
)
_BEARER = re.compile(r"(?i)bearer\s+[^\s,;]+")
MAX_ASSERTIONS = 4096
MAX_ASSERTION_REASON = 2048
MAX_FAILURE_CODE = 256
MAX_EVENTS = 100_000
MAX_BYTES = 64 * 1024 * 1024


def _reject_symlink_ancestors(path: Path) -> None:
    current = path if path.is_absolute() else Path.cwd() / path
    while True:
        if current.is_symlink():
            raise ValueError("flight recorder path cannot contain symlinked components")
        if current == current.parent:
            return
        current = current.parent


def _safe_host(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    parts = urlsplit(value)
    if not parts.scheme or not parts.netloc:
        return value.split("@", 1)[-1]
    hostname = parts.hostname or ""
    try:
        port = f":{parts.port}" if parts.port is not None else ""
    except ValueError:
        port = ""
    return f"{parts.scheme}://{hostname}{port}{parts.path}"


def redact(value: Any) -> Any:
    """Recursively remove credentials and query values from JSON-compatible data."""

    if isinstance(value, dict):
        return {str(key): "<redacted>" if (
                    str(key).casefold() in SECRET_KEYS
                    or any(part in str(key).casefold() for part in ("authorization", "cookie", "password", "token", "secret", "api-key", "apikey"))
                ) else redact(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        value = _BEARER.sub("Bearer <redacted>", value)
        value = _SECRET_VALUE.sub(lambda match: f"{match.group(1)}=<redacted>", value)
        # Raw URLs are never retained.  Preserve only the scheme and authority,
        # never a query string or fragment.
        if "?" in value or "#" in value or "@" in urlsplit(value).netloc:
            parts = urlsplit(value)
            if parts.scheme and parts.netloc:
                value = _safe_host(value)
            elif value.startswith("/"):
                value = value.split("?", 1)[0].split("#", 1)[0]
            else:
                value = re.split(r"[?#]", value, maxsplit=1)[0]
        return value
    return value


def _encoded_size(value: Any) -> int:
    return len((json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode())


def _fsync_parent(path: Path) -> None:
    """Flush the directory entry after publishing a recorder artifact."""

    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _append_private_bytes(path: Path, data: bytes) -> None:
    """Append one already-sanitized record without following a symlink."""

    if path.exists() and (path.is_symlink() or not path.is_file()):
        raise ValueError("flight recorder artifact must be a regular file")
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("short recorder write")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    _fsync_parent(path.parent)


def _replace_private_bytes(path: Path, data: bytes) -> None:
    """Atomically replace a recorder file while retaining private permissions."""

    if path.is_symlink():
        raise ValueError("flight recorder artifact must not be a symlink")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix=f".{path.name}.", suffix=".tmp",
                                         dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            os.chmod(temporary, 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
        _fsync_parent(path.parent)
    finally:
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass


def _load_event_journal(path: Path, max_bytes: int) -> tuple[list[dict[str, Any]], int, bool]:
    """Load only complete, sanitized JSONL records from a crashed recorder.

    A process can die after writing part of its last line.  The complete prefix
    remains useful evidence; the incomplete suffix makes the recording
    ``failed_to_record`` rather than silently turning it into a passing run.
    """

    raw = path.read_bytes()
    if len(raw) > max_bytes:
        return [], 0, True
    complete = raw
    damaged = False
    if raw and not raw.endswith(b"\n"):
        damaged = True
        complete = raw[:raw.rfind(b"\n") + 1] if b"\n" in raw else b""
    events: list[dict[str, Any]] = []
    safe_lines: list[bytes] = []
    offset = 0
    for line in complete.splitlines(keepends=True):
        offset += len(line)
        try:
            value = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
            damaged = True
            offset -= len(line)
            break
        if (not isinstance(value, dict) or type(value.get("index")) is not int
                or value.get("index") != len(events) or value.get("kind") not in {"action", "network", "log", "frame"}
                or not isinstance(value.get("payload"), dict)):
            damaged = True
            offset -= len(line)
            break
        safe_value = redact(value)
        safe_line = (json.dumps(safe_value, sort_keys=True, separators=(",", ":"),
                                  ensure_ascii=False) + "\n").encode("utf-8")
        if safe_line != line:
            damaged = True
        events.append(safe_value)
        safe_lines.append(safe_line)
    if offset != len(raw):
        damaged = True
    if damaged and path.exists():
        # Preserve every complete record, discard only a torn/corrupt suffix.
        sanitized = b"".join(safe_lines)
        _replace_private_bytes(path, sanitized)
        offset = len(sanitized)
    return events, offset, damaged


def _recover_attachments(root: Path, max_bytes: int) -> tuple[list[str], list[dict[str, Any]], int, bool]:
    """Recover only recorder-shaped attachments left by an interrupted owner."""

    diagnostics: list[str] = []
    attachments: list[dict[str, Any]] = []
    used = 0
    damaged = False
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if relative in {"events.jsonl", "manifest.json", "receipt.json"}:
            continue
        if relative.startswith("logs/"):
            try:
                if path.stat().st_size > max_bytes:
                    damaged = True
                    continue
                raw = path.read_bytes()
            except OSError:
                damaged = True
                continue
            if not re.fullmatch(rb"content withheld \(\d+ bytes\)\n", raw):
                # Do not expose an arbitrary file dropped into the private
                # directory during recovery.
                damaged = True
                continue
            diagnostics.append(relative)
            attachments.append({"path": relative, "kind": "diagnostic", "bytes": 0,
                                "sha256": hashlib.sha256(raw).hexdigest(), "retained": True})
            used += len(raw)
        elif relative.startswith("frames/") and relative.lower().endswith(".png"):
            try:
                if path.stat().st_size > max_bytes:
                    damaged = True
                    continue
                raw = path.read_bytes()
                dimensions = _png_dimensions(raw)
            except (OSError, ValueError):
                damaged = True
                continue
            diagnostics.append(relative)
            attachments.append({"path": relative, "kind": "frame", "bytes": len(raw),
                                "sha256": hashlib.sha256(raw).hexdigest(), "retained": True,
                                "dimensions": list(dimensions)})
            used += len(raw)
    return sorted(set(diagnostics)), attachments, used, damaged


class FlightRecorder:
    def __init__(self, root: str | Path, *, max_events: int = 2048, max_bytes: int = 8 * 1024 * 1024):
        if (type(max_events) is not int or not 1 <= max_events <= MAX_EVENTS
                or type(max_bytes) is not int or not 1 <= max_bytes <= MAX_BYTES):
            raise ValueError("flight recorder budgets must be positive integers")
        self.root = Path(root)
        _reject_symlink_ancestors(self.root)
        self.root.mkdir(parents=True, exist_ok=True)
        if self.root.is_symlink():
            raise ValueError("flight recorder root must not be a symlink")
        self.root.chmod(0o700)
        receipt_path = self.root / "receipt.json"
        if receipt_path.exists() or receipt_path.is_symlink():
            raise ValueError("flight recorder already has a complete receipt")
        self.max_events, self.max_bytes = max_events, max_bytes
        self.events: list[dict[str, Any]] = []
        self.used = 0
        self.assertions: list[dict[str, Any]] = []
        self.diagnostics: list[str] = []
        self.attachments: list[dict[str, Any]] = []
        self._failed_to_record = False
        self._finished = False

        journal = self.root / "events.jsonl"
        if journal.exists() or journal.is_symlink():
            if journal.is_symlink() or not journal.is_file():
                raise ValueError("flight recorder journal must be a regular file")
            self.events, self.used, damaged = _load_event_journal(journal, self.max_bytes)
            # Reopening a run after its owner died is recovery, not a fresh
            # passing attempt.  The caller must publish failed_to_record.
            self._failed_to_record = True
        recovered_diagnostics, recovered_attachments, attachment_bytes, attachment_damage = _recover_attachments(
            self.root, self.max_bytes)
        self.diagnostics.extend(recovered_diagnostics)
        self.attachments.extend(recovered_attachments)
        self.used += attachment_bytes
        self._failed_to_record = self._failed_to_record or attachment_damage
        if self.used > self.max_bytes:
            self._failed_to_record = True

    def _reserve(self, encoded_size: int, *, event: bool = False) -> None:
        if event and len(self.events) >= self.max_events:
            self._failed_to_record = True
            raise ValueError("flight recorder budget exceeded: event count")
        if self.used + encoded_size > self.max_bytes:
            self._failed_to_record = True
            raise ValueError("flight recorder budget exceeded: bytes")

    def event(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self._finished:
            raise ValueError("flight recorder is already finished")
        if not isinstance(payload, dict):
            raise ValueError("event payload must be an object")
        # Bound untrusted input before any redaction or decoding can make it
        # appear smaller than the actual record supplied by a caller.
        raw_size = len(json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"))
        if raw_size > self.max_bytes:
            self._failed_to_record = True
            raise ValueError("flight recorder budget exceeded: input")
        if kind == "log":
            category = payload.get("category", "log")
            safe = {"message": "<redacted>",
                    "category": category if isinstance(category, str) and category in {"log", "warning", "error", "info"}
                    else "<redacted>"}
        elif kind == "network":
            safe = {key: payload[key] for key in ("status", "duration_ms", "host", "path") if key in payload}
            if "host" in safe:
                safe["host"] = _safe_host(safe["host"])
            if "path" in safe:
                safe["path"] = str(safe["path"]).split("?", 1)[0].split("#", 1)[0]
        elif kind == "action":
            safe = {key: payload[key] for key in ("id", "op") if key in payload}
            target = payload.get("target")
            if isinstance(target, dict) and isinstance(target.get("testId"), str):
                safe["target"] = {"testId": target["testId"]}
        elif kind == "frame":
            safe = {key: payload[key] for key in ("id", "seq", "width", "height", "sha256", "dropped") if key in payload}
            observed = payload.get("observed_ns")
            if type(observed) is int and 0 <= observed < 2**63:
                safe["observed_ns"] = observed
        else:
            raise ValueError("unsupported event kind")
        item = {"index": len(self.events), "kind": kind, "payload": redact(safe)}
        encoded_size = _encoded_size(item)
        self._reserve(encoded_size, event=True)
        try:
            _append_private_bytes(self.root / "events.jsonl", (json.dumps(item, sort_keys=True,
                                                                            separators=(",", ":"),
                                                                            ensure_ascii=False) + "\n").encode())
        except (OSError, ValueError) as exc:
            self._failed_to_record = True
            raise ValueError("flight recorder journal could not be persisted") from exc
        self.events.append(item)
        self.used += encoded_size
        return item

    def attach(self, name: str, raw: bytes, *, kind: str = "diagnostic", retain: bool = False) -> dict[str, Any]:
        if self._finished:
            raise ValueError("flight recorder is already finished")
        if not is_relative_path(name) or name in self.diagnostics \
                or any(item.get("path") == name for item in self.attachments):
            raise ValueError("invalid or duplicate relative attachment")
        if not isinstance(raw, (bytes, bytearray)):
            raise ValueError("attachment must be bytes")
        if kind not in {"diagnostic", "frame"} or type(retain) is not bool:
            raise ValueError("attachment kind or retention option is invalid")
        if len(raw) > self.max_bytes:
            self._failed_to_record = True
            raise ValueError("flight recorder budget exceeded: attachment")
        summary = {"kind": kind, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                   "retained": False}
        if kind == "frame":
            if not name.startswith("frames/") or not name.lower().endswith(".png"):
                raise ValueError("retained frame path must be a relative frames/*.png path")
            dimensions = _png_dimensions(bytes(raw))
            summary["dimensions"] = list(dimensions)
            # Hash-only is the safe default.  Retaining pixels is an explicit
            # caller opt-in and accepts only bounded, structurally valid PNGs.
            if retain:
                self._reserve(len(raw))
                write_private_bytes(self.root, name, bytes(raw))
                self.diagnostics.append(name)
                summary["retained"] = True
                self.used += len(raw)
            else:
                self._reserve(_encoded_size(summary))
                self.used += _encoded_size(summary)
            visible_name = name if retain else None
        else:
            # Keep the requested diagnostic path, but retain no raw content.
            withheld = f"content withheld ({len(raw)} bytes)\n".encode()
            self._reserve(len(withheld))
            write_private_bytes(self.root, name, withheld)
            visible_name = name
            self.diagnostics.append(visible_name)
            self.used += len(withheld)
        self.attachments.append({"path": visible_name, **summary})
        return {"path": visible_name, **summary}

    def add_assertion(self, assertion_id: str, status: str, reason: str | None = None) -> None:
        if len(self.assertions) >= MAX_ASSERTIONS:
            self._failed_to_record = True
            raise ValueError("flight recorder assertion budget exceeded")
        if reason is not None and (not isinstance(reason, str) or len(reason) > MAX_ASSERTION_REASON):
            raise ValueError("assertion reason is too long")
        item: dict[str, Any] = {"id": assertion_id, "status": status}
        if reason:
            # Free-form reasons can contain arbitrary app data. Keep only the
            # fact that a reason existed, never its contents.
            item["reason"] = "<redacted>"
        self.assertions.append(item)

    def finish(self, *, identity: dict[str, Any], status: str, failure_code: str | None = None) -> dict[str, Any]:
        if self._finished:
            raise ValueError("flight recorder is already finished")
        final_status = "failed_to_record" if self._failed_to_record else status
        receipt: dict[str, Any] = {"schema": 1, **identity, "status": final_status,
                                   "assertions": self.assertions, "diagnostics": sorted(self.diagnostics),
                                   "attachments": self.attachments}
        if failure_code:
            if not isinstance(failure_code, str) or len(failure_code) > MAX_FAILURE_CODE:
                raise ValueError("failure code is too long")
            receipt["failure_code"] = redact(failure_code)
        validate_record(receipt)
        journal = self.root / "events.jsonl"
        if not journal.exists():
            _append_private_bytes(journal, b"")
        manifest = {"schema": 1, **{key: value for key, value in identity.items() if key != "status"}}
        if failure_code:
            manifest["failure_code"] = redact(failure_code)
        write_json_atomic(self.root / "manifest.json", redact(manifest))
        # Identity and diagnostics are already schema checked; redaction is a
        # second defence for future metadata additions.
        write_json_atomic(self.root / "receipt.json", redact(receipt))
        self._finished = True
        return receipt

    @classmethod
    def recover(cls, root: str | Path, *, identity: dict[str, Any],
                failure_code: str = "recorder_crash") -> dict[str, Any]:
        """Publish a fail-closed receipt for a recorder owner that crashed.

        The method never invents a run identity: the caller must supply the
        same joined identity that was durably assigned by the runner.  If a
        complete receipt already exists it is returned unchanged.
        """

        target = Path(root)
        receipt_path = target / "receipt.json"
        if receipt_path.exists() and not receipt_path.is_symlink():
            existing = read_json(receipt_path)
            validate_record(existing)
            return existing
        recorder = cls(target)
        recorder._failed_to_record = True
        return recorder.finish(identity=identity, status="failed_to_record", failure_code=failure_code)


def _png_dimensions(data: bytes) -> tuple[int, int]:
    signature = b"\x89PNG\r\n\x1a\n"
    if len(data) < 24 or data[:8] != signature or data[12:16] != b"IHDR":
        raise ValueError("frame attachment must be a PNG")
    offset, width, height, has_idat, has_iend = 8, None, None, False, False
    while offset + 12 <= len(data):
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        if length > len(data) or offset + 12 + length > len(data):
            raise ValueError("frame PNG chunk is malformed")
        kind_start = offset + 4
        kind = data[kind_start:kind_start + 4]
        body_start = kind_start + 4
        body = data[body_start:body_start + length]
        crc_start = body_start + length
        expected_crc = struct.unpack(">I", data[crc_start:crc_start + 4])[0]
        if zlib.crc32(kind + body) & 0xffffffff != expected_crc:
            raise ValueError("frame PNG checksum is invalid")
        if kind == b"IHDR":
            if length != 13 or width is not None:
                raise ValueError("frame PNG header is malformed")
            width, height, bit_depth, color_type, compression, filtering, interlace = struct.unpack(">IIBBBBB", body)
            if (not 1 <= width <= 4096 or not 1 <= height <= 4096 or bit_depth != 8
                    or color_type not in (0, 2, 4, 6) or compression != 0 or filtering != 0 or interlace != 0):
                raise ValueError("frame dimensions or format exceed bounds")
        elif kind == b"IDAT":
            has_idat = True
        elif kind == b"IEND":
            if length != 0:
                raise ValueError("frame PNG end chunk is malformed")
            has_iend = True
            offset = crc_start + 4
            break
        else:
            raise ValueError("frame PNG metadata chunks are not retained")
        offset = crc_start + 4
    if width is None or height is None or not has_idat or not has_iend or offset != len(data):
        raise ValueError("frame PNG is incomplete")
    return width, height

