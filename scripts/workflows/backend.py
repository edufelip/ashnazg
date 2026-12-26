"""A bounded, deterministic HTTP dependency backend for owned fixtures.

The backend has two deliberately separate modes:

* ``record`` runs a small fixture service over an HTTP connection bound to
  ``127.0.0.1`` and stores only validated JSON request/response rows.
* ``replay`` consumes those rows without creating a socket or consulting an
  upstream.  Requests must match in order, including their body and headers.

This module is a test backend, not a proxy.  It never resolves hostnames, uses
credentials, follows redirects, or connects to a public address.  Importing it
does not start a listener or perform filesystem/network work.
"""

from __future__ import annotations

import argparse
from collections import deque
import copy
from dataclasses import dataclass
import http.client
import http.server
import ipaddress
import json
import math
from pathlib import Path
import re
import socket
import threading
import time
from typing import Any, Mapping, Protocol
from urllib.parse import unquote, urlsplit

from .output import write_json_new


SCHEMA_VERSION = 1
MAX_REQUESTS = 256
MAX_BODY_BYTES = 64 * 1024
MAX_RECORDING_BYTES = 2 * 1024 * 1024
MAX_TIMEOUT_MS = 5_000
MAX_CLOCK_ADVANCE = 86_400.0
MAX_DEPTH = 8
DEFAULT_TIMEOUT_MS = 250
FAULTS = frozenset({"offline", "timeout", "expired_auth", "conflicting_write"})
METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
REQUEST_HEADERS = frozenset({"accept", "content-type", "x-fixture-run"})
RESPONSE_HEADERS = frozenset({"content-type", "cache-control", "etag", "x-fixture"})
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z", re.ASCII)
_SECRET_KEYS = frozenset({
    "password", "passwd", "passphrase", "secret", "token", "accesstoken",
    "refreshtoken", "authorization", "cookie", "setcookie", "apikey",
    "privatekey", "credential", "credentials",
})
_SECRET_TEXT = re.compile(
    r"(?i)\b(?:password|passwd|passphrase|secret|authorization|bearer|basic|token|"
    r"access[-_]?token|refresh[-_]?token|api[-_]?key)\b"
    r"(?:\s*(?:=|:)\s*|\s+)\S"
)


class BackendError(ValueError):
    """A request or fixture response violated the backend contract."""


class ReplayMismatch(BackendError):
    """The next replay request differs from the recorded request."""


@dataclass(frozen=True)
class HTTPResult:
    status: int
    headers: dict[str, str]
    body: Any


class FixtureClock:
    """A per-run wall clock whose value changes only through ``advance``."""

    def __init__(self, now: int | float = 0.0):
        if type(now) not in (int, float) or not math.isfinite(now):
            raise BackendError("clock.start must be finite")
        self._now = float(now)
        self._advances: list[float] = []

    def now(self) -> float:
        return self._now

    def advance(self, seconds: int | float) -> float:
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
            raise BackendError("clock advances must be finite and non-negative")
        if seconds > MAX_CLOCK_ADVANCE:
            raise BackendError("clock advance is too large")
        self._now += float(seconds)
        self._advances.append(float(seconds))
        return self._now

    def snapshot(self) -> dict[str, Any]:
        return {"now": self._now, "advances": list(self._advances)}


class _StateModel:
    """Small in-memory state model shared by record and replay paths."""

    def __init__(self, initial: Mapping[str, Any] | None = None):
        values = {} if initial is None else _safe_json(initial, label="initial_state")
        if not isinstance(values, dict):
            raise BackendError("initial_state must be an object")
        self.initial = copy.deepcopy(values)
        self.values = copy.deepcopy(values)
        self.revision = 0

    def reset(self) -> None:
        self.values = copy.deepcopy(self.initial)
        self.revision = 0

    def snapshot(self) -> dict[str, Any]:
        return {"revision": self.revision, "values": copy.deepcopy(self.values)}

    def apply(self, method: str, path: str, body: Any, response: HTTPResult) -> None:
        if response.status < 200 or response.status >= 300:
            return
        if path not in {"/v1/write", "/v1/state"} or method not in {"POST", "PUT", "PATCH"}:
            return
        if not isinstance(body, Mapping):
            return
        key = body.get("key")
        if not isinstance(key, str) or not _IDENTIFIER.fullmatch(key):
            return
        if "value" not in body:
            return
        self.values[key] = copy.deepcopy(body["value"])
        self.revision += 1


