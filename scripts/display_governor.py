#!/usr/bin/env python3
"""Offline, bounded activity policy for an explicitly qualified guest.

This module never invokes ADB, Docker, SurfaceFlinger or a shell command.  The
display object is an injected adapter and must return an explicit readback
acknowledgement for every mode request.  The policy is disabled by default;
the live runner remains a separate, explicitly gated integration tool.
"""

from __future__ import annotations

import re
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable


ACTIVE_CONFIG = 1
IDLE_CONFIG = 0
QUIET_GRACE_NS = 2_000_000_000
LEASE_TTL_NS = 30_000_000_000
MAX_LEASES = 16
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class GovernorError(ValueError):
    """A malformed policy request or an unacknowledged display transition."""


def _action_id(value: str) -> str:
    if not isinstance(value, str) or UUID_RE.fullmatch(value) is None:
        raise GovernorError("action ID must be a canonical lowercase UUID")
    try:
        if str(uuid.UUID(value)) != value:
            raise GovernorError("action ID must be a canonical lowercase UUID")
    except (ValueError, AttributeError) as exc:
        raise GovernorError("action ID must be a canonical lowercase UUID") from exc
    return value


@dataclass(frozen=True)
class GovernorReceipt:
    config: int
    acknowledged: bool
    selected_config: int | None
    sequence: int


class ActivityGovernor:
    """Keep one bounded active lease per action and settle to config 0."""

    def __init__(
        self,
        display,
        *,
        clock: Callable[[], int] = time.monotonic_ns,
        enabled: bool = False,
        lease_ttl_ns: int = LEASE_TTL_NS,
        quiet_grace_ns: int = QUIET_GRACE_NS,
        max_leases: int = MAX_LEASES,
    ):
        if type(lease_ttl_ns) is not int or lease_ttl_ns <= 0:
            raise GovernorError("lease TTL must be positive")
        if type(quiet_grace_ns) is not int or quiet_grace_ns < 0:
            raise GovernorError("quiet grace must be nonnegative")
        if type(max_leases) is not int or not 1 <= max_leases <= MAX_LEASES:
            raise GovernorError("lease cap is outside the bounded policy")
        if type(enabled) is not bool:
            raise GovernorError("enabled must be a boolean")
        self.display = display
        self.clock = clock
        self.enabled = enabled
        self.lease_ttl_ns = lease_ttl_ns
        self.quiet_grace_ns = quiet_grace_ns
        self.max_leases = max_leases
        self._available = enabled and display is not None
        self._failure_reason: str | None = None
        if enabled and display is None:
            self._failure_reason = "display adapter is unavailable"
        self._leases: dict[str, int] = {}
        self._expired_actions: OrderedDict[str, None] = OrderedDict()
        self._quiet_deadline: int | None = self.clock() + quiet_grace_ns
        self._selected_config = IDLE_CONFIG
        self._request_sequence = 0
        self._ack_sequence = 0
        self._receipts: list[GovernorReceipt] = []

    @property
    def available(self) -> bool:
        return self._available

    @property
    def failure_reason(self) -> str | None:
        return self._failure_reason

    @property
    def selected_config(self) -> int:
        return self._selected_config

    @property
    def active_count(self) -> int:
        if not self.enabled:
            return 0
        self._purge_expired()
        return len(self._leases)

    @property
    def requests(self) -> tuple[GovernorReceipt, ...]:
        return tuple(self._receipts)

    def _purge_expired(self) -> None:
        if not self._leases:
            return
        now = self.clock()
        expired = [action for action, deadline in self._leases.items() if now >= deadline]
        if not expired:
            return
        latest_deadline = max(self._leases[action] for action in expired)
        for action in expired:
            self._leases.pop(action, None)
            self._remember_expired(action)
        if not self._leases:
            self._quiet_deadline = latest_deadline + self.quiet_grace_ns

    def _remember_expired(self, action_id: str) -> None:
        self._expired_actions.pop(action_id, None)
        self._expired_actions[action_id] = None
        while len(self._expired_actions) > MAX_LEASES:
            self._expired_actions.popitem(last=False)

    def _request(self, config: int) -> GovernorReceipt:
        if config not in (IDLE_CONFIG, ACTIVE_CONFIG):
            raise GovernorError("display config must be 0 or 1")
        request = getattr(self.display, "request_config", None) if self.display is not None else None
        if request is None and self.display is not None:
            request = getattr(self.display, "request", None)
        if request is None:
            self._fail_closed("display sink has no bounded config request")
            raise GovernorError(self._failure_reason)

        self._request_sequence += 1
        try:
            response = request(config)
        except Exception as exc:  # pragma: no cover - adapter-specific failures
            self._record_rejected(config)
            self._fail_closed("display config request failed")
            raise GovernorError(self._failure_reason) from exc

        acknowledged, selected, sequence = self._read_ack(response)
        if not acknowledged or selected != config:
            self._record_rejected(config)
            self._fail_closed("display config request was not acknowledged")
            raise GovernorError(self._failure_reason)
        if sequence is not None:
            if sequence <= self._ack_sequence:
                self._record_rejected(config)
                self._fail_closed("display acknowledgement sequence is not increasing")
                raise GovernorError(self._failure_reason)
            self._ack_sequence = sequence
        receipt = GovernorReceipt(config, True, selected, sequence or self._request_sequence)
        self._receipts.append(receipt)
        self._selected_config = selected
        return receipt

    def _read_ack(self, response) -> tuple[bool, int | None, int | None]:
        if isinstance(response, dict):
            acknowledged = response.get("acknowledged") is True
            selected = response.get("selected_config")
            has_sequence = "sequence" in response or "request_sequence" in response
            raw_sequence = response.get("sequence", response.get("request_sequence"))
        else:
            acknowledged = getattr(response, "acknowledged", False) is True
            selected = getattr(response, "selected_config", None)
            has_sequence = hasattr(response, "sequence") or hasattr(response, "request_sequence")
            raw_sequence = getattr(response, "sequence", getattr(response, "request_sequence", None))
        if has_sequence and (type(raw_sequence) is not int or raw_sequence <= 0):
            return False, None, None
        sequence = raw_sequence if has_sequence else None
        return acknowledged, selected if type(selected) is int else None, sequence

    def _record_rejected(self, config: int) -> None:
        self._receipts.append(GovernorReceipt(config, False, None, self._request_sequence))

    def _fail_closed(self, reason: str) -> None:
        self._available = False
        self._failure_reason = reason
        self._leases.clear()
        self._quiet_deadline = None

    def action_started(self, action_id: str, authenticated: bool = True) -> bool:
        if not self.enabled or not self._available or authenticated is not True:
            return False
        if action_id in {"snapshot", "ui_snapshot", "ping"}:
            return False
        action_id = _action_id(action_id)
        self._purge_expired()
        if action_id in self._expired_actions:
            return False
        now = self.clock()
        if action_id in self._leases:
            self._leases[action_id] = now + self.lease_ttl_ns
            self._quiet_deadline = None
            return False
        if len(self._leases) >= self.max_leases:
            raise GovernorError("display governor lease cap reached")
        was_idle = not self._leases
        self._leases[action_id] = now + self.lease_ttl_ns
        self._quiet_deadline = None
        if not was_idle or self._selected_config == ACTIVE_CONFIG:
            return False
        try:
            self._request(ACTIVE_CONFIG)
        except GovernorError:
            self._leases.pop(action_id, None)
            return False
        return True

    def action_settled(self, action_id: str) -> bool:
        if not self.enabled or not self._available:
            return False
        if action_id in {"snapshot", "ui_snapshot", "ping"}:
            return False
        action_id = _action_id(action_id)
        self._purge_expired()
        if action_id not in self._leases:
            return False
        self._leases.pop(action_id, None)
        if not self._leases:
            self._quiet_deadline = self.clock() + self.quiet_grace_ns
        return True

    def action_failed(self, action_id: str) -> bool:
        return self.action_settled(action_id)

    def tick(self) -> bool:
        if not self.enabled or not self._available:
            return False
        self._purge_expired()
        if self._leases or self._quiet_deadline is None or self.clock() < self._quiet_deadline:
            return False
        if self._selected_config == IDLE_CONFIG:
            self._quiet_deadline = None
            return False
        try:
            self._request(IDLE_CONFIG)
        except GovernorError:
            return False
        self._quiet_deadline = None
        return True

    def snapshot(self) -> dict:
        self._purge_expired()
        return {
            "enabled": self.enabled,
            "available": self._available,
            "selected_config": self._selected_config,
            "active_count": len(self._leases),
            "quiet_deadline_ns": self._quiet_deadline,
            "request_sequence": self._request_sequence,
            "failure_reason": self._failure_reason,
        }


