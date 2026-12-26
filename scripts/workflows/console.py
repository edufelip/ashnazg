"""Local, redacted debugging console with an explicit human takeover fence.

The console deliberately has two small seams:

* :class:`TrustedSessionAdapter` is the only operational bridge.  A caller has
  to pass an explicitly trusted adapter; the console never imports a module or
  executes a command supplied by a request or by the browser.
* :class:`ConsoleController` owns one session's input epoch.  Every queued
  operation carries that epoch and is discarded when control changes hands.

The command line entry point renders a fixture into a standalone HTML file.
``create_server`` is an embedding seam for a trusted caller, but it only binds
literal loopback addresses and does not start a server itself.
"""

from __future__ import annotations

import argparse
import base64
import copy
import hmac
import html
import http.server
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit, urlunsplit


SCHEMA_VERSION = 1
MAX_MODEL_BYTES = 2 * 1024 * 1024
MAX_REQUEST_BYTES = 128 * 1024
MAX_ITEMS = 512
MAX_TEXT = 8 * 1024
MAX_TIMEOUT_SECONDS = 15 * 60
MAX_INVALIDATED_IDS = 4096

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,127}\Z", re.ASCII)
_AUTH_SCHEME = re.compile(r"(?i)\b(bearer|basic)\s+[^\s,;]+")
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(token|password|passwd|secret|authorization|api[-_]?key|cookie|otp|mfa)\b"
    r"(\s*(?:=|:)\s*|\s+)([^&\s,;]+)"
)
_SECRET_KEY_PARTS = (
    "authorization",
    "cookie",
    "password",
    "passcode",
    "passwd",
    "token",
    "secret",
    "api-key",
    "api_key",
    "apikey",
    "bearer",
    "otp",
    "mfa",
)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SAFE_IMAGE = re.compile(r"^data:image/(?:png|jpeg|webp);base64,[A-Za-z0-9+/=]+\Z")
_ALLOWED_ACTIONS = frozenset({"tap", "swipe", "type", "key", "wait"})
_ALLOWED_KEYS = frozenset({"BACK", "HOME", "ENTER", "ESCAPE", "TAB"})
_FORBIDDEN_ACTION_FIELDS = frozenset({
    "code", "command", "eval", "javascript", "script", "shell", "url",
    "program", "argv", "module", "import",
})


class ConsoleError(ValueError):
    """Base class for fail-closed console errors."""


class TrustError(ConsoleError):
    """The caller did not supply an explicitly trusted session adapter."""


class OwnershipError(ConsoleError):
    """The requested operation is not owned by the current operator."""


class EpochError(OwnershipError):
    """A command or acknowledgement belongs to an older input epoch."""


class FreshSnapshotError(OwnershipError):
    """Agent input remains fenced until a fresh post-return snapshot exists."""


class AdapterError(ConsoleError):
    """The trusted operational adapter did not produce a safe result."""


def _bounded_text(value: Any, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ConsoleError(f"{label} must be text")
    value = _CONTROL.sub("", value).strip()
    if (not allow_empty and not value) or len(value) > MAX_TEXT:
        raise ConsoleError(f"{label} is empty or too long")
    return value


def _identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ConsoleError(f"{label} must be a bounded identifier")
    return value


def _finite_number(value: Any, label: str, *, minimum: float | None = None) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ConsoleError(f"{label} must be finite")
    number = float(value)
    if minimum is not None and number < minimum:
        raise ConsoleError(f"{label} is out of range")
    return number


def _positive_epoch(value: Any, label: str = "epoch") -> int:
    if type(value) is not int or value < 0:
        raise ConsoleError(f"{label} must be a non-negative integer")
    return value


def _secret_key(key: Any) -> bool:
    lowered = str(key).casefold().replace(" ", "_")
    return any(part in lowered for part in _SECRET_KEY_PARTS)


def _redact_url(value: str) -> str:
    """Remove credentials, queries and fragments from a URL in a string."""

    try:
        parts = urlsplit(value)
    except ValueError:
        return value
    if not parts.scheme or not parts.netloc:
        return value
    try:
        hostname = parts.hostname or ""
        port = f":{parts.port}" if parts.port is not None else ""
    except ValueError:
        return value
    netloc = hostname + port
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def redact(value: Any) -> Any:
    """Recursively redact credential-like fields and URL query material.

    The function is intentionally JSON-shaped and never attempts to evaluate
    or interpret a value.  It is used for adapter data, action receipts and
    the HTML bootstrap payload.
    """

    if isinstance(value, Mapping):
        return {
            redact(str(key)): "<redacted>" if _secret_key(key) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, str):
        # A validated data image is an approved screenshot payload. Keep it
        # intact so the image-specific size bound can be applied later.
        if _safe_image(value) is not None:
            return value
        value = _CONTROL.sub("", value)
        # Handle a URL embedded in ordinary log text without exposing its
        # query or userinfo.  A URL beginning at a word boundary is enough for
        # diagnostics; all other text remains unchanged.
        def clean_url(match: re.Match[str]) -> str:
            return _redact_url(match.group(0))

        value = re.sub(r"(?i)\bhttps?://[^\s<>]+", clean_url, value)
        value = _AUTH_SCHEME.sub(r"\1 <redacted>", value)
        value = _SECRET_ASSIGNMENT.sub(lambda match: f"{match.group(1)}=<redacted>", value)
        return value[:MAX_TEXT]
    return value


def _bounded_json(value: Any, *, depth: int = 0, preserve_image: bool = False) -> Any:
    """Keep adapter output bounded before it reaches the browser."""

    if depth > 8:
        return "<truncated>"
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= MAX_ITEMS:
                result["<truncated>"] = True
                break
            key_text = str(key)[:256]
            result[key_text] = _bounded_json(
                item,
                depth=depth + 1,
                preserve_image=key_text.casefold() in {"src", "image"},
            )
        return result
    if isinstance(value, (list, tuple)):
        result = [_bounded_json(item, depth=depth + 1, preserve_image=preserve_image)
                  for item in value[:MAX_ITEMS]]
        if len(value) > MAX_ITEMS:
            result.append("<truncated>")
        return result
    if isinstance(value, str):
        if preserve_image and _safe_image(value) is not None:
            return value
        return value[:MAX_TEXT]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:MAX_TEXT]


