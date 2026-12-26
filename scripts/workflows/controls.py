"""Offline selector repair and visible-control source lookup.

This workflow deliberately stops at an evidence-backed proposal.  It never
opens a device, changes a flow, writes source files, or contacts a service.
``repair`` consumes an Ashnazg UI snapshot and proposes a semantic selector
when a low-risk operation has one clearly better replacement.  ``locate``
binds a visible node to an opt-in development source index, including the
component, source line, route, handler, and recent local commits.

The input formats are intentionally small JSON objects so snapshots produced
by the existing Android tooling can be used without a new adapter.  The
loader accepts both the flat ``nodes`` snapshots and nested ``tree`` payloads.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from typing import Any, Iterable, Mapping, Sequence


SCHEMA_VERSION = 1
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_NODES = 10_000
MAX_ENTRIES = 20_000
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_COMMITS = 5

# These are observational operations.  A missing selector during a write,
# navigation, or input action always goes to review, even if its semantic score
# is high.  Callers may explicitly mark another operation low-risk, but the
# explicit opt-in is still checked against the no-side-effect flag.
LOW_RISK_OPERATIONS = frozenset({
    "assert_visible", "assert_enabled", "assert_exists", "observe", "locate",
    "read", "inspect", "verify_visible", "snapshot", "focus", "scroll",
})
CONSEQUENTIAL_OPERATIONS = frozenset({
    "tap", "click", "press", "submit", "save", "delete", "remove", "purchase",
    "navigate", "type", "input", "fill", "toggle", "swipe", "back", "long_press",
})
DESTRUCTIVE_OPERATIONS = frozenset({
    "submit", "save", "delete", "remove", "purchase", "type", "input", "fill",
    "toggle", "swipe", "back", "long_press",
})

SOURCE_EXTENSIONS = frozenset({
    ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".kt", ".kts", ".java",
    ".swift", ".py", ".xml", ".vue", ".svelte",
})
SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", ".gradle", ".idea", ".next", ".expo", "node_modules",
    "target", "build", "dist", "out", "coverage", "__pycache__", "Pods", "DerivedData",
    "artifacts", ".venv", "venv", "examples", "tests", "docs",
})
INDEX_FILE_HINTS = ("source-index", "source_map", "sourcemap", "ui-index", "instrumentation")

_DUPLICATE_JSON = object()
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+/-]{0,255}\Z")
_SHA = re.compile(r"[0-9a-fA-F]{40,64}\Z")
_PROPERTY = re.compile(
    r"(?:testID|testId|test_id|automationId|accessibilityIdentifier|resource-id|"
    r"accessibilityLabel|accessibilityHint|aria-label|contentDescription|label|title|"
    r"placeholder|text|name)\s*[:=]\s*[\"']([^\"']{1,256})[\"']"
)
_ID_PROPERTY = re.compile(
    r"(?:testID|testId|test_id|automationId|accessibilityIdentifier|resource-id)\s*[:=]\s*[\"']([^\"']{1,256})[\"']"
)
_ROLE_PROPERTY = re.compile(r"(?:role|accessibilityRole|controlType|type)\s*[:=]\s*[\"']([^\"']{1,128})[\"']")
_HANDLER = re.compile(r"(?:onPress|onClick|onSubmit|onChange|onLongPress|handler|action)\s*[:=]\s*(?:\{\s*)?([A-Za-z_$][A-Za-z0-9_$.-]*)")
_ROUTE = re.compile(r"(?:navigate|push|replace|route|screen|routeName)\s*\(?(?:\s*[:=]\s*)?[\"']([^\"']{1,256})[\"']")
_COMPONENT = re.compile(r"(?:function|class)\s+([A-Za-z_$][A-Za-z0-9_$]*)|(?:const|let|var)\s+([A-Z][A-Za-z0-9_$]*)\s*=")


class ControlsError(ValueError):
    """An input, source index, or safety contract was invalid."""


def _json_bytes(value: Any) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ControlsError("value is not canonical JSON") from exc


def _sha256(value: Any) -> str:
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def _reject_constant(value: str) -> Any:
    raise ControlsError(f"non-finite JSON value: {value}")


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ControlsError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _read_json(path: str | Path) -> Any:
    source = Path(path)
    if source.is_symlink() or not source.is_file():
        raise ControlsError(f"JSON input is not a regular file: {source}")
    if source.stat().st_size > MAX_JSON_BYTES:
        raise ControlsError("JSON input exceeds size limit")
    try:
        raw = source.read_bytes()
        return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant,
                          object_pairs_hook=_reject_duplicates)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ControlsError(f"malformed JSON input: {source}") from exc


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ControlsError(f"{label} must be an object")
    return dict(value)


def _text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _norm(value: Any) -> str:
    text = _text(value) or ""
    return re.sub(r"[^a-z0-9]+", " ", text.casefold()).strip()


def _tokens(value: Any) -> set[str]:
    return set(_norm(value).split())


def _path(value: Any, *, label: str = "source") -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ControlsError(f"{label} must be a relative POSIX path")
    candidate = PurePosixPath(value)
    if candidate.is_absolute() or ".." in candidate.parts or "." in candidate.parts:
        raise ControlsError(f"{label} must be a relative POSIX path")
    return candidate.as_posix()


def _identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ControlsError(f"{label} must be a bounded identifier")
    return value


def _first(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _list_text(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if not isinstance(value, (list, tuple)):
        return []
    result: list[str] = []
    for item in value:
        if isinstance(item, Mapping):
            item = _first(item, "label", "text", "name", "id", "testId", "test_id")
        item = _text(item)
        if item:
            result.append(item)
    return result


def _role(value: Any) -> str | None:
    text = _text(value)
    return text.casefold() if text else None


def _node_id(node: Mapping[str, Any]) -> str | None:
    return _text(_first(node, "testId", "test_id", "automationId", "accessibilityIdentifier",
                         "resourceId", "resource-id", "id", "selector"))


def _node_labels(node: Mapping[str, Any]) -> list[str]:
    values: list[str] = []
    for key in ("label", "text", "title", "name", "contentDescription", "accessibilityLabel",
                "ariaLabel", "aria-label", "placeholder", "hint"):
        values.extend(_list_text(node.get(key)))
    for key in ("nearby_labels", "nearbyLabels", "labels", "nearby_text", "nearbyText"):
        values.extend(_list_text(node.get(key)))
    visual = node.get("visual_context", node.get("visualContext"))
    if isinstance(visual, Mapping):
        values.extend(_list_text(_first(visual, "labels", "nearby_labels", "text")))
    # Keep order and remove duplicates without leaking any other node fields.
    return list(dict.fromkeys(value for value in values if value))


def _node_ancestry(node: Mapping[str, Any], inherited: Sequence[str] = ()) -> list[str]:
    raw = _first(node, "ancestry", "ancestors", "parentPath", "parent_path", "hierarchy")
    values = _list_text(raw)
    if values:
        return values
    parent = _text(_first(node, "parentId", "parent_id", "parent"))
    return [*inherited, parent] if parent else list(inherited)


def _node_route(node: Mapping[str, Any]) -> str | None:
    return _text(_first(node, "route", "screen", "navigationRoute", "navigation_route", "currentRoute"))


def _node_handler(node: Mapping[str, Any]) -> str | None:
    return _text(_first(node, "handler", "onPress", "onClick", "onSubmit", "action", "pressHandler"))


def _node_visible(node: Mapping[str, Any], inherited_visible: bool = True) -> bool:
    value = node.get("visible", node.get("isVisible", True))
    return inherited_visible and value is not False and node.get("hidden") is not True


def _node_role(node: Mapping[str, Any]) -> str | None:
    return _role(_first(node, "role", "accessibilityRole", "controlType", "type", "className"))


def _node_visual(node: Mapping[str, Any]) -> dict[str, Any]:
    visual = _first(node, "visual_context", "visualContext", "visual")
    result = dict(visual) if isinstance(visual, Mapping) else {}
    for key in ("bounds", "frame", "position", "region", "icon", "color", "size"):
        if key in node and key not in result:
            result[key] = node[key]
    return result


def _normal_node(node: Mapping[str, Any], *, ancestry: Sequence[str] = (), visible: bool = True) -> dict[str, Any]:
    copy = dict(node)
    copy["_id"] = _node_id(node)
    copy["_role"] = _node_role(node)
    copy["_labels"] = _node_labels(node)
    copy["_ancestry"] = _node_ancestry(node, ancestry)
    copy["_route"] = _node_route(node)
    copy["_handler"] = _node_handler(node)
    copy["_visual"] = _node_visual(node)
    copy["_visible"] = _node_visible(node, visible)
    return copy


def _flatten_nodes(snapshot: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = _first(snapshot, "nodes", "controls")
    if raw is None:
        tree = snapshot.get("tree", snapshot.get("root"))
        raw = [tree] if isinstance(tree, Mapping) else []
    if not isinstance(raw, list):
        raise ControlsError("snapshot nodes must be an array")
    result: list[dict[str, Any]] = []

    def visit(node: Any, ancestry: Sequence[str], visible: bool) -> None:
        if not isinstance(node, Mapping):
            raise ControlsError("snapshot nodes must contain objects")
        normalized = _normal_node(node, ancestry=ancestry, visible=visible)
        result.append(normalized)
        if len(result) > MAX_NODES:
            raise ControlsError("snapshot contains too many nodes")
        child_ancestry = [*ancestry]
        identifier = normalized.get("_id")
        label = normalized.get("label") or normalized.get("text")
        if identifier:
            child_ancestry.append(identifier)
        elif _text(label):
            child_ancestry.append(_text(label) or "")
        children = node.get("children", node.get("childNodes", []))
        if children is not None:
            if not isinstance(children, list):
                raise ControlsError("snapshot children must be an array")
            for child in children:
                visit(child, child_ancestry, normalized["_visible"])

    for item in raw:
        visit(item, (), True)
    return result


def _snapshot_build(snapshot: Mapping[str, Any]) -> dict[str, str]:
    build = snapshot.get("build", snapshot.get("build_info", {}))
    result: dict[str, str] = {}
    if isinstance(build, Mapping):
        for key in ("digest", "build_digest", "bundle_digest", "source_sha256", "manifest_sha256", "version"):
            value = _text(build.get(key))
            if value:
                result[key] = value
    for key in ("build_digest", "bundle_digest", "source_sha256", "manifest_sha256", "version"):
        value = _text(snapshot.get(key))
        if value and key not in result:
            result[key] = value
    if "build_digest" not in result and result.get("digest"):
        result["build_digest"] = result["digest"]
    return result


def _snapshot_guard(snapshot: Mapping[str, Any]) -> str | None:
    """Return a fail-closed reason for an explicitly incomplete/stale snapshot."""

    if snapshot.get("truncated") is True or snapshot.get("complete") is False:
        return "incomplete_snapshot"
    if snapshot.get("stale") is True or snapshot.get("stale_build") is True:
        return "stale_build"
    return None


def _target_from(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        return {"testId": value}
    if not isinstance(value, Mapping):
        return {}
    target = dict(value)
    # Accept the common aliases used in Android and React Native snapshots.
    if "testId" not in target:
        for key in ("test_id", "automationId", "accessibilityIdentifier", "resourceId", "id"):
            if key in target:
                target["testId"] = target[key]
                break
    if "label" not in target:
        target_label = _first(target, "text", "title", "contentDescription", "accessibilityLabel", "name")
        if target_label is not None:
            target["label"] = target_label
    if "nearby_labels" not in target:
        target["nearby_labels"] = _list_text(_first(target, "nearbyLabels", "labels", "nearbyText"))
    if "ancestry" not in target:
        target["ancestry"] = _list_text(_first(target, "ancestors", "ancestor", "parentPath", "parent_path", "hierarchy", "parent"))
    return target


def _request_target(snapshot: Mapping[str, Any], request: Mapping[str, Any] | None = None) -> dict[str, Any]:
    source = request or snapshot
    for key in ("target", "control", "selector", "failed_selector", "failedSelector", "original"):
        if key in source and source[key] is not None:
            return _target_from(source[key])
    # A request may identify a target by its top-level fields.
    fields = {key: source[key] for key in (
        "testId", "test_id", "id", "role", "accessibilityRole", "label", "text", "ancestor", "parent",
        "parentId", "route", "screen", "nearby_labels", "nearbyLabels", "visual_context",
    ) if key in source}
    return _target_from(fields)


def _selector_for(node: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    identifier = node.get("_id") or _node_id(node)
    role = node.get("_role") or _node_role(node)
    labels = node.get("_labels") or _node_labels(node)
    ancestry = node.get("_ancestry") or _node_ancestry(node)
    route = node.get("_route") or _node_route(node)
    if identifier:
        result["testId"] = identifier
    if role:
        result["role"] = role
    if labels:
        result["label"] = labels[0]
    if ancestry:
        result["ancestor"] = ancestry[-1]
    if route:
        result["route"] = route
    return result


def _similarity_tokens(left: Iterable[str], right: Iterable[str]) -> float:
    a = set().union(*(_tokens(value) for value in left if value)) if left else set()
    b = set().union(*(_tokens(value) for value in right if value)) if right else set()
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _visual_similarity(left: Mapping[str, Any], right: Mapping[str, Any]) -> float:
    if not left or not right:
        return 0.0
    shared = 0
    total = 0
    for key in ("region", "icon", "color", "size", "position"):
        if key in left and key in right:
            total += 1
            if _norm(left[key]) == _norm(right[key]):
                shared += 1
    # Bounds are useful context but are never accepted as an identity by
    # themselves.  Compare their coarse region when supplied by a snapshot.
    for key in ("bounds", "frame"):
        if key in left and key in right:
            total += 1
            if left[key] == right[key]:
                shared += 1
    return shared / total if total else 0.0


def _score_node(target: Mapping[str, Any], node: Mapping[str, Any]) -> tuple[float, list[str]]:
    score = 0.0
    reasons: list[str] = []
    target_role = _role(_first(target, "role", "accessibilityRole", "controlType", "type"))
    node_role = node.get("_role") or _node_role(node)
    if target_role and node_role:
        if target_role == node_role:
            score += 0.28
            reasons.append("semantic_role")
        else:
            return 0.0, ["role_mismatch"]

    target_labels = _list_text(_first(target, "nearby_labels", "nearbyLabels", "labels", "nearbyText"))
    target_label = _first(target, "label", "text", "title", "contentDescription", "accessibilityLabel", "name")
    if target_label is not None:
        target_labels = [*target_labels, *_list_text(target_label)]
    node_labels = node.get("_labels") or _node_labels(node)
    label_norm = _norm(target_label)
    if label_norm and any(_norm(label) == label_norm for label in node_labels):
        score += 0.20
        reasons.append("exact_label")
    elif target_labels and _similarity_tokens(target_labels, node_labels) >= 0.34:
        score += 0.11
        reasons.append("nearby_label")

    target_ancestry = _list_text(_first(target, "ancestry", "ancestors", "parentPath", "parent_path", "hierarchy", "parent"))
    node_ancestry = node.get("_ancestry") or _node_ancestry(node)
    if target_ancestry and node_ancestry:
        target_tokens = [_norm(item) for item in target_ancestry]
        node_tokens = [_norm(item) for item in node_ancestry]
        if target_tokens == node_tokens or (len(target_tokens) <= len(node_tokens)
                                             and node_tokens[-len(target_tokens):] == target_tokens):
            score += 0.27
            reasons.append("hierarchy")
        elif _similarity_tokens(target_ancestry, node_ancestry) >= 0.34:
            score += 0.12
            reasons.append("nearby_hierarchy")

    target_route = _text(_first(target, "route", "screen", "navigationRoute", "currentRoute"))
    node_route = node.get("_route") or _node_route(node)
    if target_route and node_route:
        if _norm(target_route) != _norm(node_route):
            return 0.0, ["route_mismatch"]
        score += 0.10
        reasons.append("route")

    target_handler = _text(_first(target, "handler", "onPress", "onClick", "action"))
    node_handler = node.get("_handler") or _node_handler(node)
    if target_handler and node_handler and _norm(target_handler) == _norm(node_handler):
        score += 0.06
        reasons.append("handler")

    visual = _first(target, "visual_context", "visualContext", "visual")
    visual_score = _visual_similarity(visual if isinstance(visual, Mapping) else {}, node.get("_visual", {}))
    if visual_score:
        score += 0.09 * visual_score
        reasons.append("visual_context")

    target_id = _text(_first(target, "testId", "test_id", "id", "selector"))
    node_id = node.get("_id") or _node_id(node)
    if target_id and node_id and target_id == node_id:
        score += 0.42
        reasons.append("stable_id")
    return min(score, 1.0), reasons


def _score_entry(node: Mapping[str, Any], entry: Mapping[str, Any]) -> tuple[float, list[str]]:
    score = 0.0
    reasons: list[str] = []
    node_id = node.get("_id") or _node_id(node)
    entry_id = _text(_first(entry, "testId", "test_id", "control_id", "controlId", "id", "selector"))
    if node_id and entry_id and node_id == entry_id:
        score += 0.64
        reasons.append("stable_id")
    elif node_id and entry_id:
        # A different test ID is an explicit mismatch.  Do not let a shared
        # label accidentally jump to a different row.
        score -= 0.40

    node_role = node.get("_role") or _node_role(node)
    entry_role = _role(_first(entry, "role", "accessibilityRole", "controlType", "type"))
    if node_role and entry_role:
        if node_role != entry_role:
            return 0.0, ["role_mismatch"]
        score += 0.10
        reasons.append("semantic_role")
    labels = node.get("_labels") or _node_labels(node)
    entry_labels = _list_text(_first(entry, "label", "text", "title", "contentDescription", "accessibilityLabel", "name"))
    if entry_labels and labels:
        similarity = _similarity_tokens(entry_labels, labels)
        if similarity >= 0.9:
            score += 0.16
            reasons.append("exact_label")
        elif similarity >= 0.34:
            score += 0.08
            reasons.append("label")
    node_ancestry = node.get("_ancestry") or _node_ancestry(node)
    entry_ancestry = _list_text(_first(entry, "ancestry", "ancestors", "parentPath", "parent_path", "hierarchy", "parent"))
    if node_ancestry and entry_ancestry:
        if [_norm(x) for x in node_ancestry] == [_norm(x) for x in entry_ancestry]:
            score += 0.16
            reasons.append("hierarchy")
        elif _similarity_tokens(node_ancestry, entry_ancestry) >= 0.34:
            score += 0.06
            reasons.append("nearby_hierarchy")
    node_route = node.get("_route") or _node_route(node)
    entry_route = _text(_first(entry, "route", "screen", "navigationRoute", "currentRoute"))
    if node_route and entry_route:
        if _norm(node_route) != _norm(entry_route):
            return 0.0, ["route_mismatch"]
        score += 0.08
        reasons.append("route")
    node_handler = node.get("_handler") or _node_handler(node)
    entry_handler = _text(_first(entry, "handler", "onPress", "onClick", "action"))
    if node_handler and entry_handler and _norm(node_handler) == _norm(entry_handler):
        score += 0.05
        reasons.append("handler")
    return max(0.0, min(score, 1.0)), reasons


def _candidate_public(node: Mapping[str, Any], score: float, reasons: Sequence[str]) -> dict[str, Any]:
    return {
        "selector": _selector_for(node),
        "id": node.get("_id") or _node_id(node),
        "role": node.get("_role") or _node_role(node),
        "label": (node.get("_labels") or _node_labels(node) or [None])[0],
        "ancestor": (node.get("_ancestry") or _node_ancestry(node) or [None])[-1],
        "route": node.get("_route") or _node_route(node),
        "confidence": round(score, 4),
        "reasons": list(reasons),
    }


def _operation(request: Mapping[str, Any]) -> str:
    value = _text(_first(request, "operation", "op", "action", "kind"))
    return value.casefold().replace("-", "_") if value else "unknown"


def _is_low_risk(request: Mapping[str, Any], operation: str) -> bool:
    if request.get("consequential") is True or request.get("side_effects") is True:
        return False
    explicit = request.get("risk")
    if isinstance(explicit, str) and explicit.casefold() in {"high", "medium", "consequential"}:
        return False
    if operation in DESTRUCTIVE_OPERATIONS:
        return False
    if operation in CONSEQUENTIAL_OPERATIONS:
        # Interaction recovery is never implicit.  A caller may opt into a
        # substitution only after declaring the action low-risk and free of
        # side effects; this is still represented as an explicit policy fact
        # in the report so a review can reject it for its own environment.
        policy = request.get("_trusted_policy", {})
        if not isinstance(policy, Mapping):
            return False
        return ((policy.get("allow_interaction_recovery") is True
                 or policy.get("auto_recover_interaction") is True)
                and policy.get("risk") == "low"
                and policy.get("side_effects") is False)
    return operation in LOW_RISK_OPERATIONS


def _old_selector(target: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key in ("testId", "test_id", "id", "selector", "role", "label", "ancestor", "route"):
        if key in target and target[key] is not None:
            result[key] = target[key]
    return result


def evaluate_repair(snapshot: Mapping[str, Any], request: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Return a reviewable selector proposal without mutating *snapshot*.

    ``snapshot`` may carry the request fields itself.  ``request`` wins for
    operation and selector fields but the visible nodes and build identity
    always come from the snapshot.  This prevents a stale request from
    authorizing a target that is no longer visible.
    """

    original = _object(snapshot, "snapshot")
    supplied = _object(request, "request") if request is not None else {}
    guard = _snapshot_guard(original)
    expected = _snapshot_build(supplied)
    actual = _snapshot_build(original)
    if any(actual.get(key) != value for key, value in expected.items() if key != "digest"):
        guard = "stale_build"
    snapshot_id = _text(_first(original, "snapshotId", "snapshot_id"))
    for key in ("snapshotId", "snapshot_id"):
        if key in supplied and (not snapshot_id or _text(supplied[key]) != snapshot_id):
            guard = "stale_snapshot"
    if guard:
        return {
            "schema": SCHEMA_VERSION, "kind": "selector_repair", "status": "stale_build" if guard == "stale_build" else "blocked",
            "decision": "review", "reason": guard, "auto_applied": False, "requires_review": True,
            "operation": _operation({**original, **supplied}), "risk": "consequential",
            "interaction_opt_in": False, "old_selector": _old_selector(_request_target(original)),
            "proposed_selector": None, "candidate_count": 0, "alternatives": [], "confidence": 0.0, "margin": 0.0,
            "snapshot_id": _text(original.get("snapshotId", original.get("snapshot_id"))),
            "build": _snapshot_build(original), "assertions_preserved": True, "live_execution": "not_performed",
        }
    nodes = _flatten_nodes(original)
    target_source = supplied if any(key in supplied for key in (
        "target", "control", "selector", "failed_selector", "failedSelector", "original",
        "testId", "test_id", "id", "label", "text", "role", "ancestor", "parent",
    )) else original
    target = _request_target(target_source)
    effective_request = {**original, **supplied, "_trusted_policy": supplied}
    operation = _operation(effective_request)
    low_risk = _is_low_risk(effective_request, operation)
    interaction_opt_in = bool(
        (supplied.get("allow_interaction_recovery") is True
         or supplied.get("auto_recover_interaction") is True)
    )
    visible = [node for node in nodes if node.get("_visible")]
    target_id = _text(_first(target, "testId", "test_id", "id", "selector"))
    exact = [node for node in visible if target_id and ((_node_id(node) or "") == target_id)]
    if len(exact) == 1:
        return {
            "schema": SCHEMA_VERSION, "kind": "selector_repair", "status": "unchanged",
            "decision": "unchanged", "auto_applied": False, "requires_review": False,
            "operation": operation, "risk": "low" if low_risk else "consequential",
            "interaction_opt_in": interaction_opt_in,
            "old_selector": _old_selector(target), "proposed_selector": _selector_for(exact[0]),
            "candidate_count": 1, "alternatives": [_candidate_public(exact[0], 1.0, ["stable_id"])],
            "confidence": 1.0, "margin": 1.0, "snapshot_id": _text(original.get("snapshotId", original.get("snapshot_id"))),
            "build": _snapshot_build(original), "assertions_preserved": True,
            "live_execution": "not_performed",
        }
    if len(exact) > 1:
        candidates = [(node, 0.0, ["duplicate_stable_id"]) for node in exact]
    else:
        candidates = []
        for node in visible:
            score, reasons = _score_node(target, node)
            if score > 0:
                candidates.append((node, score, reasons))
        candidates.sort(key=lambda item: (-item[1], _node_id(item[0]) or ""))
    # Keep weak near-misses out of the ambiguity set.  They remain useful in a
    # review report only when no plausible candidate exists; a Cancel button
    # sharing a parent with Save must not make an otherwise unique Save repair
    # ambiguous.
    plausible = [item for item in candidates if item[1] >= 0.62]
    considered = plausible or candidates
    alternatives = [_candidate_public(node, score, reasons) for node, score, reasons in considered]
    top = considered[0][1] if considered else 0.0
    second = considered[1][1] if len(considered) > 1 else 0.0
    margin = top - second if candidates else 0.0
    # A tie is intentionally wider than floating-point equality so tiny visual
    # differences cannot silently choose one row after a redesign.
    # A selector addresses every matching node, including weak semantic matches.
    best = considered[0][0] if considered else {}
    replacement_id = _node_id(best)
    unique = bool(replacement_id) and sum(_node_id(node) == replacement_id for node in visible) == 1
    ambiguous = len(considered) != 1 or margin < 0.12 or not unique
    disabled = best.get("enabled") is False and (
        operation in CONSEQUENTIAL_OPERATIONS or operation in {"assert_enabled", "focus"}
    )
    confident = top >= 0.82 and margin >= 0.12
    auto = bool(considered and confident and not ambiguous and not disabled and low_risk)
    if auto:
        status, decision, requires_review = "auto_recovered", "auto_recover", False
        reason = "one_confident_low_risk_candidate"
    elif not candidates:
        status, decision, requires_review = "unresolved", "review", True
        reason = "no_visible_semantic_candidate"
    elif ambiguous:
        status, decision, requires_review = "review", "review", True
        reason = "ambiguous_candidates"
    elif disabled:
        status, decision, requires_review = "review", "review", True
        reason = "disabled_candidate"
    elif not low_risk:
        status, decision, requires_review = "review", "review", True
        reason = "consequential_operation"
    else:
        status, decision, requires_review = "review", "review", True
        reason = "candidate_below_confidence_threshold"
    proposed = alternatives[0]["selector"] if not ambiguous and not disabled else None
    return {
        "schema": SCHEMA_VERSION, "kind": "selector_repair", "status": status, "decision": decision,
        "reason": reason, "auto_applied": auto, "requires_review": requires_review,
        "operation": operation, "risk": "low" if low_risk else "consequential",
        "interaction_opt_in": interaction_opt_in,
        "old_selector": _old_selector(target), "proposed_selector": proposed,
        "candidate_count": len(considered), "alternatives": alternatives,
        "confidence": round(top, 4), "margin": round(margin, 4),
        "snapshot_id": _text(original.get("snapshotId", original.get("snapshot_id"))),
        "build": _snapshot_build(original), "assertions_preserved": True,
        "live_execution": "not_performed",
    }


