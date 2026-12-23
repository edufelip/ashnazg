"""Pure in-memory CI retirement readiness audit across live branches (N08).

Evaluates active branch workflow trees, reusable local workflows, referenced
local scripts, per-ref policy requirements, passing receipts pinned to exact
commit SHAs, asset ownership, runner observability, inactivity confirmation,
shared dependencies, and rollback documentation.

``evaluate(request)`` performs zero filesystem, git, subprocess, or network I/O
and never mutates its input.  Read-only Git tree loading lives in
``load_git_ref_trees``, and bounded symlink-safe JSON I/O lives in
``load_request`` and ``write_report_atomic``.
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from scripts.experience.contracts import (
    SCHEMA_VERSION,
    identifier,
    is_relative_path,
    write_json_atomic,
)
from scripts.experience.replay import contains_credential_literal

MAX_FILE_BYTES = 1024 * 1024  # 1 MiB
ASSET_KINDS = frozenset({"avd", "sdk", "runner", "device"})
SUITE_KINDS = frozenset({"full", "smoke"})
RECEIPT_STATUSES = frozenset({"passed", "failed", "inconclusive"})

_SHA1_RE = re.compile(r"[0-9a-f]{40}\Z")
_TOKEN_PREFIX_RE = re.compile(
    r"(?:^|[\s=:,'\"])(?:ghp_[A-Za-z0-9]{16,}|gho_[A-Za-z0-9]{16,}|"
    r"github_pat_[A-Za-z0-9_]{16,}|sk-[A-Za-z0-9_-]{16,}|"
    r"xox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{20,}|AKIA[0-9A-Z]{16})"
)
_EXTRA_SECRET_KEYS = frozenset({"apikey"})
_REQUEST_KEYS = frozenset({"schema", "refs", "assets", "policies", "receipts"})
_REF_KEYS = frozenset({"revision", "files", "workflow_paths"})
_ASSET_KEYS = frozenset({
    "asset_id",
    "kind",
    "owner",
    "patterns",
    "depends_on",
    "observable",
    "confirmed_inactive",
    "rollback_documented",
    "rollback_doc",
})
_POLICY_KEYS = frozenset({"required_jobs", "full_suite_required", "protected"})
_RECEIPT_KEYS = frozenset({"ref", "revision", "job", "suite_kind", "status"})

_USES_RE = re.compile(r"^\s*(?:-\s*)?uses\s*:\s*(['\"]?)([^'\"#\s]+)\1")
_INTERPRETER_RE = re.compile(
    r"\b(?:bash|sh|python3|python)\s+(['\"]?)(\$\{\{[^}]+\}\}[^\s'\";&|)]*|[^\s'\";&|)]+)\1"
)
_SCRIPT_PATH_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s'\":=;&|]))((?:\./)?(?:scripts/[A-Za-z0-9_./-]+|[A-Za-z0-9_./-]+\.(?:sh|py|bash|ps1)))"
)
_DYNAMIC_EXPR_RE = re.compile(r"\$\{\{[^}]+\}\}")
_SCRIPT_EXTENSIONS = (".sh", ".py", ".bash", ".ps1")
_NON_BLOCKING_INCONCLUSIVE_REASONS = frozenset({"unresolved_reference", "unobservable_runner"})


def _check_keys(obj: Any, allowed: frozenset[str], label: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError(f"{label} must be an object")
    unknown = set(obj) - allowed
    if unknown:
        raise ValueError(f"unknown {label} keys: {','.join(sorted(unknown))}")
    return obj


def _has_extra_secret_key(value: Any) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if str(key).casefold() in _EXTRA_SECRET_KEYS:
                return True
            if _has_extra_secret_key(item):
                return True
        return False
    if isinstance(value, (list, tuple)):
        return any(_has_extra_secret_key(item) for item in value)
    return False


def _has_token_prefix(value: Any) -> bool:
    if isinstance(value, str):
        return _TOKEN_PREFIX_RE.search(value) is not None
    if isinstance(value, Mapping):
        return any(
            _has_token_prefix(key) or _has_token_prefix(item)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(_has_token_prefix(item) for item in value)
    return False


def _reject_secrets(value: Any, label: str = "request") -> None:
    if (
        _has_extra_secret_key(value)
        or contains_credential_literal(value)
        or _has_token_prefix(value)
    ):
        raise ValueError(f"{label} must not contain secrets or credential literals")


def _require_bool(value: Any, field: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field} must be a boolean")
    return value


def _validate_ref_name(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a non-empty string")
    if value.startswith("-"):
        raise ValueError(f"{field} must not start with '-'")
    if ".." in value:
        raise ValueError(f"{field} must not contain '..'")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{field} must not contain whitespace or control characters")
    return value


def _validate_sha1(value: Any, field: str) -> str:
    if not isinstance(value, str) or _SHA1_RE.fullmatch(value) is None:
        raise ValueError(f"{field} must be a 40-character lowercase hex commit SHA")
    return value


def _validate_rel_path(value: Any, field: str) -> str:
    if not isinstance(value, str) or "\x00" in value or not is_relative_path(value):
        raise ValueError(f"{field} must be a safe relative POSIX path")
    return value


def _validate_non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or any(ord(ch) < 32 for ch in value):
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _strip_yaml_comment(line: str) -> tuple[str, str]:
    """Split a line into (code_part, comment_part) honoring single/double quotes."""
    in_single = False
    in_double = False
    escaped = False
    for index, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            return line[:index], line[index + 1 :]
    return line, ""


def _normalize_local_path(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if "@" in cleaned and not cleaned.startswith("${{"):
        cleaned = cleaned.split("@", 1)[0]
    return cleaned


def _looks_like_workflow_file(path: str, content: str, explicit_paths: set[str]) -> bool:
    if path in explicit_paths:
        return True
    if not path.endswith((".yml", ".yaml")):
        return False
    if path.startswith(".github/workflows/"):
        return True
    if "/" not in path:
        for raw_line in content.splitlines():
            code, _ = _strip_yaml_comment(raw_line)
            stripped = code.strip()
            if stripped.startswith(("jobs:", "on:")):
                return True
    return False


def _is_doc_file(path: str) -> bool:
    lower = path.lower()
    return lower.endswith(".md") or lower.startswith("docs/")


def _split_top_level_commas(text: str) -> list[str]:
    """Split *text* on commas outside quotes and nested ``{}`` / ``[]``."""
    parts: list[str] = []
    start = 0
    depth = 0
    in_single = False
    in_double = False
    escaped = False
    for index, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double:
            if ch in "{[":
                depth += 1
            elif ch in "}]" and depth > 0:
                depth -= 1
            elif ch == "," and depth == 0:
                parts.append(text[start:index])
                start = index + 1
    parts.append(text[start:])
    return parts


def _split_yaml_key_value(line: str) -> tuple[str, str] | None:
    """Split a YAML mapping entry on its first unquoted ``:``."""
    in_single = False
    in_double = False
    escaped = False
    for index, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == ":" and not in_single and not in_double:
            if index + 1 == len(line) or line[index + 1].isspace():
                key = line[:index].strip().strip("'\"")
                value = line[index + 1 :].strip()
                return (key, value) if key else None
    return None


def _parse_inline_on_triggers(rhs: str) -> set[str]:
    """Parse inline YAML ``on:`` trigger syntax (scalar, sequence, or flow mapping)."""
    triggers: set[str] = set()
    value = rhs.strip()
    if not value:
        return triggers
    if value.startswith("{") and value.endswith("}"):
        for entry in _split_top_level_commas(value[1:-1]):
            entry = entry.strip()
            if not entry:
                continue
            kv = _split_yaml_key_value(entry)
            name = kv[0] if kv is not None else entry.split(":", 1)[0].strip().strip("'\"")
            if name:
                triggers.add(name)
        return triggers
    if value.startswith("[") and value.endswith("]"):
        for entry in _split_top_level_commas(value[1:-1]):
            name = entry.strip().strip("'\"")
            if name:
                triggers.add(name)
        return triggers
    name = value.strip("'\"")
    if name:
        triggers.add(name)
    return triggers


def _flow_delimiter_balance(text: str) -> int:
    """Return net ``{``/``[`` minus ``}``/``]`` count outside YAML quotes."""
    balance = 0
    in_single = False
    in_double = False
    escaped = False
    for ch in text:
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double:
            if ch in "{[":
                balance += 1
            elif ch in "}]":
                balance -= 1
    return balance


def _extract_uses_targets(code: str, initial_brace_depth: int = 0) -> tuple[list[str], int]:
    """Extract ``uses:`` targets from block-style lines and YAML flow mappings.

    Returns ``(targets, ending_brace_depth)``.
    """
    if initial_brace_depth == 0:
        block_match = _USES_RE.match(code)
        if block_match:
            target = block_match.group(2).strip()
            if target and not target.startswith("{"):
                return [target], 0

    targets: list[str] = []
    n = len(code)
    brace_depth = max(0, initial_brace_depth)
    in_single = False
    in_double = False
    escaped = False
    expect_key = brace_depth > 0
    i = 0
    while i < n:
        ch = code[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\" and in_double:
            escaped = True
            i += 1
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            i += 1
            continue
        if in_single or in_double:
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
        if ch.isspace():
            i += 1
            continue
        if brace_depth > 0 and expect_key:
            expect_key = False
            key_match = re.match(r"(['\"]?)uses\1\s*:\s*", code[i:])
            if key_match:
                val_start = i + key_match.end()
                if val_start < n and code[val_start] in ("'", '"'):
                    quote = code[val_start]
                    val_end = val_start + 1
                    while val_end < n:
                        if quote == '"' and code[val_end] == "\\":
                            val_end += 2
                            continue
                        if code[val_end] == quote:
                            break
                        val_end += 1
                    target = code[val_start + 1 : val_end].strip()
                    i = min(val_end + 1, n)
                else:
                    val_end = val_start
                    while val_end < n and code[val_end] not in " \t,{}#":
                        val_end += 1
                    target = code[val_start:val_end].strip()
                    i = val_end
                if target and target not in targets:
                    targets.append(target)
                continue
        i += 1

    return targets, brace_depth


def _is_block_scalar_header(code: str) -> bool:
    return re.search(r":\s*[|>][+-]?\s*$", code) is not None


def _parse_workflow_triggers_and_jobs(content: str) -> tuple[bool, set[str], dict[str, list[tuple[int, str, str]]]]:
    """Parse triggers and per-job lines from a GitHub Actions workflow YAML file.

    Returns ``(has_workflow_dispatch, triggers, jobs)`` where ``jobs`` maps each
    job ID to a list of ``(line_number, code_part, comment_part)`` tuples.
    """
    lines = content.splitlines()
    triggers: set[str] = set()
    has_workflow_dispatch = False

    in_on = False
    on_indent = 0
    on_buffer: list[str] | None = None
    on_balance = 0
    in_jobs = False
    jobs_indent = 0
    current_job: str | None = None
    job_key_indent: int | None = None
    job_flow_balance = 0
    jobs: dict[str, list[tuple[int, str, str]]] = {}

    for line_no, raw_line in enumerate(lines, start=1):
        code, comment = _strip_yaml_comment(raw_line)
        stripped = code.strip()
        if not stripped and not comment.strip():
            continue
        indent = len(code) - len(code.lstrip(" "))

        if stripped:
            if on_buffer is not None:
                on_buffer.append(stripped)
                on_balance += _flow_delimiter_balance(stripped)
                if on_balance <= 0:
                    inline_triggers = _parse_inline_on_triggers(" ".join(on_buffer))
                    triggers.update(inline_triggers)
                    if "workflow_dispatch" in inline_triggers:
                        has_workflow_dispatch = True
                    on_buffer = None
                    on_balance = 0
                    in_on = False
                continue

            # Top-level section transitions.
            if indent == 0:
                if in_on:
                    in_on = False
                if in_jobs:
                    in_jobs = False
                    current_job = None
                    job_key_indent = None

                if stripped.startswith("on:"):
                    in_on = True
                    on_indent = indent
                    rhs = stripped[3:].strip()
                    if rhs:
                        if rhs.startswith(("{", "[")):
                            balance = _flow_delimiter_balance(rhs)
                            if balance > 0:
                                on_buffer = [rhs]
                                on_balance = balance
                                continue
                        inline_triggers = _parse_inline_on_triggers(rhs)
                        triggers.update(inline_triggers)
                        if "workflow_dispatch" in inline_triggers:
                            has_workflow_dispatch = True
                        in_on = False
                    continue

                if stripped == "jobs:":
                    in_jobs = True
                    jobs_indent = indent
                    current_job = None
                    job_key_indent = None
                    job_flow_balance = 0
                    continue

            elif in_on and indent > on_indent:
                key = stripped.split(":", 1)[0].strip().lstrip("- ").strip("'\"")
                if key:
                    triggers.add(key)
                    if key == "workflow_dispatch":
                        has_workflow_dispatch = True
                continue

            elif in_jobs and indent > jobs_indent:
                if current_job is not None and job_flow_balance > 0:
                    jobs[current_job].append((line_no, code, comment))
                    job_flow_balance = max(0, job_flow_balance + _flow_delimiter_balance(code))
                    continue
                if job_key_indent is None or indent == job_key_indent:
                    kv = _split_yaml_key_value(stripped)
                    if kv is not None:
                        candidate, value = kv
                        if value == "":
                            if job_key_indent is None:
                                job_key_indent = indent
                            current_job = candidate
                            job_flow_balance = 0
                            jobs.setdefault(current_job, [])
                            continue
                        if value.startswith("{"):
                            if job_key_indent is None:
                                job_key_indent = indent
                            current_job = candidate
                            job_flow_balance = max(0, _flow_delimiter_balance(value))
                            jobs.setdefault(current_job, [])
                            jobs[current_job].append((line_no, code, comment))
                            continue
                if current_job is not None:
                    jobs[current_job].append((line_no, code, comment))
                    continue

        elif in_jobs and current_job is not None and comment.strip():
            jobs[current_job].append((line_no, code, comment))

    return has_workflow_dispatch, triggers, jobs


def _is_manual_classification(has_workflow_dispatch: bool, triggers: set[str], job_name: str) -> bool:
    if "manual" in job_name.lower():
        return True
    if has_workflow_dispatch and not (triggers - {"workflow_dispatch"}):
        return True
    return False


def _match_assets(text: str, assets: list[dict[str, Any]]) -> list[str]:
    lowered = text.lower()
    matched: list[str] = []
    for asset in assets:
        if any(pat in lowered for pat in asset["_patterns_lower"]):
            matched.append(asset["asset_id"])
    return matched


def _extract_script_targets(code: str) -> list[tuple[str, bool]]:
    """Return list of ``(target, is_dynamic)`` script references in a line of code."""
    results: list[tuple[str, bool]] = []
    seen: set[str] = set()

    for match in _INTERPRETER_RE.finditer(code):
        raw_target = match.group(2).strip()
        if not raw_target or raw_target.startswith("-"):
            continue
        is_dynamic = _DYNAMIC_EXPR_RE.search(raw_target) is not None
        if is_dynamic:
            if raw_target not in seen:
                seen.add(raw_target)
                results.append((raw_target, True))
        else:
            norm = _normalize_local_path(raw_target)
            if norm and not norm.startswith(("http://", "https://")):
                if norm.startswith("scripts/") or norm.endswith(_SCRIPT_EXTENSIONS):
                    if norm not in seen:
                        seen.add(norm)
                        results.append((norm, False))

    for match in _SCRIPT_PATH_RE.finditer(code):
        raw_target = match.group(1).strip()
        if _DYNAMIC_EXPR_RE.search(raw_target):
            continue
        norm = _normalize_local_path(raw_target)
        if norm and not norm.startswith(("http://", "https://")) and norm not in seen:
            seen.add(norm)
            results.append((norm, False))

    return results


def _parse_refs(raw_refs: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw_refs, dict) or not raw_refs:
        raise ValueError("refs must be a non-empty object")
    parsed: dict[str, dict[str, Any]] = {}
    for ref_name, raw_entry in raw_refs.items():
        safe_ref = _validate_ref_name(ref_name, f"refs[{ref_name!r}]")
        entry = _check_keys(raw_entry, _REF_KEYS, f"refs.{safe_ref}")
        if "revision" not in entry or "files" not in entry:
            raise ValueError(f"refs.{safe_ref} requires revision and files")
        revision = _validate_sha1(entry["revision"], f"refs.{safe_ref}.revision")
        raw_files = entry["files"]
        if not isinstance(raw_files, dict):
            raise ValueError(f"refs.{safe_ref}.files must be an object")
        files: dict[str, str] = {}
        for rel_path, content in raw_files.items():
            safe_path = _validate_rel_path(rel_path, f"refs.{safe_ref}.files key")
            if not isinstance(content, str):
                raise ValueError(f"refs.{safe_ref}.files[{safe_path!r}] must be a string")
            files[safe_path] = content
        workflow_paths: list[str] = []
        if "workflow_paths" in entry:
            raw_wf_paths = entry["workflow_paths"]
            if not isinstance(raw_wf_paths, list):
                raise ValueError(f"refs.{safe_ref}.workflow_paths must be a list")
            for idx, wp in enumerate(raw_wf_paths):
                workflow_paths.append(_validate_rel_path(wp, f"refs.{safe_ref}.workflow_paths[{idx}]"))
        parsed[safe_ref] = {
            "revision": revision,
            "files": files,
            "workflow_paths": workflow_paths,
        }
    return parsed


def _parse_assets(raw_assets: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_assets, list) or not raw_assets:
        raise ValueError("assets must be a non-empty list")
    parsed: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, raw_asset in enumerate(raw_assets):
        asset = _check_keys(raw_asset, _ASSET_KEYS, f"assets[{idx}]")
        for required in ("asset_id", "kind", "patterns", "observable", "confirmed_inactive", "rollback_documented"):
            if required not in asset:
                raise ValueError(f"assets[{idx}] requires {required}")
        try:
            asset_id = identifier(asset["asset_id"])
        except ValueError as exc:
            raise ValueError(f"assets[{idx}].asset_id must be a bounded semantic identifier") from exc
        if asset_id in seen_ids:
            raise ValueError(f"duplicate asset_id: {asset_id}")
        seen_ids.add(asset_id)

        kind = asset["kind"]
        if not isinstance(kind, str) or kind not in ASSET_KINDS:
            raise ValueError(f"assets[{idx}].kind must be one of {sorted(ASSET_KINDS)}")

        owner = asset.get("owner")
        if owner is not None and not isinstance(owner, str):
            raise ValueError(f"assets[{idx}].owner must be a string or null")
        owner_clean = owner.strip() if isinstance(owner, str) else ""

        raw_patterns = asset["patterns"]
        if not isinstance(raw_patterns, list) or not raw_patterns:
            raise ValueError(f"assets[{idx}].patterns must be a non-empty list of strings")
        patterns: list[str] = []
        for p_idx, pat in enumerate(raw_patterns):
            patterns.append(_validate_non_empty_str(pat, f"assets[{idx}].patterns[{p_idx}]"))

        depends_on: list[str] = []
        if "depends_on" in asset:
            raw_deps = asset["depends_on"]
            if not isinstance(raw_deps, list):
                raise ValueError(f"assets[{idx}].depends_on must be a list")
            for d_idx, dep in enumerate(raw_deps):
                try:
                    depends_on.append(identifier(dep))
                except ValueError as exc:
                    raise ValueError(f"assets[{idx}].depends_on[{d_idx}] is invalid") from exc

        observable = _require_bool(asset["observable"], f"assets[{idx}].observable")
        confirmed_inactive = _require_bool(asset["confirmed_inactive"], f"assets[{idx}].confirmed_inactive")
        rollback_documented = _require_bool(asset["rollback_documented"], f"assets[{idx}].rollback_documented")

        rollback_doc = asset.get("rollback_doc")
        if rollback_doc is not None:
            if not isinstance(rollback_doc, str):
                raise ValueError(f"assets[{idx}].rollback_doc must be a string or null")
            if rollback_doc.strip():
                rollback_doc = _validate_rel_path(rollback_doc, f"assets[{idx}].rollback_doc")
            else:
                rollback_doc = None

        parsed.append({
            "asset_id": asset_id,
            "kind": kind,
            "owner": owner_clean or None,
            "patterns": patterns,
            "_patterns_lower": [p.lower() for p in patterns],
            "depends_on": depends_on,
            "observable": observable,
            "confirmed_inactive": confirmed_inactive,
            "rollback_documented": rollback_documented,
            "rollback_doc": rollback_doc,
        })

    for asset in parsed:
        for dep in asset["depends_on"]:
            if dep not in seen_ids:
                raise ValueError(f"asset {asset['asset_id']} depends_on unknown asset {dep}")
    return parsed


def _parse_policies(raw_policies: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw_policies, dict):
        raise ValueError("policies must be an object")
    parsed: dict[str, dict[str, Any]] = {}
    for ref_name, raw_policy in raw_policies.items():
        safe_ref = _validate_ref_name(ref_name, f"policies[{ref_name!r}]")
        policy = _check_keys(raw_policy, _POLICY_KEYS, f"policies.{safe_ref}")
        for required in ("required_jobs", "full_suite_required", "protected"):
            if required not in policy:
                raise ValueError(f"policies.{safe_ref} requires {required}")
        raw_jobs = policy["required_jobs"]
        if not isinstance(raw_jobs, list):
            raise ValueError(f"policies.{safe_ref}.required_jobs must be a list")
        required_jobs = [
            _validate_non_empty_str(job, f"policies.{safe_ref}.required_jobs[{i}]")
            for i, job in enumerate(raw_jobs)
        ]
        parsed[safe_ref] = {
            "required_jobs": required_jobs,
            "full_suite_required": _require_bool(
                policy["full_suite_required"], f"policies.{safe_ref}.full_suite_required"
            ),
            "protected": _require_bool(policy["protected"], f"policies.{safe_ref}.protected"),
        }
    return parsed


def _parse_receipts(raw_receipts: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_receipts, list):
        raise ValueError("receipts must be a list")
    parsed: list[dict[str, Any]] = []
    for idx, raw_receipt in enumerate(raw_receipts):
        receipt = _check_keys(raw_receipt, _RECEIPT_KEYS, f"receipts[{idx}]")
        for required in ("ref", "revision", "job", "suite_kind", "status"):
            if required not in receipt:
                raise ValueError(f"receipts[{idx}] requires {required}")
        suite_kind = receipt["suite_kind"]
        if not isinstance(suite_kind, str) or suite_kind not in SUITE_KINDS:
            raise ValueError(f"receipts[{idx}].suite_kind must be one of {sorted(SUITE_KINDS)}")
        status = receipt["status"]
        if not isinstance(status, str) or status not in RECEIPT_STATUSES:
            raise ValueError(f"receipts[{idx}].status must be one of {sorted(RECEIPT_STATUSES)}")
        parsed.append({
            "ref": _validate_ref_name(receipt["ref"], f"receipts[{idx}].ref"),
            "revision": _validate_sha1(receipt["revision"], f"receipts[{idx}].revision"),
            "job": _validate_non_empty_str(receipt["job"], f"receipts[{idx}].job"),
            "suite_kind": suite_kind,
            "status": status,
        })
    return parsed


def _scan_script(
    ref_name: str,
    entry_workflow: str,
    entry_job: str,
    script_path: str,
    is_manual: bool,
    files: dict[str, str],
    assets: list[dict[str, Any]],
    visited: set[tuple[str, str]],
    references: list[dict[str, Any]],
    doc_references: list[dict[str, Any]],
) -> None:
    visit_key = ("script", script_path)
    if visit_key in visited:
        return
    visited.add(visit_key)

    content = files.get(script_path)
    if content is None:
        return

    for line_no, raw_line in enumerate(content.splitlines(), start=1):
        code, comment = _strip_yaml_comment(raw_line)
        if comment.strip():
            for asset_id in _match_assets(comment, assets):
                doc_references.append({
                    "ref": ref_name,
                    "workflow": entry_workflow,
                    "job": entry_job,
                    "file": script_path,
                    "line": line_no,
                    "asset_id": asset_id,
                    "classification": "documentation",
                })
        if not code.strip():
            continue

        classification = "manual_fallback" if is_manual else "emulator_launch"
        for asset_id in _match_assets(code, assets):
            references.append({
                "ref": ref_name,
                "workflow": entry_workflow,
                "job": entry_job,
                "file": script_path,
                "line": line_no,
                "asset_id": asset_id,
                "classification": classification,
                "reason": classification,
            })

        for target, is_dynamic in _extract_script_targets(code):
            if is_dynamic:
                references.append({
                    "ref": ref_name,
                    "workflow": entry_workflow,
                    "job": entry_job,
                    "file": script_path,
                    "line": line_no,
                    "asset_id": None,
                    "classification": "unknown",
                    "reason": "unresolved_reference",
                    "target": target,
                    "detail": "dynamic_script_reference",
                })
            elif target not in files:
                references.append({
                    "ref": ref_name,
                    "workflow": entry_workflow,
                    "job": entry_job,
                    "file": script_path,
                    "line": line_no,
                    "asset_id": None,
                    "classification": "unknown",
                    "reason": "unresolved_reference",
                    "target": target,
                    "detail": f"missing_script_file:{target}",
                })
            else:
                _scan_script(
                    ref_name,
                    entry_workflow,
                    entry_job,
                    target,
                    is_manual,
                    files,
                    assets,
                    visited,
                    references,
                    doc_references,
                )


def _scan_workflow_job(
    ref_name: str,
    entry_workflow: str,
    entry_job: str,
    current_workflow: str,
    current_job_lines: list[tuple[int, str, str]],
    is_manual: bool,
    files: dict[str, str],
    assets: list[dict[str, Any]],
    visited: set[tuple[str, str]],
    references: list[dict[str, Any]],
    doc_references: list[dict[str, Any]],
) -> None:
    classification = "manual_fallback" if is_manual else "emulator_launch"
    block_scalar_indent: int | None = None
    flow_brace_depth = 0

    for line_no, code, comment in current_job_lines:
        if comment.strip():
            for asset_id in _match_assets(comment, assets):
                doc_references.append({
                    "ref": ref_name,
                    "workflow": entry_workflow,
                    "job": entry_job,
                    "file": current_workflow,
                    "line": line_no,
                    "asset_id": asset_id,
                    "classification": "documentation",
                })
        if not code.strip():
            continue

        line_indent = len(code) - len(code.lstrip(" "))
        in_block_scalar = False
        if block_scalar_indent is not None:
            if line_indent > block_scalar_indent:
                in_block_scalar = True
            else:
                block_scalar_indent = None

        if not in_block_scalar:
            prev_brace_depth = flow_brace_depth
            is_block_uses = False
            if prev_brace_depth == 0:
                block_match = _USES_RE.match(code)
                if block_match:
                    target = block_match.group(2).strip()
                    if target and not target.startswith("{"):
                        is_block_uses = True
            uses_targets, flow_brace_depth = _extract_uses_targets(
                code,
                initial_brace_depth=prev_brace_depth,
            )
            if uses_targets:
                for raw_target in uses_targets:
                    if _DYNAMIC_EXPR_RE.search(raw_target):
                        references.append({
                            "ref": ref_name,
                            "workflow": entry_workflow,
                            "job": entry_job,
                            "file": current_workflow,
                            "line": line_no,
                            "asset_id": None,
                            "classification": "unknown",
                            "reason": "unresolved_reference",
                            "target": raw_target,
                            "detail": "dynamic_workflow_reference",
                        })
                        continue
                    if raw_target.startswith("./"):
                        norm_target = _normalize_local_path(raw_target)
                        if norm_target not in files:
                            references.append({
                                "ref": ref_name,
                                "workflow": entry_workflow,
                                "job": entry_job,
                                "file": current_workflow,
                                "line": line_no,
                                "asset_id": None,
                                "classification": "unknown",
                                "reason": "unresolved_reference",
                                "target": raw_target,
                                "detail": f"missing_workflow_file:{norm_target}",
                            })
                            continue
                        visit_key = ("workflow", norm_target)
                        if visit_key in visited:
                            continue
                        visited.add(visit_key)
                        sub_dispatch, sub_triggers, sub_jobs = _parse_workflow_triggers_and_jobs(files[norm_target])
                        for sub_job_name, sub_lines in sub_jobs.items():
                            sub_manual = is_manual or _is_manual_classification(sub_dispatch, sub_triggers, sub_job_name)
                            _scan_workflow_job(
                                ref_name,
                                entry_workflow,
                                entry_job,
                                norm_target,
                                sub_lines,
                                sub_manual,
                                files,
                                assets,
                                visited,
                                references,
                                doc_references,
                            )
                if is_block_uses:
                    continue

        if block_scalar_indent is None and _is_block_scalar_header(code):
            block_scalar_indent = line_indent

        for asset_id in _match_assets(code, assets):
            references.append({
                "ref": ref_name,
                "workflow": entry_workflow,
                "job": entry_job,
                "file": current_workflow,
                "line": line_no,
                "asset_id": asset_id,
                "classification": classification,
                "reason": classification,
            })

        for target, is_dynamic in _extract_script_targets(code):
            if is_dynamic:
                references.append({
                    "ref": ref_name,
                    "workflow": entry_workflow,
                    "job": entry_job,
                    "file": current_workflow,
                    "line": line_no,
                    "asset_id": None,
                    "classification": "unknown",
                    "reason": "unresolved_reference",
                    "target": target,
                    "detail": "dynamic_script_reference",
                })
            elif target not in files:
                references.append({
                    "ref": ref_name,
                    "workflow": entry_workflow,
                    "job": entry_job,
                    "file": current_workflow,
                    "line": line_no,
                    "asset_id": None,
                    "classification": "unknown",
                    "reason": "unresolved_reference",
                    "target": target,
                    "detail": f"missing_script_file:{target}",
                })
            else:
                _scan_script(
                    ref_name,
                    entry_workflow,
                    entry_job,
                    target,
                    is_manual,
                    files,
                    assets,
                    visited,
                    references,
                    doc_references,
                )


def _select_first_blocker(
    references: list[dict[str, Any]],
    coverage: dict[str, dict[str, Any]],
    asset_reports: list[dict[str, Any]],
) -> tuple[str | None, str | None, str | None, str | None]:
    priority = {"emulator_launch": 0, "manual_fallback": 0, "unknown": 1}
    if references:
        ordered = sorted(
            references,
            key=lambda r: (
                priority.get(r["classification"], 2),
                r["ref"],
                r["workflow"],
                r["job"],
                r["file"],
                r.get("line", 0),
            ),
        )
        first = ordered[0]
        return first["ref"], first["workflow"], first["job"], first["file"]

    for ref_name in sorted(coverage):
        cov = coverage[ref_name]
        if not cov["satisfied"]:
            job = cov["missing_jobs"][0] if cov["missing_jobs"] else None
            return ref_name, None, job, None

    if any(a["verdict"] == "keep" for a in asset_reports):
        return None, None, None, None
    return None, None, None, None


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate CI retirement readiness strictly in memory.

    Raises ``ValueError`` on malformed input, unknown keys, invalid SHAs,
    unsafe paths, or embedded secrets/credentials.  Never mutates *request*.
    """
    _check_keys(request, _REQUEST_KEYS, "request")
    _reject_secrets(request, "request")
    if "schema" not in request or type(request["schema"]) is not int or request["schema"] != SCHEMA_VERSION:
        raise ValueError("schema must be integer 1")
    for required in ("refs", "assets", "policies", "receipts"):
        if required not in request:
            raise ValueError(f"{required} is required")

    refs = _parse_refs(request["refs"])
    assets = _parse_assets(request["assets"])
    policies = _parse_policies(request["policies"])
    receipts = _parse_receipts(request["receipts"])

    references: list[dict[str, Any]] = []
    doc_references: list[dict[str, Any]] = []

    for ref_name in sorted(refs):
        ref_data = refs[ref_name]
        files = ref_data["files"]
        explicit_wf = set(ref_data["workflow_paths"])
        for file_path in sorted(files):
            content = files[file_path]
            if _looks_like_workflow_file(file_path, content, explicit_wf):
                has_dispatch, triggers, jobs = _parse_workflow_triggers_and_jobs(content)
                for job_name in sorted(jobs):
                    is_manual = _is_manual_classification(has_dispatch, triggers, job_name)
                    visited: set[tuple[str, str]] = {("workflow", file_path)}
                    _scan_workflow_job(
                        ref_name,
                        file_path,
                        job_name,
                        file_path,
                        jobs[job_name],
                        is_manual,
                        files,
                        assets,
                        visited,
                        references,
                        doc_references,
                    )
            elif _is_doc_file(file_path):
                for line_no, raw_line in enumerate(content.splitlines(), start=1):
                    for asset_id in _match_assets(raw_line, assets):
                        doc_references.append({
                            "ref": ref_name,
                            "workflow": None,
                            "job": None,
                            "file": file_path,
                            "line": line_no,
                            "asset_id": asset_id,
                            "classification": "documentation",
                        })

    # Per-ref policy and receipt coverage checks.
    coverage: dict[str, dict[str, Any]] = {}
    global_reasons: set[str] = set()
    missing_evidence: set[str] = set()

    receipt_index: set[tuple[str, str, str, str]] = set()
    receipt_statuses_by_job: dict[tuple[str, str, str], set[str]] = {}
    for receipt in receipts:
        job_key = (receipt["ref"], receipt["revision"], receipt["job"])
        receipt_statuses_by_job.setdefault(job_key, set()).add(receipt["status"])
        if receipt["status"] == "passed":
            receipt_index.add((receipt["ref"], receipt["revision"], receipt["job"], receipt["suite_kind"]))

    for ref_name in sorted(refs):
        ref_rev = refs[ref_name]["revision"]
        policy = policies.get(ref_name)
        if policy is None:
            coverage[ref_name] = {
                "revision": ref_rev,
                "policy_present": False,
                "satisfied": False,
                "missing_jobs": [],
                "reason": "missing_policy",
            }
            global_reasons.add("missing_policy")
            missing_evidence.add(f"policy:{ref_name}")
            continue

        missing_jobs: list[str] = []
        contradictory_jobs: list[str] = []
        for req_job in policy["required_jobs"]:
            observed_statuses = receipt_statuses_by_job.get((ref_name, ref_rev, req_job), set())
            if observed_statuses & {"failed", "inconclusive"}:
                contradictory_jobs.append(req_job)
                missing_jobs.append(req_job)
                missing_evidence.add(f"receipt_conflict:{ref_name}:{ref_rev[:8]}:{req_job}")
                continue
            has_full = (ref_name, ref_rev, req_job, "full") in receipt_index
            has_smoke = (ref_name, ref_rev, req_job, "smoke") in receipt_index
            ok = has_full if policy["full_suite_required"] else (has_full or has_smoke)
            if not ok:
                missing_jobs.append(req_job)
                suite_label = "full" if policy["full_suite_required"] else "any"
                missing_evidence.add(f"receipt:{ref_name}:{ref_rev[:8]}:{req_job}:{suite_label}")

        satisfied = not missing_jobs
        if contradictory_jobs:
            global_reasons.add("contradictory_or_failed_receipt")
            global_reasons.add("incomplete_coverage")
            coverage_reason: str | None = "contradictory_or_failed_receipt"
        elif not satisfied:
            global_reasons.add("incomplete_coverage")
            coverage_reason = "incomplete_coverage"
        else:
            coverage_reason = None
        coverage[ref_name] = {
            "revision": ref_rev,
            "policy_present": True,
            "protected": policy["protected"],
            "full_suite_required": policy["full_suite_required"],
            "satisfied": satisfied,
            "missing_jobs": missing_jobs,
            "reason": coverage_reason,
        }

    # Per-asset direct blocking reasons.
    asset_reasons: dict[str, set[str]] = {asset["asset_id"]: set() for asset in assets}
    asset_required_by: dict[str, set[str]] = {asset["asset_id"]: set() for asset in assets}
    asset_deps: dict[str, list[str]] = {asset["asset_id"]: list(asset["depends_on"]) for asset in assets}

    has_unresolved_reference = any(r["classification"] == "unknown" for r in references)
    if has_unresolved_reference:
        global_reasons.add("unresolved_reference")
        for r in references:
            if r["classification"] == "unknown":
                missing_evidence.add(f"unresolved:{r['ref']}:{r['target']}")

    for r in references:
        aid = r.get("asset_id")
        if aid is not None and aid in asset_reasons:
            asset_reasons[aid].add(r["reason"])
            global_reasons.add(r["reason"])

    for asset in assets:
        aid = asset["asset_id"]
        if asset["owner"] is None:
            asset_reasons[aid].add("unknown_ownership")
            missing_evidence.add(f"owner:{aid}")
        if not asset["observable"]:
            asset_reasons[aid].add("unobservable_runner")
            missing_evidence.add(f"observability:{aid}")
        if not asset["confirmed_inactive"]:
            asset_reasons[aid].add("active_or_unconfirmed_inactivity")
            missing_evidence.add(f"inactivity_confirmation:{aid}")
        if not asset["rollback_documented"]:
            asset_reasons[aid].add("missing_rollback_path")
            missing_evidence.add(f"rollback_doc:{aid}")

        asset_reasons[aid].update(global_reasons)

    # Fixed-point propagation: if asset A must be kept, every asset A depends_on must also be kept.
    changed = True
    while changed:
        changed = False
        for aid, deps in asset_deps.items():
            if asset_reasons[aid]:
                for dep in deps:
                    if "required_by_dependent_asset" not in asset_reasons[dep]:
                        asset_reasons[dep].add("required_by_dependent_asset")
                        changed = True
                    if aid not in asset_required_by[dep]:
                        asset_required_by[dep].add(aid)
                        changed = True

    asset_reports: list[dict[str, Any]] = []
    all_blocking_reasons: set[str] = set()
    for asset in assets:
        aid = asset["asset_id"]
        reasons = sorted(asset_reasons[aid])
        all_blocking_reasons.update(reasons)
        asset_reports.append({
            "asset_id": aid,
            "kind": asset["kind"],
            "owner": asset["owner"],
            "verdict": "keep" if reasons else "eligible_for_review",
            "blocking_reasons": reasons,
            "depends_on": list(asset["depends_on"]),
            "required_by": sorted(asset_required_by[aid]),
            "observable": asset["observable"],
            "confirmed_inactive": asset["confirmed_inactive"],
            "rollback_documented": asset["rollback_documented"],
            "rollback_doc": asset["rollback_doc"],
        })

    decision = "eligible_for_review" if not all_blocking_reasons else "keep"
    if decision == "eligible_for_review":
        outcome = "passed"
    elif (all_blocking_reasons - {"required_by_dependent_asset"}) <= _NON_BLOCKING_INCONCLUSIVE_REASONS:
        outcome = "inconclusive"
    else:
        outcome = "failed"

    blocking_ref, blocking_workflow, blocking_job, blocking_file = _select_first_blocker(
        references, coverage, asset_reports
    )

    return {
        "schema": SCHEMA_VERSION,
        "decision": decision,
        "outcome": outcome,
        "blocking_ref": blocking_ref,
        "blocking_workflow": blocking_workflow,
        "blocking_job": blocking_job,
        "blocking_file": blocking_file,
        "blocking_reasons": sorted(all_blocking_reasons),
        "missing_evidence": sorted(missing_evidence),
        "assets": asset_reports,
        "references": references,
        "documentation_references": doc_references,
        "coverage": coverage,
        "advisory_only": True,
        "devices_deleted": 0,
        "triggers_modified": 0,
        "live_execution": "not_performed",
    }


