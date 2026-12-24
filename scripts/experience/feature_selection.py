"""Reachable-feature test selection in shadow mode (N04).

Zero import-time side effects. ``evaluate(request)`` is pure in-memory and
never mutates its input or performs filesystem, network, subprocess, or device
I/O. Filesystem access lives exclusively in ``load_request`` and
``write_report_atomic``.
"""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
from collections import deque
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from scripts import suite_impact
from .replay import contains_credential_literal

SCHEMA_VERSION = 1
_MAX_REQUEST_BYTES = 1024 * 1024

_DATA_KEYS = frozenset({
    "mode",
    "graph_revision",
    "expected_revision",
    "graph_stale",
    "changed_files",
    "changed",
    "component_imports",
    "screen_components",
    "screen_cases",
    "case_screens",
    "cases",
    "shared_modules",
    "retained_full_results",
    "audit_index",
})
_TOP_LEVEL_KEYS = frozenset({"schema", "given"}) | _DATA_KEYS
# Keys of these objects are module, screen or case names chosen by the project.
_NAME_KEYED_MAPS = frozenset({
    "component_imports",
    "screen_components",
    "screen_cases",
    "case_screens",
    "retained_full_results",
})
_RENAME_KEYS = frozenset({"from", "to"})
_CASE_KEYS = frozenset({"case_id", "mandatory", "prerequisites"})
_VALID_CASE_RESULTS = frozenset({"passed", "failed"})

_SECRET_KEY_SUBSTRINGS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "api-key",
    "authorization",
    "cookie",
)

_TOKEN_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:ghp_[A-Za-z0-9]{8,}|gho_[A-Za-z0-9]{8,}|ghs_[A-Za-z0-9]{8,}|"
    r"ghu_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,}|sk-[A-Za-z0-9_-]{12,}|"
    r"xox[baprs]-[A-Za-z0-9-]{8,}|AIza[0-9A-Za-z_-]{8,}|AKIA[0-9A-Z]{8,})"
)


def _check_no_secrets(value: Any, *, keys_are_names: bool = False) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            key_str = str(key)
            key_folded = key_str.casefold()
            if not keys_are_names and any(part in key_folded for part in _SECRET_KEY_SUBSTRINGS):
                raise ValueError(f"credential-like key is not allowed: {key_str}")
            if _TOKEN_PREFIX_RE.search(key_str) is not None:
                raise ValueError("credential token prefix is not allowed in feature-selection request")
            if contains_credential_literal(key_str):
                raise ValueError("credential literal is not allowed in feature-selection request")
            _check_no_secrets(item, keys_are_names=key_str in _NAME_KEYED_MAPS)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_no_secrets(item)
    elif isinstance(value, str):
        if _TOKEN_PREFIX_RE.search(value) is not None:
            raise ValueError("credential token prefix is not allowed in feature-selection request")
        if contains_credential_literal(value):
            raise ValueError("credential literal is not allowed in feature-selection request")


def _strict_bool(value: Any, field: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field} must be a boolean")
    return value


def _strict_int(value: Any, field: str, *, minimum: int = 0) -> int:
    if type(value) is not int:
        raise ValueError(f"{field} must be an integer")
    if value < minimum:
        raise ValueError(f"{field} must be >= {minimum}")
    return value