def _instrumentation_candidates(repo: Path) -> list[Path]:
    result: list[Path] = []
    for directory, directories, files in os.walk(repo, topdown=True, followlinks=False):
        directories[:] = sorted(
            name for name in directories
            if name not in SKIP_DIRS and not (Path(directory) / name).is_symlink()
        )
        for name in sorted(files):
            path = Path(directory) / name
            if path.is_symlink() or path.suffix.casefold() != ".json":
                continue
            if any(part in {"examples", "tests", "docs"} for part in path.relative_to(repo).parts[:-1]):
                continue
            if any(hint in name.casefold() for hint in INDEX_FILE_HINTS):
                result.append(path)
    return result


def _source_in_repo(repo: Path, source: str) -> bool:
    try:
        candidate = repo / source
        current = repo
        for component in PurePosixPath(source).parts:
            current = current / component
            if current.is_symlink():
                return False
        resolved = candidate.resolve()
        root = repo.resolve()
        return resolved.is_file() and not resolved.is_symlink() and (resolved == root or root in resolved.parents)
    except OSError:
        return False


def _git_output(repo: Path, args: Sequence[str], *, timeout: int = 10) -> list[str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        result = subprocess.run(["git", "-C", str(repo), *args], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                env=env, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode:
        return []
    return result.stdout.splitlines()


def _recent_commits(repo: Path, source: str) -> list[dict[str, str]]:
    lines = _git_output(repo, ["log", f"-n{MAX_COMMITS}", "--format=%H%x09%aI%x09%s", "--", source])
    commits: list[dict[str, str]] = []
    for line in lines:
        parts = line.split("\t", 2)
        if len(parts) != 3 or not _SHA.fullmatch(parts[0]):
            continue
        commits.append({"sha": parts[0], "date": parts[1], "subject": parts[2][:256]})
    return commits


def _nearest_component(lines: Sequence[str], line_number: int) -> str | None:
    for index in range(line_number - 1, max(-1, line_number - 80), -1):
        match = _COMPONENT.search(lines[index])
        if match:
            return match.group(1) or match.group(2)
    return None


def _line_context(lines: Sequence[str], line_number: int) -> str:
    start = max(0, line_number - 3)
    end = min(len(lines), line_number + 2)
    return "\n".join(lines[start:end])


def _scan_source_file(repo: Path, path: Path) -> list[dict[str, Any]]:
    try:
        if path.stat().st_size > MAX_SOURCE_BYTES:
            return []
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    lines = text.splitlines()
    source = path.relative_to(repo).as_posix()
    entries: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for number, line in enumerate(lines, 1):
        ids = _ID_PROPERTY.findall(line)
        if not ids:
            continue
        context = _line_context(lines, number)
        properties = {match.group(0).split("=", 1)[0].split(":", 1)[0].strip(): match.group(1)
                      for match in _PROPERTY.finditer(context)}
        component = _nearest_component(lines, number)
        handler_match = _HANDLER.search(context)
        route_match = _ROUTE.search(context)
        role_match = _ROLE_PROPERTY.search(context)
        labels = [value for key, value in properties.items()
                  if key not in {"testID", "testId", "test_id", "automationId", "accessibilityIdentifier", "resource-id"}]
        # A test ID may occur more than once in a file; retain both source
        # locations because a shared label is not a unique source mapping.
        for identifier in ids:
            key = (identifier, number)
            if key in seen:
                continue
            seen.add(key)
            entries.append({
                "testId": identifier,
                "role": role_match.group(1) if role_match else None,
                "label": labels[0] if labels else None,
                "component": component,
                "source": source,
                "line": number,
                "column": max(1, line.find(identifier) + 1),
                "route": route_match.group(1) if route_match else None,
                "handler": handler_match.group(1) if handler_match else None,
                # Filled once per source file by build_source_index.  Calling
                # git for every control would make a large checkout needlessly
                # expensive while producing the same commit list.
                "recent_commits": [],
            })
    return entries


def _normalize_index_entry(value: Mapping[str, Any], *, repo: Path | None = None) -> dict[str, Any] | None:
    entry = dict(value)
    source_value = _first(entry, "source", "path", "source_path", "file")
    if source_value is None:
        return None
    try:
        source = _path(source_value)
    except ControlsError:
        return None
    line = _first(entry, "line", "source_line", "lineNumber")
    if type(line) is not int or line < 1:
        return None
    normalized: dict[str, Any] = {"source": source, "line": line}
    if repo is not None and not _source_in_repo(repo, source):
        # Keep a bounded relative entry so locate can explain a stale source
        # rather than silently converting it into "no mapping".
        normalized["_source_missing"] = True
    column = _first(entry, "column", "source_column", "columnNumber")
    if type(column) is int and column >= 1:
        normalized["column"] = column
    for key, aliases in {
        "testId": ("testId", "test_id", "control_id", "controlId", "id", "selector"),
        "role": ("role", "accessibilityRole", "controlType", "type"),
        "label": ("label", "text", "title", "contentDescription", "accessibilityLabel", "name"),
        "component": ("component", "component_path", "componentName"),
        "route": ("route", "screen", "navigationRoute", "navigation_route"),
        "handler": ("handler", "onPress", "onClick", "onSubmit", "action"),
    }.items():
        item = _text(_first(entry, *aliases))
        if item:
            normalized[key] = item
    ancestry = _list_text(_first(entry, "ancestry", "ancestors", "parentPath", "parent_path", "hierarchy", "parent"))
    if ancestry:
        normalized["ancestry"] = ancestry
    commits = entry.get("recent_commits", entry.get("commits", []))
    if isinstance(commits, list):
        normalized["recent_commits"] = [dict(commit) for commit in commits
                                         if isinstance(commit, Mapping) and isinstance(commit.get("sha"), str)][:MAX_COMMITS]
    for key in ("build_digest", "bundle_digest", "source_sha256", "manifest_sha256"):
        item = _text(entry.get(key))
        if item:
            normalized[key] = item
    return normalized


def _entries_from_payload(payload: Mapping[str, Any], *, repo: Path | None = None) -> list[dict[str, Any]]:
    raw = payload.get("entries", payload.get("controls", []))
    if isinstance(payload.get("mappings"), Mapping):
        raw = []
        for key, value in payload["mappings"].items():
            if isinstance(value, Mapping):
                raw.append({"testId": key, **dict(value)})
    if not isinstance(raw, list):
        raise ControlsError("source index entries must be an array")
    entries: list[dict[str, Any]] = []
    for item in raw[:MAX_ENTRIES]:
        if isinstance(item, Mapping):
            normalized = _normalize_index_entry(item, repo=repo)
            if normalized:
                entries.append(normalized)
    return entries


def load_source_index(path: str | Path, *, repo: Path | None = None) -> dict[str, Any]:
    payload = _object(_read_json(path), "source index")
    if payload.get("schema", SCHEMA_VERSION) != SCHEMA_VERSION:
        raise ControlsError("source index schema must be 1")
    entries = _entries_from_payload(payload, repo=repo)
    index = {key: value for key, value in payload.items() if key not in {"entries", "mappings", "index_sha256"}}
    index.update({"schema": SCHEMA_VERSION, "entries": entries})
    expected = _text(payload.get("index_sha256"))
    if expected:
        actual = _sha256(index)
        if expected.casefold() != actual:
            raise ControlsError("source index digest does not match its entries")
        index["index_sha256"] = expected.casefold()
    else:
        index["index_sha256"] = _sha256(index)
    return index


def _walk_source_files(repo: Path) -> Iterable[Path]:
    # Prune dependency and build trees before descending.  ``Path.rglob``
    # enumerates every file in those trees before a caller can filter them,
    # which is surprisingly expensive in a checkout containing QA artifacts.
    for directory, directories, files in os.walk(repo, topdown=True, followlinks=False):
        directories[:] = sorted(
            name for name in directories
            if name not in SKIP_DIRS and not (Path(directory) / name).is_symlink()
        )
        for name in sorted(files):
            path = Path(directory) / name
            if path.is_symlink() or path.suffix.casefold() not in SOURCE_EXTENSIONS:
                continue
            yield path


def build_source_index(repo: str | Path, *, build_digest: str | None = None) -> dict[str, Any]:
    """Generate a development source index from instrumentation and checkout text."""

    root = Path(repo)
    if root.is_symlink() or not root.is_dir():
        raise ControlsError("repository root must be a regular directory")
    root = root.resolve()
    instrumentation: list[dict[str, Any]] = []
    metadata: dict[str, Any] = {}
    for candidate in _instrumentation_candidates(root):
        try:
            payload = _object(_read_json(candidate), "instrumentation map")
        except ControlsError:
            continue
        rows = _entries_from_payload(payload, repo=root)
        if rows:
            instrumentation.extend(rows)
            for key, value in _index_build(payload).items():
                if key in metadata and metadata[key].casefold() != value.casefold():
                    raise ControlsError("conflicting instrumentation identities")
                metadata[key] = value
    scanned: list[dict[str, Any]] = []
    commit_cache: dict[str, list[dict[str, str]]] = {}
    for source in _walk_source_files(root):
        new_entries = _scan_source_file(root, source)
        scanned.extend(new_entries)
        if new_entries:
            relative = source.relative_to(root).as_posix()
            commits = commit_cache.setdefault(relative, _recent_commits(root, relative))
            for entry in new_entries:
                entry["recent_commits"] = commits
        if len(scanned) + len(instrumentation) >= MAX_ENTRIES:
            break
    # Instrumentation is authoritative for a control line; textual fallback is
    # retained only when it adds a distinct control/source location.
    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int]] = set()
    for entry in [*instrumentation, *scanned]:
        identity = (str(entry.get("testId", "")), str(entry.get("source", "")), int(entry.get("line", 0)))
        if identity in seen:
            continue
        seen.add(identity)
        if not entry.get("recent_commits"):
            entry["recent_commits"] = _recent_commits(root, entry["source"])
        merged.append(entry)
    head = _git_output(root, ["rev-parse", "HEAD"], timeout=5)
    index: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "kind": "ashnazg_control_source_index",
        "source_root": ".",
        "source_kind": "development_instrumentation_and_checkout_scan",
        "checkout_sha": head[0] if head and _SHA.fullmatch(head[0]) else None,
        "entries": merged,
    }
    for key, value in metadata.items():
        index[key] = value
    if build_digest:
        if index.get("build_digest", build_digest).casefold() != build_digest.casefold():
            raise ControlsError("requested build differs from instrumentation")
        index.setdefault("build_digest", build_digest)
    index["index_sha256"] = _sha256(index)
    return index