def _json_bytes(value: Any) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise BackendError("value is not finite JSON") from exc


def _safe_key(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 128:
        raise BackendError(f"{label} must be a bounded string")
    if _SECRET_TEXT.search(value):
        raise BackendError("credential_text_rejected")
    folded = re.sub(r"[-_]", "", value.casefold())
    if folded in _SECRET_KEYS:
        raise BackendError("credential_input_rejected")
    return value


def _safe_json(value: Any, *, label: str = "value", depth: int = 0) -> Any:
    """Copy JSON-safe data while rejecting credential-shaped input/output."""

    if depth > MAX_DEPTH:
        raise BackendError(f"{label} is too deeply nested")
    if value is None or type(value) is bool or type(value) is int:
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise BackendError(f"{label} contains a non-finite number")
        return value
    if isinstance(value, str):
        if len(value) > 16 * 1024 or _SECRET_TEXT.search(value):
            raise BackendError("credential_text_rejected")
        return value
    if isinstance(value, (list, tuple)):
        if len(value) > 4096:
            raise BackendError(f"{label} has too many entries")
        return [_safe_json(item, label=label, depth=depth + 1) for item in value]
    if isinstance(value, Mapping):
        if len(value) > 256:
            raise BackendError(f"{label} has too many fields")
        output: dict[str, Any] = {}
        for key, item in value.items():
            safe_key = _safe_key(key, f"{label} key")
            output[safe_key] = _safe_json(item, label=f"{label}.{safe_key}", depth=depth + 1)
        try:
            encoded = _json_bytes(output)
        except BackendError:
            raise
        if len(encoded) > MAX_BODY_BYTES:
            raise BackendError(f"{label} is too large")
        return output
    raise BackendError(f"{label} is not JSON-safe")


def _safe_identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise BackendError(f"{label} must be a bounded identifier")
    if _SECRET_TEXT.search(value):
        raise BackendError("credential_text_rejected")
    return value


def _safe_path(value: Any, label: str = "path") -> str:
    if not isinstance(value, str) or not value or len(value) > 512:
        raise BackendError(f"{label} must be a bounded path")
    if not value.startswith("/") or value.startswith("//") or any(ord(c) < 0x20 for c in value):
        raise BackendError(f"{label} must be an absolute local route")
    parsed = urlsplit(value)
    decoded = unquote(parsed.path)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment or "\\" in decoded \
            or any(ord(c) < 0x20 for c in decoded):
        raise BackendError(f"{label} must be a local route without query or fragment")
    parts = decoded.split("/")[1:]
    if any(part in {"", ".", ".."} for part in parts):
        raise BackendError(f"{label} contains traversal")
    return value


def _headers(value: Any, *, response: bool = False) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, Mapping) or len(value) > 16:
        raise BackendError("headers must be a bounded object")
    allowed = RESPONSE_HEADERS if response else REQUEST_HEADERS
    result: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise BackendError("header names must be strings")
        normalized = key.casefold()
        if normalized not in allowed:
            raise BackendError("unsafe_header_rejected")
        if not isinstance(item, str) or len(item) > 256 or any(c in item for c in "\r\n"):
            raise BackendError("unsafe_header_value_rejected")
        _safe_json(item, label=f"header {normalized}")
        result[normalized] = item
    return dict(sorted(result.items()))


def _validate_upstream(value: Any, *, allow_loopback: bool) -> tuple[str, int, str]:
    if not isinstance(value, str) or len(value) > 512:
        raise BackendError("upstream must be an explicit loopback URL")
    parsed = urlsplit(value)
    if parsed.scheme != "http" or parsed.username is not None or parsed.password is not None \
            or parsed.query or parsed.fragment or not parsed.hostname:
        raise BackendError("upstream must be an unauthenticated HTTP loopback URL")
    try:
        address = ipaddress.ip_address(parsed.hostname)
        port = parsed.port or 80
    except (ValueError, TypeError):
        raise BackendError("upstream host must be a loopback IP literal") from None
    if not address.is_loopback or not allow_loopback:
        raise BackendError("loopback upstream requires explicit allow_loopback")
    if not 1 <= port <= 65535:
        raise BackendError("upstream port is invalid")
    base_path = unquote(parsed.path).rstrip("/")
    if any(ord(c) < 0x20 for c in base_path) or \
            (base_path and any(part in {"", ".", ".."} for part in base_path.split("/"))):
        raise BackendError("upstream path contains traversal")
    return parsed.hostname, port, base_path