def _non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _str_list(value: Any, field: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list of strings")
    result: list[str] = []
    for index, item in enumerate(value):
        result.append(_non_empty_str(item, f"{field}[{index}]"))
    return result


def _str_to_str_list_map(value: Any, field: str) -> dict[str, list[str]]:
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be an object mapping strings to string lists")
    result: dict[str, list[str]] = {}
    for key, items in value.items():
        clean_key = _non_empty_str(key, f"{field} key")
        result[clean_key] = _str_list(items, f"{field}[{clean_key}]")
    return result


def _is_clean_path(path: str) -> bool:
    return bool(path) and "\\" not in path and not any(ord(c) < 32 for c in path)


def _merge_payload(request: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(request, dict):
        raise ValueError("feature-selection request must be an object")
    _check_no_secrets(request)

    unknown = set(request) - _TOP_LEVEL_KEYS
    if unknown:
        raise ValueError(
            f"feature-selection request contains unknown keys: {', '.join(sorted(unknown))}"
        )

    schema = request.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ValueError("feature-selection request requires integer schema 1")

    merged: dict[str, Any] = {}
    for key in _DATA_KEYS:
        if key in request:
            merged[key] = request[key]

    if "given" in request:
        raw_given = request["given"]
        if not isinstance(raw_given, dict):
            raise ValueError("given must be an object")
        unknown_given = set(raw_given) - _DATA_KEYS
        if unknown_given:
            raise ValueError(
                f"given contains unknown keys: {', '.join(sorted(unknown_given))}"
            )
        overlap = set(merged) & set(raw_given)
        if overlap:
            raise ValueError(
                f"fields provided both at top level and in given: {', '.join(sorted(overlap))}"
            )
        merged.update(raw_given)

    if "changed" in merged and "changed_files" in merged:
        raise ValueError("changed and changed_files are mutually exclusive")

    return merged


def _parse_cases(raw_cases: Any) -> tuple[list[str], dict[str, list[str]], list[str]]:
    if not isinstance(raw_cases, list) or not raw_cases:
        raise ValueError("cases must be a non-empty list")
    all_case_ids: list[str] = []
    seen: set[str] = set()
    needs: dict[str, list[str]] = {}
    smoke: list[str] = []
    for index, item in enumerate(raw_cases):
        if isinstance(item, str):
            case_id = _non_empty_str(item, f"cases[{index}]")
            mandatory = False
            prerequisites: list[str] = []
        elif isinstance(item, dict):
            unknown = set(item) - _CASE_KEYS
            if unknown:
                raise ValueError(
                    f"cases[{index}] contains unknown keys: {', '.join(sorted(unknown))}"
                )
            if "case_id" not in item:
                raise ValueError(f"cases[{index}].case_id is required")
            case_id = _non_empty_str(item["case_id"], f"cases[{index}].case_id")
            mandatory = _strict_bool(item.get("mandatory", False), f"cases[{index}].mandatory")
            prerequisites = (
                _str_list(item["prerequisites"], f"cases[{index}].prerequisites")
                if "prerequisites" in item
                else []
            )
        else:
            raise ValueError(f"cases[{index}] must be a string or case object")
        if case_id in seen:
            raise ValueError(f"duplicate case_id: {case_id}")
        seen.add(case_id)
        all_case_ids.append(case_id)
        needs[case_id] = prerequisites
        if mandatory:
            smoke.append(case_id)

    case_set = set(all_case_ids)
    for case_id, prereqs in needs.items():
        for prereq in prereqs:
            if prereq not in case_set:
                raise ValueError(
                    f"case {case_id!r} references unknown prerequisite: {prereq}"
                )
    return sorted(all_case_ids), needs, sorted(smoke)


def _parse_changed(raw_changed: Any) -> tuple[list[str], list[dict[str, str]]]:
    if raw_changed is None:
        return [], []
    if not isinstance(raw_changed, list):
        raise ValueError("changed_files must be a list")
    normalized: list[str] = []
    seen: set[str] = set()
    renames: list[dict[str, str]] = []

    def add_path(path: str) -> None:
        if path not in seen:
            seen.add(path)
            normalized.append(path)

    for index, item in enumerate(raw_changed):
        if isinstance(item, str):
            path = _non_empty_str(item, f"changed_files[{index}]")
            add_path(path)
        elif isinstance(item, dict):
            unknown = set(item) - _RENAME_KEYS
            if unknown:
                raise ValueError(
                    f"changed_files[{index}] contains unknown keys: {', '.join(sorted(unknown))}"
                )
            if "from" not in item or "to" not in item:
                raise ValueError(f"changed_files[{index}] rename object requires from and to")
            old_path = _non_empty_str(item["from"], f"changed_files[{index}].from")
            new_path = _non_empty_str(item["to"], f"changed_files[{index}].to")
            add_path(old_path)
            add_path(new_path)
            renames.append({"from": old_path, "to": new_path})
        else:
            raise ValueError(f"changed_files[{index}] must be a string or rename object")
    return normalized, renames


def _closure(starts: Iterable[str], edges: Mapping[str, Iterable[str]]) -> set[str]:
    """Return *starts* and everything reachable from them along *edges*."""

    visited = set(starts)
    queue = deque(visited)
    while queue:
        for target in edges.get(queue.popleft(), ()):
            if target not in visited:
                visited.add(target)
                queue.append(target)
    return visited


def _is_policy_full(paths: list[str]) -> bool:
    """Tell whether suite_impact runs everything for these paths, whatever the mapping says."""

    universe = {"mapped", "other"}
    return bool(paths) and (
        suite_impact.select(paths, {path: ["mapped"] for path in paths}, universe) == universe
    )


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate reachable-feature test selection in shadow mode purely in memory."""

    data = _merge_payload(request)

    mode = data.get("mode", "shadow")
    if mode != "shadow":
        raise ValueError("feature selection supports mode='shadow' only")

    graph_revision = (
        _non_empty_str(data["graph_revision"], "graph_revision")
        if "graph_revision" in data and data["graph_revision"] is not None
        else None
    )
    expected_revision = (
        _non_empty_str(data["expected_revision"], "expected_revision")
        if "expected_revision" in data and data["expected_revision"] is not None
        else None
    )
    graph_stale_flag = _strict_bool(data.get("graph_stale", False), "graph_stale")
    revision_mismatch = (
        graph_revision is not None
        and expected_revision is not None
        and graph_revision != expected_revision
    )
    graph_stale = graph_stale_flag or revision_mismatch

    all_case_ids, needs, smoke = _parse_cases(data.get("cases"))
    case_set = set(all_case_ids)

    raw_changed = data.get("changed_files") if "changed_files" in data else data.get("changed")
    changed_modules, renamed_files = _parse_changed(raw_changed)

    audit_index = (
        _strict_int(data["audit_index"], "audit_index", minimum=1)
        if "audit_index" in data and data["audit_index"] is not None
        else None
    )

    shared_modules = set(
        _str_list(data["shared_modules"], "shared_modules")
        if "shared_modules" in data and data["shared_modules"] is not None
        else []
    )

    has_graph_maps = any(
        key in data and data[key] is not None
        for key in ("component_imports", "screen_components", "screen_cases", "case_screens")
    )

    component_imports = (
        _str_to_str_list_map(data["component_imports"], "component_imports")
        if "component_imports" in data and data["component_imports"] is not None
        else {}
    )
    screen_components = (
        _str_to_str_list_map(data["screen_components"], "screen_components")
        if "screen_components" in data and data["screen_components"] is not None
        else {}
    )
    screen_cases = (
        _str_to_str_list_map(data["screen_cases"], "screen_cases")
        if "screen_cases" in data and data["screen_cases"] is not None
        else {}
    )
    case_screens = (
        _str_to_str_list_map(data["case_screens"], "case_screens")
        if "case_screens" in data and data["case_screens"] is not None
        else {}
    )

    retained_full_results: dict[str, str] | None = None
    if "retained_full_results" in data and data["retained_full_results"] is not None:
        raw_results = data["retained_full_results"]
        if not isinstance(raw_results, dict):
            raise ValueError("retained_full_results must be an object")
        retained_full_results = {}
        for case_id, status in raw_results.items():
            clean_case = _non_empty_str(case_id, "retained_full_results key")
            if clean_case not in case_set:
                raise ValueError(f"retained_full_results references unknown case: {clean_case}")
            clean_status = _non_empty_str(status, f"retained_full_results[{clean_case}]")
            if clean_status not in _VALID_CASE_RESULTS:
                raise ValueError(
                    f"retained_full_results[{clean_case}] must be 'passed' or 'failed'"
                )
            retained_full_results[clean_case] = clean_status

    # Build reverse dependency and screen/case indexes.
    reverse_imports: dict[str, set[str]] = {}
    known_modules: set[str] = set()
    for module, imports in component_imports.items():
        known_modules.add(module)
        for dep in imports:
            known_modules.add(dep)
            reverse_imports.setdefault(dep, set()).add(module)

    missing_graph = not has_graph_maps
    # Without both revisions the graph cannot be shown to match the changed build.
    unverified_revision = has_graph_maps and (graph_revision is None or expected_revision is None)

    component_to_screens: dict[str, set[str]] = {}
    for screen, components in screen_components.items():
        for component in components:
            known_modules.add(component)
            component_to_screens.setdefault(component, set()).add(screen)

    screen_to_cases: dict[str, set[str]] = {}
    for screen, linked_cases in screen_cases.items():
        for case_id in linked_cases:
            if case_id not in case_set:
                raise ValueError(f"screen_cases[{screen!r}] references unknown case: {case_id}")
            screen_to_cases.setdefault(screen, set()).add(case_id)
    for case_id, linked_screens in case_screens.items():
        if case_id not in case_set:
            raise ValueError(f"case_screens references unknown case: {case_id}")
        for screen in linked_screens:
            screen_to_cases.setdefault(screen, set()).add(case_id)

    coverage: dict[str, list[str]] = {}
    affected_components: set[str] = set()
    affected_screens: set[str] = set()
    direct_narrow_cases: set[str] = set()
    mapping_gaps: list[dict[str, str]] = []
    reasons: set[str] = set()
    rationale: list[str] = []

    def add_gaps(kind: str, targets: Iterable[str], detail: str) -> None:
        mapping_gaps.extend({"kind": kind, "target": t, "detail": detail} for t in targets)

    if graph_stale:
        reasons.add("stale_graph")
        if revision_mismatch:
            rationale.append(
                f"graph_revision {graph_revision!r} does not match expected_revision {expected_revision!r}; expanding to full"
            )
        else:
            rationale.append("graph marked stale; expanding to full")
    if unverified_revision:
        reasons.add("unverified_graph_revision")
        rationale.append(
            "graph_revision and expected_revision are both required to trust the graph; expanding to full"
        )
    if missing_graph:
        reasons.add("missing_graph")
        rationale.append("no component graph provided; expanding to full")

    if not changed_modules:
        reasons.add("empty_changes")
        rationale.append("no changed modules provided; expanding to full")

    clean_modules = [mod for mod in changed_modules if _is_clean_path(mod)]
    invalid_modules = set(changed_modules) - set(clean_modules)
    unshared_modules = [mod for mod in clean_modules if mod not in shared_modules]
    mapped_modules: list[str] = []
    unindexed_modules: set[str] = set()
    unmapped_modules: set[str] = set()
    if has_graph_maps:
        # Components that some screen with a case renders, directly or via imports.
        case_reaching = _closure(
            (c for c, screens in component_to_screens.items() if screens & screen_to_cases.keys()),
            component_imports,
        )
        unindexed_modules = set(unshared_modules) - known_modules
        unmapped_modules = set(unshared_modules) - unindexed_modules - case_reaching
        mapped_modules = [mod for mod in unshared_modules if mod in case_reaching]
        affected_components = _closure(
            set(unshared_modules) - unindexed_modules, reverse_imports
        )
        for component in affected_components:
            affected_screens.update(component_to_screens.get(component, ()))
        for screen in affected_screens:
            direct_narrow_cases.update(screen_to_cases.get(screen, ()))
        # A case runs its prerequisites first, so it also runs whatever changed in them.
        dependents: dict[str, list[str]] = {}
        for case_id, prerequisites in needs.items():
            for prerequisite in prerequisites:
                dependents.setdefault(prerequisite, []).append(case_id)
        direct_narrow_cases = _closure(direct_narrow_cases, dependents)
        # select() only needs the union, so list it once instead of once per module.
        union = sorted(direct_narrow_cases)
        coverage = {mod: union if index == 0 else union[:1] for index, mod in enumerate(mapped_modules)}

        # Holes anywhere in the graph hide dependents that a walk from the change cannot see.
        add_gaps(
            "missing_import_record",
            known_modules - component_imports.keys(),
            "component is used by the graph but has no import record",
        )
        add_gaps(
            "unmapped_component",
            affected_components
            - _closure(component_to_screens, component_imports)
            - unmapped_modules,
            "affected component is not reachable from any observed screen",
        )
        add_gaps(
            "screen_without_components",
            (screen for screen in screen_to_cases if not screen_components.get(screen)),
            "screen has cases but no observed components",
        )
        add_gaps(
            "screen_without_cases",
            affected_screens - screen_to_cases.keys(),
            "affected screen has no observed case",
        )
    else:
        # Compact form: treat case IDs as self-mapped modules.
        mapped_modules = [mod for mod in unshared_modules if mod in case_set]
        unindexed_modules = set(unshared_modules) - case_set
        affected_components = set(mapped_modules)
        direct_narrow_cases = set(mapped_modules)
        coverage = {mod: [mod] for mod in mapped_modules}

    narrow_with_smoke_and_needs = _closure(direct_narrow_cases | set(smoke), needs)
    if has_graph_maps:
        # Leaving a case out is safe only when its screens, and those of every case it
        # runs first, show that the change cannot reach it.
        add_gaps(
            "unmapped_case",
            _closure(case_set - narrow_with_smoke_and_needs, needs).difference(
                *screen_to_cases.values()
            ),
            "an excluded case is, or depends on, a case without any observed screen",
        )

    partial_mapping = bool(mapping_gaps)
    if partial_mapping:
        reasons.add("mapping_gap")
        rationale.append("the graph has holes, so some dependents may be missing; expanding to full")

    unknown_modules = sorted(invalid_modules | unindexed_modules | unmapped_modules)
    if unknown_modules:
        reasons.add("unknown_module")
    add_gaps(
        "invalid_module_path", invalid_modules, "changed module path failed safety normalization"
    )
    add_gaps(
        "unknown_module",
        unindexed_modules,
        "changed module is absent from the component/screen graph"
        if has_graph_maps
        else "changed module is absent from the compact case universe",
    )
    add_gaps(
        "unmapped_module",
        unmapped_modules,
        "changed module has no observed screen-to-case mapping",
    )

    shared_modules_affected = sorted(
        (set(clean_modules) | affected_components) & shared_modules
    )
    if shared_modules_affected:
        reasons.add("shared_module_changed")
        rationale.append(
            f"change touches shared modules {shared_modules_affected}; expanding to full"
        )

    selected = suite_impact.select(
        changed_modules,
        coverage,
        case_set,
        needs=needs,
        smoke=smoke,
        audit_index=audit_index,
    )

    if audit_index is not None and audit_index % 10 == 0:
        reasons.add("periodic_shadow_audit")
        rationale.append("periodic shadow audit index triggered full run")

    # suite_impact runs some paths (build files, runtime sources) in full by policy.
    suite_policy_full = _is_policy_full(clean_modules)
    if suite_policy_full:
        reasons.add("suite_impact_fallback")
        rationale.append("suite_impact.select expanded conservatively to full suite")
    if (
        graph_stale
        or unverified_revision
        or missing_graph
        or shared_modules_affected
        or unknown_modules
        or partial_mapping
    ):
        selected = set(case_set)

    # A failure outside the narrow set is a mapping miss only when the mapping was
    # what decided the selection. Policy expansions already run everything.
    policy_expansion = (
        bool(shared_modules_affected) or not changed_modules or suite_policy_full
    )
    audit_baseline: str | None = None
    audit_report: dict[str, Any] | None = None
    missed_failing_cases: list[str] = []
    retained_results_missing: list[str] = []
    if retained_full_results is not None:
        audit_baseline = "full" if policy_expansion else "narrow"
        audit_report = suite_impact.audit(
            case_set if policy_expansion else narrow_with_smoke_and_needs,
            retained_full_results,
        )
        missed_failing_cases = list(audit_report["missed"])
        retained_results_missing = sorted(case_set - set(retained_full_results))
        if retained_results_missing:
            selected = set(case_set)
            reasons.add("incomplete_retained_results")
            rationale.append(
                "retained results do not cover every case, so the audit cannot rule out a miss"
            )
        if missed_failing_cases:
            selected = set(case_set)
            reasons.add("selection_miss_detected")
            for missed_case in missed_failing_cases:
                mapping_gaps.append({
                    "kind": "missed_failing_case",
                    "target": missed_case,
                    "detail": "failing case in retained full results was not covered by narrow selection",
                })
            rationale.append(
                f"shadow audit detected missed failing cases {missed_failing_cases}; demanding full coverage"
            )

    mapping_gaps.sort(key=lambda gap: (gap["kind"], gap["target"]))
    included = sorted(selected)
    excluded = sorted(case_set - selected)
    scope = "full" if not excluded else "narrow"
    if audit_report is not None:
        audit_report["require_full"] = scope == "full"
    prerequisites_included = sorted(
        (narrow_with_smoke_and_needs - direct_narrow_cases - set(smoke)) & selected
    )

    if missed_failing_cases:
        outcome = "failed"
    elif retained_results_missing:
        outcome = "inconclusive"
    else:
        outcome = "passed"

    if not reasons:
        reasons.add("reachable_selection")
        rationale.append("selected reachable feature cases with transitive prerequisites and mandatory smoke cases")

    sorted_reasons = sorted(reasons)
    if "selection_miss_detected" in reasons:
        primary_reason = "selection_miss_detected"
    elif "stale_graph" in reasons:
        primary_reason = "stale_graph"
    elif "unverified_graph_revision" in reasons:
        primary_reason = "unverified_graph_revision"
    elif "unknown_module" in reasons:
        primary_reason = "unknown_module"
    elif "missing_graph" in reasons:
        primary_reason = "missing_graph"
    elif "mapping_gap" in reasons:
        primary_reason = "mapping_gap"
    elif "shared_module_changed" in reasons:
        primary_reason = "shared_module_changed"
    else:
        primary_reason = sorted_reasons[0]

    if (
        missed_failing_cases
        or unknown_modules
        or graph_stale
        or unverified_revision
        or missing_graph
        or partial_mapping
        or retained_results_missing
    ):
        uncertainty = "high"
    elif scope == "full":
        uncertainty = "medium"
    else:
        uncertainty = "low"

    return {
        "schema": SCHEMA_VERSION,
        "mode": "shadow",
        "ci_required_checks_changed": False,
        "live_execution": "not_performed",
        "scope": scope,
        "outcome": outcome,
        "reason": primary_reason,
        "reasons": sorted_reasons,
        "require_full": scope == "full",
        "uncertainty": uncertainty,
        "included": included,
        "excluded": excluded,
        "mandatory_cases": smoke,
        "prerequisites_included": prerequisites_included,
        "changed_modules": sorted(changed_modules),
        "renamed_files": renamed_files,
        "affected_components": sorted(affected_components),
        "affected_screens": sorted(affected_screens),
        "unknown_modules": unknown_modules,
        "shared_modules_affected": shared_modules_affected,
        "missed_failing_cases": missed_failing_cases,
        "mapping_gaps": mapping_gaps,
        "graph_revision": graph_revision,
        "expected_revision": expected_revision,
        "graph_stale": graph_stale,
        "audit": audit_report,
        "audit_baseline": audit_baseline,
        "retained_results_missing": retained_results_missing,
        "rationale": rationale,
    }


def _check_no_symlink_ancestors(path: Path) -> None:
    raw = Path(path) if path.is_absolute() else Path(os.getcwd()) / path
    parts = raw.parts
    if not parts:
        return
    current = Path(parts[0])
    for part in parts[1:-1]:
        if part == ".":
            continue
        if part == "..":
            current = current.parent
            continue
        current = current / part
        if current.is_symlink():
            raise ValueError("path parent must not be a symlink")


def load_request(path: str | Path) -> dict[str, Any]:
    """Load a feature-selection request JSON file safely (no symlinks, <= 1 MiB)."""

    source = Path(path)
    _check_no_symlink_ancestors(source)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(source, flags)
    except OSError as exc:
        raise ValueError(
            f"cannot open feature-selection request without following symlinks: {source}"
        ) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("feature-selection request must be a regular file")
        if st.st_size > _MAX_REQUEST_BYTES:
            raise ValueError("feature-selection request exceeds 1 MiB size limit")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(_MAX_REQUEST_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > _MAX_REQUEST_BYTES:
        raise ValueError("feature-selection request exceeds 1 MiB size limit")

    def reject_constant(value: str) -> Any:
        raise ValueError(f"non-finite JSON value: {value}")

    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        payload = json.loads(
            raw.decode("utf-8"),
            parse_constant=reject_constant,
            object_pairs_hook=reject_duplicates,
        )
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"malformed JSON in feature-selection request: {source}") from exc
    if not isinstance(payload, dict):
        raise ValueError("feature-selection request JSON must be an object")
    return payload


def write_report_atomic(path: str | Path, report: dict[str, Any]) -> Path:
    """Write a feature-selection report JSON atomically with mode 0o600."""

    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    target = Path(path)
    _check_no_symlink_ancestors(target)
    if target.is_symlink():
        raise ValueError("feature-selection report output must not be a symlink")
    if target.exists() and target.is_dir():
        raise ValueError("feature-selection report output must not be a directory")
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    _check_no_symlink_ancestors(target)
    encoded = (
        json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")
    temporary: Path | None = None
    fd_open = False
    fd = -1
    try:
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=parent
        )
        fd_open = True
        temporary = Path(temp_name)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb", closefd=True) as stream:
            fd_open = False
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        temporary = None
        return target
    except BaseException:
        if fd_open and fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
        raise