def load_git_ref_trees(
    repo_path: str | Path,
    refs: list[str],
    *,
    max_files_per_ref: int = 256,
    max_file_bytes: int = 256 * 1024,
) -> dict[str, dict[str, Any]]:
    """Read pinned commit SHAs and text files for *refs* without switching branches."""
    import subprocess

    repo = Path(repo_path)
    if not refs:
        raise ValueError("refs must be a non-empty list")

    trees: dict[str, dict[str, Any]] = {}
    for raw_ref in refs:
        ref = _validate_ref_name(raw_ref, "ref")
        rev_proc = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--verify", f"{ref}^{{commit}}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if rev_proc.returncode != 0:
            raise ValueError(f"cannot resolve git ref {ref!r}")
        revision = _validate_sha1(rev_proc.stdout.strip(), f"revision({ref})")

        list_proc = subprocess.run(
            ["git", "-C", str(repo), "ls-tree", "-r", "-l", "-z", revision],
            capture_output=True,
            text=True,
            check=False,
        )
        if list_proc.returncode != 0:
            raise ValueError(f"cannot list git tree for {ref!r}")
        raw_entries = [entry for entry in list_proc.stdout.split("\0") if entry]
        if len(raw_entries) > max_files_per_ref:
            raise ValueError(f"ref {ref!r} exceeds max_files_per_ref={max_files_per_ref}")

        files: dict[str, str] = {}
        for entry in raw_entries:
            meta, sep, rel_path = entry.partition("\t")
            if not sep:
                continue
            meta_parts = meta.split()
            if len(meta_parts) != 4:
                continue
            mode, obj_type, _oid, size_text = meta_parts
            if mode not in {"100644", "100755"} or obj_type != "blob":
                continue
            if not is_relative_path(rel_path):
                continue
            try:
                blob_size = int(size_text)
            except ValueError:
                continue
            if blob_size > max_file_bytes:
                continue
            show_proc = subprocess.run(
                ["git", "-C", str(repo), "show", f"{revision}:{rel_path}"],
                capture_output=True,
                check=False,
            )
            if show_proc.returncode != 0:
                raise ValueError(f"cannot read {rel_path!r} at {revision}")
            raw_bytes = show_proc.stdout
            if len(raw_bytes) > max_file_bytes:
                continue
            try:
                files[rel_path] = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                continue

        trees[ref] = {"revision": revision, "files": files}
    return trees