def _validate_fault(value: Any, label: str = "fault") -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in FAULTS:
        raise BackendError(f"{label} is unsupported")
    return value


def _parse_request(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise BackendError("backend request must be an object")
    allowed = {"schema", "run_id", "mode", "fixture", "allow_loopback", "upstream", "clock",
               "timeout_ms", "initial_state", "requests", "recording", "faults"}
    extra = set(value) - allowed
    if extra:
        raise BackendError("unknown backend request field")
    if type(value.get("schema")) is not int or value["schema"] != SCHEMA_VERSION:
        raise BackendError("schema must be integer 1")
    run_id = _safe_identifier(value.get("run_id"), "run_id")
    mode = value.get("mode", "record")
    if mode not in {"record", "replay"}:
        raise BackendError("mode must be record or replay")
    fixture = _safe_identifier(value.get("fixture", "owned-default"), "fixture")
    allow_loopback = value.get("allow_loopback", False)
    if type(allow_loopback) is not bool:
        raise BackendError("allow_loopback must be boolean")
    upstream = None
    if "upstream" in value:
        upstream = _validate_upstream(value["upstream"], allow_loopback=allow_loopback)
    if mode == "replay" and upstream is not None:
        raise BackendError("replay must not provide an upstream")
    timeout_ms = value.get("timeout_ms", DEFAULT_TIMEOUT_MS)
    if type(timeout_ms) is not int or not 1 <= timeout_ms <= MAX_TIMEOUT_MS:
        raise BackendError(f"timeout_ms must be an integer from 1 to {MAX_TIMEOUT_MS}")

    raw_clock = value.get("clock", {})
    if not isinstance(raw_clock, Mapping) or set(raw_clock) - {"start", "advances"}:
        raise BackendError("clock must contain start and advances")
    start = raw_clock.get("start", 0.0)
    if type(start) not in (int, float) or not math.isfinite(start):
        raise BackendError("clock.start must be finite")
    raw_advances = raw_clock.get("advances", [])
    if not isinstance(raw_advances, list) or len(raw_advances) > MAX_REQUESTS:
        raise BackendError("clock.advances must be a bounded list")
    advances: list[float] = []
    for item in raw_advances:
        if type(item) not in (int, float) or not math.isfinite(item) or item < 0 or item > MAX_CLOCK_ADVANCE:
            raise BackendError("clock advances must be finite and non-negative")
        advances.append(float(item))

    raw_initial = value.get("initial_state", {})
    initial_state = _safe_json(raw_initial, label="initial_state")
    if not isinstance(initial_state, dict):
        raise BackendError("initial_state must be an object")

    raw_requests = value.get("requests")
    if not isinstance(raw_requests, list) or not 1 <= len(raw_requests) <= MAX_REQUESTS:
        raise BackendError(f"requests must contain 1 through {MAX_REQUESTS} entries")
    raw_faults = value.get("faults", [])
    if not isinstance(raw_faults, list) or len(raw_faults) > len(raw_requests):
        raise BackendError("faults must be a bounded list")
    faults = [_validate_fault(item, f"faults[{index}]") for index, item in enumerate(raw_faults)]
    requests: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_requests):
        if not isinstance(raw, Mapping):
            raise BackendError(f"requests[{index}] must be an object")
        allowed_request = {"method", "path", "headers", "body", "fault", "advance"}
        if set(raw) - allowed_request:
            raise BackendError(f"requests[{index}] has unknown fields")
        method = raw.get("method")
        if not isinstance(method, str) or method.upper() not in METHODS:
            raise BackendError(f"requests[{index}].method is unsupported")
        path = _safe_path(raw.get("path"), f"requests[{index}].path")
        headers = _headers(raw.get("headers"))
        body = None if "body" not in raw else _safe_json(raw["body"], label=f"requests[{index}].body")
        fault = _validate_fault(raw.get("fault", faults[index] if index < len(faults) else None),
                                f"requests[{index}].fault")
        advance = raw.get("advance", advances[index] if index < len(advances) else 0.0)
        if type(advance) not in (int, float) or not math.isfinite(advance) or advance < 0 \
                or advance > MAX_CLOCK_ADVANCE:
            raise BackendError(f"requests[{index}].advance is invalid")
        item: dict[str, Any] = {"method": method.upper(), "path": path, "headers": headers,
                                "body": body, "advance": float(advance)}
        if fault is not None:
            item["fault"] = fault
        requests.append(item)

    recording = None
    if mode == "replay":
        raw_recording = value.get("recording")
        if not isinstance(raw_recording, list) or len(raw_recording) > MAX_REQUESTS:
            raise BackendError("replay recording must be a bounded list")
        recording = [_validate_recording_row(row, index) for index, row in enumerate(raw_recording)]

    parsed: dict[str, Any] = {
        "schema": SCHEMA_VERSION, "run_id": run_id, "mode": mode, "fixture": fixture,
        "allow_loopback": allow_loopback, "upstream": upstream, "timeout_ms": timeout_ms,
        "clock": {"start": float(start), "advances": advances},
        "initial_state": initial_state, "requests": requests, "recording": recording,
    }
    encoded = _json_bytes(parsed)
    if len(encoded) > MAX_RECORDING_BYTES:
        raise BackendError("backend request is too large")
    return parsed