DisplayGovernor = ActivityGovernor


def _mode_acknowledged(value, expected: int) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("acknowledged") is not True or value.get("selected_config") != expected:
        return False
    sequence = value.get("sequence", value.get("request_sequence"))
    return sequence is None or (type(sequence) is int and sequence > 0)


def verify_acceptance_receipt(receipt: dict) -> dict:
    """Validate already-collected HWC/pool evidence without promoting gaps."""
    if not isinstance(receipt, dict):
        raise GovernorError("display receipt must be an object")
    required = ("before", "during", "after", "pool", "complete")
    missing = [name for name in required if name not in receipt]
    if missing:
        return {"complete": False, "status": "incomplete", "missing": missing}
    if receipt.get("complete") is not True:
        return {"complete": False, "status": "incomplete", "missing": []}
    before = receipt.get("before")
    if not isinstance(before, dict) or before.get("selected_config") not in (IDLE_CONFIG, ACTIVE_CONFIG):
        return {"complete": False, "status": "incomplete", "missing": ["before_mode"]}
    if not _mode_acknowledged(receipt.get("during"), ACTIVE_CONFIG):
        return {"complete": False, "status": "incomplete", "missing": ["active_ack"]}
    if not _mode_acknowledged(receipt.get("after"), IDLE_CONFIG):
        return {"complete": False, "status": "incomplete", "missing": ["idle_ack"]}
    pool = receipt.get("pool")
    if not isinstance(pool, dict) or pool.get("state") not in {"ready", "active"}:
        return {"complete": False, "status": "incomplete", "missing": ["pool_ready"]}
    snapshot = receipt.get("ui_snapshot")
    if snapshot is not None:
        if not isinstance(snapshot, dict):
            return {"complete": False, "status": "incomplete", "missing": ["snapshot_shape"]}
        if snapshot.get("mode_changed") is True:
            return {"complete": False, "status": "incomplete", "missing": ["snapshot_neutrality"]}
    return {"complete": True, "status": "verified", "missing": []}


__all__ = [
    "ACTIVE_CONFIG",
    "IDLE_CONFIG",
    "ActivityGovernor",
    "DisplayGovernor",
    "GovernorError",
    "GovernorReceipt",
    "verify_acceptance_receipt",
]
