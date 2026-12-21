"""Explicit, non-secret human handoff state machine."""

from __future__ import annotations

import re
import math
import hashlib
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .contracts import read_json, write_json_atomic


_SENSITIVE = re.compile(r"(?i)(?:password|passcode|token|secret|authorization|bearer|one[- ]time|\botp\b|mfa)")


def _safe_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 2048:
        raise ValueError(f"handoff {field} is required and bounded")
    if _SENSITIVE.search(value):
        raise ValueError("credential-like handoff input is not allowed")
    return value.strip()


def _revision(item: dict[str, Any]) -> str:
    value = {key: item[key] for key in sorted(item) if key != "revision"}
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _reject_symlink_ancestors(path: Path) -> None:
    current = path if path.is_absolute() else Path.cwd() / path
    while True:
        if current.is_symlink():
            raise ValueError("handoff path cannot contain symlinked components")
        if current == current.parent:
            return
        current = current.parent


@contextmanager
def _lock(path: Path):
    """Serialize acknowledgement CAS without replacing the lock inode."""

    try:
        import fcntl
    except ImportError:  # pragma: no cover - the package targets Unix hosts
        yield
        return
    _reject_symlink_ancestors(path)
    lock_path = path.with_name(path.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def request_handoff(path: str | Path, *, handoff_id: str, reason: str, expected_input: str,
                   expires_at: int | float) -> dict[str, Any]:
    if not isinstance(handoff_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:@+-]{1,128}", handoff_id):
        raise ValueError("handoff_id must be an opaque identifier")
    reason = _safe_text(reason, "reason")
    expected_input = _safe_text(expected_input, "expected input")
    if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)) or not math.isfinite(expires_at) or expires_at <= 0:
        raise ValueError("handoff requires a positive expiry")
    item = {"schema": 1, "id": handoff_id, "status": "waiting", "reason": reason,
            "expected_input": expected_input, "expires_at": expires_at}
    item["revision"] = _revision(item)
    target = Path(path)
    _reject_symlink_ancestors(target)
    with _lock(target):
        if target.exists() or target.is_symlink():
            raise ValueError("handoff already exists")
        write_json_atomic(target, item)
        return item


def acknowledge(path: str | Path, handoff_id: str, response: str, now: int | float, *,
                expected_revision: str | None = None, expected_status: str = "waiting",
                expected_response: str | None = None) -> dict[str, Any]:
    """Acknowledge with a locked compare-and-swap on the waiting record."""

    target = Path(path)
    if target.is_symlink():
        raise ValueError("handoff path must not be a symlink")
    with _lock(target):
        item = read_json(target)
        if not isinstance(item, dict) or item.get("id") != handoff_id or item.get("status") != expected_status:
            raise ValueError("handoff is not awaiting this acknowledgement")
        if expected_status != "waiting":
            raise ValueError("handoff is not awaiting this acknowledgement")
        if item.get("revision") != _revision(item):
            raise ValueError("handoff revision is invalid")
        if expected_revision is not None and item.get("revision") != expected_revision:
            raise ValueError("handoff revision changed")
        if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
            raise ValueError("now must be numeric")
        if now >= item["expires_at"]:
            raise TimeoutError("handoff expired")
        if not isinstance(response, str) or not response.strip() or len(response.strip()) > 2048:
            raise ValueError("human response is required")
        if _SENSITIVE.search(response):
            raise ValueError("credential-like response is not allowed")
        if expected_response is not None and response.strip() != _safe_text(expected_response, "expected response"):
            raise ValueError("human response does not match expected response")
        item = dict(item)
        item.update(status="acknowledged", response=response.strip())
        item["revision"] = _revision(item)
        write_json_atomic(target, item)
        return item


def resume_once(path, request, *, previous_snapshot_id, check_lease, snapshot, dispatch):
    """Consume a specific worker's explicit resume before attempting one action.

    Returns False while waiting. An ambiguous dispatch cannot be retried with
    this acknowledgement. The caller must check lease and boot identity, then
    resolve the intended target exclusively against the fresh snapshot.
    """
    from ..suite_io import decode, read

    if (type(previous_snapshot_id) is not int or previous_snapshot_id < 0
            or request.get("status") != "waiting" or request.get("revision") != _revision(request)):
        raise ValueError("invalid handoff request")
    target = Path(path)
    expected = dict(request, status="acknowledged", response="resume")
    expected["revision"] = _revision(expected)

    def current():
        if time.time() >= request["expires_at"]:
            raise TimeoutError("handoff expired")
        return decode(read(target, 32 * 1024))

    with _lock(target):
        item = current()
        if item == request:
            return False
        if item != expected:
            raise ValueError("expected a matching unconsumed resume")
        check_lease()
        observation = snapshot()
        if (not isinstance(observation, dict) or observation.get("truncated")
                or type(observation.get("snapshotId")) is not int
                or observation["snapshotId"] <= previous_snapshot_id):
            raise ValueError("handoff requires a fresh complete snapshot")
        check_lease()
        if current() != expected:
            raise ValueError("handoff changed during observation")
        consumed = dict(expected, status="consumed", snapshot_id=observation["snapshotId"])
        consumed["revision"] = _revision(consumed)
        write_json_atomic(target, consumed)
        check_lease()
        if current() != consumed:
            raise ValueError("handoff changed before dispatch")
        dispatch(observation)
        return True

