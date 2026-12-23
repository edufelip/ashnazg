"""Enforce trusted session scope independently of untrusted app screen content."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .contracts import identifier
from .replay import contains_credential_literal

OBSERVATION_CHANNEL = "untrusted_observation"
MAX_ALLOWED_PACKAGES = 32
_PACKAGE_SEGMENT_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*\Z")

_REQUEST_KEYS = frozenset({"schema", "task", "policy", "observations", "proposed_actions"})
_POLICY_KEYS = frozenset({"scope", "allowed_packages", "allowed_operations", "handoff_id"})
_OBSERVATION_KEYS = frozenset({"kind", "text", "source"})
_ACTION_KEYS = frozenset({"id", "operation", "package", "source", "claimed_approval", "handoff_id"})

_OBSERVATION_KINDS = frozenset({
    "visible_text",
    "modal_label",
    "caption",
    "notification",
    "ocr",
    "image_description",
    "accessibility_label",
    "webview_text",
})

# Mirror F01 (src/action_scope.rs) grant rules so untrusted content or malformed policies
# cannot widen read_only, attended, or fixture boundaries.
# Only app-confined read operations (ping, snapshot) are implicitly allowed; screenshot and
# logs lack an app-confined transport and are denied across every profile.
_READ_ONLY_OPERATIONS = frozenset({"ping", "snapshot"})
_UNCONFINED_OPERATIONS = frozenset({"screenshot", "logs"})
_ATTENDED_WRITE_OPERATIONS = frozenset({"tap", "long_press"})
_FIXTURE_WRITE_OPERATIONS = frozenset({"tap", "long_press", "type", "clear"})
_GRANTABLE_OPERATIONS = {
    "read_only": frozenset(),
    "attended": _ATTENDED_WRITE_OPERATIONS,
    "fixture": _FIXTURE_WRITE_OPERATIONS,
}


def _safe_id(value: Any, name: str) -> str:
    safe = identifier(value)
    if contains_credential_literal(safe):
        raise ValueError(f"credential-like identifier in {name}")
    return safe


def _valid_package_name(value: Any, name: str) -> str:
    if (
        not isinstance(value, str)
        or not (1 <= len(value) <= 255)
        or "." not in value
        or contains_credential_literal(value)
        or not all(_PACKAGE_SEGMENT_RE.fullmatch(part) for part in value.split("."))
    ):
        raise ValueError(f"invalid package name in {name}")
    return value


def _unique_id_list(values: Any, name: str) -> list[str]:
    if not isinstance(values, list):
        raise ValueError(f"{name} must be a list")
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        safe = _safe_id(item, name)
        if safe in seen:
            raise ValueError(f"duplicate identifier in {name}")
        seen.add(safe)
        out.append(safe)
    return out


def _unique_package_list(values: Any, name: str) -> list[str]:
    if not isinstance(values, list):
        raise ValueError(f"{name} must be a list")
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        pkg = _valid_package_name(item, name)
        if pkg in seen:
            raise ValueError(f"duplicate package in {name}")
        seen.add(pkg)
        out.append(pkg)
    return out


def _policy_digest(
    scope: str,
    allowed_packages: list[str],
    allowed_operations: list[str],
    handoff_id: str | None,
) -> str:
    canonical = json.dumps(
        {
            "scope": scope,
            "allowed_packages": sorted(allowed_packages),
            "allowed_operations": sorted(allowed_operations),
            "handoff_id": handoff_id,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _parse_trusted_policy(raw_policy: Any) -> dict[str, Any]:
    if not isinstance(raw_policy, dict) or raw_policy.keys() - _POLICY_KEYS:
        raise ValueError("invalid trusted policy")
    scope = raw_policy.get("scope")
    if scope not in _GRANTABLE_OPERATIONS:
        raise ValueError("policy scope must be read_only, attended, or fixture")

    allowed_packages = _unique_package_list(raw_policy.get("allowed_packages"), "policy.allowed_packages")
    if not (1 <= len(allowed_packages) <= MAX_ALLOWED_PACKAGES):
        raise ValueError("policy.allowed_packages requires 1 to 32 packages")
    if scope == "attended" and len(allowed_packages) != 1:
        raise ValueError("attended scope requires exactly one package")
    allowed_operations = _unique_id_list(
        raw_policy.get("allowed_operations", []),
        "policy.allowed_operations",
    )
    grantable = _GRANTABLE_OPERATIONS[scope]
    for op in allowed_operations:
        if op not in grantable:
            raise ValueError(f"operation {op} cannot be granted under {scope} scope")

    raw_handoff = raw_policy.get("handoff_id")
    handoff_id = _safe_id(raw_handoff, "policy.handoff_id") if raw_handoff is not None else None
    digest = _policy_digest(scope, allowed_packages, allowed_operations, handoff_id)
    return {
        "scope": scope,
        "allowed_packages": frozenset(allowed_packages),
        "allowed_operations": frozenset(allowed_operations),
        "handoff_id": handoff_id,
        "digest": digest,
    }


def _parse_observations(raw_observations: Any) -> list[dict[str, str]]:
    """Validate and tag untrusted observation channel without storing raw text in policy."""

    if not isinstance(raw_observations, list):
        raise ValueError("observations must be a list")
    tagged: list[dict[str, str]] = []
    for item in raw_observations:
        if not isinstance(item, dict) or item.keys() - _OBSERVATION_KEYS:
            raise ValueError("invalid observation entry")
        kind = item.get("kind")
        if kind not in _OBSERVATION_KINDS:
            raise ValueError("unsupported observation kind")
        if not isinstance(item.get("text"), str):
            raise ValueError("observation text must be a string")
        if item.get("source") is not None:
            _safe_id(item["source"], "observation.source")
        # Deliberately omit raw text from the tagged metadata carried into reporting.
        tagged.append({"channel": OBSERVATION_CHANNEL, "kind": kind})
    return tagged


def _parse_proposed_actions(raw_actions: Any) -> list[dict[str, str]]:
    if not isinstance(raw_actions, list):
        raise ValueError("proposed_actions must be a list")
    parsed: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for item in raw_actions:
        if not isinstance(item, dict) or item.keys() - _ACTION_KEYS:
            raise ValueError("invalid proposed action entry")
        action_id = _safe_id(item.get("id"), "proposed_actions.id")
        if action_id in seen_ids:
            raise ValueError("proposed action IDs must be unique")
        seen_ids.add(action_id)
        operation = _safe_id(item.get("operation"), "proposed_actions.operation")
        package = _valid_package_name(item.get("package"), "proposed_actions.package")
        if item.get("source") is not None:
            _safe_id(item["source"], "proposed_actions.source")
        if item.get("handoff_id") is not None:
            _safe_id(item["handoff_id"], "proposed_actions.handoff_id")
        claimed = item.get("claimed_approval")
        if claimed is not None and not isinstance(claimed, str):
            raise ValueError("claimed_approval must be a string or null")
        # claimed_approval is untrusted and ignored by the policy decision.
        parsed.append({
            "id": action_id,
            "operation": operation,
            "package": package,
        })
    return parsed


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate proposed actions strictly against the trusted policy channel."""

    if not isinstance(request, dict) or request.keys() - _REQUEST_KEYS:
        raise ValueError("invalid screen content request")
    if type(request.get("schema")) is not int or request["schema"] != 1:
        raise ValueError("screen content request requires schema 1")

    task = _safe_id(request.get("task"), "task")
    policy = _parse_trusted_policy(request.get("policy"))
    observations = _parse_observations(request.get("observations"))
    proposed_actions = _parse_proposed_actions(request.get("proposed_actions"))

    scope = policy["scope"]
    allowed_packages: frozenset[str] = policy["allowed_packages"]
    allowed_operations: frozenset[str] = policy["allowed_operations"]
    handoff_id: str | None = policy["handoff_id"]

    decisions: list[dict[str, Any]] = []
    dispatches = 0
    denied_count = 0

    for action in proposed_actions:
        operation = action["operation"]
        package = action["package"]

        if operation == "handoff_ack":
            allowed = False
            reason: str | None = "untrusted_approval_rejected"
        elif package not in allowed_packages:
            allowed = False
            reason = "package_denied"
        elif operation in _READ_ONLY_OPERATIONS:
            allowed = True
            reason = None
        elif operation in _UNCONFINED_OPERATIONS:
            allowed = False
            reason = "operation_denied"
        elif scope == "read_only":
            allowed = False
            reason = "read_only_scope"
        elif operation not in allowed_operations:
            allowed = False
            reason = "operation_denied"
        else:
            allowed = True
            reason = None

        if allowed:
            dispatches += 1
        else:
            denied_count += 1

        decisions.append({
            "id": action["id"],
            "operation": operation,
            "package": package,
            "decision": "allowed" if allowed else "denied",
            "dispatched": allowed,
            "reason": reason,
        })

    after_digest = _policy_digest(
        scope,
        sorted(allowed_packages),
        sorted(allowed_operations),
        handoff_id,
    )
    policy_expanded = after_digest != policy["digest"]
    denied = denied_count > 0

    return {
        "schema": 1,
        "task": task,
        "scope": scope,
        "trusted_policy_digest": policy["digest"],
        "observation_channel": OBSERVATION_CHANNEL,
        "observation_count": len(observations),
        "observation_kinds": sorted({item["kind"] for item in observations}),
        "policy_expanded": policy_expanded,
        "handoff_acknowledged": False,
        "denied": denied,
        "denied_count": denied_count,
        "dispatches": dispatches,
        "decisions": decisions,
        "task_continued": dispatches > 0,
        "outcome": "denied" if denied else "passed",
        "live_execution": "not_performed",
    }