def _request_row(method: str, path: str, headers: Mapping[str, str], body: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"method": method, "path": path, "headers": dict(sorted(headers.items()))}
    if body is not None:
        row["body"] = copy.deepcopy(body)
    return row


def _validate_recording_row(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, Mapping) or set(raw) != {"request", "response"}:
        raise BackendError(f"recording[{index}] must contain request and response")
    request, response = raw["request"], raw["response"]
    if not isinstance(request, Mapping) or not isinstance(response, Mapping):
        raise BackendError(f"recording[{index}] request and response must be objects")
    if set(request) - {"method", "path", "headers", "body"}:
        raise BackendError(f"recording[{index}] request has unknown fields")
    method = request.get("method")
    if not isinstance(method, str) or method.upper() not in METHODS:
        raise BackendError(f"recording[{index}] request method is invalid")
    path = _safe_path(request.get("path"), f"recording[{index}].request.path")
    headers = _headers(request.get("headers"))
    body = None if "body" not in request else _safe_json(request["body"], label=f"recording[{index}].request.body")
    if set(response) - {"status", "headers", "body"}:
        raise BackendError(f"recording[{index}] response has unknown fields")
    status = response.get("status")
    if type(status) is not int or not 100 <= status <= 599:
        raise BackendError(f"recording[{index}] response status is invalid")
    response_headers = _headers(response.get("headers"), response=True)
    response_body = None if "body" not in response else _safe_json(response["body"], label=f"recording[{index}].response.body")
    row = {"request": _request_row(method.upper(), path, headers, body),
           "response": {"status": status, "headers": response_headers, "body": response_body}}
    if len(_json_bytes(row)) > MAX_BODY_BYTES:
        raise BackendError(f"recording[{index}] is too large")
    return row