def _index_build(index: Mapping[str, Any]) -> dict[str, str]:
    build = _snapshot_build(index)
    result = {key: build[key] for key in ("build_digest", "bundle_digest", "source_sha256", "manifest_sha256")
              if key in build}
    if "build_digest" not in result and _text(index.get("digest")):
        result["build_digest"] = _text(index.get("digest")) or ""
    return result


def _build_matches(snapshot: Mapping[str, Any], index: Mapping[str, Any]) -> tuple[bool, str | None]:
    snapshot_build = _snapshot_build(snapshot)
    index_build = _index_build(index)
    for key in ("build_digest", "bundle_digest", "source_sha256", "manifest_sha256"):
        left, right = snapshot_build.get(key), index_build.get(key)
        if left and right and left.casefold() != right.casefold():
            return False, key
    return True, None


def _choose_control(snapshot: Mapping[str, Any], control: Any = None) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    nodes = [node for node in _flatten_nodes(snapshot) if node.get("_visible")]
    target = _target_from(control) if control is not None else _request_target(snapshot)
    target_id = _text(_first(target, "testId", "test_id", "id", "selector"))
    if target_id:
        exact = [node for node in nodes if (_node_id(node) or "") == target_id]
        if len(exact) == 1:
            return exact[0], [_candidate_public(exact[0], 1.0, ["stable_id"])]
        if len(exact) > 1:
            return None, [_candidate_public(node, 1.0, ["duplicate_stable_id"]) for node in exact]
    if not target:
        focused = [node for node in nodes if node.get("focused") is True or node.get("selected") is True]
        if len(focused) == 1:
            return focused[0], [_candidate_public(focused[0], 1.0, ["focused_control"])]
        return None, []
    ranked: list[tuple[dict[str, Any], float, list[str]]] = []
    for node in nodes:
        score, reasons = _score_node(target, node)
        if score > 0:
            ranked.append((node, score, reasons))
    ranked.sort(key=lambda row: (-row[1], _node_id(row[0]) or ""))
    candidates = [_candidate_public(node, score, reasons) for node, score, reasons in ranked]
    if len(ranked) == 1 or (ranked and ranked[0][1] >= 0.82 and ranked[0][1] - ranked[1][1] >= 0.12):
        return ranked[0][0], candidates
    return None, candidates