def _reject_symlink_ancestors(target: Path) -> None:
    current = target.parent
    while current != current.parent:
        if current.is_symlink():
            raise ValueError(f"request parent must not be a symlink: {current}")
        current = current.parent


def load_request(path: str | Path) -> dict[str, Any]:
    """Load a bounded JSON retirement-audit request without following symlinks."""
    target = Path(path)
    _reject_symlink_ancestors(target)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags)
    except OSError as exc:
        raise ValueError(f"cannot open request file safely: {target}") from exc
    try:
        mode = os.fstat(fd).st_mode
        if not stat.S_ISREG(mode):
            raise ValueError("request path must be a regular file")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            raw = stream.read(MAX_FILE_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("request file exceeds 1 MiB limit")

    def reject_constant(constant: str) -> None:
        raise ValueError(f"non-finite JSON value: {constant}")

    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        data = json.loads(
            raw.decode("utf-8"),
            parse_constant=reject_constant,
            object_pairs_hook=reject_duplicates,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"malformed JSON request: {target}") from exc
    if not isinstance(data, dict):
        raise ValueError("request JSON must be an object")
    return data


def write_report_atomic(path: str | Path, report: dict[str, Any]) -> Path:
    """Atomically write an evaluated retirement-audit report (<= 1 MiB)."""
    target = Path(path)
    if target.is_symlink():
        raise ValueError(f"retirement audit report output must not be a symlink: {target}")
    if target.exists() and target.is_dir():
        raise ValueError("retirement audit report output must not be a directory")
    encoded = (
        json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")
    if len(encoded) > MAX_FILE_BYTES:
        raise ValueError("report exceeds 1 MiB limit")
    return write_json_atomic(target, report)