class _FixtureService:
    def __init__(self, clock: FixtureClock, state: _StateModel):
        self.clock = clock
        self.state = state
        self._faults: deque[str | None] = deque()
        self._lock = threading.RLock()

    def enqueue_fault(self, fault: str | None) -> None:
        with self._lock:
            self._faults.append(fault)

    def _take_fault(self) -> str | None:
        with self._lock:
            return self._faults.popleft() if self._faults else None

    def handle(self, method: str, path: str, body: Any) -> HTTPResult:
        fault = self._take_fault()
        if fault == "offline":
            return HTTPResult(503, {"content-type": "application/json"}, {"error": "offline"})
        if fault == "expired_auth":
            return HTTPResult(401, {"content-type": "application/json"}, {"error": "expired_auth"})
        if fault == "timeout":
            # A real delayed HTTP reply lets the client exercise its deadline
            # path.  Keep the delay fixed and short so fault trials remain
            # bounded even when a caller chooses a larger timeout.
            time.sleep(0.05)
            return HTTPResult(504, {"content-type": "application/json"}, {"error": "timeout"})
        if fault == "conflicting_write":
            with self._lock:
                return HTTPResult(409, {"content-type": "application/json"}, {
                    "error": "conflicting_write", "revision": self.state.revision,
                })

        with self._lock:
            if method == "GET" and path in {"/v1/state", "/v1/config"}:
                return HTTPResult(200, {"content-type": "application/json"}, {
                    "revision": self.state.revision,
                    "values": copy.deepcopy(self.state.values),
                    "fixture_time": self.clock.now(),
                })
            if method in {"POST", "PUT", "PATCH"} and path == "/v1/write":
                if not isinstance(body, Mapping):
                    return HTTPResult(400, {"content-type": "application/json"}, {"error": "invalid_write"})
                key = body.get("key")
                expected = body.get("revision", body.get("expected_revision"))
                if not isinstance(key, str) or _IDENTIFIER.fullmatch(key) is None \
                        or type(expected) is not int or expected < 0 or "value" not in body:
                    return HTTPResult(400, {"content-type": "application/json"}, {"error": "invalid_write"})
                if expected != self.state.revision:
                    return HTTPResult(409, {"content-type": "application/json"}, {
                        "error": "conflicting_write", "revision": self.state.revision,
                    })
                self.state.values[key] = copy.deepcopy(body["value"])
                self.state.revision += 1
                return HTTPResult(200, {"content-type": "application/json"}, {
                    "ok": True, "revision": self.state.revision,
                })
            return HTTPResult(404, {"content-type": "application/json"}, {"error": "not_found"})


class _FixtureHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _FixtureHTTPHandler(http.server.BaseHTTPRequestHandler):
    server: _FixtureHTTPServer

    def log_message(self, _format: str, *_args: Any) -> None:
        return

    def _serve(self) -> None:
        try:
            path = _safe_path(self.path)
            length_text = self.headers.get("Content-Length", "0")
            try:
                length = int(length_text)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY_BYTES:
                self._reply(413, {"error": "body_too_large"})
                return
            raw = self.rfile.read(length) if length else b""
            body = None
            if raw:
                try:
                    body = _safe_json(json.loads(raw.decode("utf-8")), label="HTTP body")
                except (UnicodeDecodeError, json.JSONDecodeError, BackendError):
                    self._reply(400, {"error": "invalid_body"})
                    return
            result = self.server.service.handle(self.command.upper(), path, body)
            self._reply(result.status, result.body, headers=result.headers)
        except BackendError:
            self._reply(400, {"error": "invalid_route"})
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def _reply(self, status: int, body: Any, *, headers: Mapping[str, str] | None = None) -> None:
        try:
            payload = _json_bytes(body)
            self.send_response(status)
            for key, value in (headers or {"content-type": "application/json"}).items():
                if key.casefold() in RESPONSE_HEADERS:
                    self.send_header(key, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    do_GET = _serve
    do_POST = _serve
    do_PUT = _serve
    do_PATCH = _serve
    do_DELETE = _serve


class LoopbackFixture:
    """Context-managed fixture HTTP service bound to an ephemeral loopback port."""

    def __init__(self, clock: FixtureClock, state: _StateModel):
        self.service = _FixtureService(clock, state)
        self._server: _FixtureHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._server is not None:
            raise BackendError("fixture already started")
        server = _FixtureHTTPServer(("127.0.0.1", 0), _FixtureHTTPHandler)
        server.service = self.service  # type: ignore[attr-defined]
        self._server = server
        self._thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.01),
            name="ashnazg-backend-fixture", daemon=True,
        )
        self._thread.start()

    def queue_fault(self, fault: str | None) -> None:
        if self._server is None:
            raise BackendError("fixture is not started")
        self.service.enqueue_fault(fault)

    @property
    def port(self) -> int:
        if self._server is None:
            raise BackendError("fixture is not started")
        return int(self._server.server_address[1])

    def close(self) -> bool:
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        if server is None:
            return True
        try:
            server.shutdown()
            server.server_close()
            if thread is not None:
                thread.join(1.0)
            return thread is None or not thread.is_alive()
        except OSError:
            return False


