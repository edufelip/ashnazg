"""Pure in-memory edit classification before retesting (D01).

Classifies a set of changed repository paths plus runtime fingerprint metadata
into the minimum safe retest action on the ladder:
``no_op`` < ``refresh`` < ``restart`` < ``reinstall`` < ``native_rebuild``.

Unknown native impact fails closed to ``native_rebuild``. This module performs
no filesystem, network, subprocess, or device I/O and never issues a data reset.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

from scripts.experience.contracts import SCHEMA_VERSION, identifier, is_relative_path
from scripts.experience.replay import contains_credential_literal

MODES = ("no_op", "refresh", "restart", "reinstall", "native_rebuild")
_MODE_RANK = {mode: index for index, mode in enumerate(MODES)}

_TOP_LEVEL_KEYS = frozenset({"schema", "changed", "runtime", "layout", "native_change"})
_CHANGE_ENTRY_KEYS = frozenset({"path", "change_type", "old_path"})
_CHANGE_TYPES = frozenset({"added", "modified", "deleted", "renamed"})
_RUNTIME_KEYS = frozenset({
    "base_native_fingerprint",
    "candidate_native_fingerprint",
    "base_abi",
    "candidate_abi",
    "app_installed",
    "native_change",
    "data_reset_requested",
})
_LAYOUT_KEYS = frozenset({
    "component_roots",
    "component_extensions",
    "init_paths",
    "fixture_roots",
    "native_roots",
    "native_files",
    "reinstall_extensions",
})

_DEFAULT_LAYOUT: dict[str, tuple[str, ...]] = {
    "component_roots": ("src/components/", "src/screens/", "src/copy/"),
    "component_extensions": (".ts", ".tsx", ".js", ".jsx"),
    "init_paths": (
        "metro.config.",
        "babel.config.",
        "index.",
        "App.",
        "src/app/",
        "src/init/",
        "app/_layout.",
    ),
    "fixture_roots": ("fixtures/", "examples/"),
    "native_roots": ("android/", "ios/", "native/", "modules/native/"),
    "native_files": (
        "build.gradle",
        "build.gradle.kts",
        "settings.gradle",
        "settings.gradle.kts",
        "AndroidManifest.xml",
        "Podfile",
        "Podfile.lock",
        "Info.plist",
        "package.json",
        "yarn.lock",
        "package-lock.json",
        "bun.lock",
        "app.json",
        "app.config.ts",
        "app.config.js",
    ),
    "reinstall_extensions": (".apk", ".aab", ".ipa"),
}


def _check_keys(obj: dict[str, Any], allowed: frozenset[str], label: str) -> None:
    if not isinstance(obj, dict):
        raise ValueError(f"{label} must be an object")
    unknown = set(obj) - allowed
    if unknown:
        raise ValueError(f"unknown {label} keys: {','.join(sorted(unknown))}")


def _require_bool(value: Any, field: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field} must be a boolean")
    return value


def _validate_path(value: Any, field: str) -> str:
    if not is_relative_path(value):
        raise ValueError(f"{field} must be a safe relative POSIX path")
    if contains_credential_literal(value):
        raise ValueError(f"{field} must not contain a credential literal")
    return value


def _validate_optional_id(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string identifier")
    if contains_credential_literal(value):
        raise ValueError(f"{field} must not contain a credential literal")
    return identifier(value)


def _validate_string_list(value: Any, field: str, *, extension: bool = False,
                          check_relative: bool = False) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list of strings")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item:
            raise ValueError(f"{field} entries must be non-empty strings")
        if contains_credential_literal(item):
            raise ValueError(f"{field} entries must not contain credential literals")
        if extension and not item.startswith("."):
            raise ValueError(f"{field} entries must start with '.'")
        if check_relative and not is_relative_path(item):
            raise ValueError(f"{field} entries must be safe relative POSIX paths")
        result.append(item)
    return tuple(result)


def _parse_layout(raw: Any) -> dict[str, tuple[str, ...]]:
    if raw is None:
        return dict(_DEFAULT_LAYOUT)
    _check_keys(raw, _LAYOUT_KEYS, "layout")
    layout = dict(_DEFAULT_LAYOUT)
    for key in _LAYOUT_KEYS:
        if key not in raw:
            continue
        is_ext = key in {"component_extensions", "reinstall_extensions"}
        is_rel = key in {"component_roots", "fixture_roots", "native_roots"}
        layout[key] = _validate_string_list(
            raw[key],
            f"layout.{key}",
            extension=is_ext,
            check_relative=is_rel,
        )
    return layout


def _parse_runtime(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {
            "base_native_fingerprint": None,
            "candidate_native_fingerprint": None,
            "base_abi": None,
            "candidate_abi": None,
            "app_installed": True,
            "native_change": False,
            "data_reset_requested": False,
        }
    _check_keys(raw, _RUNTIME_KEYS, "runtime")
    return {
        "base_native_fingerprint": _validate_optional_id(
            raw.get("base_native_fingerprint"), "runtime.base_native_fingerprint"
        ),
        "candidate_native_fingerprint": _validate_optional_id(
            raw.get("candidate_native_fingerprint"), "runtime.candidate_native_fingerprint"
        ),
        "base_abi": _validate_optional_id(raw.get("base_abi"), "runtime.base_abi"),
        "candidate_abi": _validate_optional_id(raw.get("candidate_abi"), "runtime.candidate_abi"),
        "app_installed": _require_bool(raw.get("app_installed", True), "runtime.app_installed"),
        "native_change": _require_bool(raw.get("native_change", False), "runtime.native_change"),
        "data_reset_requested": _require_bool(
            raw.get("data_reset_requested", False), "runtime.data_reset_requested"
        ),
    }


def _parse_changed(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise ValueError("changed must be a list")
    seen: set[tuple[str, str, str | None]] = set()
    entries: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if isinstance(item, str):
            path = _validate_path(item, f"changed[{index}]")
            change_type = "modified"
            old_path: str | None = None
        else:
            if not isinstance(item, dict):
                raise ValueError(f"changed[{index}] must be a path string or object")
            _check_keys(item, _CHANGE_ENTRY_KEYS, f"changed[{index}]")
            if "path" not in item:
                raise ValueError(f"changed[{index}].path is required")
            path = _validate_path(item["path"], f"changed[{index}].path")
            change_type = item.get("change_type", "modified")
            if not isinstance(change_type, str) or change_type not in _CHANGE_TYPES:
                raise ValueError(f"changed[{index}].change_type is invalid")
            if change_type == "renamed":
                if "old_path" not in item:
                    raise ValueError(f"changed[{index}].old_path is required for rename")
                old_path = _validate_path(item["old_path"], f"changed[{index}].old_path")
            else:
                if "old_path" in item:
                    raise ValueError(f"changed[{index}].old_path is only valid for rename")
                old_path = None
        key = (path, change_type, old_path)
        if key in seen:
            continue
        seen.add(key)
        entries.append({"path": path, "change_type": change_type, "old_path": old_path})
    return entries


def _matches_root(path: str, roots: tuple[str, ...]) -> bool:
    lower_path = path.lower()
    for root in roots:
        trimmed = root.rstrip("/").lower()
        if trimmed and (lower_path == trimmed or lower_path.startswith(trimmed + "/")):
            return True
    return False


def _matches_init_path(path: str, basename: str, init_paths: tuple[str, ...]) -> bool:
    lower_path = path.lower()
    lower_basename = basename.lower()
    for prefix in init_paths:
        lower_prefix = prefix.lower()
        if lower_prefix.endswith("/"):
            trimmed = lower_prefix.rstrip("/")
            if trimmed and (lower_path == trimmed or lower_path.startswith(trimmed + "/")):
                return True
        elif lower_path.startswith(lower_prefix) or lower_basename.startswith(lower_prefix):
            return True
    return False


def _classify_single_path(
    path: str,
    layout: dict[str, tuple[str, ...]],
    *,
    allow_root_level_components: bool = True,
) -> tuple[str, str, str]:
    basename = PurePosixPath(path).name
    lower_path = path.lower()

    if _matches_root(path, layout["native_roots"]):
        return ("native_code_or_build", "native_rebuild", "native_root")
    if basename.lower() in {name.lower() for name in layout["native_files"]}:
        return ("native_manifest_or_dependency", "native_rebuild", "native_file")
    if any(lower_path.endswith(ext.lower()) for ext in layout["reinstall_extensions"]):
        return ("prebuilt_artifact", "reinstall", "prebuilt_artifact")
    if _matches_init_path(path, basename, layout["init_paths"]):
        return ("module_init", "restart", "module_init")
    if _matches_root(path, layout["fixture_roots"]):
        return ("fixture_data", "restart", "fixture_data")
    has_component_ext = any(
        lower_path.endswith(ext.lower()) for ext in layout["component_extensions"]
    )
    if has_component_ext and (
        not layout["component_roots"]
        or (allow_root_level_components and "/" not in path)
        or _matches_root(path, layout["component_roots"])
    ):
        return ("component_only", "refresh", "component_only")
    return ("unknown_native_impact", "native_rebuild", "unknown_native_impact")


def _reused_for_mode(mode: str) -> list[str]:
    if mode in {"no_op", "refresh"}:
        return ["native_binary", "metro_cache", "installed_data"]
    if mode == "restart":
        return ["native_binary", "installed_data"]
    return ["installed_data"]


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Classify an edit set and runtime state into the minimum safe retest mode.

    The returned dictionary is deterministic, order-independent, and never
    modifies *request*.
    """
    _check_keys(request, _TOP_LEVEL_KEYS, "request")
    if "schema" not in request or type(request["schema"]) is not int or request["schema"] != SCHEMA_VERSION:
        raise ValueError("schema must be integer 1")
    if "changed" not in request:
        raise ValueError("changed is required")

    changed = _parse_changed(request["changed"])
    runtime = _parse_runtime(request.get("runtime"))
    raw_layout = request.get("layout")
    layout = _parse_layout(raw_layout)
    allow_root_level_components = not (isinstance(raw_layout, dict) and "component_roots" in raw_layout)
    top_native_change = _require_bool(request.get("native_change", False), "native_change")

    mode = "no_op"
    invalidation_reasons: set[str] = set()
    path_decisions: list[dict[str, Any]] = []

    def escalate(candidate: str, reason: str) -> None:
        nonlocal mode
        invalidation_reasons.add(reason)
        if _MODE_RANK[candidate] > _MODE_RANK[mode]:
            mode = candidate

    for entry in changed:
        path = entry["path"]
        change_type = entry["change_type"]
        old_path = entry["old_path"]

        new_cat, new_mode, new_reason = _classify_single_path(
            path, layout, allow_root_level_components=allow_root_level_components
        )
        if change_type == "renamed" and old_path is not None:
            old_cat, old_mode, old_reason = _classify_single_path(
                old_path, layout, allow_root_level_components=allow_root_level_components
            )
            if _MODE_RANK[old_mode] > _MODE_RANK[new_mode]:
                category, required_mode, reason = old_cat, old_mode, old_reason
            else:
                category, required_mode, reason = new_cat, new_mode, new_reason
        else:
            category, required_mode, reason = new_cat, new_mode, new_reason
            if change_type == "deleted" and required_mode == "refresh":
                required_mode = "restart"
                reason = "component_deleted"

        escalate(required_mode, reason)
        path_decisions.append({
            "path": path,
            "change_type": change_type,
            "old_path": old_path,
            "category": category,
            "required_mode": required_mode,
            "reason": reason,
        })

    if top_native_change or runtime["native_change"]:
        escalate("native_rebuild", "explicit_native_change")

    base_fp = runtime["base_native_fingerprint"]
    cand_fp = runtime["candidate_native_fingerprint"]
    if (base_fp is not None or cand_fp is not None) and base_fp != cand_fp:
        escalate("native_rebuild", "native_fingerprint_changed")

    base_abi = runtime["base_abi"]
    cand_abi = runtime["candidate_abi"]
    if (base_abi is not None or cand_abi is not None) and base_abi != cand_abi:
        escalate("native_rebuild", "abi_changed")

    if not runtime["app_installed"]:
        escalate("reinstall", "app_not_installed")

    path_decisions.sort(key=lambda item: (item["path"], item["old_path"] or "", item["change_type"]))
    install_needed = mode in {"reinstall", "native_rebuild"}

    return {
        "schema": SCHEMA_VERSION,
        "mode": mode,
        "refresh_only": mode == "refresh",
        "data_preserving_install": install_needed,
        "install_mode": "data_preserving_install" if install_needed else "none",
        "reset_state": (
            "requires_operator_approval" if runtime["data_reset_requested"] else "not_requested"
        ),
        "issues_reset": False,
        "reused": _reused_for_mode(mode),
        "invalidation_reasons": sorted(invalidation_reasons),
        "path_decisions": path_decisions,
        "outcome": "passed",
        "live_execution": "not_performed",
    }
