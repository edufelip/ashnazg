"""Strict offline HTTP recording replay; no network fallback exists."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from .contracts import read_jsonl


SAFE_REQUEST_HEADERS = {"x-app", "accept", "content-type"}
SAFE_RESPONSE_HEADERS = {"content-type", "cache-control", "etag", "x-fixture"}
FORBIDDEN_FIELDS = {"authorization", "cookie", "set-cookie", "token", "password", "secret", "body"}
MAX_ROW_BYTES = 1024 * 1024
_SECRET_TEXT = re.compile(
    r"(?i)(?:\b(?:password|passwd|secret|authorization|bearer|api[-_]?key)\b|"
    r"\btoken\b(?:\s*(?:=|:)\s*|\s+)\S)"
)


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict[str, str]
    body: Any


def _validate_path(path: Any) -> str:
    if not isinstance(path, str) or not path or len(path) > 512 or "?" in path or "#" in path \
            or any(ord(char) < 0x20 for char in path):
        raise ValueError("HTTP replay paths must be relative and contain no query or fragment")
    parsed = urlsplit(path)
    decoded = unquote(parsed.path)
    if parsed.scheme or parsed.netloc or not path.startswith("/") or path.startswith("//") \
            or "\\" in decoded or "//" in decoded \
            or any(part in {"", ".", ".."} for part in PurePosixPath(decoded).parts):
        raise ValueError("HTTP replay path must be a local relative route")
    return path


def _safe_body(value: Any, *, depth: int = 0) -> Any:
    if depth > 8:
        raise ValueError("HTTP replay body is too deeply nested")
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError("HTTP replay body contains a non-finite number")
        return value
    if isinstance(value, str):
        if len(value) > 16 * 1024 or _SECRET_TEXT.search(value):
            raise ValueError("HTTP replay body contains unsafe text")
        return value
    if isinstance(value, list):
        if len(value) > 4096:
            raise ValueError("HTTP replay body is too large")
        return [_safe_body(item, depth=depth + 1) for item in value]
    if isinstance(value, Mapping):
        if len(value) > 256:
            raise ValueError("HTTP replay body is too large")
        result = {}
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 128 or key.casefold() in FORBIDDEN_FIELDS:
                raise ValueError("HTTP replay body contains an unsafe field")
            result[key] = _safe_body(item, depth=depth + 1)
        return result
    raise ValueError("HTTP replay body is not JSON-safe")


def _validate_row(row: Any) -> dict[str, Any]:
    if not isinstance(row, Mapping) or set(row) != {"request", "response"}:
        raise ValueError("HTTP replay row must contain request and response")
    request, response = row["request"], row["response"]
    if not isinstance(request, Mapping) or not isinstance(response, Mapping):
        raise ValueError("HTTP replay request and response must be objects")
    method, path = request.get("method"), _validate_path(request.get("path"))
    if not isinstance(method, str) or method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        raise ValueError("HTTP replay method is invalid")
    headers = request.get("headers", {})
    if not isinstance(headers, Mapping):
        raise ValueError("HTTP replay headers must be an object")
    safe_headers = {}
    for key, value in headers.items():
        if str(key).casefold() not in SAFE_REQUEST_HEADERS:
            raise ValueError("HTTP replay contains an unsafe request header")
        if not isinstance(value, str) or len(value) > 256 or _SECRET_TEXT.search(value):
            raise ValueError("HTTP replay contains an unsafe request header value")
        safe_headers[str(key).casefold()] = value
    if any(str(key).casefold() in FORBIDDEN_FIELDS for key in request):
        raise ValueError("HTTP replay contains credential or body data")
    status = response.get("status")
    if type(status) is not int or not 100 <= status <= 599:
        raise ValueError("HTTP replay response status is invalid")
    response_headers = response.get("headers", {})
    if not isinstance(response_headers, Mapping):
        raise ValueError("HTTP replay response headers are invalid")
    normalized_response_headers = {}
    for key, value in response_headers.items():
        normalized_key = str(key).casefold()
        if normalized_key not in SAFE_RESPONSE_HEADERS or not isinstance(value, str) or len(value) > 256 \
                or any(char in value for char in "\r\n") or _SECRET_TEXT.search(value):
            raise ValueError("HTTP replay response contains an unsafe header")
        normalized_response_headers[normalized_key] = value
    normalized = {"request": {"method": method, "path": path, "headers": safe_headers},
            "response": {"status": status, "headers": normalized_response_headers,
                         "body": _safe_body(response.get("body"))}}
    try:
        encoded = json.dumps(normalized, sort_keys=True, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("HTTP replay row is not JSON-safe") from exc
    if len(encoded) > MAX_ROW_BYTES:
        raise ValueError("HTTP replay row exceeds size limit")
    return normalized


class ReplayTransport:
    offline_only = True

    def __init__(self, rows: Iterable[Mapping[str, Any]]):
        self.rows = [_validate_row(row) for row in rows]
        self.index = 0
        self.network_calls = 0

    @classmethod
    def from_jsonl(cls, path: str | Path):
        return cls(read_jsonl(path, max_bytes=4 * 1024 * 1024, max_lines=4096,
                              max_line_bytes=MAX_ROW_BYTES))

    def request(self, method: str, path: str, *, headers: Mapping[str, str] | None = None,
                body: Any = None) -> Response:
        if body is not None:
            raise AssertionError("HTTP replay does not accept request bodies")
        if self.index >= len(self.rows):
            raise AssertionError("unexpected HTTP request: recording exhausted")
        expected = self.rows[self.index]["request"]
        supplied_headers = {str(key).casefold(): value for key, value in (headers or {}).items()}
        if (method, path) != (expected["method"], expected["path"]):
            raise AssertionError("HTTP request diverged from recording")
        if supplied_headers != expected["headers"]:
            raise AssertionError("HTTP request headers diverged from recording")
        self.index += 1
        response = self.rows[self.index - 1]["response"]
        return Response(response["status"], dict(response["headers"]), response.get("body"))

    def assert_exhausted(self) -> None:
        if self.index != len(self.rows):
            raise AssertionError("HTTP recording was not fully consumed")


def derive_seed(seed: int, case_id: str, replica: int) -> int:
    if type(seed) is not int or not isinstance(case_id, str) or type(replica) is not int:
        raise ValueError("seed, case_id, and replica are invalid")
    digest = __import__("hashlib").sha256(f"{seed}:{case_id}:{replica}".encode()).digest()
    return int.from_bytes(digest[:8], "big")