def _json_bytes(value: Any) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    except (TypeError, ValueError) as exc:
        raise ConsoleError("console data is not JSON-compatible") from exc


def _safe_image(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 1_500_000 or not _SAFE_IMAGE.fullmatch(value):
        return None
    try:
        # Decode only to bound the actual payload; the result is not retained.
        base64.b64decode(value.partition(",")[2], validate=True)
    except (ValueError, base64.binascii.Error):
        return None
    return value


def _normalise_sections(model: dict[str, Any]) -> dict[str, Any]:
    sections: dict[str, Any] = {}
    for section in ("devices", "screenshots", "logs", "network", "resources"):
        raw = model.get(section, [])
        if raw is None:
            raw = []
        if not isinstance(raw, list):
            raise ConsoleError(f"{section} must be a list")
        items: list[Any] = []
        for item in raw[:MAX_ITEMS]:
            if isinstance(item, Mapping):
                row = dict(item)
            else:
                row = {"value": item}
            if section == "screenshots":
                source = row.get("src", row.get("image"))
                image = _safe_image(source)
                row["src"] = image
                if "image" in row:
                    row["image"] = image
            items.append(row)
        if len(raw) > MAX_ITEMS:
            items.append({"value": "<truncated>"})
        sections[section] = items
    return sections


def normalise_model(value: Mapping[str, Any], *, session_id: str | None = None) -> dict[str, Any]:
    """Validate and redact one adapter read model for the console."""

    if not isinstance(value, Mapping):
        raise ConsoleError("session adapter model must be an object")
    safe = _bounded_json(redact(dict(value)))
    if not isinstance(safe, dict):  # pragma: no cover - _bounded_json preserves dicts
        raise ConsoleError("session adapter model must be an object")
    raw_session = safe.get("session_id", safe.get("sessionId", session_id))
    if raw_session is None:
        raise ConsoleError("session adapter model is missing session_id")
    model_session = _identifier(raw_session, "session_id")
    if session_id is not None and model_session != session_id:
        raise OwnershipError("adapter session does not match console session")
    safe["schema"] = SCHEMA_VERSION
    safe["session_id"] = model_session
    safe.pop("sessionId", None)
    safe["sections"] = _normalise_sections(safe)
    # Keep the panel fields at the top level as well, so a fixture remains
    # useful to callers that do not need the controller envelope.
    for section, items in safe["sections"].items():
        safe[section] = items
    return safe


def _validate_timeout(value: Any) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 < float(value) <= MAX_TIMEOUT_SECONDS:
        raise ConsoleError(f"timeout_seconds must be between 0 and {MAX_TIMEOUT_SECONDS}")
    return float(value)


def validate_action(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a semantic action; arbitrary code and URLs are never allowed."""

    if not isinstance(value, Mapping):
        raise ConsoleError("action must be an object")
    keys = {str(key).casefold() for key in value}
    forbidden = keys & _FORBIDDEN_ACTION_FIELDS
    if forbidden:
        raise ConsoleError("arbitrary code or external targets are not allowed")
    kind = value.get("kind", value.get("type"))
    if not isinstance(kind, str) or kind.casefold() not in _ALLOWED_ACTIONS:
        raise ConsoleError("action kind is not supported")
    kind = kind.casefold()
    action: dict[str, Any] = {"kind": kind}
    if kind == "tap":
        if "target" in value:
            action["target"] = _identifier(value["target"], "tap target")
        else:
            action["x"] = _finite_number(value.get("x"), "tap x", minimum=0)
            action["y"] = _finite_number(value.get("y"), "tap y", minimum=0)
    elif kind == "swipe":
        for field in ("x1", "y1", "x2", "y2"):
            action[field] = _finite_number(value.get(field), f"swipe {field}", minimum=0)
        duration = value.get("duration_ms", 250)
        if type(duration) is not int or not 1 <= duration <= 60_000:
            raise ConsoleError("swipe duration_ms is out of range")
        action["duration_ms"] = duration
    elif kind == "type":
        text = _bounded_text(value.get("text"), "type text")
        if _SECRET_ASSIGNMENT.search(text) or _AUTH_SCHEME.search(text):
            raise ConsoleError("credential-like text cannot be queued")
        action["text"] = text
    elif kind == "key":
        key = _bounded_text(value.get("key"), "key")
        key = key.upper()
        if key not in _ALLOWED_KEYS:
            raise ConsoleError("key is not supported")
        action["key"] = key
    else:  # wait
        duration = value.get("duration_ms", 100)
        if type(duration) is not int or not 1 <= duration <= 60_000:
            raise ConsoleError("wait duration_ms is out of range")
        action["duration_ms"] = duration
    return action


class TrustedSessionAdapter:
    """Explicit operational bridge implemented by the session owner.

    Subclasses must provide a stable ``session_id``, a read-only
    ``read_model`` method and a semantic ``dispatch_action`` method.  The
    marker is intentionally explicit so a path, module name or browser value
    can never be treated as an adapter automatically.
    """

    __ashnazg_trusted__ = True
    trusted = True

    @property
    def session_id(self) -> str:  # pragma: no cover - interface method
        raise NotImplementedError

    def read_model(self) -> Mapping[str, Any]:  # pragma: no cover - interface method
        raise NotImplementedError

    def dispatch_action(self, action: Mapping[str, Any]) -> Mapping[str, Any]:  # pragma: no cover
        raise NotImplementedError


def _require_adapter(adapter: Any) -> None:
    if not isinstance(adapter, TrustedSessionAdapter) and getattr(adapter, "__ashnazg_trusted__", False) is not True:
        raise TrustError("trusted explicit session adapter is required")
    if not isinstance(getattr(adapter, "session_id", None), str):
        raise TrustError("trusted adapter must expose session_id")
    if not callable(getattr(adapter, "read_model", None)):
        raise TrustError("trusted adapter must expose read_model")
    if not callable(getattr(adapter, "dispatch_action", None)):
        raise TrustError("trusted adapter must expose dispatch_action")


@dataclass(frozen=True)
class _QueuedAction:
    command_id: str
    session_id: str
    owner_id: str
    epoch: int
    action: dict[str, Any]
    queued_at: float


class ConsoleController:
    """One-session owner, epoch and redacted read-model controller."""

    def __init__(
        self,
        adapter: TrustedSessionAdapter,
        *,
        owner_id: str = "agent",
        epoch: int = 0,
        session_id: str | None = None,
        agent_id: str = "agent",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        _require_adapter(adapter)
        self.adapter = adapter
        adapter_session = _identifier(adapter.session_id, "adapter session_id")
        self.session_id = _identifier(session_id or adapter_session, "session_id")
        if self.session_id != adapter_session:
            raise OwnershipError("adapter session does not match console session")
        self.agent_id = _identifier(agent_id, "agent_id")
        self.owner_id = _identifier(owner_id, "owner_id")
        self.epoch = _positive_epoch(epoch)
        if not callable(clock):
            raise ConsoleError("clock must be callable")
        self._clock = clock
        self._lock = threading.RLock()
        self._state = "agent_owned" if self.owner_id == self.agent_id else "human_owned"
        self._freeze_reason: str | None = None
        self._expires_at: float | None = None
        self._handoff_id: str | None = None
        self._requires_snapshot = False
        self._last_snapshot_marker: int | None = None
        self._snapshot: dict[str, Any] | None = None
        self._queue: dict[str, _QueuedAction] = {}
        self._invalidated: set[str] = set()

    def _now(self, now: Any = None) -> float:
        value = self._clock() if now is None else now
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ConsoleError("clock value must be finite")
        return float(value)

    def _invalidate_queue_locked(self) -> None:
        self._invalidated.update(self._queue)
        if len(self._invalidated) > MAX_INVALIDATED_IDS:
            self._invalidated = set(sorted(self._invalidated)[-MAX_INVALIDATED_IDS:])
        self._queue.clear()

    def _expire_locked(self, now: float) -> None:
        if self._state == "human_owned" and self._expires_at is not None and now >= self._expires_at:
            self.epoch += 1
            self._state = "frozen"
            self._freeze_reason = "takeover_expired"
            self._expires_at = None
            self._handoff_id = None
            self._invalidate_queue_locked()

    def _state_locked(self, now: Any = None) -> dict[str, Any]:
        self._expire_locked(self._now(now))
        expires_in = None
        if self._expires_at is not None:
            expires_in = max(0.0, self._expires_at - self._now(now))
        return {
            "schema": SCHEMA_VERSION,
            "session_id": self.session_id,
            "owner_id": self.owner_id,
            "agent_id": self.agent_id,
            "epoch": self.epoch,
            "state": self._state,
            "frozen": self._state != "agent_owned",
            "freeze_reason": redact(self._freeze_reason) if self._freeze_reason is not None else None,
            "expires_at": self._expires_at,
            "expires_in_seconds": expires_in,
            "handoff_id": self._handoff_id,
            "requires_snapshot": self._requires_snapshot,
            "queued_actions": len(self._queue),
        }

    def state(self, *, now: Any = None) -> dict[str, Any]:
        with self._lock:
            return self._state_locked(now)

    def _read_adapter_locked(self) -> dict[str, Any]:
        try:
            model = self.adapter.read_model()
        except Exception as exc:  # trusted adapter errors stay bounded
            raise AdapterError("session snapshot failed") from exc
        return normalise_model(model, session_id=self.session_id)

    def _view_locked(self, model: Mapping[str, Any] | None = None, *, now: Any = None) -> dict[str, Any]:
        state = self._state_locked(now)
        selected = copy.deepcopy(dict(model if model is not None else self._snapshot or {"session_id": self.session_id}))
        selected = _bounded_json(redact(selected))
        if not isinstance(selected, dict):  # pragma: no cover - defensive
            selected = {"session_id": self.session_id}
        selected["console"] = state
        selected["schema"] = SCHEMA_VERSION
        selected["session_id"] = self.session_id
        return selected

    def snapshot(self, *, now: Any = None) -> dict[str, Any]:
        """Read and sanitize the model; a post-return read clears the fence."""

        with self._lock:
            state_before = self._state_locked(now)
            model = self._read_adapter_locked()
            marker = model.get("snapshot_id", model.get("snapshotId"))
            marker_int = marker if type(marker) is int and marker >= 0 else None
            if state_before["requires_snapshot"]:
                if marker_int is None:
                    raise FreshSnapshotError("fresh snapshot must include a numeric snapshot marker")
                if (self._last_snapshot_marker is not None
                        and marker_int <= self._last_snapshot_marker):
                    raise FreshSnapshotError("fresh snapshot is required before agent resume")
                self._requires_snapshot = False
                self._state = "agent_owned"
                self._freeze_reason = None
            if marker_int is not None and (
                self._last_snapshot_marker is None or marker_int > self._last_snapshot_marker
            ):
                self._last_snapshot_marker = marker_int
            self._snapshot = model
            return self._view_locked(model, now=now)

    refresh_snapshot = snapshot

    def request_takeover(
        self,
        human_id: str,
        reason: str,
        timeout_seconds: float = 300,
        *,
        now: Any = None,
    ) -> dict[str, Any]:
        human_id = _identifier(human_id, "human_id")
        reason = redact(_bounded_text(reason, "takeover reason"))
        if human_id == self.agent_id:
            raise OwnershipError("human owner must be distinct from agent owner")
        timeout = _validate_timeout(timeout_seconds)
        with self._lock:
            current = self._state_locked(now)
            if current["state"] != "agent_owned" or current["owner_id"] != self.agent_id:
                raise OwnershipError("session is already owned or frozen")
            current_now = self._now(now)
            self.epoch += 1
            self.owner_id = human_id
            self._state = "human_owned"
            self._freeze_reason = reason
            self._expires_at = current_now + timeout
            self._handoff_id = secrets.token_urlsafe(18)
            self._invalidate_queue_locked()
            return self._state_locked(now)

    # Friendly aliases used by embedding callers and the HTTP handler.
    takeover = request_takeover
    acquire_human = request_takeover

    def return_to_agent(
        self,
        human_id: str,
        epoch: int,
        *,
        handoff_id: str | None = None,
        now: Any = None,
    ) -> dict[str, Any]:
        human_id = _identifier(human_id, "human_id")
        epoch = _positive_epoch(epoch)
        with self._lock:
            current = self._state_locked(now)
            if current["owner_id"] != human_id or current["state"] not in ("human_owned", "frozen"):
                raise OwnershipError("only the active human owner may return control")
            if epoch != self.epoch:
                raise EpochError("return acknowledgement belongs to an old epoch")
            if handoff_id is not None and handoff_id != self._handoff_id:
                raise EpochError("return acknowledgement belongs to another handoff")
            self.epoch += 1
            self.owner_id = self.agent_id
            self._state = "awaiting_snapshot"
            self._freeze_reason = "returned_requires_snapshot"
            self._expires_at = None
            self._handoff_id = None
            self._requires_snapshot = True
            self._invalidate_queue_locked()
            return self._state_locked(now)

    return_control = return_to_agent

    def disconnect_human(self, human_id: str, epoch: int, *, now: Any = None) -> dict[str, Any]:
        """Fence input after a human transport disappears; return remains explicit."""

        human_id = _identifier(human_id, "human_id")
        epoch = _positive_epoch(epoch)
        with self._lock:
            current = self._state_locked(now)
            if current["owner_id"] != human_id or current["state"] != "human_owned":
                raise OwnershipError("only the active human owner may disconnect")
            if epoch != self.epoch:
                raise EpochError("disconnect belongs to an old epoch")
            self.epoch += 1
            self._state = "frozen"
            self._freeze_reason = "human_disconnected"
            self._expires_at = None
            self._handoff_id = None
            self._invalidate_queue_locked()
            return self._state_locked(now)

    def expire(self, *, now: Any = None) -> dict[str, Any]:
        with self._lock:
            return self._state_locked(now)

    def _assert_agent_current_locked(self, owner_id: str, epoch: int, *, command_id: str | None = None) -> None:
        owner_id = _identifier(owner_id, "owner_id")
        epoch = _positive_epoch(epoch)
        current = self._state_locked()
        if command_id is not None and command_id in self._invalidated:
            raise EpochError("queued action was invalidated by an owner transition")
        if self._requires_snapshot:
            raise FreshSnapshotError("fresh snapshot is required before agent input")
        if current["owner_id"] != owner_id or current["state"] != "agent_owned":
            raise OwnershipError("agent input is frozen or owned by another operator")
        if epoch != self.epoch:
            raise EpochError("action belongs to an old epoch")

    def queue_action(self, action: Mapping[str, Any], owner_id: str, epoch: int) -> dict[str, Any]:
        safe_action = validate_action(action)
        with self._lock:
            self._assert_agent_current_locked(owner_id, epoch)
            command_id = "cmd-" + secrets.token_urlsafe(18)
            item = _QueuedAction(command_id, self.session_id, owner_id, epoch, safe_action, self._now())
            self._queue[command_id] = item
            return {
                "schema": SCHEMA_VERSION,
                "command_id": command_id,
                "session_id": self.session_id,
                "owner_id": owner_id,
                "epoch": epoch,
                "action": copy.deepcopy(safe_action),
                "status": "queued",
            }

    enqueue = queue_action

    def _dispatch_locked(self, action: Mapping[str, Any]) -> dict[str, Any]:
        try:
            result = self.adapter.dispatch_action(copy.deepcopy(dict(action)))
        except Exception as exc:
            # A lost/ambiguous result must never be replayed by this layer.
            raise AdapterError("session action failed or was ambiguous") from exc
        safe = _bounded_json(redact(result)) if isinstance(result, Mapping) else {"result": redact(result)}
        return safe if isinstance(safe, dict) else {"result": safe}

    def dispatch_queued(self, command_id: str, owner_id: str, epoch: int) -> dict[str, Any]:
        command_id = _identifier(command_id, "command_id")
        with self._lock:
            item = self._queue.pop(command_id, None)
            self._assert_agent_current_locked(owner_id, epoch, command_id=command_id)
            if item is None:
                raise EpochError("queued action is unknown or was invalidated")
            if item.session_id != self.session_id or item.owner_id != owner_id or item.epoch != epoch:
                self._invalidated.add(command_id)
                raise EpochError("queued action belongs to another session or epoch")
            result = self._dispatch_locked(item.action)
            return {
                "schema": SCHEMA_VERSION,
                "command_id": command_id,
                "status": "dispatched",
                "session_id": self.session_id,
                "owner_id": owner_id,
                "epoch": epoch,
                "result": result,
            }

    dispatch = dispatch_queued

    def human_action(self, action: Mapping[str, Any], owner_id: str, epoch: int) -> dict[str, Any]:
        safe_action = validate_action(action)
        owner_id = _identifier(owner_id, "owner_id")
        epoch = _positive_epoch(epoch)
        with self._lock:
            current = self._state_locked()
            if current["state"] != "human_owned" or current["owner_id"] != owner_id:
                raise OwnershipError("human input is not owned by this operator")
            if epoch != self.epoch:
                raise EpochError("human action belongs to an old epoch")
            result = self._dispatch_locked(safe_action)
            return {
                "schema": SCHEMA_VERSION,
                "status": "dispatched",
                "session_id": self.session_id,
                "owner_id": owner_id,
                "epoch": epoch,
                "result": result,
            }

    operator_action = human_action

    def view_model(self) -> dict[str, Any]:
        with self._lock:
            return self._view_locked()


class FixtureSessionAdapter(TrustedSessionAdapter):
    """A deterministic, offline adapter used by examples and focused tests."""

    def __init__(self, model: Mapping[str, Any]) -> None:
        if not isinstance(model, Mapping):
            raise ConsoleError("fixture model must be an object")
        raw_session = model.get("session_id", model.get("sessionId"))
        self._session_id = _identifier(raw_session, "session_id")
        self._model = copy.deepcopy(dict(model))
        marker = self._model.get("snapshot_id", self._model.get("snapshotId"))
        self._snapshot_counter = marker if type(marker) is int and marker >= 0 else None
        self.calls: list[tuple[str, Any]] = []
        self._action_results: list[Mapping[str, Any]] = []

    @property
    def session_id(self) -> str:
        return self._session_id

    def read_model(self) -> Mapping[str, Any]:
        self.calls.append(("snapshot", None))
        model = copy.deepcopy(self._model)
        if self._snapshot_counter is not None:
            self._snapshot_counter += 1
            if "snapshot_id" in model:
                model["snapshot_id"] = self._snapshot_counter
            else:
                model["snapshotId"] = self._snapshot_counter
        return model

    def dispatch_action(self, action: Mapping[str, Any]) -> Mapping[str, Any]:
        safe = copy.deepcopy(dict(action))
        self.calls.append(("action", safe))
        result: Mapping[str, Any] = {"accepted": True, "action": safe}
        self._action_results.append(result)
        return result


def run(request: Mapping[str, Any], adapter: TrustedSessionAdapter) -> dict[str, Any]:
    """Execute one console state operation through an explicit adapter.

    This is deliberately a small in-process API rather than a plugin loader.
    A caller that wants real device operations supplies its already-authenticated
    Ashnazg session adapter; fixture callers use :class:`FixtureSessionAdapter`.
    """

    if not isinstance(request, Mapping):
        raise ConsoleError("console request must be an object")
    _require_adapter(adapter)
    operation = request.get("operation", "snapshot")
    if not isinstance(operation, str):
        raise ConsoleError("operation must be text")
    operation = operation.casefold()
    owner = request.get("owner_id", "agent")
    epoch = request.get("epoch", 0)
    controller = ConsoleController(
        adapter,
        owner_id=owner,
        epoch=epoch,
        session_id=request.get("session_id"),
        agent_id=request.get("agent_id", "agent"),
    )
    if operation in ("snapshot", "refresh"):
        model = controller.snapshot()
    elif operation in ("takeover", "human"):
        state = controller.request_takeover(
            request.get("human_id"), request.get("reason"), request.get("timeout_seconds", 300)
        )
        model = controller.view_model()
        model["console"] = state
    elif operation in ("return", "resume"):
        state = controller.return_to_agent(
            request.get("human_id"), epoch, handoff_id=request.get("handoff_id")
        )
        model = controller.view_model()
        model["console"] = state
    elif operation in ("queue", "enqueue"):
        queued = controller.queue_action(request.get("action"), owner, epoch)
        model = controller.view_model()
        model["queued"] = queued
    elif operation in ("dispatch", "dispatch_queued"):
        dispatched = controller.dispatch_queued(request.get("command_id"), owner, epoch)
        model = controller.view_model()
        model["dispatched"] = dispatched
    elif operation in ("human_action", "operator_action"):
        dispatched = controller.human_action(request.get("action"), owner, epoch)
        model = controller.view_model()
        model["dispatched"] = dispatched
    elif operation == "expire":
        model = controller.view_model()
        model["console"] = controller.expire(now=request.get("now"))
    else:
        raise ConsoleError("unknown console operation")
    return {
        "schema": SCHEMA_VERSION,
        "operation": operation,
        "status": "ready",
        "session_id": controller.session_id,
        "state": controller.state(),
        "model": _bounded_json(redact(model)),
    }


def _script_json(value: Any) -> str:
    data = json.dumps(_bounded_json(redact(value)), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def render_html(model: Mapping[str, Any], *, title: str = "Ashnazg debugging console", auth_token: str | None = None) -> str:
    """Render a self-contained, text-only-safe local console document."""

    safe = _bounded_json(redact(dict(model)))
    if not isinstance(safe, dict):
        raise ConsoleError("console model must be an object")
    title = html.escape(_bounded_text(title, "title"), quote=True)
    token = _script_json(auth_token or "")
    payload = _script_json(safe)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; connect-src 'self'; frame-ancestors 'none'">
<title>{title}</title>
<style>
:root {{ color-scheme: dark; --bg:#0b1020; --panel:#131b2e; --line:#2a3959; --ink:#eef4ff; --muted:#9caecc; --good:#6ee7b7; --warn:#fbbf24; --bad:#fb7185; }}
* {{ box-sizing:border-box; }} body {{ margin:0; font:14px/1.45 ui-sans-serif,system-ui,sans-serif; background:var(--bg); color:var(--ink); }}
header {{ position:sticky; top:0; z-index:2; display:flex; gap:16px; align-items:center; justify-content:space-between; padding:18px 24px; background:#0b1020ee; border-bottom:1px solid var(--line); backdrop-filter:blur(12px); }}
h1 {{ margin:0; font-size:20px; letter-spacing:.02em; }} h2 {{ margin:0 0 12px; font-size:15px; }}
.status {{ display:flex; gap:10px; align-items:center; color:var(--muted); }} .pill {{ padding:4px 9px; border:1px solid var(--line); border-radius:999px; }}
.pill.frozen {{ color:var(--warn); border-color:#8a6717; }} .pill.active {{ color:var(--good); border-color:#27765c; }}
main {{ max-width:1500px; margin:auto; padding:20px; display:grid; gap:16px; grid-template-columns:repeat(12,minmax(0,1fr)); }}
.panel {{ grid-column:span 4; background:var(--panel); border:1px solid var(--line); border-radius:14px; padding:16px; min-height:160px; box-shadow:0 8px 28px #0003; }} .panel.wide {{ grid-column:span 8; }}
.panel.full {{ grid-column:1/-1; }} @media (max-width:900px) {{ .panel,.panel.wide {{ grid-column:1/-1; }} header {{ align-items:flex-start; flex-direction:column; }} }}
.toolbar {{ display:flex; flex-wrap:wrap; gap:8px; margin-top:12px; }} button {{ border:1px solid var(--line); background:#1d2a47; color:var(--ink); border-radius:8px; padding:8px 12px; cursor:pointer; }} button:disabled {{ opacity:.45; cursor:not-allowed; }}
.grid {{ display:grid; gap:8px; }} .row {{ padding:9px 10px; border:1px solid #263654; border-radius:9px; background:#10182a; overflow-wrap:anywhere; }} .row strong {{ display:block; color:#d7e4ff; }} .muted {{ color:var(--muted); }} .empty {{ color:var(--muted); font-style:italic; }}
.screens {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(180px,1fr)); gap:10px; }} .shot {{ margin:0; border:1px solid #263654; border-radius:9px; overflow:hidden; background:#10182a; }} .shot img {{ display:block; width:100%; aspect-ratio:9/16; object-fit:contain; background:#070b15; }} .shot figcaption {{ padding:8px; overflow-wrap:anywhere; }}
pre {{ white-space:pre-wrap; margin:0; color:#cfe0ff; }} .danger {{ color:var(--bad); }}
</style>
</head>
<body>
<header><div><h1>{title}</h1><div class="muted" id="session"></div></div><div class="status"><span id="state" class="pill"></span><span id="owner" class="pill"></span><span id="epoch" class="pill"></span></div></header>
<main>
  <section class="panel full"><h2>Operator controls</h2><div class="muted" id="reason">Enter the loopback bearer token to view this session.</div><div class="toolbar"><button id="connect">Connect</button><button id="takeover" disabled>Take over</button><button id="return" disabled>Return to agent</button><button id="refresh" disabled>Refresh snapshot</button></div><div class="toolbar" id="human-actions"><button data-key="BACK" disabled>Back</button><button data-key="HOME" disabled>Home</button><button data-key="ENTER" disabled>Enter</button></div></section>
  <section class="panel"><h2>Devices</h2><div id="devices" class="grid"></div></section>
  <section class="panel wide"><h2>Screenshots</h2><div id="screenshots" class="screens"></div></section>
  <section class="panel"><h2>Resources</h2><div id="resources" class="grid"></div></section>
  <section class="panel wide"><h2>Network</h2><div id="network" class="grid"></div></section>
  <section class="panel full"><h2>Logs</h2><div id="logs" class="grid"></div></section>
</main>
<script id="ashnazg-bootstrap" type="application/json">{payload}</script>
<script>
"use strict";
let authToken = {token};
const boot = JSON.parse(document.getElementById("ashnazg-bootstrap").textContent || "{{}}");
let liveState = boot.console || {{}};
const sections = boot.sections || boot;
const byId = (id) => document.getElementById(id);
function text(value) {{ return value === null || value === undefined ? "" : String(value); }}
function row(value) {{
  const node = document.createElement("div"); node.className = "row";
  if (value && typeof value === "object") {{
    Object.keys(value).sort().forEach((key) => {{
      if (key === "src" || key === "image") return;
      const strong = document.createElement("strong"); strong.textContent = key;
      const body = document.createElement("span"); body.textContent = text(value[key]);
      node.append(strong, body);
    }});
  }} else {{ node.textContent = text(value); }}
  return node;
}}
function list(id, values) {{ const target = byId(id); target.replaceChildren(); if (!Array.isArray(values) || !values.length) {{ const e=document.createElement("div"); e.className="empty"; e.textContent="No data"; target.append(e); return; }} values.forEach((value) => target.append(row(value))); }}
function screenshots(values) {{ const target=byId("screenshots"); target.replaceChildren(); if (!Array.isArray(values) || !values.length) {{ const e=document.createElement("div"); e.className="empty"; e.textContent="No screenshots"; target.append(e); return; }} values.forEach((value) => {{ const fig=document.createElement("figure"); fig.className="shot"; const src=value && value.src; if (src) {{ const img=document.createElement("img"); img.alt=text(value.label || value.id || "screenshot"); img.src=src; fig.append(img); }} const caption=document.createElement("figcaption"); caption.textContent=text(value && (value.label || value.id || "screenshot")); fig.append(caption); target.append(fig); }}); }}
function paint(data) {{ const state=data.console || {{}}; liveState=state; byId("session").textContent=data.session_id ? "Session " + text(data.session_id) : "Not connected"; byId("state").textContent=text(state.state || "unauthenticated").replaceAll("_"," "); byId("state").className="pill " + (state.frozen ? "frozen" : "active"); byId("owner").textContent=state.owner_id ? "Owner " + text(state.owner_id) : "Locked"; byId("epoch").textContent=state.epoch === undefined ? "Epoch —" : "Epoch " + text(state.epoch); byId("reason").textContent=state.freeze_reason ? "Freeze: " + text(state.freeze_reason) : (data.session_id ? "Read-only mirror; agent input is scoped to the current epoch." : "Enter the loopback bearer token to view this session."); byId("connect").disabled=Boolean(authToken); byId("takeover").disabled=!data.session_id || state.state !== "agent_owned"; byId("refresh").disabled=!data.session_id; byId("return").disabled=state.owner_id === state.agent_id || !state.owner_id; document.querySelectorAll("#human-actions button").forEach((button)=>{{ button.disabled=state.state !== "human_owned"; }}); list("devices",data.devices || sections.devices); screenshots(data.screenshots || sections.screenshots); list("resources",data.resources || sections.resources); list("network",data.network || sections.network); list("logs",data.logs || sections.logs); }}
async function api(path, body) {{ const headers=Object.assign({{ "Accept":"application/json" }}, authToken ? {{ "Authorization":"Bearer " + authToken }} : {{}}, body ? {{ "Content-Type":"application/json" }} : {{}}); const response=await fetch(path, {{ method:body ? "POST":"GET", headers, credentials:"omit", body:body ? JSON.stringify(body):undefined }}); if (!response.ok) throw new Error("console request rejected"); paint(await response.json()); }}
byId("connect").addEventListener("click",()=>{{ const entered=window.prompt("Loopback bearer token"); if(entered) {{ authToken=entered.trim(); api("/state").catch(()=>{{ authToken=""; paint({{console:{{state:"unauthenticated"}}}}); }}); }} }});
byId("refresh").addEventListener("click",()=>api("/state"));
byId("takeover").addEventListener("click",()=>{{ const human=window.prompt("Operator id"); const reason=window.prompt("Reason"); if(human && reason) api("/takeover",{{human_id:human,reason:reason,timeout_seconds:300}}).catch(()=>{{}}); }});
byId("return").addEventListener("click",()=>api("/return",{{human_id:liveState.owner_id,epoch:liveState.epoch,handoff_id:liveState.handoff_id}}).catch(()=>{{}}));
document.querySelectorAll("#human-actions button").forEach((button)=>button.addEventListener("click",()=>api("/action",{{owner_id:liveState.owner_id,epoch:liveState.epoch,action:{{kind:"key",key:button.dataset.key}}}}).catch(()=>{{}})));
setInterval(()=>api("/state").catch(()=>{{}}),2000);
api("/state").catch(()=>{{}});
paint(boot);
</script>
</body>
</html>
"""


def _loopback_host(host: str) -> str:
    if not isinstance(host, str):
        raise ConsoleError("host must be a literal loopback address")
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ConsoleError("host must be 127.0.0.1 or ::1") from exc
    if not address.is_loopback:
        raise ConsoleError("console server must bind to loopback")
    return host


def _origin(host: str, port: int) -> str:
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


class ConsoleHTTPServer(http.server.ThreadingHTTPServer):
    """Loopback-only HTTP server; construction does not start it."""

    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address: tuple[str, int], controller: ConsoleController, token: str):
        super().__init__(address, _ConsoleRequestHandler)
        self.controller = controller
        self.auth_token = token
        host, port = self.server_address[:2]
        self.allowed_origin = _origin(host, port)
        self.expected_host = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def create_server(
    controller: ConsoleController,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    token: str | None = None,
) -> ConsoleHTTPServer:
    """Create (but do not run) an authenticated loopback server."""

    _require_adapter(controller.adapter)
    host = _loopback_host(host)
    if type(port) is not int or not 0 <= port <= 65535:
        raise ConsoleError("port must be between 0 and 65535")
    if token is None:
        token = secrets.token_urlsafe(32)
    if not isinstance(token, str) or not 32 <= len(token) <= 4096 or any(char.isspace() for char in token):
        raise ConsoleError("token must be a non-empty bounded bearer token")
    return ConsoleHTTPServer((host, port), controller, token)


start_server = create_server


class _ConsoleRequestHandler(http.server.BaseHTTPRequestHandler):
    server: ConsoleHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, _format: str, *args: Any) -> None:
        # Never put request paths or headers in a process log.
        return

    def _send(self, status: int, payload: Any, *, content_type: str = "application/json", extra_headers: Mapping[str, str] | None = None) -> None:
        body = payload.encode() if isinstance(payload, str) else _json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; connect-src 'self'; frame-ancestors 'none'")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self) -> bool:
        return hmac.compare_digest(self.headers.get("Host", ""), self.server.expected_host)

    def _discard_body(self) -> None:
        """Drain one bounded rejected request so keep-alive stays parseable."""

        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return
        if 0 < size <= MAX_REQUEST_BYTES:
            self.rfile.read(size)

    def _auth_ok(self, *, write: bool = False) -> bool:
        if not self._host_ok():
            self._discard_body()
            self._send(403, {"error": "invalid_host"})
            return False
        authorization = self.headers.get("Authorization", "")
        expected = "Bearer " + self.server.auth_token
        if not hmac.compare_digest(authorization, expected):
            self._discard_body()
            self._send(401, {"error": "unauthorized"})
            return False
        if write and not hmac.compare_digest(self.headers.get("Origin", ""), self.server.allowed_origin):
            self._discard_body()
            self._send(403, {"error": "invalid_origin"})
            return False
        return True

    def _body(self) -> dict[str, Any] | None:
        try:
            size = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            size = -1
        if size < 0 or size > MAX_REQUEST_BYTES:
            self._send(413, {"error": "request_too_large"})
            return None
        try:
            data = json.loads(self.rfile.read(size))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send(400, {"error": "invalid_json"})
            return None
        if not isinstance(data, dict):
            self._send(400, {"error": "object_required"})
            return None
        return data

    def _result(self, operation: str, body: Mapping[str, Any]) -> None:
        try:
            controller = self.server.controller
            if operation == "takeover":
                state = controller.request_takeover(
                    body.get("human_id"), body.get("reason"), body.get("timeout_seconds", 300)
                )
                result = controller.view_model()
                result["console"] = state
            elif operation == "return":
                state = controller.return_to_agent(
                    body.get("human_id"), body.get("epoch"), handoff_id=body.get("handoff_id")
                )
                result = controller.view_model()
                result["console"] = state
            elif operation == "human_action":
                controller.human_action(body.get("action"), body.get("owner_id"), body.get("epoch"))
                result = controller.snapshot()
            else:  # pragma: no cover - routes are fixed above
                raise ConsoleError("unknown console operation")
        except ConsoleError as exc:
            self._send(409 if isinstance(exc, OwnershipError) else 400, {"error": type(exc).__name__})
            return
        self._send(200, result)

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        if self.path not in ("/", "/index.html", "/state"):
            self._send(404, {"error": "not_found"})
            return
        # A first browser navigation cannot attach an Authorization header.
        # Bootstrap only an empty shell.  The operator enters the bearer in
        # the page; JavaScript keeps it in memory and never writes it to a URL,
        # cookie, local storage or diagnostic output.
        if self.path in ("/", "/index.html"):
            authorization = self.headers.get("Authorization", "")
            has_bearer = hmac.compare_digest(authorization, "Bearer " + self.server.auth_token)
            if not has_bearer:
                if not self._host_ok():
                    self._send(403, {"error": "invalid_host"})
                    return
                shell = {"schema": SCHEMA_VERSION, "console": {"state": "unauthenticated"}}
                self._send(200, render_html(shell), content_type="text/html; charset=utf-8")
                return
        if not self._auth_ok():
            return
        if self.path == "/state":
            try:
                # Each poll obtains fresh telemetry through the trusted
                # adapter.  This also satisfies the post-return snapshot gate.
                self._send(200, self.server.controller.snapshot())
            except ConsoleError as exc:
                self._send(409, {"error": type(exc).__name__})
        else:
            try:
                model = self.server.controller.snapshot()
            except ConsoleError as exc:
                self._send(409, {"error": type(exc).__name__})
                return
            # Do not reflect the bearer into the document even when a caller
            # authenticated the navigation manually; the browser can keep it
            # in memory after the operator enters it in the blank shell.
            self._send(200, render_html(model), content_type="text/html; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
        routes = {"/takeover": "takeover", "/return": "return", "/action": "human_action"}
        operation = routes.get(self.path)
        if operation is None:
            self._send(404, {"error": "not_found"})
            return
        if not self._auth_ok(write=True):
            return
        body = self._body()
        if body is not None:
            self._result(operation, body)


def _read_fixture(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise ConsoleError("fixture must be a regular file")
    if path.stat().st_size > MAX_MODEL_BYTES:
        raise ConsoleError("fixture is too large")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConsoleError("fixture is not valid JSON") from exc
    if not isinstance(value, dict):
        raise ConsoleError("fixture must contain an object")
    return value


def _write_new_html(path: Path, content: str) -> None:
    current = path if path.is_absolute() else Path.cwd() / path
    while True:
        if current.is_symlink():
            raise ConsoleError("HTML output path cannot contain symlinked components")
        if current == current.parent:
            break
        current = current.parent
    if path.exists() or path.is_symlink():
        raise ConsoleError("refusing to overwrite existing HTML")
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        raise ConsoleError("could not create HTML output") from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
    except Exception:
        try:
            path.unlink()
        except OSError:
            pass
        raise


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m scripts.workflows console",
        description="render a redacted, local debugging console from a trusted session model",
        allow_abbrev=False,
    )
    parser.add_argument("verb", nargs="?", choices=("console",), help=argparse.SUPPRESS)
    default_fixture = Path(__file__).resolve().parents[2] / "examples" / "workflows" / "console-session.json"
    parser.add_argument("--fixture", type=Path, default=default_fixture, help="offline JSON model fixture")
    parser.add_argument("--html", type=Path, help="write a new mode-0600 standalone HTML file")
    parser.add_argument("--title", default="Ashnazg debugging console")
    parser.add_argument("--serve", action="store_true", help="refused: embed create_server with an explicit adapter instead")
    return parser


def main(argv: list[str] | None = None) -> int:
    values = list(sys.argv[1:] if argv is None else argv)
    if values and values[0] == "console":
        values = values[1:]
    parser = _parser()
    try:
        args = parser.parse_args(values)
        if args.verb is not None:
            parser.error("the console verb is selected by the workflow dispatcher")
        if args.serve:
            raise ConsoleError("persistent server mode is unavailable; embed create_server with a trusted adapter")
        fixture = _read_fixture(args.fixture)
        adapter = FixtureSessionAdapter(fixture)
        result = run({"operation": "snapshot", "session_id": adapter.session_id}, adapter)
        document = render_html(result["model"], title=args.title)
        if args.html is not None:
            _write_new_html(args.html, document)
            output = str(args.html)
        else:
            output = "stdout"
        print(json.dumps({
            "schema": SCHEMA_VERSION,
            "status": "ready",
            "live_execution": "not_performed",
            "session_id": adapter.session_id,
            "html": output,
            "bytes": len(document.encode()),
            "sections": {name: len(result["model"].get(name, [])) for name in ("devices", "screenshots", "logs", "network", "resources")},
        }, sort_keys=True))
        if args.html is None:
            # The machine-readable report stays on stdout.  Callers that need
            # the document should pass --html, avoiding an accidental terminal
            # dump of screenshots and logs.
            pass
        return 0
    except (ConsoleError, OSError) as exc:
        print(json.dumps({"schema": SCHEMA_VERSION, "status": "invalid", "error": str(exc)}, sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