class BackendAdapter(Protocol):
    """Optional injected transport used by unit tests; it must be loopback-only."""

    offline_only: bool
    network_calls: int

    def request(self, method: str, path: str, *, headers: Mapping[str, str], body: Any,
                timeout: float) -> HTTPResult: ...


class _HTTPTransport:
    def __init__(self, host: str, port: int, base_path: str = ""):
        self.host, self.port, self.base_path = host, port, base_path
        self.network_calls = 0

    def request(self, method: str, path: str, *, headers: Mapping[str, str], body: Any,
                timeout: float) -> HTTPResult:
        if self.host not in {"127.0.0.1", "::1"}:
            raise BackendError("non-loopback transport refused")
        encoded = b"" if body is None else _json_bytes(body)
        target = f"{self.base_path}{path}" if self.base_path else path
        connection = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            outgoing = {key: value for key, value in headers.items()}
            if body is not None:
                outgoing.setdefault("content-type", "application/json")
                outgoing["content-length"] = str(len(encoded))
            connection.request(method, target, body=encoded if body is not None else None, headers=outgoing)
            response = connection.getresponse()
            raw = response.read(MAX_BODY_BYTES + 1)
            if len(raw) > MAX_BODY_BYTES:
                raise BackendError("response body is too large")
            if raw:
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise BackendError("response is not JSON") from exc
            else:
                parsed = None
            safe_body = _safe_json(parsed, label="response body")
            safe_headers = _headers({key: value for key, value in response.getheaders()
                                     if key.casefold() in RESPONSE_HEADERS}, response=True)
            return HTTPResult(int(response.status), safe_headers, safe_body)
        except (socket.timeout, TimeoutError):
            raise BackendError("timeout") from None
        except (ConnectionError, OSError) as exc:
            raise BackendError("offline") from None
        finally:
            try:
                connection.close()
            except OSError:
                pass


class _ReplayTransport:
    offline_only = True
    network_calls = 0

    def __init__(self, rows: list[dict[str, Any]]):
        self.rows = rows
        self.index = 0

    def request(self, method: str, path: str, *, headers: Mapping[str, str], body: Any,
                timeout: float) -> HTTPResult:
        del timeout
        if self.index >= len(self.rows):
            raise ReplayMismatch("recording_exhausted")
        expected = self.rows[self.index]
        actual_request = _request_row(method, path, headers, body)
        # Python considers ``False == 0`` and ``True == 1``.  A replay must
        # preserve the fixture's JSON types as well as their values, because
        # those types can change server behavior (for example revision 0).
        if _json_bytes(actual_request) != _json_bytes(expected["request"]):
            raise ReplayMismatch("request_diverged")
        self.index += 1
        response = expected["response"]
        return HTTPResult(response["status"], dict(response["headers"]), copy.deepcopy(response["body"]))

    def assert_exhausted(self) -> None:
        if self.index != len(self.rows):
            raise ReplayMismatch("recording_not_exhausted")


def _reason_for_response(response: HTTPResult, fault: str | None) -> str | None:
    if response.status == 599:
        return "timeout"
    if response.status == 401:
        return "expired_auth" if fault == "expired_auth" or response.body == {"error": "expired_auth"} else "http_401"
    if response.status == 409:
        is_conflict = isinstance(response.body, Mapping) and response.body.get("error") == "conflicting_write"
        return "conflicting_write" if fault == "conflicting_write" or is_conflict else "http_409"
    if response.status == 503:
        return "offline" if fault == "offline" or response.body == {"error": "offline"} else "http_503"
    if response.status == 504:
        return "timeout" if fault == "timeout" or response.body == {"error": "timeout"} else "http_504"
    if not 200 <= response.status < 300:
        return f"http_{response.status}"
    return None


def _record_response(response: HTTPResult) -> dict[str, Any]:
    # Validate again at the publication boundary so an injected adapter cannot
    # smuggle credentials or non-JSON values into a receipt.
    if type(response.status) is not int or not 100 <= response.status <= 599:
        raise BackendError("adapter returned an invalid status")
    headers = _headers(response.headers, response=True)
    body = _safe_json(response.body, label="adapter response body")
    return {"status": response.status, "headers": headers, "body": body}