def _location_public(node: Mapping[str, Any], entry: Mapping[str, Any], confidence: float,
                    reasons: Sequence[str]) -> dict[str, Any]:
    return {
        "control": _selector_for(node),
        "component": entry.get("component"),
        "source": {key: entry[key] for key in ("source", "line", "column") if key in entry},
        "route": entry.get("route") or node.get("_route"),
        "handler": entry.get("handler") or node.get("_handler"),
        "ancestry": entry.get("ancestry") or node.get("_ancestry") or [],
        "recent_commits": entry.get("recent_commits", []),
        "confidence": round(confidence, 4),
        "reasons": list(reasons),
    }


def evaluate_locate(snapshot: Mapping[str, Any], index: Mapping[str, Any] | None = None,
                   *, repo: str | Path | None = None, control: Any = None) -> dict[str, Any]:
    """Map one visible snapshot node to a development source index entry."""

    original = _object(snapshot, "snapshot")
    root = Path(repo).resolve() if repo is not None else None
    if root is not None and (root.is_symlink() or not root.is_dir()):
        raise ControlsError("repository root must be a regular directory")
    base: dict[str, Any] = {
        "schema": SCHEMA_VERSION, "kind": "control_location",
        "snapshot_id": _text(original.get("snapshotId", original.get("snapshot_id"))),
        "build": _snapshot_build(original), "visible_candidates": [],
        "live_execution": "not_performed",
    }
    guard = _snapshot_guard(original)
    if guard:
        base.update({"status": "stale_build" if guard == "stale_build" else "blocked",
                     "reason": guard, "location": None, "candidates": []})
        return base
    selected, visible_candidates = _choose_control(original, control)
    if selected is None:
        base.update({"status": "ambiguous" if visible_candidates else "unresolved",
                     "reason": "ambiguous_visible_control" if visible_candidates else "no_visible_control",
                     "location": None, "candidates": []})
        return base
    if index is None:
        if root is None:
            base.update({"status": "blocked", "reason": "missing_source_index", "location": None, "candidates": []})
            return base
        index = build_source_index(root)
    checked = _object(index, "source index")
    entries = _entries_from_payload(checked, repo=root)
    checked = dict(checked)
    checked["entries"] = entries
    matches, stale = _build_matches(original, checked)
    base["source_index_sha256"] = _text(checked.get("index_sha256")) or _sha256(checked)
    if not matches:
        base.update({"status": "stale_build", "reason": f"{stale}_mismatch", "location": None, "candidates": []})
        return base
    ranked: list[tuple[dict[str, Any], float, list[str]]] = []
    for entry in entries:
        score, reasons = _score_entry(selected, entry)
        if score >= 0.62:
            ranked.append((entry, score, reasons))
    ranked.sort(key=lambda row: (-row[1], row[0].get("source", ""), row[0].get("line", 0)))
    if not ranked:
        base.update({"status": "unresolved", "reason": "no_source_mapping", "location": None, "candidates": []})
        return base
    # Do not claim a source line if the entry disappeared from the checkout or
    # if two equally good rows share the same visible semantic identity.
    valid: list[tuple[dict[str, Any], float, list[str]]] = []
    invalid: list[dict[str, Any]] = []
    for entry, score, reasons in ranked:
        if root is not None and not _source_in_repo(root, entry["source"]):
            invalid.append({"source": entry["source"], "line": entry["line"], "reason": "source_missing"})
        else:
            valid.append((entry, score, reasons))
    if not valid:
        base.update({"status": "stale_source", "reason": "source_file_missing", "location": None,
                     "candidates": invalid})
        return base
    top = valid[0][1]
    second = valid[1][1] if len(valid) > 1 else 0.0
    if len(valid) > 1 and top - second < 0.12:
        base.update({"status": "ambiguous", "reason": "ambiguous_source_mapping", "location": None,
                     "candidates": [_location_public(selected, entry, score, reasons)
                                    for entry, score, reasons in valid]})
        return base
    entry, score, reasons = valid[0]
    base.update({"status": "located", "reason": "unique_source_mapping", "location": _location_public(selected, entry, score, reasons),
                 "candidates": [_location_public(selected, item, item_score, item_reasons)
                                for item, item_score, item_reasons in valid]})
    return base


