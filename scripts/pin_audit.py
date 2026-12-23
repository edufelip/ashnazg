#!/usr/bin/env python3
"""Detect dependency, action-pin, and binding drift without executing actions.

All filesystem/workspace reads stay behind ``PinAuditAdapter``. Importing this
module performs no filesystem, subprocess, or network work.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
from typing import Any, Protocol

if __package__:
    from .experience.contracts import SHA256_RE, identifier
    from .experience.replay import contains_credential_literal
else:
    _REPO_ROOT = str(Path(__file__).resolve().parent.parent)
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)
    from scripts.experience.contracts import SHA256_RE, identifier
    from scripts.experience.replay import contains_credential_literal

SCHEMA_VERSION = 1
MAX_WORKFLOW_BYTES = 1024 * 1024
MAX_REQUEST_BYTES = 1024 * 1024
MAX_TEXT_LEN = 512

SHA40_RE = re.compile(r"[0-9a-f]{40}\Z")
IMAGE_DIGEST_RE = re.compile(r"[^\s@]+@sha256:[0-9a-f]{64}\Z")
REUSABLE_WORKFLOW_RE = re.compile(
    r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/\.github/workflows/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.ya?ml\Z"
)
EXTERNAL_ACTION_RE = re.compile(
    r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*\Z"
)
_BLOCK_SCALAR_KEY_RE = re.compile(
    r"^(?:-\s+)?(?:[A-Za-z0-9_.-]+|\"[^\"]*\"|'[^']*')\s*:\s*[|>][+-]?[0-9]*\s*(?:#.*)?$"
)
_BLOCK_SCALAR_LIST_RE = re.compile(r"^-\s+[|>][+-]?[0-9]*\s*(?:#.*)?$")
_USES_LINE_RE = re.compile(
    r"^(?P<prefix>\s*(?:-\s+)?)(?:uses|\"uses\"|'uses')\s*:\s*(?P<rest>.*)$"
)
_FLOW_USES_KEY_RE = re.compile(r"(?:uses|\"uses\"|'uses')\s*:\s*")
_BLOCK_SCALAR_INDICATOR_RE = re.compile(r"^[|>][+-]?[0-9]*$")

_REQUEST_KEYS = frozenset({
    "schema",
    "run_id",
    "allow_live_execution",
    "workflows",
    "workflow_root",
    "policy",
    "bindings",
})
_POLICY_KEYS = frozenset({
    "external_actions",
    "reusable_workflows",
    "local_actions",
})
_PIN_RULE_KEYS = frozenset({"sha", "version_comment"})
_BINDINGS_KEYS = frozenset({"supervisor", "image", "catalog", "source_lock"})
_SUPERVISOR_KEYS = frozenset({
    "expected_revision",
    "observed_revision",
    "expected_sha256",
    "observed_sha256",
})
_IMAGE_KEYS = frozenset({
    "expected_digest",
    "observed_digest",
    "expected_platform_digests",
    "observed_platform_digests",
})
_CATALOG_KEYS = frozenset({
    "expected_source_sha",
    "observed_source_sha",
    "expected_version",
    "observed_version",
    "expected_artifacts",
    "observed_artifacts",
})
_SOURCE_LOCK_KEYS = frozenset({
    "expected_packages",
    "observed_packages",
    "collected_package_digests",
    "guest_built",
})


class PinAuditAdapter(Protocol):
    offline_only: bool

    def open_workspace(self, run_id: str) -> dict[str, Any]: ...
    def read_workflow(self, workspace: dict[str, Any], rel_path: str) -> str: ...
    def close_workspace(self, workspace: dict[str, Any]) -> bool: ...


def _validate_rel_path(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a non-empty relative path")
    if "\x00" in value or "\\" in value or value.startswith("/"):
        raise ValueError(f"{name} must be a safe relative POSIX path")
    if re.match(r"^[A-Za-z]:", value):
        raise ValueError(f"{name} must not be a drive-qualified path")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "." in path.parts:
        raise ValueError(f"{name} must not contain traversal segments")
    if contains_credential_literal(value):
        raise ValueError(f"credential-like value in {name}")
    return value


class InMemoryPinAuditAdapter:
    """Offline adapter serving inline workflow texts from memory."""

    offline_only = True

    def __init__(self, workflows: dict[str, str]) -> None:
        if not isinstance(workflows, dict):
            raise ValueError("workflows must be a mapping")
        copied: dict[str, str] = {}
        for rel_path, content in workflows.items():
            safe_path = _validate_rel_path(rel_path, "workflows key")
            if not isinstance(content, str):
                raise ValueError(f"workflow content for {safe_path} must be a string")
            copied[safe_path] = content
        self._workflows = copied

    def open_workspace(self, run_id: str) -> dict[str, Any]:
        return {"run_id": run_id, "kind": "in_memory"}

    def read_workflow(self, workspace: dict[str, Any], rel_path: str) -> str:
        safe_path = _validate_rel_path(rel_path, "rel_path")
        if safe_path not in self._workflows:
            raise FileNotFoundError(f"workflow not found: {safe_path}")
        return self._workflows[safe_path]

    def close_workspace(self, workspace: dict[str, Any]) -> bool:
        return True


class LocalPinAuditAdapter:
    """Offline adapter safely reading bounded regular workflow files."""

    offline_only = True

    def __init__(self, root: Path, *, max_bytes: int = MAX_WORKFLOW_BYTES) -> None:
        if type(max_bytes) is not int or max_bytes < 1:
            raise ValueError("max_bytes must be a positive integer")
        self._root = Path(root)
        self._max_bytes = max_bytes

    def open_workspace(self, run_id: str) -> dict[str, Any]:
        try:
            info = os.stat(self._root, follow_symlinks=False)
        except OSError as exc:
            raise ValueError("workflow root does not exist or cannot be inspected") from exc
        if stat.S_ISLNK(info.st_mode):
            raise ValueError("workflow root must not be a symlink")
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("workflow root must be a directory")
        return {"run_id": run_id, "kind": "local", "root": str(self._root)}

    def read_workflow(self, workspace: dict[str, Any], rel_path: str) -> str:
        safe_path = _validate_rel_path(rel_path, "rel_path")
        current = self._root
        parts = PurePosixPath(safe_path).parts
        for idx, part in enumerate(parts):
            current = current / part
            try:
                info = os.stat(current, follow_symlinks=False)
            except FileNotFoundError as exc:
                raise FileNotFoundError(f"workflow not found: {safe_path}") from exc
            if stat.S_ISLNK(info.st_mode):
                raise ValueError(f"workflow path component must not be a symlink: {safe_path}")
            is_leaf = idx == len(parts) - 1
            if not is_leaf and not stat.S_ISDIR(info.st_mode):
                raise ValueError(f"workflow parent is not a directory: {safe_path}")
            if is_leaf and not stat.S_ISREG(info.st_mode):
                raise ValueError(f"workflow must be a regular file: {safe_path}")

        flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(current, flags)
        except OSError as exc:
            raise ValueError(f"cannot safely open workflow: {safe_path}") from exc
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode):
                raise ValueError(f"workflow must be a regular file: {safe_path}")
            if opened.st_size > self._max_bytes:
                raise ValueError(f"workflow exceeds size limit of {self._max_bytes} bytes: {safe_path}")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(self._max_bytes + 1)
            if len(raw) > self._max_bytes:
                raise ValueError(f"workflow exceeds size limit of {self._max_bytes} bytes: {safe_path}")
            try:
                return raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError(f"workflow is not valid UTF-8: {safe_path}") from exc
        finally:
            os.close(fd)

    def close_workspace(self, workspace: dict[str, Any]) -> bool:
        return True


def _reject_unknown_keys(obj: Any, allowed: frozenset[str], name: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError(f"{name} must be an object")
    extra = set(obj.keys()) - allowed
    if extra:
        raise ValueError(f"{name} contains unknown keys: {', '.join(sorted(str(k) for k in extra))}")
    return obj


def _strict_bool(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be boolean")
    return value


def _safe_id(value: Any, name: str) -> str:
    safe = identifier(value)
    if contains_credential_literal(safe):
        raise ValueError(f"credential-like identifier in {name}")
    return safe


def _safe_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    if len(value) > MAX_TEXT_LEN:
        raise ValueError(f"{name} exceeds maximum length {MAX_TEXT_LEN}")
    if contains_credential_literal(value):
        raise ValueError(f"credential-like value in {name}")
    return value


def _safe_sha256(value: Any, name: str) -> str:
    if not isinstance(value, str) or SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{name} must be 64 lowercase hexadecimal characters")
    return value


def _split_yaml_value_and_comment(rest: str) -> tuple[str, str | None]:
    text = rest.strip()
    if not text:
        return "", None
    if text[0] == "#":
        return "", text[1:].strip() or None
    if text[0] == '"':
        chars: list[str] = []
        i = 1
        while i < len(text):
            ch = text[i]
            if ch == "\\" and i + 1 < len(text):
                chars.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                tail = text[i + 1 :].strip()
                comment = tail[1:].strip() or None if tail.startswith("#") else None
                return "".join(chars).strip(), comment
            chars.append(ch)
            i += 1
        return text, None
    if text[0] == "'":
        chars = []
        i = 1
        while i < len(text):
            ch = text[i]
            if ch == "'":
                if i + 1 < len(text) and text[i + 1] == "'":
                    chars.append("'")
                    i += 2
                    continue
                tail = text[i + 1 :].strip()
                comment = tail[1:].strip() or None if tail.startswith("#") else None
                return "".join(chars).strip(), comment
            chars.append(ch)
            i += 1
        return text, None
    # Unquoted YAML scalar: comment begins at whitespace followed by '#'.
    comment_match = re.search(r"\s+#(.*)$", text)
    if comment_match is not None:
        value = text[: comment_match.start()].strip()
        comment = comment_match.group(1).strip() or None
        return value, comment
    return text, None


def _classify_reference(raw_ref: str) -> tuple[str, str, str | None]:
    if not raw_ref or "${{" in raw_ref or "$" in raw_ref:
        return "unknown_dynamic_form", raw_ref, None
    if raw_ref.startswith("docker://"):
        return "unknown_dynamic_form", raw_ref, None
    if raw_ref.startswith("./"):
        return "local_action", raw_ref, None
    if "@" not in raw_ref:
        return "unknown_dynamic_form", raw_ref, None
    target, ref = raw_ref.split("@", 1)
    if not target or not ref:
        return "unknown_dynamic_form", raw_ref, None
    if ".." in PurePosixPath(target).parts:
        return "unknown_dynamic_form", raw_ref, None
    if REUSABLE_WORKFLOW_RE.fullmatch(target) is not None:
        return "reusable_workflow", target, ref
    if EXTERNAL_ACTION_RE.fullmatch(target) is not None:
        return "external_action", target, ref
    return "unknown_dynamic_form", raw_ref, None


def _strip_yaml_inline_comment(line: str) -> tuple[str, str | None]:
    in_single = False
    in_double = False
    i = 0
    length = len(line)
    while i < length:
        ch = line[i]
        if in_double:
            if ch == "\\" and i + 1 < length:
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if in_single:
            if ch == "'":
                if i + 1 < length and line[i + 1] == "'":
                    i += 2
                    continue
                in_single = False
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == "#" and (i == 0 or line[i - 1] in (" ", "\t")):
            return line[:i], line[i + 1 :].strip() or None
        i += 1
    return line, None


def _extract_flow_uses_entries(
    raw_line: str,
    line_no: int,
    rel_path: str,
    initial_depth: int = 0,
    *,
    code: str | None = None,
    trailing_comment: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    if code is None:
        code, trailing_comment = _strip_yaml_inline_comment(raw_line)

    brace_depth = max(0, initial_depth)
    if brace_depth == 0 and "{" not in code:
        return [], 0

    stripped = raw_line.lstrip(" ")
    leading_ws = raw_line[: len(raw_line) - len(stripped)]
    prefix = f"{leading_ws}- " if stripped.startswith("- ") else leading_ws

    found: list[str] = []
    in_single = False
    in_double = False
    expect_key = brace_depth > 0
    i = 0
    length = len(code)

    while i < length:
        ch = code[i]
        if in_double:
            if ch == "\\" and i + 1 < length:
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if in_single:
            if ch == "'":
                if i + 1 < length and code[i + 1] == "'":
                    i += 2
                    continue
                in_single = False
            i += 1
            continue

        if ch == "{":
            brace_depth += 1
            expect_key = True
            i += 1
            continue
        if ch == "}":
            if brace_depth > 0:
                brace_depth -= 1
            expect_key = False
            i += 1
            continue
        if ch == "," and brace_depth > 0:
            expect_key = True
            i += 1
            continue

        if brace_depth > 0 and expect_key:
            if ch in (" ", "\t"):
                i += 1
                continue
            key_match = _FLOW_USES_KEY_RE.match(code, i)
            if key_match is not None:
                i = key_match.end()
                if i < length and code[i] == '"':
                    chars: list[str] = []
                    i += 1
                    while i < length:
                        c = code[i]
                        if c == "\\" and i + 1 < length:
                            chars.append(code[i + 1])
                            i += 2
                            continue
                        if c == '"':
                            i += 1
                            break
                        chars.append(c)
                        i += 1
                    found.append("".join(chars).strip())
                elif i < length and code[i] == "'":
                    chars = []
                    i += 1
                    while i < length:
                        c = code[i]
                        if c == "'":
                            if i + 1 < length and code[i + 1] == "'":
                                chars.append("'")
                                i += 2
                                continue
                            i += 1
                            break
                        chars.append(c)
                        i += 1
                    found.append("".join(chars).strip())
                else:
                    start = i
                    while i < length and code[i] not in (",", "}"):
                        i += 1
                    found.append(code[start:i].strip())
                expect_key = False
                continue
            expect_key = False

        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch == "'":
            in_single = True
            i += 1
            continue
        i += 1

    entries: list[dict[str, Any]] = []
    comment = trailing_comment if len(found) == 1 else None
    for value in found:
        kind, target, ref = _classify_reference(value)
        entries.append({
            "file": rel_path,
            "line": line_no,
            "kind": kind,
            "reference": value,
            "target": target,
            "ref": ref,
            "version_comment": comment,
            "prefix": prefix,
            "raw_line": raw_line,
        })
    return entries, brace_depth


def scan_workflow_uses(text: str, rel_path: str) -> list[dict[str, Any]]:
    """Deterministically extract all structural ``uses:`` entries with 1-based line numbers.

    Ignores comment-only lines and YAML block scalars (``|``, ``>``, ``|-``,
    ``>-``, ``|+``, ``>+``) so ``uses:`` inside shell scripts is not misparsed.
    """
    entries: list[dict[str, Any]] = []
    block_indent: int | None = None
    brace_depth = 0

    for line_no, raw_line in enumerate(text.splitlines(), 1):
        stripped = raw_line.lstrip(" ")
        indent = len(raw_line) - len(stripped)

        if block_indent is not None:
            if not stripped.strip():
                continue
            if stripped.startswith("\t") or indent > block_indent:
                continue
            block_indent = None

        if not stripped.strip() or stripped.startswith("#"):
            continue

        code, trailing_comment = _strip_yaml_inline_comment(raw_line)
        brace_depth_before = brace_depth
        if brace_depth_before > 0:
            flow_entries, brace_depth = _extract_flow_uses_entries(
                raw_line,
                line_no,
                rel_path,
                initial_depth=brace_depth_before,
                code=code,
                trailing_comment=trailing_comment,
            )
            entries.extend(flow_entries)
            continue

        uses_match = _USES_LINE_RE.match(raw_line)
        if uses_match is not None:
            value, comment = _split_yaml_value_and_comment(uses_match.group("rest"))
            if _BLOCK_SCALAR_INDICATOR_RE.fullmatch(value) is not None:
                entries.append({
                    "file": rel_path,
                    "line": line_no,
                    "kind": "unknown_dynamic_form",
                    "reference": value,
                    "target": value,
                    "ref": None,
                    "version_comment": comment,
                    "prefix": uses_match.group("prefix"),
                    "raw_line": raw_line,
                })
                block_indent = indent
                continue
            kind, target, ref = _classify_reference(value)
            entries.append({
                "file": rel_path,
                "line": line_no,
                "kind": kind,
                "reference": value,
                "target": target,
                "ref": ref,
                "version_comment": comment,
                "prefix": uses_match.group("prefix"),
                "raw_line": raw_line,
            })
            continue

        if "{" in code:
            flow_entries, brace_depth = _extract_flow_uses_entries(
                raw_line,
                line_no,
                rel_path,
                initial_depth=brace_depth_before,
                code=code,
                trailing_comment=trailing_comment,
            )
            entries.extend(flow_entries)

        if _BLOCK_SCALAR_KEY_RE.match(stripped) or _BLOCK_SCALAR_LIST_RE.match(stripped):
            block_indent = indent

    return entries


def _proposed_uses_line(entry: dict[str, Any], rule: dict[str, Any]) -> str:
    prefix = entry["prefix"]
    target = entry["target"]
    sha = rule["sha"]
    comment = rule.get("version_comment")
    suffix = f" # {comment}" if comment is not None else ""
    return f"{prefix}uses: {target}@{sha}{suffix}"


def _make_finding(
    *,
    file: str,
    line: int,
    kind: str,
    reference: str,
    reason: str,
    expected_revision: str | None,
    expected_version_comment: str | None,
    proposed_fix: str,
) -> dict[str, Any]:
    return {
        "file": file,
        "line": line,
        "kind": kind,
        "reference": reference,
        "reason": reason,
        "expected_revision": expected_revision,
        "expected_version_comment": expected_version_comment,
        "proposed_fix": proposed_fix,
    }


def _evaluate_entry(entry: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any] | None:
    kind = entry["kind"]
    raw_ref = entry["reference"]
    rel_path = entry["file"]
    line_no = entry["line"]

    if kind == "unknown_dynamic_form":
        return _make_finding(
            file=rel_path,
            line=line_no,
            kind=kind,
            reference=raw_ref,
            reason="unknown_dynamic_form",
            expected_revision=None,
            expected_version_comment=None,
            proposed_fix=f"{entry['prefix']}uses: <approved-action>@<40-hex-sha>",
        )

    if kind == "local_action":
        if ".." in PurePosixPath(raw_ref).parts or "\\" in raw_ref or "${{" in raw_ref:
            return _make_finding(
                file=rel_path,
                line=line_no,
                kind=kind,
                reference=raw_ref,
                reason="unsafe_local_action",
                expected_revision=None,
                expected_version_comment=None,
                proposed_fix=f"Replace unsafe local action path {raw_ref}",
            )
        allowed_local = policy.get("local_actions")
        if allowed_local is not None and raw_ref not in allowed_local:
            return _make_finding(
                file=rel_path,
                line=line_no,
                kind=kind,
                reference=raw_ref,
                reason="unapproved_reference",
                expected_revision=None,
                expected_version_comment=None,
                proposed_fix=f"Add {raw_ref} to policy.local_actions or remove reference",
            )
        return None

    table = policy["reusable_workflows"] if kind == "reusable_workflow" else policy["external_actions"]
    target = entry["target"]
    ref = entry["ref"]
    rule = table.get(target)
    if rule is None:
        return _make_finding(
            file=rel_path,
            line=line_no,
            kind=kind,
            reference=raw_ref,
            reason="unapproved_reference",
            expected_revision=None,
            expected_version_comment=None,
            proposed_fix=f"Add {target} to policy or remove reference",
        )

    expected_sha = rule["sha"]
    expected_comment = rule.get("version_comment")
    if ref is None or SHA40_RE.fullmatch(ref) is None:
        return _make_finding(
            file=rel_path,
            line=line_no,
            kind=kind,
            reference=raw_ref,
            reason="unpinned_ref",
            expected_revision=expected_sha,
            expected_version_comment=expected_comment,
            proposed_fix=_proposed_uses_line(entry, rule),
        )
    if ref != expected_sha:
        return _make_finding(
            file=rel_path,
            line=line_no,
            kind=kind,
            reference=raw_ref,
            reason="stale_pin",
            expected_revision=expected_sha,
            expected_version_comment=expected_comment,
            proposed_fix=_proposed_uses_line(entry, rule),
        )
    if expected_comment is not None and entry["version_comment"] != expected_comment:
        return _make_finding(
            file=rel_path,
            line=line_no,
            kind=kind,
            reference=raw_ref,
            reason="version_comment_mismatch",
            expected_revision=expected_sha,
            expected_version_comment=expected_comment,
            proposed_fix=_proposed_uses_line(entry, rule),
        )
    return None


def _parse_pin_rules(raw: Any, name: str) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        raise ValueError(f"{name} must be an object")
    rules: dict[str, dict[str, Any]] = {}
    for target, raw_rule in raw.items():
        if not isinstance(target, str) or not target.strip():
            raise ValueError(f"{name} keys must be non-empty strings")
        if contains_credential_literal(target):
            raise ValueError(f"credential-like value in {name}")
        rule = _reject_unknown_keys(raw_rule, _PIN_RULE_KEYS, f"{name}[{target}]")
        sha = rule.get("sha")
        if not isinstance(sha, str) or SHA40_RE.fullmatch(sha) is None:
            raise ValueError(f"{name}[{target}].sha must be 40 lowercase hexadecimal characters")
        version_comment = rule.get("version_comment")
        if version_comment is not None:
            version_comment = _safe_text(version_comment, f"{name}[{target}].version_comment")
        rules[target] = {"sha": sha, "version_comment": version_comment}
    return rules


def _parse_policy(raw: Any) -> dict[str, Any]:
    obj = _reject_unknown_keys(raw, _POLICY_KEYS, "policy")
    if "external_actions" not in obj:
        raise ValueError("policy missing required field: external_actions")
    external = _parse_pin_rules(obj["external_actions"], "policy.external_actions")
    reusable = _parse_pin_rules(obj.get("reusable_workflows", {}), "policy.reusable_workflows")
    local_actions: set[str] | None = None
    if "local_actions" in obj and obj["local_actions"] is not None:
        if not isinstance(obj["local_actions"], list):
            raise ValueError("policy.local_actions must be a list")
        local_actions = {_safe_text(item, "policy.local_actions") for item in obj["local_actions"]}
    return {
        "external_actions": external,
        "reusable_workflows": reusable,
        "local_actions": local_actions,
    }


def _parse_string_map(raw: Any, name: str, *, sha256_values: bool = False) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ValueError(f"{name} must be an object")
    parsed: dict[str, str] = {}
    for key, value in raw.items():
        safe_key = _safe_text(key, f"{name} key")
        parsed[safe_key] = _safe_sha256(value, f"{name}[{safe_key}]") if sha256_values else _safe_text(value, f"{name}[{safe_key}]")
    return parsed


def _parse_bindings(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    obj = _reject_unknown_keys(raw, _BINDINGS_KEYS, "bindings")
    parsed: dict[str, Any] = {}

    if "supervisor" in obj and obj["supervisor"] is not None:
        sup = _reject_unknown_keys(obj["supervisor"], _SUPERVISOR_KEYS, "bindings.supervisor")
        if "expected_revision" not in sup or "observed_revision" not in sup:
            raise ValueError("bindings.supervisor requires expected_revision and observed_revision")
        entry: dict[str, Any] = {
            "expected_revision": _safe_text(sup["expected_revision"], "bindings.supervisor.expected_revision"),
            "observed_revision": _safe_text(sup["observed_revision"], "bindings.supervisor.observed_revision"),
        }
        if "expected_sha256" in sup and sup["expected_sha256"] is not None:
            entry["expected_sha256"] = _safe_sha256(sup["expected_sha256"], "bindings.supervisor.expected_sha256")
            entry["observed_sha256"] = (
                _safe_sha256(sup["observed_sha256"], "bindings.supervisor.observed_sha256")
                if sup.get("observed_sha256") is not None
                else None
            )
        parsed["supervisor"] = entry

    if "image" in obj and obj["image"] is not None:
        img = _reject_unknown_keys(obj["image"], _IMAGE_KEYS, "bindings.image")
        if "expected_digest" not in img or "observed_digest" not in img:
            raise ValueError("bindings.image requires expected_digest and observed_digest")
        entry = {
            "expected_digest": _safe_text(img["expected_digest"], "bindings.image.expected_digest"),
            "observed_digest": _safe_text(img["observed_digest"], "bindings.image.observed_digest"),
        }
        if "expected_platform_digests" in img and img["expected_platform_digests"] is not None:
            entry["expected_platform_digests"] = _parse_string_map(
                img["expected_platform_digests"], "bindings.image.expected_platform_digests"
            )
        if "observed_platform_digests" in img and img["observed_platform_digests"] is not None:
            entry["observed_platform_digests"] = _parse_string_map(
                img["observed_platform_digests"], "bindings.image.observed_platform_digests"
            )
        parsed["image"] = entry

    if "catalog" in obj and obj["catalog"] is not None:
        cat = _reject_unknown_keys(obj["catalog"], _CATALOG_KEYS, "bindings.catalog")
        for req in ("expected_source_sha", "observed_source_sha", "expected_version", "observed_version"):
            if req not in cat:
                raise ValueError(f"bindings.catalog missing required field: {req}")
        entry = {
            "expected_source_sha": _safe_text(cat["expected_source_sha"], "bindings.catalog.expected_source_sha"),
            "observed_source_sha": _safe_text(cat["observed_source_sha"], "bindings.catalog.observed_source_sha"),
            "expected_version": _safe_text(cat["expected_version"], "bindings.catalog.expected_version"),
            "observed_version": _safe_text(cat["observed_version"], "bindings.catalog.observed_version"),
        }
        if "expected_artifacts" in cat and cat["expected_artifacts"] is not None:
            entry["expected_artifacts"] = _parse_string_map(
                cat["expected_artifacts"], "bindings.catalog.expected_artifacts", sha256_values=True
            )
        if "observed_artifacts" in cat and cat["observed_artifacts"] is not None:
            entry["observed_artifacts"] = _parse_string_map(
                cat["observed_artifacts"], "bindings.catalog.observed_artifacts", sha256_values=True
            )
        parsed["catalog"] = entry

    if "source_lock" in obj and obj["source_lock"] is not None:
        sl = _reject_unknown_keys(obj["source_lock"], _SOURCE_LOCK_KEYS, "bindings.source_lock")
        if "expected_packages" not in sl or "observed_packages" not in sl:
            raise ValueError("bindings.source_lock requires expected_packages and observed_packages")
        entry = {
            "expected_packages": _parse_string_map(
                sl["expected_packages"], "bindings.source_lock.expected_packages", sha256_values=True
            ),
            "observed_packages": _parse_string_map(
                sl["observed_packages"], "bindings.source_lock.observed_packages", sha256_values=True
            ),
            "collected_package_digests": _parse_string_map(
                sl.get("collected_package_digests", {}),
                "bindings.source_lock.collected_package_digests",
                sha256_values=True,
            ),
            "guest_built": _strict_bool(sl.get("guest_built", False), "bindings.source_lock.guest_built"),
        }
        parsed["source_lock"] = entry

    return parsed


def _parse_request(raw: Any) -> dict[str, Any]:
    obj = _reject_unknown_keys(raw, _REQUEST_KEYS, "request")
    if contains_credential_literal(obj):
        raise ValueError("credential-like value is not allowed in audit request")
    if "schema" not in obj or type(obj["schema"]) is not int or obj["schema"] != SCHEMA_VERSION:
        raise ValueError("request.schema must be integer 1")
    if "run_id" not in obj:
        raise ValueError("request missing required field: run_id")
    run_id = _safe_id(obj["run_id"], "request.run_id")
    allow_live = _strict_bool(obj.get("allow_live_execution", False), "request.allow_live_execution")

    if "workflows" not in obj:
        raise ValueError("request missing required field: workflows")
    raw_workflows = obj["workflows"]
    if isinstance(raw_workflows, list):
        workflow_paths = sorted({_validate_rel_path(p, "request.workflows") for p in raw_workflows})
    elif isinstance(raw_workflows, dict):
        workflow_paths = sorted(_validate_rel_path(p, "request.workflows") for p in raw_workflows.keys())
    else:
        raise ValueError("request.workflows must be a list of paths or mapping of path to content")

    if "policy" not in obj:
        raise ValueError("request missing required field: policy")
    policy = _parse_policy(obj["policy"])
    bindings = _parse_bindings(obj.get("bindings"))

    return {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "allow_live_execution": allow_live,
        "workflow_paths": workflow_paths,
        "policy": policy,
        "bindings": bindings,
    }


def _check_bindings(bindings: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    findings: list[dict[str, Any]] = []
    checks: dict[str, dict[str, Any]] = {}

    # 1. Supervisor binding
    sup = bindings.get("supervisor")
    if sup is None:
        checks["supervisor"] = {"status": "skipped", "findings": 0}
    else:
        sup_findings = 0
        if sup["observed_revision"] != sup["expected_revision"]:
            sup_findings += 1
            findings.append(_make_finding(
                file="bindings:supervisor",
                line=0,
                kind="supervisor",
                reference=sup["observed_revision"],
                reason="supervisor_drift",
                expected_revision=sup["expected_revision"],
                expected_version_comment=None,
                proposed_fix=f"Pin supervisor revision to {sup['expected_revision']}",
            ))
        if "expected_sha256" in sup and sup.get("observed_sha256") != sup["expected_sha256"]:
            sup_findings += 1
            findings.append(_make_finding(
                file="bindings:supervisor",
                line=0,
                kind="supervisor",
                reference=str(sup.get("observed_sha256")),
                reason="supervisor_drift",
                expected_revision=sup["expected_sha256"],
                expected_version_comment=None,
                proposed_fix=f"Pin supervisor sha256 to {sup['expected_sha256']}",
            ))
        checks["supervisor"] = {"status": "failed" if sup_findings else "passed", "findings": sup_findings}

    # 2. Image binding (immutable @sha256:<64-hex> required)
    img = bindings.get("image")
    if img is None:
        checks["image"] = {"status": "skipped", "findings": 0}
    else:
        img_findings = 0
        exp_digest = img["expected_digest"]
        obs_digest = img["observed_digest"]
        if (
            IMAGE_DIGEST_RE.fullmatch(exp_digest) is None
            or IMAGE_DIGEST_RE.fullmatch(obs_digest) is None
            or obs_digest != exp_digest
        ):
            img_findings += 1
            findings.append(_make_finding(
                file="bindings:image",
                line=0,
                kind="image",
                reference=obs_digest,
                reason="image_drift",
                expected_revision=exp_digest,
                expected_version_comment=None,
                proposed_fix=f"Pin image to immutable digest {exp_digest}",
            ))
        exp_plat = img.get("expected_platform_digests", {})
        obs_plat = img.get("observed_platform_digests", {})
        for platform_name in sorted(set(exp_plat) | set(obs_plat)):
            ep = exp_plat.get(platform_name)
            op = obs_plat.get(platform_name)
            if (
                ep is None
                or op is None
                or IMAGE_DIGEST_RE.fullmatch(ep) is None
                or IMAGE_DIGEST_RE.fullmatch(op) is None
                or op != ep
            ):
                img_findings += 1
                findings.append(_make_finding(
                    file="bindings:image",
                    line=0,
                    kind="image",
                    reference=f"{platform_name}:{op}",
                    reason="image_drift",
                    expected_revision=ep,
                    expected_version_comment=None,
                    proposed_fix=f"Pin {platform_name} image digest to {ep}",
                ))
        checks["image"] = {"status": "failed" if img_findings else "passed", "findings": img_findings}

    # 3. Catalog binding
    cat = bindings.get("catalog")
    if cat is None:
        checks["catalog"] = {"status": "skipped", "findings": 0}
    else:
        cat_findings = 0
        if (
            cat["observed_source_sha"] != cat["expected_source_sha"]
            or cat["observed_version"] != cat["expected_version"]
        ):
            cat_findings += 1
            findings.append(_make_finding(
                file="bindings:catalog",
                line=0,
                kind="catalog",
                reference=f"{cat['observed_version']}@{cat['observed_source_sha']}",
                reason="catalog_drift",
                expected_revision=f"{cat['expected_version']}@{cat['expected_source_sha']}",
                expected_version_comment=None,
                proposed_fix=f"Align catalog to {cat['expected_version']}@{cat['expected_source_sha']}",
            ))
        exp_art = cat.get("expected_artifacts", {})
        obs_art = cat.get("observed_artifacts", {})
        for art_name in sorted(set(exp_art) | set(obs_art)):
            ea = exp_art.get(art_name)
            oa = obs_art.get(art_name)
            if ea != oa:
                cat_findings += 1
                findings.append(_make_finding(
                    file="bindings:catalog",
                    line=0,
                    kind="catalog",
                    reference=f"{art_name}:{oa}",
                    reason="catalog_drift",
                    expected_revision=ea,
                    expected_version_comment=None,
                    proposed_fix=f"Update catalog artifact {art_name} digest to {ea}",
                ))
        checks["catalog"] = {"status": "failed" if cat_findings else "passed", "findings": cat_findings}

    # 4. Source-lock binding (fails stale source collection even when guest_built=True)
    sl = bindings.get("source_lock")
    if sl is None:
        checks["source_lock"] = {"status": "skipped", "findings": 0}
    else:
        sl_findings = 0
        exp_pkgs = sl["expected_packages"]
        obs_pkgs = sl["observed_packages"]
        collected = sl["collected_package_digests"]
        for pkg in sorted(set(exp_pkgs) | set(obs_pkgs) | set(collected)):
            ep = exp_pkgs.get(pkg)
            op = obs_pkgs.get(pkg)
            cp = collected.get(pkg)
            if op != ep:
                sl_findings += 1
                findings.append(_make_finding(
                    file="bindings:source_lock",
                    line=0,
                    kind="source_lock",
                    reference=f"{pkg}:{op}",
                    reason="source_lock_drift",
                    expected_revision=ep,
                    expected_version_comment=None,
                    proposed_fix=f"Align source lock package {pkg} to {ep}",
                ))
            if op is not None and cp != op:
                sl_findings += 1
                findings.append(_make_finding(
                    file="bindings:source_lock",
                    line=0,
                    kind="source_lock",
                    reference=f"{pkg}:{op}",
                    reason="stale_source_collection",
                    expected_revision=op,
                    expected_version_comment=None,
                    proposed_fix=f"Recollect sources for package {pkg} matching {op}",
                ))
            elif op is None and cp is not None:
                sl_findings += 1
                findings.append(_make_finding(
                    file="bindings:source_lock",
                    line=0,
                    kind="source_lock",
                    reference=f"{pkg}:{cp}",
                    reason="stale_source_collection",
                    expected_revision=None,
                    expected_version_comment=None,
                    proposed_fix=f"Remove unexpected collected source entry {pkg}",
                ))
        checks["source_lock"] = {"status": "failed" if sl_findings else "passed", "findings": sl_findings}

    return findings, checks


def run(
    request: dict[str, Any],
    adapter: PinAuditAdapter,
    *,
    live: bool = False,
) -> dict[str, Any]:
    """Audit workflow pins and distinct bindings without modifying any file."""

    if type(live) is not bool:
        raise ValueError("live must be boolean")
    if live is False and getattr(adapter, "offline_only", False) is not True:
        raise ValueError("live adapter rejected when live=False")
    if live is True and getattr(adapter, "offline_only", False) is True:
        raise ValueError("offline adapter rejected when live=True")

    spec = _parse_request(request)
    if live is True and spec["allow_live_execution"] is not True:
        raise ValueError("live execution requires allow_live_execution=True")

    run_id = spec["run_id"]
    findings: list[dict[str, Any]] = []
    checks: dict[str, dict[str, Any]] = {
        "workflows": {"status": "skipped", "findings": 0},
        "supervisor": {"status": "skipped", "findings": 0},
        "image": {"status": "skipped", "findings": 0},
        "catalog": {"status": "skipped", "findings": 0},
        "source_lock": {"status": "skipped", "findings": 0},
    }

    acquired_workspace: dict[str, Any] | None = None
    adapter_error = False
    cleanup = "skipped"

    try:
        try:
            raw_workspace = adapter.open_workspace(run_id)
            if not isinstance(raw_workspace, dict):
                raise ValueError("open_workspace must return a dict")
            acquired_workspace = raw_workspace
        except Exception:
            adapter_error = True

        if not adapter_error and acquired_workspace is not None:
            wf_findings: list[dict[str, Any]] = []
            try:
                for rel_path in spec["workflow_paths"]:
                    content = adapter.read_workflow(copy.deepcopy(acquired_workspace), rel_path)
                    if not isinstance(content, str):
                        raise ValueError("read_workflow must return text")
                    for entry in scan_workflow_uses(content, rel_path):
                        finding = _evaluate_entry(entry, spec["policy"])
                        if finding is not None:
                            wf_findings.append(finding)
            except Exception:
                adapter_error = True
            else:
                findings.extend(wf_findings)
                checks["workflows"] = {
                    "status": "failed" if wf_findings else "passed",
                    "findings": len(wf_findings),
                }
    finally:
        if acquired_workspace is not None:
            try:
                closed = adapter.close_workspace(copy.deepcopy(acquired_workspace))
                cleanup = "ok" if closed is True else "failed"
            except Exception:
                cleanup = "failed"

    binding_findings, binding_checks = _check_bindings(spec["bindings"])
    findings.extend(binding_findings)
    checks.update(binding_checks)

    findings.sort(key=lambda item: (item["file"], item["line"], item["reason"], item["reference"]))
    finding_locations = [
        [f["file"], f["line"]]
        for f in findings
        if f["line"] > 0
    ]
    proposed_fixes = [
        {
            "file": f["file"],
            "line": f["line"],
            "reason": f["reason"],
            "proposed_fix": f["proposed_fix"],
        }
        for f in findings
    ]

    if adapter_error:
        outcome = "failed"
        reason: str | None = "adapter_error"
    elif cleanup == "failed":
        outcome = "failed"
        reason = "cleanup_failed"
    elif findings:
        outcome = "failed"
        reason = "drift_detected"
    else:
        outcome = "passed"
        reason = None

    return {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "live_execution": "performed" if live else "not_performed",
        "outcome": outcome,
        "reason": reason,
        "exit_code": 0 if outcome == "passed" else 1,
        "findings": findings,
        "finding_locations": finding_locations,
        "proposed_fixes": proposed_fixes,
        "checks": checks,
        "files_modified": 0,
        "cleanup": cleanup,
    }


def _load_json_request(path: Path) -> dict[str, Any]:
    def reject_constant(value: str) -> Any:
        raise ValueError(f"non-finite JSON value: {value}")

    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode):
        raise ValueError("audit request must not be a symlink")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("audit request must be a regular file")
    if info.st_size > MAX_REQUEST_BYTES:
        raise ValueError(f"audit request exceeds size limit of {MAX_REQUEST_BYTES} bytes")

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise ValueError("audit request must be a regular file")
        if opened.st_size > MAX_REQUEST_BYTES:
            raise ValueError(f"audit request exceeds size limit of {MAX_REQUEST_BYTES} bytes")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw_bytes = stream.read(MAX_REQUEST_BYTES + 1)
        if len(raw_bytes) > MAX_REQUEST_BYTES:
            raise ValueError(f"audit request exceeds size limit of {MAX_REQUEST_BYTES} bytes")
    finally:
        os.close(fd)

    raw = raw_bytes.decode("utf-8")
    data = json.loads(raw, parse_constant=reject_constant, object_pairs_hook=reject_duplicates)
    if not isinstance(data, dict):
        raise ValueError("audit request JSON must be an object")
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit workflow pins and dependency bindings.")
    parser.add_argument("request_json", help="Path to JSON audit request.")
    try:
        args = parser.parse_args(argv)
        req_path = Path(args.request_json)
        request = _load_json_request(req_path)
        _parse_request(request)
        if "workflow_root" in request and request["workflow_root"] is not None:
            if not isinstance(request["workflow_root"], str) or not request["workflow_root"].strip():
                raise ValueError("workflow_root must be a non-empty string")
            adapter: PinAuditAdapter = LocalPinAuditAdapter(Path(request["workflow_root"]))
        elif isinstance(request.get("workflows"), dict):
            adapter = InMemoryPinAuditAdapter(request["workflows"])
        else:
            raise ValueError("CLI requires inline workflows mapping or workflow_root")
        report = run(request, adapter, live=False)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else 2
    except Exception:
        print("invalid audit request", file=sys.stderr)
        return 2

    print(json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False))
    return int(report["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