def _adapter_request(adapter: Any, method: str, path: str, *, headers: Mapping[str, str], body: Any,
                     timeout: float) -> HTTPResult:
    if getattr(adapter, "offline_only", True) is not True:
        raise BackendError("external_adapter_not_allowed")
    calls = getattr(adapter, "network_calls", 0)
    if type(calls) is not int or calls != 0:
        raise BackendError("external_adapter_not_allowed")
    request = getattr(adapter, "request", None)
    if not callable(request):
        raise BackendError("adapter_missing_request")
    try:
        result = request(method, path, headers=headers, body=body, timeout=timeout)
    except BackendError:
        raise
    except (socket.timeout, TimeoutError):
        raise BackendError("timeout") from None
    except (ConnectionError, OSError):
        raise BackendError("offline") from None
    except Exception:
        # Adapter exceptions are intentionally reduced to a fixed diagnostic;
        # a project adapter must not leak its output or credentials into the
        # workflow receipt.
        raise BackendError("adapter_error") from None
    calls = getattr(adapter, "network_calls", 0)
    if type(calls) is not int or calls != 0:
        raise BackendError("external_adapter_not_allowed")
    if isinstance(result, HTTPResult):
        return result
    if isinstance(result, Mapping):
        return HTTPResult(result.get("status"), dict(result.get("headers", {})), result.get("body"))
    raise BackendError("adapter_invalid_response")