# Small public aliases keep the workflow convenient for callers that mirror
# the dispatcher verbs while preserving the explicit ``evaluate_*`` names used
# by the offline tests.
def repair(snapshot: Mapping[str, Any], request: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return evaluate_repair(snapshot, request)


def locate(snapshot: Mapping[str, Any], index: Mapping[str, Any] | None = None,
           *, repo: str | Path | None = None, control: Any = None) -> dict[str, Any]:
    return evaluate_locate(snapshot, index, repo=repo, control=control)


def _load_snapshot(path: str | Path) -> dict[str, Any]:
    value = _read_json(path)
    return _object(value, "snapshot")


def _write_new_json(path: str | Path, value: Any) -> None:
    target = Path(path)
    if target.is_symlink() or target.exists():
        raise ControlsError(f"refusing to overwrite output: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Create with the private mode at the kernel boundary, rather than relying
    # only on a post-write chmod if a process is interrupted between those
    # operations.  Reports and indexes may contain local source paths.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        descriptor = os.open(target, flags, 0o600)
    except FileExistsError as exc:
        raise ControlsError(f"refusing to overwrite output: {target}") from exc
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            descriptor = -1
            json.dump(value, stream, sort_keys=True, indent=2, ensure_ascii=False)
            stream.write("\n")
    finally:
        if descriptor != -1:
            os.close(descriptor)


def _parser(verb: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=f"ashnazg workflow {verb}", allow_abbrev=False)
    parser.add_argument("snapshot_pos", nargs="?", type=Path, help="snapshot JSON")
    parser.add_argument("--snapshot", type=Path, help="snapshot JSON (alternative to positional input)")
    parser.add_argument("--request", type=Path, help="repair request JSON")
    parser.add_argument("--repo", type=Path, help="checkout root for locate/source-index generation")
    parser.add_argument("--index", type=Path, help="development source index JSON")
    parser.add_argument("--write-index", type=Path, help="write a newly generated source index (no overwrite)")
    parser.add_argument("--control", help="visible control test ID or JSON selector")
    parser.add_argument("--selector", help="selector/test ID alias for --control or repair target")
    parser.add_argument("--operation", help="operation risk class for repair")
    parser.add_argument("--output", type=Path, help="write report to a new JSON file")
    return parser


def _resolve_snapshot_arg(args: argparse.Namespace) -> Path:
    path = args.snapshot or args.snapshot_pos
    if path is None:
        raise ControlsError("a snapshot JSON path is required")
    if args.snapshot is not None and args.snapshot_pos is not None:
        raise ControlsError("use either positional snapshot or --snapshot")
    return path


def _parse_control(value: str | None) -> Any:
    if not value:
        return None
    if value.lstrip().startswith("{"):
        try:
            return _object(json.loads(value), "control selector")
        except (json.JSONDecodeError, ControlsError) as exc:
            raise ControlsError("--control must be a test ID or JSON object") from exc
    return value


def main(argv: list[str] | None = None) -> int:
    """Run ``repair`` or ``locate`` and return 0, 1 (review), or 2 (blocked)."""

    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "controls":
        args.pop(0)
    if not args or args[0] in {"-h", "--help"}:
        print("Usage: ashnazg workflow {repair|locate} SNAPSHOT [options]")
        print("  repair  propose a semantic selector repair; never mutates a flow")
        print("  locate  map a visible control to a checkout source index")
        return 0 if args else 2
    verb = args.pop(0)
    if verb not in {"repair", "locate"}:
        print("controls: expected repair or locate", file=sys.stderr)
        return 2
    parser = _parser(verb)
    try:
        parsed = parser.parse_args(args)
        snapshot_path = _resolve_snapshot_arg(parsed)
        snapshot = _load_snapshot(snapshot_path)
        if verb == "repair":
            request = _read_json(parsed.request) if parsed.request else None
            if request is not None:
                request = _object(request, "request")
            if parsed.operation:
                request = dict(request or {})
                request["operation"] = parsed.operation
            if parsed.selector:
                request = dict(request or {})
                request["selector"] = parsed.selector
            report = evaluate_repair(snapshot, request)
        else:
            repo = parsed.repo.resolve() if parsed.repo else None
            source_index = load_source_index(parsed.index, repo=repo) if parsed.index else None
            if parsed.write_index:
                if repo is None:
                    raise ControlsError("--write-index requires --repo")
                generated = build_source_index(repo)
                _write_new_json(parsed.write_index, generated)
                if source_index is None:
                    source_index = generated
            report = evaluate_locate(snapshot, source_index, repo=repo,
                                     control=_parse_control(parsed.control or parsed.selector))
        if parsed.output:
            _write_new_json(parsed.output, report)
        print(json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False))
        if report.get("status") in {"auto_recovered", "unchanged", "located"}:
            return 0
        if report.get("status") in {"review", "ambiguous", "unresolved", "stale_build", "stale_source"}:
            return 1
        return 2
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    except (ControlsError, OSError, TypeError, ValueError) as exc:
        print(json.dumps({"schema": SCHEMA_VERSION, "kind": "controls_error", "status": "blocked",
                          "reason": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover - exercised by the dispatcher
    raise SystemExit(main())
