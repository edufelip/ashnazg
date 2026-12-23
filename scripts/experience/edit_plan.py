"""Classify an edit set before retesting (D01).

Pure in-memory evaluation via :func:`evaluate`. Optional persistence helpers
(:func:`load_plan_request`, :func:`write_plan`) live separately so decisions
never touch the filesystem, network, or devices.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from ..suite_io import decode, read
from .contracts import SAFE_ID_RE, is_relative_path, write_json_atomic
from .replay import contains_credential_literal

SCHEMA_VERSION = 1

ACTION_PRECEDENCE: dict[str, int] = {
    "refresh": 0,
    "restart": 1,
    "reinstall": 2,
    "native_rebuild": 3,
}

_CHANGE_TYPES = frozenset({"modified", "added", "deleted", "renamed"})

_REQUEST_REQUIRED_KEYS = frozenset({"schema", "changes", "native_fingerprint", "app_state"})
_REQUEST_OPTIONAL_KEYS = frozenset({"layout"})
_REQUEST_KEYS = _REQUEST_REQUIRED_KEYS | _REQUEST_OPTIONAL_KEYS

_CHANGE_REQUIRED_KEYS = frozenset({"path", "change_type"})
_CHANGE_OPTIONAL_KEYS = frozenset({"old_path"})
_CHANGE_KEYS = _CHANGE_REQUIRED_KEYS | _CHANGE_OPTIONAL_KEYS

_FINGERPRINT_REQUIRED_KEYS = frozenset({"base", "candidate"})
_FINGERPRINT_OPTIONAL_KEYS = frozenset({"unknown_impact", "abi_changed"})
_FINGERPRINT_KEYS = _FINGERPRINT_REQUIRED_KEYS | _FINGERPRINT_OPTIONAL_KEYS

_APP_STATE_REQUIRED_KEYS = frozenset({"installed"})
_APP_STATE_OPTIONAL_KEYS = frozenset({
    "runtime_fingerprint",
    "current_abi",
    "target_abi",
    "data_schema_changed",
})
_APP_STATE_KEYS = _APP_STATE_REQUIRED_KEYS | _APP_STATE_OPTIONAL_KEYS

_LAYOUT_KEYS = frozenset({
    "component_roots",
    "component_extensions",
    "entry_points",
    "init_modules",
    "metro_configs",
    "fixture_roots",
    "asset_roots",
    "native_roots",
    "native_manifests",
    "native_dependency_files",
})

_DEFAULT_COMPONENT_ROOTS = ("src/components/", "src/screens/", "src/copy/", "app/")
_DEFAULT_COMPONENT_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx")
_DEFAULT_ENTRY_POINTS = (
    "index.js",
    "index.ts",
    "index.tsx",
    "App.tsx",
    "App.js",
    "src/index.ts",
    "src/index.tsx",
    "src/main.ts",
    "src/main.tsx",
)
_DEFAULT_INIT_MODULES = ("src/init/", "src/bootstrap/", "src/providers/")
_DEFAULT_METRO_CONFIGS = (
    "metro.config.js",
    "metro.config.cjs",
    "metro.config.ts",
    "babel.config.js",
    "babel.config.cjs",
)
_DEFAULT_FIXTURE_ROOTS = ("fixtures/", "seeds/", "mocks/")
_DEFAULT_ASSET_ROOTS = ("assets/",)
_DEFAULT_NATIVE_ROOTS = ("android/", "ios/", "native/", "modules/native/")
_DEFAULT_NATIVE_MANIFESTS = (
    "AndroidManifest.xml",
    "build.gradle",
    "build.gradle.kts",
    "settings.gradle",
    "settings.gradle.kts",
    "gradle.properties",
    "Podfile",
    "Podfile.lock",
    "Info.plist",
    "app.json",
    "app.config.js",
    "app.config.ts",
)
_DEFAULT_NATIVE_DEPENDENCY_FILES = (
    "package.json",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "Cargo.toml",
    "Cargo.lock",
    "libs.versions.toml",
)

_NATIVE_MANIFEST_SUFFIXES = (".gradle", ".gradle.kts", ".podspec", ".plist", ".xcconfig")
_NATIVE_SOURCE_SUFFIXES = frozenset({
    ".kt", ".java", ".c", ".cc", ".cpp", ".h", ".hpp",
    ".m", ".mm", ".swift", ".rs", ".so", ".aar", ".jar",
})


@dataclass(frozen=True)
class _Change:
    path: str
    change_type: str
    old_path: str | None


@dataclass(frozen=True)
class _NativeFingerprint:
    base: str
    candidate: str
    unknown_impact: bool
    abi_changed: bool


@dataclass(frozen=True)
class _AppState:
    installed: bool
    runtime_fingerprint: str | None
    current_abi: str | None
    target_abi: str | None
    data_schema_changed: bool


@dataclass(frozen=True)
class _Layout:
    component_roots: tuple[str, ...]
    component_extensions: tuple[str, ...]
    entry_points: tuple[str, ...]
    init_modules: tuple[str, ...]
    metro_configs: tuple[str, ...]
    fixture_roots: tuple[str, ...]
    asset_roots: tuple[str, ...]
    native_roots: tuple[str, ...]
    native_manifests: tuple[str, ...]
    native_dependency_files: tuple[str, ...]


@dataclass(frozen=True)
class _Classification:
    category: str
    action: str
    reason: str
    rule_rank: int


def _reject_non_finite(value: Any) -> None:
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite float value is not allowed")
    elif isinstance(value, dict):
        for k, v in value.items():
            _reject_non_finite(k)
            _reject_non_finite(v)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _reject_non_finite(item)


def _strict_int(value: Any, name: str) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer")
    return value


def _strict_bool(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a boolean")
    return value


def _safe_id(value: Any, name: str) -> str:
    if not isinstance(value, str) or SAFE_ID_RE.fullmatch(value) is None:
        raise ValueError(f"{name} must be a bounded safe identifier")
    if contains_credential_literal(value):
        raise ValueError(f"credential-like literal in {name}")
    return value


def _safe_rel_path(value: Any, name: str) -> str:
    if not is_relative_path(value):
        raise ValueError(f"{name} must be a safe relative path")
    if contains_credential_literal(value):
        raise ValueError(f"credential-like literal in {name}")
    return value


def _safe_prefix_list(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list of relative directory prefixes")
    items: list[str] = []
    for raw in value:
        if not isinstance(raw, str) or not raw:
            raise ValueError(f"{name} entries must be non-empty strings")
        stripped = raw[:-1] if raw.endswith("/") else raw
        _safe_rel_path(stripped, name)
        items.append(raw)
    return tuple(items)


def _safe_path_list(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list of relative paths")
    return tuple(_safe_rel_path(raw, name) for raw in value)


def _safe_extension_list(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list of file extensions")
    items: list[str] = []
    for raw in value:
        if (
            not isinstance(raw, str)
            or not raw.startswith(".")
            or len(raw) < 2
            or "/" in raw
            or "\\" in raw
        ):
            raise ValueError(f"{name} entries must be file extensions starting with '.'")
        if contains_credential_literal(raw):
            raise ValueError(f"credential-like literal in {name}")
        items.append(raw.lower())
    return tuple(items)


def _default_layout() -> _Layout:
    return _Layout(
        component_roots=_DEFAULT_COMPONENT_ROOTS,
        component_extensions=_DEFAULT_COMPONENT_EXTENSIONS,
        entry_points=_DEFAULT_ENTRY_POINTS,
        init_modules=_DEFAULT_INIT_MODULES,
        metro_configs=_DEFAULT_METRO_CONFIGS,
        fixture_roots=_DEFAULT_FIXTURE_ROOTS,
        asset_roots=_DEFAULT_ASSET_ROOTS,
        native_roots=_DEFAULT_NATIVE_ROOTS,
        native_manifests=_DEFAULT_NATIVE_MANIFESTS,
        native_dependency_files=_DEFAULT_NATIVE_DEPENDENCY_FILES,
    )


def _parse_layout(raw: Any) -> _Layout:
    """Parse a custom layout mapping without inheriting React Native defaults.

    Note: ``_NATIVE_MANIFEST_SUFFIXES`` and ``_NATIVE_SOURCE_SUFFIXES`` remain
    active as unconditional conservative native-impact safeguards even when a
    custom layout is supplied.
    """
    if not isinstance(raw, dict) or raw.keys() - _LAYOUT_KEYS:
        raise ValueError("invalid layout object")
    # Custom layouts do NOT silently fall back to React Native defaults.
    # Unconditional native suffix checks (_NATIVE_MANIFEST_SUFFIXES and
    # _NATIVE_SOURCE_SUFFIXES) still apply in _classify_path.
    return _Layout(
        component_roots=_safe_prefix_list(raw["component_roots"], "layout.component_roots")
        if "component_roots" in raw else (),
        component_extensions=_safe_extension_list(raw["component_extensions"], "layout.component_extensions")
        if "component_extensions" in raw else (),
        entry_points=_safe_path_list(raw["entry_points"], "layout.entry_points")
        if "entry_points" in raw else (),
        init_modules=_safe_prefix_list(raw["init_modules"], "layout.init_modules")
        if "init_modules" in raw else (),
        metro_configs=_safe_path_list(raw["metro_configs"], "layout.metro_configs")
        if "metro_configs" in raw else (),
        fixture_roots=_safe_prefix_list(raw["fixture_roots"], "layout.fixture_roots")
        if "fixture_roots" in raw else (),
        asset_roots=_safe_prefix_list(raw["asset_roots"], "layout.asset_roots")
        if "asset_roots" in raw else (),
        native_roots=_safe_prefix_list(raw["native_roots"], "layout.native_roots")
        if "native_roots" in raw else (),
        native_manifests=_safe_path_list(raw["native_manifests"], "layout.native_manifests")
        if "native_manifests" in raw else (),
        native_dependency_files=_safe_path_list(raw["native_dependency_files"], "layout.native_dependency_files")
        if "native_dependency_files" in raw else (),
    )


def _parse_changes(raw: Any) -> tuple[_Change, ...]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("changes must be a non-empty list")
    parsed: list[_Change] = []
    for idx, item in enumerate(raw):
        if isinstance(item, str):
            path = _safe_rel_path(item, f"changes[{idx}]")
            parsed.append(_Change(path=path, change_type="modified", old_path=None))
            continue
        if not isinstance(item, dict) or item.keys() - _CHANGE_KEYS:
            raise ValueError(f"invalid change object at index {idx}")
        missing = _CHANGE_REQUIRED_KEYS - item.keys()
        if missing:
            raise ValueError(
                f"changes[{idx}] missing required keys: {', '.join(sorted(missing))}"
            )
        path = _safe_rel_path(item["path"], f"changes[{idx}].path")
        change_type = item["change_type"]
        if not isinstance(change_type, str) or change_type not in _CHANGE_TYPES:
            raise ValueError(f"invalid change_type at changes[{idx}]: {change_type}")
        raw_old = item.get("old_path")
        old_path: str | None = None
        if change_type == "renamed":
            old_path = _safe_rel_path(raw_old, f"changes[{idx}].old_path")
        elif raw_old is not None:
            raise ValueError(f"changes[{idx}].old_path is only allowed when change_type is 'renamed'")
        parsed.append(_Change(path=path, change_type=change_type, old_path=old_path))
    return tuple(parsed)


def _parse_fingerprint(raw: Any) -> _NativeFingerprint:
    if not isinstance(raw, dict) or raw.keys() - _FINGERPRINT_KEYS:
        raise ValueError("invalid native_fingerprint object")
    missing = _FINGERPRINT_REQUIRED_KEYS - raw.keys()
    if missing:
        raise ValueError(
            f"native_fingerprint missing required keys: {', '.join(sorted(missing))}"
        )
    base = _safe_id(raw["base"], "native_fingerprint.base")
    candidate = _safe_id(raw["candidate"], "native_fingerprint.candidate")
    unknown_impact = (
        _strict_bool(raw["unknown_impact"], "native_fingerprint.unknown_impact")
        if "unknown_impact" in raw
        else False
    )
    abi_changed = (
        _strict_bool(raw["abi_changed"], "native_fingerprint.abi_changed")
        if "abi_changed" in raw
        else False
    )
    return _NativeFingerprint(
        base=base,
        candidate=candidate,
        unknown_impact=unknown_impact,
        abi_changed=abi_changed,
    )


def _parse_app_state(raw: Any) -> _AppState:
    if not isinstance(raw, dict) or raw.keys() - _APP_STATE_KEYS:
        raise ValueError("invalid app_state object")
    missing = _APP_STATE_REQUIRED_KEYS - raw.keys()
    if missing:
        raise ValueError(f"app_state missing required keys: {', '.join(sorted(missing))}")
    installed = _strict_bool(raw["installed"], "app_state.installed")
    runtime_fingerprint = (
        _safe_id(raw["runtime_fingerprint"], "app_state.runtime_fingerprint")
        if raw.get("runtime_fingerprint") is not None
        else None
    )
    current_abi = (
        _safe_id(raw["current_abi"], "app_state.current_abi")
        if raw.get("current_abi") is not None
        else None
    )
    target_abi = (
        _safe_id(raw["target_abi"], "app_state.target_abi")
        if raw.get("target_abi") is not None
        else None
    )
    data_schema_changed = (
        _strict_bool(raw["data_schema_changed"], "app_state.data_schema_changed")
        if "data_schema_changed" in raw
        else False
    )
    return _AppState(
        installed=installed,
        runtime_fingerprint=runtime_fingerprint,
        current_abi=current_abi,
        target_abi=target_abi,
        data_schema_changed=data_schema_changed,
    )


def _matches_prefix(path: str, prefixes: tuple[str, ...]) -> bool:
    folded_path = path.casefold()
    for prefix in prefixes:
        folded_prefix = prefix.casefold()
        if folded_prefix.endswith("/"):
            if folded_path.startswith(folded_prefix):
                return True
        elif folded_path == folded_prefix or folded_path.startswith(folded_prefix + "/"):
            return True
    return False


def _matches_exact_or_basename(path: str, targets: tuple[str, ...]) -> bool:
    folded_targets = {t.casefold() for t in targets}
    folded_path = path.casefold()
    folded_basename = PurePosixPath(path).name.casefold()
    return folded_path in folded_targets or folded_basename in folded_targets


def _classify_path(path: str, layout: _Layout) -> _Classification:
    lower = path.lower()
    suffix = PurePosixPath(path).suffix.lower()

    if _matches_exact_or_basename(path, layout.native_manifests) or lower.endswith(_NATIVE_MANIFEST_SUFFIXES):
        return _Classification(
            category="native_manifest_or_build",
            action="native_rebuild",
            reason="native manifest or build configuration changed",
            rule_rank=1,
        )
    if _matches_exact_or_basename(path, layout.native_dependency_files):
        return _Classification(
            category="native_dependency",
            action="native_rebuild",
            reason="native dependency manifest or lockfile changed",
            rule_rank=2,
        )
    if _matches_prefix(path, layout.native_roots) or suffix in _NATIVE_SOURCE_SUFFIXES:
        return _Classification(
            category="native_source",
            action="native_rebuild",
            reason="native source or binary changed",
            rule_rank=3,
        )
    if path.casefold() in {ep.casefold() for ep in layout.entry_points}:
        return _Classification(
            category="entry_point",
            action="restart",
            reason="application entry point changed",
            rule_rank=4,
        )
    if _matches_exact_or_basename(path, layout.metro_configs):
        return _Classification(
            category="metro_config",
            action="restart",
            reason="bundler or Metro configuration changed",
            rule_rank=5,
        )
    if _matches_prefix(path, layout.init_modules):
        return _Classification(
            category="module_init",
            action="restart",
            reason="module initialization path changed",
            rule_rank=6,
        )
    if _matches_prefix(path, layout.fixture_roots):
        return _Classification(
            category="fixture_data",
            action="restart",
            reason="fixture data changed",
            rule_rank=7,
        )
    if _matches_prefix(path, layout.asset_roots):
        return _Classification(
            category="asset_update",
            action="reinstall",
            reason="bundled asset changed",
            rule_rank=8,
        )
    if _matches_prefix(path, layout.component_roots) or (
        bool(layout.component_extensions) and suffix in layout.component_extensions
    ):
        return _Classification(
            category="component_edit",
            action="refresh",
            reason="component or copy edit permits refresh",
            rule_rank=9,
        )
    return _Classification(
        category="unknown_native_impact",
        action="native_rebuild",
        reason="unrecognized path conservatively treated as native impact",
        rule_rank=0,
    )


def _higher_classification(left: _Classification, right: _Classification) -> _Classification:
    left_prec = ACTION_PRECEDENCE[left.action]
    right_prec = ACTION_PRECEDENCE[right.action]
    if right_prec > left_prec:
        return right
    if right_prec == left_prec and right.rule_rank < left.rule_rank:
        return right
    return left


def _escalate(current: str, target: str) -> str:
    return target if ACTION_PRECEDENCE[target] > ACTION_PRECEDENCE[current] else current


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Classify an edit set purely in memory.

    Never mutates *request* and performs zero filesystem, network, or subprocess I/O.
    """

    if not isinstance(request, dict) or request.keys() - _REQUEST_KEYS:
        raise ValueError("invalid edit plan request")
    missing = _REQUEST_REQUIRED_KEYS - request.keys()
    if missing:
        raise ValueError(f"edit plan request missing keys: {', '.join(sorted(missing))}")
    _reject_non_finite(request)

    schema = _strict_int(request["schema"], "schema")
    if schema != SCHEMA_VERSION:
        raise ValueError(f"unsupported schema version: {schema}")

    changes = _parse_changes(request["changes"])
    fingerprint = _parse_fingerprint(request["native_fingerprint"])
    app_state = _parse_app_state(request["app_state"])
    layout = _parse_layout(request["layout"]) if "layout" in request else _default_layout()

    path_decisions: list[dict[str, Any]] = []
    evaluated_paths: set[str] = set()
    counts_by_action: dict[str, int] = {
        "refresh": 0,
        "restart": 0,
        "reinstall": 0,
        "native_rebuild": 0,
    }
    invalidation_reasons: set[str] = set()
    mode = "refresh"
    has_fixture_change = False

    for change in changes:
        evaluated_paths.add(change.path)
        chosen = _classify_path(change.path, layout)
        if change.old_path is not None:
            evaluated_paths.add(change.old_path)
            old_cls = _classify_path(change.old_path, layout)
            chosen = _higher_classification(chosen, old_cls)
            if old_cls.category == "fixture_data":
                has_fixture_change = True

        if chosen.category == "fixture_data":
            has_fixture_change = True
        if chosen.category != "component_edit":
            invalidation_reasons.add(chosen.category)

        mode = _escalate(mode, chosen.action)
        counts_by_action[chosen.action] += 1
        path_decisions.append({
            "path": change.path,
            "change_type": change.change_type,
            "old_path": change.old_path,
            "category": chosen.category,
            "action": chosen.action,
            "reason": chosen.reason,
        })

    path_decisions.sort(key=lambda item: (item["path"], item["change_type"], item["old_path"] or ""))

    if fingerprint.base != fingerprint.candidate:
        mode = _escalate(mode, "native_rebuild")
        invalidation_reasons.add("native_fingerprint_changed")
    if fingerprint.unknown_impact:
        mode = _escalate(mode, "native_rebuild")
        invalidation_reasons.add("unknown_native_impact")

    abi_changed = fingerprint.abi_changed or (
        app_state.current_abi is not None
        and app_state.target_abi is not None
        and app_state.current_abi != app_state.target_abi
    )
    if abi_changed:
        mode = _escalate(mode, "native_rebuild")
        invalidation_reasons.add("abi_changed")

    if not app_state.installed:
        mode = _escalate(mode, "reinstall")
        invalidation_reasons.add("app_not_installed")
    if (
        app_state.runtime_fingerprint is not None
        and app_state.runtime_fingerprint != fingerprint.candidate
    ):
        mode = _escalate(mode, "reinstall")
        invalidation_reasons.add("runtime_fingerprint_mismatch")

    reset_reasons: list[str] = []
    if app_state.data_schema_changed:
        reset_reasons.append("data_schema_changed")
    if abi_changed:
        reset_reasons.append("abi_changed")
    if has_fixture_change:
        reset_reasons.append("fixture_data_changed")
    reset_reasons.sort()

    reset_recommended = bool(reset_reasons)
    data_preserving_install = (
        mode in {"reinstall", "native_rebuild"}
        and not reset_recommended
        and app_state.installed
    )

    if mode == "refresh":
        reused = ["app_data", "gradle_cache", "installed_apk", "native_binary"]
    elif mode == "restart":
        reused = (
            ["gradle_cache", "installed_apk", "native_binary"]
            if reset_recommended
            else ["app_data", "gradle_cache", "installed_apk", "native_binary"]
        )
    elif mode == "reinstall":
        reused = ["gradle_cache", "native_binary"]
        if data_preserving_install:
            reused.append("app_data")
        reused.sort()
    else:
        reused = ["app_data"] if data_preserving_install else []

    return {
        "schema": SCHEMA_VERSION,
        "live_execution": "not_performed",
        "host_commands_executed": 0,
        "outcome": "passed",
        "mode": mode,
        "refresh_only": mode == "refresh",
        "avoids_gradle": mode != "native_rebuild",
        "install_policy": {
            "data_preserving_install": data_preserving_install,
            "reset_recommended": reset_recommended,
            "reset_issued": False,
            "reset_reasons": reset_reasons,
        },
        "reused": reused,
        "invalidation_reasons": sorted(invalidation_reasons),
        "evaluated_paths": sorted(evaluated_paths),
        "path_decisions": path_decisions,
        "counts_by_action": counts_by_action,
    }


def load_plan_request(path: str | Path) -> dict[str, Any]:
    """Load a bounded JSON edit-plan request payload from disk."""

    source = Path(path)
    if source.is_symlink() or not source.is_file():
        raise ValueError("plan request file must be a regular non-symlink file")
    data = decode(read(source))
    if not isinstance(data, dict):
        raise ValueError("plan request file must contain a JSON object")
    return data


def write_plan(path: str | Path, payload: dict[str, Any]) -> Path:
    """Atomically write a canonical JSON edit-plan payload to disk."""

    if not isinstance(payload, dict):
        raise ValueError("plan payload must be a JSON object")
    return write_json_atomic(path, payload)