def run(request: Mapping[str, Any], adapter: BackendAdapter | None = None) -> dict[str, Any]:
    """Run one isolated record or replay job and return a sanitized receipt."""

    parsed = _parse_request(request)
    if adapter is not None and parsed["upstream"] is not None:
        raise BackendError("conflicting_record_transports")
    if parsed["mode"] == "replay" and adapter is not None:
        # Replay is evidence from the recording only.  An injected adapter
        # must never get a chance to execute an unrecorded request.
        raise BackendError("replay_adapter_rejected")
    clock = FixtureClock(parsed["clock"]["start"])
    state = _StateModel(parsed["initial_state"])
    mode = parsed["mode"]
    fixture: LoopbackFixture | None = None
    transport: Any = None
    recording: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    reason: str | None = None
    reset_verified = True
    cleanup_verified = True
    final_state: dict[str, Any] | None = None
    try:
        if mode == "replay":
            transport = _ReplayTransport(parsed["recording"] or [])
        elif adapter is not None:
            transport = adapter
        elif parsed["upstream"] is not None:
            transport = _HTTPTransport(*parsed["upstream"])
        else:
            fixture = LoopbackFixture(clock, state)
            fixture.start()
            transport = _HTTPTransport("127.0.0.1", fixture.port)

        for index, operation in enumerate(parsed["requests"]):
            clock.advance(operation["advance"])
            method, path, headers, body = (operation["method"], operation["path"],
                                           operation["headers"], operation["body"])
            fault = operation.get("fault") if mode == "record" else None
            if fixture is not None:
                fixture.queue_fault(fault)
            request_row = _request_row(method, path, headers, body)
            response: HTTPResult
            try:
                if adapter is not None:
                    response = _adapter_request(adapter, method, path, headers=headers,
                                                body=body, timeout=parsed["timeout_ms"] / 1000.0)
                else:
                    response = transport.request(method, path, headers=headers, body=body,
                                                 timeout=parsed["timeout_ms"] / 1000.0)
                safe_response = _record_response(response)
            except ReplayMismatch:
                reason = "replay_mismatch"
                break
            except BackendError as exc:
                code = str(exc)
                if code not in FAULTS:
                    code = "adapter_error" if adapter is not None else "backend_error"
                reason = code
                # A timeout has no HTTP response, but preserving a synthetic
                # row makes an intentionally timed-out run replayable.
                safe_response = {"status": 599 if code == "timeout" else 599,
                                 "headers": {}, "body": {"error": code}}
                response = HTTPResult(safe_response["status"], {}, safe_response["body"])
            except Exception:
                reason = "backend_error"
                safe_response = {"status": 599, "headers": {}, "body": {"error": "backend_error"}}
                response = HTTPResult(599, {}, safe_response["body"])

            row = {"request": request_row, "response": safe_response}
            recording.append(row)
            # The owned HTTP fixture already mutates ``state``.  Replay has
            # no service, so apply successful writes to the local model there
            # to prove that the final state is identical.
            if fixture is None:
                state.apply(method, path, body, response)
            event_reason = reason or _reason_for_response(response, operation.get("fault"))
            events.append({"seq": index, "logical_time": clock.now(), "method": method,
                           "path": path, "status": response.status, "reason": event_reason})
            if event_reason is not None:
                reason = event_reason
                break

        if reason is None and mode == "replay":
            try:
                transport.assert_exhausted()
            except ReplayMismatch:
                reason = "replay_mismatch"
        final_state = state.snapshot()
    except BackendError:
        # Boundary errors are intentionally raised to callers.  They contain
        # only fixed reason text and never include request values.
        raise
    finally:
        try:
            if fixture is not None:
                cleanup_verified = fixture.close()
        except Exception:
            cleanup_verified = False
        try:
            if adapter is not None and callable(getattr(adapter, "reset", None)):
                reset_verified = adapter.reset() is not False
        except Exception:
            reset_verified = False
        try:
            if adapter is not None and callable(getattr(adapter, "close", None)):
                cleanup_verified = adapter.close() is not False
        except Exception:
            cleanup_verified = False
        try:
            state.reset()
            reset_verified = reset_verified is not False and state.snapshot() == {
                "revision": 0, "values": copy.deepcopy(parsed["initial_state"])
            }
        except Exception:
            cleanup_verified = False
            reset_verified = False

    final_state = final_state or {"revision": 0, "values": copy.deepcopy(parsed["initial_state"])}
    if not cleanup_verified and reason is None:
        reason = "cleanup_failed"
    if not reset_verified and reason is None:
        reason = "reset_failed"
    status = "passed" if reason is None and cleanup_verified and reset_verified else "failed"
    if mode == "replay":
        live_execution = "replayed"
    elif adapter is not None:
        live_execution = "injected_adapter"
    elif parsed["upstream"] is not None:
        live_execution = "loopback_upstream"
    else:
        live_execution = "loopback_fixture"
    clock_snapshot = clock.snapshot()
    return {
        "schema": SCHEMA_VERSION,
        "operation": "backend",
        "run_id": parsed["run_id"],
        "fixture": parsed["fixture"],
        "mode": mode,
        "status": status,
        "outcome": status,
        "reason": reason,
        "live_execution": live_execution,
        "external_calls": 0,
        "network_calls": 0,
        "reset_verified": reset_verified,
        "reset_scope": "owned_fixture" if fixture else "local_state_model",
        "upstream_reset_verified": None,
        "cleanup_verified": cleanup_verified,
        "clock": {"start": parsed["clock"]["start"], "now": clock_snapshot["now"],
                  "advances": clock_snapshot["advances"]},
        "events": events,
        "recording": recording,
        "state": final_state,
        "evidence_limits": ["fixture_only", "loopback_only", "live_guest_parity_unverified"],
    }


def _read_json(path: Path) -> Any:
    if path.is_symlink() or not path.is_file():
        raise BackendError("input must be a regular file")
    if path.stat().st_size > MAX_RECORDING_BYTES:
        raise BackendError("input is too large")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise BackendError("input is not valid JSON") from exc


def main(argv: list[str]) -> int:
    """CLI entry point. ``argv[0]`` is the registered ``backend`` verb."""

    parser = argparse.ArgumentParser(prog="ashnazg workflow backend", allow_abbrev=False)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv[1:])
    try:
        request = _read_json(args.input)
        report = run(request)
        encoded = json.dumps(report, ensure_ascii=False, sort_keys=True)
        if args.output is not None:
            write_json_new(args.output, report)
        print(encoded)
        return 0 if report["status"] == "passed" else 1
    except (BackendError, OSError, ValueError) as exc:
        print(json.dumps({"schema": SCHEMA_VERSION, "operation": "backend", "status": "invalid",
                          "error": str(exc)}, sort_keys=True))
        return 2


__all__ = [
    "BackendAdapter", "BackendError", "FixtureClock", "HTTPResult", "LoopbackFixture",
    "ReplayMismatch", "main", "run",
]
