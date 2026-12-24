"""Offline per-device split install planner (A03).

Zero import-time side effects. ``evaluate(request)`` is pure in-memory and
never mutates its input or performs filesystem, network, subprocess, or device
I/O. Filesystem access lives exclusively in ``load_request``,
``load_apks_inventory``, and ``write_report_atomic``.
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
import tempfile
import zipfile
from collections import deque
from pathlib import Path, PurePosixPath
from typing import Any

from .replay import contains_credential_literal

SCHEMA_VERSION = 1
_MIB = 1024 * 1024
_MAX_REQUEST_BYTES = 1024 * 1024
_MAX_APKS_BYTES = 16 * 1024 * 1024
_MAX_APKS_ENTRIES = 1024
_MAX_APKS_UNCOMPRESSED_BYTES = 32 * 1024 * 1024
_MAX_APKS_MEMBER_BYTES = 16 * 1024 * 1024
_MAX_COMPRESSION_RATIO = 100

_TOP_LEVEL_KEYS = {
    "schema",
    "given",
    "mib",
    "abi",
    "locale",
    "density",
    "required_modules",
    "device",
    "archive",
    "expected_bundletool_files",
    "allow_delivery_modes",
}
_COMPACT_KEYS = {"mib", "abi", "locale", "density", "required_modules"}
_DEVICE_KEYS = {"sdk", "abis", "locales", "density", "required_modules"}
_ARCHIVE_KEYS = {"mode", "package_name", "version_code", "splits"}
_SPLIT_KEYS = {
    "id",
    "path",
    "module",
    "role",
    "abi",
    "density",
    "language",
    "delivery_mode",
    "depends_on",
    "min_sdk",
    "max_sdk",
    "package_name",
    "version_code",
    "compressed_bytes",
    "installed_bytes",
    "mib",
}

_ARCHIVE_MODES = {"split", "universal"}
_SPLIT_ROLES = {"master", "abi", "density", "language", "universal"}
_KNOWN_DELIVERY_MODES = {"install_time", "on_demand", "fast_follow", "conditional"}
_DEFAULT_ALLOWED_DELIVERY_MODES = {"install_time"}

_SECRET_KEY_SUBSTRINGS = (
    "api_key",
    "apikey",
    "api-key",
    "password",
    "passwd",
    "secret",
    "token",
    "authorization",
    "cookie",
)

_TOKEN_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:ghp_[A-Za-z0-9]{8,}|gho_[A-Za-z0-9]{8,}|ghs_[A-Za-z0-9]{8,}|"
    r"ghu_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,}|sk-[A-Za-z0-9_-]{12,}|"
    r"xox[baprs]-[A-Za-z0-9-]{8,}|AIza[0-9A-Za-z_-]{8,}|AKIA[0-9A-Z]{8,})"
)

_ABI_ALIASES = {
    "arm64": "arm64-v8a",
    "arm64-v8a": "arm64-v8a",
    "arm64_v8a": "arm64-v8a",
    "armeabi-v7a": "armeabi-v7a",
    "armeabi_v7a": "armeabi-v7a",
    "armv7": "armeabi-v7a",
    "arm": "armeabi-v7a",
    "x86": "x86",
    "x86_64": "x86_64",
    "x86-64": "x86_64",
    "riscv64": "riscv64",
}

_DENSITY_DPI = {
    "ldpi": 120,
    "mdpi": 160,
    "tvdpi": 213,
    "hdpi": 240,
    "xhdpi": 320,
    "xxhdpi": 480,
    "xxxhdpi": 640,
}

_LOCALE_RE = re.compile(r"^[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*$")


def _check_no_secrets(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            key_text = str(key).casefold()
            if any(part in key_text for part in _SECRET_KEY_SUBSTRINGS):
                raise ValueError("credential-like key is not allowed in split-plan request")
            _check_no_secrets(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_no_secrets(item)
    elif isinstance(value, str):
        if _TOKEN_PREFIX_RE.search(value) is not None:
            raise ValueError("credential token prefix is not allowed in split-plan request")
    if contains_credential_literal(value):
        raise ValueError("credential literal is not allowed in split-plan request")


def _strict_int(value: Any, field: str, *, minimum: int | None = None) -> int:
    if type(value) is not int:
        raise ValueError(f"{field} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{field} must be >= {minimum}")
    return value


def _strict_number(value: Any, field: str, *, minimum: float = 0.0) -> int | float:
    if type(value) is bool or type(value) not in (int, float):
        raise ValueError(f"{field} must be a finite number")
    if not math.isfinite(value):
        raise ValueError(f"{field} must be finite")
    if value < minimum:
        raise ValueError(f"{field} must be >= {minimum}")
    return value


def _non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field} must be a non-empty string")
    return stripped


def _optional_str(value: Any, field: str) -> str | None:
    if value is None:
        return None
    return _non_empty_str(value, field)


def _str_list(value: Any, field: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list of strings")
    result: list[str] = []
    for index, item in enumerate(value):
        result.append(_non_empty_str(item, f"{field}[{index}]"))
    return result


def _normalize_abi(raw: str) -> str:
    cleaned = raw.strip().lower()
    return _ABI_ALIASES.get(cleaned, cleaned)


def _normalize_locale(raw: str) -> str:
    return raw.strip().replace("_", "-").lower()


def _base_language(locale: str) -> str:
    return _normalize_locale(locale).split("-", 1)[0]


def _parse_density_dpi(raw: Any) -> int | None:
    if raw is None:
        return None
    if type(raw) is int and raw > 0:
        return raw
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if cleaned in _DENSITY_DPI:
            return _DENSITY_DPI[cleaned]
        if cleaned.endswith("dpi") and cleaned[:-3].isdigit():
            dpi = int(cleaned[:-3])
            return dpi if dpi > 0 else None
        if cleaned.isdigit():
            dpi = int(cleaned)
            return dpi if dpi > 0 else None
    return None


def _is_safe_member_path(name: str) -> bool:
    if not name or "\\" in name or "\x00" in name:
        return False
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        return False
    try:
        pure = PurePosixPath(name)
    except (TypeError, ValueError):
        return False
    return not pure.is_absolute() and ".." not in pure.parts and "." not in pure.parts


def _mib_from_bytes(num_bytes: int) -> int | float:
    exact = num_bytes / _MIB
    if exact.is_integer():
        return int(exact)
    return round(exact, 4)


def _empty_totals() -> dict[str, Any]:
    return {
        "compressed_bytes": 0,
        "installed_bytes": 0,
        "total_mib": 0,
        "artifact_count": 0,
    }


def _failure_report(
    *,
    mode: str,
    reason: str,
    missing_modules: list[str] | None = None,
    missing_abis: list[str] | None = None,
    missing_locales: list[str] | None = None,
    missing_densities: list[str] | None = None,
    missing_components: list[str] | None = None,
    mismatches: list[str] | None = None,
    available_incompatible_abis: list[str] | None = None,
    unsupported_delivery_modes: list[dict[str, str]] | None = None,
    bundletool_parity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    mods = sorted(set(missing_modules or []))
    abis = sorted(set(missing_abis or []))
    locales = sorted(set(missing_locales or []))
    densities = sorted(set(missing_densities or []))
    components = list(missing_components or [])
    if not components:
        for mod in mods:
            components.append(f"module:{mod}")
        for abi in abis:
            components.append(f"abi:{abi}")
        for loc in locales:
            components.append(f"locale:{loc}")
        for dens in densities:
            components.append(f"density:{dens}")
    return {
        "schema": SCHEMA_VERSION,
        "mode": mode,
        "outcome": "failed",
        "executable_plan": False,
        "reason": reason,
        "selected": [],
        "selected_artifacts": [],
        "total_mib": 0,
        "totals": _empty_totals(),
        "missing_modules": mods,
        "missing_abis": abis,
        "missing_locales": locales,
        "missing_densities": densities,
        "missing_components": sorted(set(components)),
        "mismatches": list(mismatches or []),
        "available_incompatible_abis": sorted(set(available_incompatible_abis or [])),
        "unsupported_delivery_modes": list(unsupported_delivery_modes or []),
        "bundletool_parity": bundletool_parity
        or {
            "checked": False,
            "matches": None,
            "expected_files": [],
            "selected_files": [],
            "missing_from_plan": [],
            "extra_in_plan": [],
        },
        "live_execution": "not_performed",
    }


def _compute_bundletool_parity(
    expected_files: list[str] | None,
    selected_artifacts: list[dict[str, Any]],
) -> dict[str, Any]:
    selected_files = sorted(
        artifact["path"] or artifact["id"] for artifact in selected_artifacts
    )
    if expected_files is None:
        return {
            "checked": False,
            "matches": None,
            "expected_files": [],
            "selected_files": selected_files,
            "missing_from_plan": [],
            "extra_in_plan": [],
        }
    expected_sorted = sorted(set(expected_files))
    expected_set = set(expected_sorted)
    selected_set = set(selected_files)
    missing = sorted(expected_set - selected_set)
    extra = sorted(selected_set - expected_set)
    return {
        "checked": True,
        "matches": not missing and not extra,
        "expected_files": expected_sorted,
        "selected_files": selected_files,
        "missing_from_plan": missing,
        "extra_in_plan": extra,
    }


def _evaluate_compact(payload: dict[str, Any]) -> dict[str, Any]:
    unknown = set(payload) - _COMPACT_KEYS
    if unknown:
        raise ValueError(f"compact split-plan contains unknown keys: {', '.join(sorted(unknown))}")

    raw_mib = payload.get("mib")
    if not isinstance(raw_mib, dict) or not raw_mib:
        raise ValueError("mib must be a non-empty object")
    mib_map: dict[str, int | float] = {}
    for key, val in raw_mib.items():
        name = _non_empty_str(key, "mib key")
        mib_map[name] = _strict_number(val, f"mib.{name}", minimum=0.0)

    required_modules = (
        _str_list(payload["required_modules"], "required_modules")
        if "required_modules" in payload
        else ["base"]
    )
    abi = _optional_str(payload.get("abi"), "abi")
    locale = _optional_str(payload.get("locale"), "locale")
    density = payload.get("density")
    if density is not None and not isinstance(density, (str, int)) or type(density) is bool:
        raise ValueError("density must be a string, positive integer, or null")

    selected: list[str] = []
    seen: set[str] = set()
    missing_modules: list[str] = []
    missing_abis: list[str] = []
    missing_locales: list[str] = []
    missing_densities: list[str] = []
    available_incompatible_abis: list[str] = []

    def add_selected(name: str) -> None:
        if name not in seen:
            seen.add(name)
            selected.append(name)

    for module in required_modules:
        if module in mib_map:
            add_selected(module)
        else:
            missing_modules.append(module)

    if abi is not None:
        wanted_abi = _normalize_abi(abi)
        abi_keys = [
            key for key in mib_map if key.strip().lower() in _ABI_ALIASES
        ]
        matched_abi = next(
            (key for key in abi_keys if _normalize_abi(key) == wanted_abi),
            None,
        )
        if matched_abi is not None:
            add_selected(matched_abi)
        else:
            missing_abis.append(abi)
            available_incompatible_abis.extend(_normalize_abi(k) for k in abi_keys)

    if locale is not None:
        wanted_locale = _normalize_locale(locale)
        wanted_lang = _base_language(locale)
        matched_locale = next(
            (
                key
                for key in mib_map
                if _normalize_locale(key) == wanted_locale
            ),
            None,
        )
        if matched_locale is None:
            matched_locale = next(
                (
                    key
                    for key in mib_map
                    if key.strip().lower() not in _ABI_ALIASES
                    and key.strip().lower() not in _DENSITY_DPI
                    and key not in required_modules
                    and _LOCALE_RE.fullmatch(key) is not None
                    and _base_language(key) == wanted_lang
                ),
                None,
            )
        if matched_locale is not None:
            add_selected(matched_locale)
        else:
            missing_locales.append(locale)

    if density is not None:
        target_dpi = _parse_density_dpi(density)
        density_candidates: list[tuple[int, str]] = []
        for key in mib_map:
            if key in required_modules or key.strip().lower() in _ABI_ALIASES:
                continue
            dpi = _parse_density_dpi(key)
            if dpi is not None:
                density_candidates.append((dpi, key))
        if target_dpi is None or not density_candidates:
            missing_densities.append(str(density))
        else:
            exact = [item for item in density_candidates if item[0] == target_dpi]
            if exact:
                add_selected(exact[0][1])
            else:
                higher = sorted(
                    [item for item in density_candidates if item[0] >= target_dpi],
                    key=lambda item: (item[0], item[1]),
                )
                chosen = (
                    higher[0]
                    if higher
                    else min(density_candidates, key=lambda item: (abs(item[0] - target_dpi), item[1]))
                )
                add_selected(chosen[1])

    if missing_modules:
        return _failure_report(
            mode="split",
            reason="missing_module",
            missing_modules=missing_modules,
            missing_abis=missing_abis,
            missing_locales=missing_locales,
            missing_densities=missing_densities,
            available_incompatible_abis=available_incompatible_abis,
        )
    if missing_abis:
        return _failure_report(
            mode="split",
            reason="missing_abi_split",
            missing_abis=missing_abis,
            missing_locales=missing_locales,
            missing_densities=missing_densities,
            available_incompatible_abis=available_incompatible_abis,
        )
    if missing_locales:
        return _failure_report(
            mode="split",
            reason="missing_language_split",
            missing_locales=missing_locales,
            missing_densities=missing_densities,
        )
    if missing_densities:
        return _failure_report(
            mode="split",
            reason="missing_density_split",
            missing_densities=missing_densities,
        )

    raw_total_mib = sum(mib_map[name] for name in selected)
    total_mib: int | float = (
        int(raw_total_mib) if isinstance(raw_total_mib, float) and raw_total_mib.is_integer() else raw_total_mib
    )
    selected_artifacts = []
    compressed_total = 0
    for name in selected:
        size_bytes = int(round(mib_map[name] * _MIB))
        compressed_total += size_bytes
        selected_artifacts.append(
            {
                "id": name,
                "path": None,
                "module": name if name in required_modules else required_modules[0] if required_modules else "base",
                "role": "master" if name in required_modules else "config",
                "compressed_bytes": size_bytes,
                "installed_bytes": size_bytes,
                "mib": mib_map[name],
            }
        )

    return {
        "schema": SCHEMA_VERSION,
        "mode": "split",
        "outcome": "passed",
        "executable_plan": True,
        "reason": None,
        "selected": selected,
        "selected_artifacts": selected_artifacts,
        "total_mib": total_mib,
        "totals": {
            "compressed_bytes": compressed_total,
            "installed_bytes": compressed_total,
            "total_mib": total_mib,
            "artifact_count": len(selected_artifacts),
        },
        "missing_modules": [],
        "missing_abis": [],
        "missing_locales": [],
        "missing_densities": [],
        "missing_components": [],
        "mismatches": [],
        "available_incompatible_abis": [],
        "unsupported_delivery_modes": [],
        "bundletool_parity": _compute_bundletool_parity(None, selected_artifacts),
        "live_execution": "not_performed",
    }


def _normalize_split(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"archive.splits[{index}] must be an object")
    unknown = set(raw) - _SPLIT_KEYS
    if unknown:
        raise ValueError(
            f"archive.splits[{index}] contains unknown keys: {', '.join(sorted(unknown))}"
        )
    split_id = _optional_str(raw.get("id"), f"archive.splits[{index}].id")
    path = _optional_str(raw.get("path"), f"archive.splits[{index}].path")
    if split_id is None and path is None:
        raise ValueError(f"archive.splits[{index}] requires id or path")
    if path is not None and not _is_safe_member_path(path):
        raise ValueError(f"archive.splits[{index}].path must be a safe relative path")
    canonical_id = split_id if split_id is not None else PurePosixPath(path).stem  # type: ignore[arg-type]

    module = _non_empty_str(raw.get("module", "base"), f"archive.splits[{index}].module")
    role = _non_empty_str(raw.get("role"), f"archive.splits[{index}].role")
    if role not in _SPLIT_ROLES:
        raise ValueError(f"archive.splits[{index}].role must be one of {sorted(_SPLIT_ROLES)}")

    abi = _optional_str(raw.get("abi"), f"archive.splits[{index}].abi")
    language = _optional_str(raw.get("language"), f"archive.splits[{index}].language")
    density = raw.get("density")
    if density is not None:
        if type(density) is bool or not isinstance(density, (int, str)):
            raise ValueError(f"archive.splits[{index}].density must be an int or string")
        if type(density) is int and density < 1:
            raise ValueError(f"archive.splits[{index}].density must be >= 1")
        if isinstance(density, str) and not density.strip():
            raise ValueError(f"archive.splits[{index}].density must be non-empty")

    delivery_mode = _non_empty_str(
        raw.get("delivery_mode", "install_time"),
        f"archive.splits[{index}].delivery_mode",
    )
    depends_on = (
        _str_list(raw["depends_on"], f"archive.splits[{index}].depends_on")
        if "depends_on" in raw
        else []
    )
    min_sdk = (
        _strict_int(raw["min_sdk"], f"archive.splits[{index}].min_sdk", minimum=1)
        if "min_sdk" in raw and raw["min_sdk"] is not None
        else None
    )
    max_sdk = (
        _strict_int(raw["max_sdk"], f"archive.splits[{index}].max_sdk", minimum=1)
        if "max_sdk" in raw and raw["max_sdk"] is not None
        else None
    )
    package_name = _optional_str(
        raw.get("package_name"), f"archive.splits[{index}].package_name"
    )
    version_code = (
        _strict_int(raw["version_code"], f"archive.splits[{index}].version_code", minimum=0)
        if "version_code" in raw and raw["version_code"] is not None
        else None
    )

    mib_val = (
        _strict_number(raw["mib"], f"archive.splits[{index}].mib", minimum=0.0)
        if "mib" in raw and raw["mib"] is not None
        else None
    )
    if "compressed_bytes" in raw and raw["compressed_bytes"] is not None:
        compressed_bytes = _strict_int(
            raw["compressed_bytes"],
            f"archive.splits[{index}].compressed_bytes",
            minimum=0,
        )
    elif mib_val is not None:
        compressed_bytes = int(round(mib_val * _MIB))
    else:
        compressed_bytes = 0

    if "installed_bytes" in raw and raw["installed_bytes"] is not None:
        installed_bytes = _strict_int(
            raw["installed_bytes"],
            f"archive.splits[{index}].installed_bytes",
            minimum=0,
        )
    elif mib_val is not None:
        installed_bytes = int(round(mib_val * _MIB))
    else:
        installed_bytes = compressed_bytes

    return {
        "id": canonical_id,
        "path": path,
        "module": module,
        "role": role,
        "abi": abi,
        "density": density,
        "language": language,
        "delivery_mode": delivery_mode,
        "depends_on": depends_on,
        "min_sdk": min_sdk,
        "max_sdk": max_sdk,
        "package_name": package_name,
        "version_code": version_code,
        "compressed_bytes": compressed_bytes,
        "installed_bytes": installed_bytes,
        "mib": mib_val if mib_val is not None else _mib_from_bytes(compressed_bytes),
    }


def _sdk_compatible(split: dict[str, Any], sdk: int) -> bool:
    if split["min_sdk"] is not None and sdk < split["min_sdk"]:
        return False
    if split["max_sdk"] is not None and sdk > split["max_sdk"]:
        return False
    return True


def _deduplicate_splits(splits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    deduped: list[dict[str, Any]] = []
    for split in splits:
        key = split["path"] or split["id"]
        if key in seen:
            if seen[key] != split:
                raise ValueError(f"conflicting duplicate split entry: {key}")
            continue
        seen[key] = split
        deduped.append(split)
    return deduped


def _evaluate_rich(request: dict[str, Any]) -> dict[str, Any]:
    raw_device = request.get("device")
    raw_archive = request.get("archive")
    if not isinstance(raw_device, dict):
        raise ValueError("device must be an object")
    if not isinstance(raw_archive, dict):
        raise ValueError("archive must be an object")

    unknown_device = set(raw_device) - _DEVICE_KEYS
    if unknown_device:
        raise ValueError(f"device contains unknown keys: {', '.join(sorted(unknown_device))}")
    unknown_archive = set(raw_archive) - _ARCHIVE_KEYS
    if unknown_archive:
        raise ValueError(f"archive contains unknown keys: {', '.join(sorted(unknown_archive))}")

    sdk = _strict_int(raw_device.get("sdk"), "device.sdk", minimum=1)
    abis = _str_list(raw_device.get("abis", []), "device.abis")
    locales = _str_list(raw_device.get("locales", []), "device.locales")
    device_density = raw_device.get("density")
    if device_density is not None:
        if type(device_density) is bool or not isinstance(device_density, (int, str)):
            raise ValueError("device.density must be an int, string, or null")
        if type(device_density) is int and device_density < 1:
            raise ValueError("device.density must be >= 1")
    required_modules = (
        _str_list(raw_device["required_modules"], "device.required_modules")
        if "required_modules" in raw_device
        else ["base"]
    )
    if not required_modules:
        raise ValueError("device.required_modules must not be empty")

    mode = _non_empty_str(raw_archive.get("mode", "split"), "archive.mode")
    if mode not in _ARCHIVE_MODES:
        raise ValueError(f"archive.mode must be one of {sorted(_ARCHIVE_MODES)}")
    archive_package = _optional_str(raw_archive.get("package_name"), "archive.package_name")
    archive_version = (
        _strict_int(raw_archive["version_code"], "archive.version_code", minimum=0)
        if "version_code" in raw_archive and raw_archive["version_code"] is not None
        else None
    )

    raw_splits = raw_archive.get("splits")
    if not isinstance(raw_splits, list) or not raw_splits:
        raise ValueError("archive.splits must be a non-empty list")

    raw_expected = request.get("expected_bundletool_files")
    expected_files: list[str] | None = None
    if raw_expected is not None:
        expected_files = _str_list(raw_expected, "expected_bundletool_files")

    raw_allowed_modes = request.get("allow_delivery_modes")
    if raw_allowed_modes is not None:
        allowed_list = _str_list(raw_allowed_modes, "allow_delivery_modes")
        unknown_allowed = set(allowed_list) - _KNOWN_DELIVERY_MODES
        if unknown_allowed:
            raise ValueError(
                f"allow_delivery_modes contains unknown modes: {', '.join(sorted(unknown_allowed))}"
            )
        allowed_delivery_modes = set(allowed_list)
    else:
        allowed_delivery_modes = set(_DEFAULT_ALLOWED_DELIVERY_MODES)

    parsed_splits = [
        _normalize_split(item, index) for index, item in enumerate(raw_splits)
    ]
    splits = _deduplicate_splits(parsed_splits)

    # 1. Verify package_name and version_code consistency across archive & all splits.
    packages: set[str] = set()
    versions: set[int] = set()
    if archive_package is not None:
        packages.add(archive_package)
    if archive_version is not None:
        versions.add(archive_version)
    for split in splits:
        if split["package_name"] is not None:
            packages.add(split["package_name"])
        if split["version_code"] is not None:
            versions.add(split["version_code"])

    mismatches: list[str] = []
    if len(packages) > 1:
        mismatches.append(f"package_name mismatch: {', '.join(sorted(packages))}")
    if len(versions) > 1:
        mismatches.append(
            f"version_code mismatch: {', '.join(str(v) for v in sorted(versions))}"
        )
    if mismatches:
        return _failure_report(
            mode=mode,
            reason="package_or_version_mismatch",
            mismatches=mismatches,
        )

    # 2. Refuse unsupported or unknown delivery modes across all splits.
    bad_delivery = [
        {"id": split["id"], "delivery_mode": split["delivery_mode"]}
        for split in splits
        if split["delivery_mode"] not in _KNOWN_DELIVERY_MODES
        or split["delivery_mode"] not in allowed_delivery_modes
    ]
    if bad_delivery:
        return _failure_report(
            mode=mode,
            reason="unsupported_delivery_mode",
            unsupported_delivery_modes=bad_delivery,
        )

    # 3. Universal archive mode.
    if mode == "universal":
        universal_splits = [s for s in splits if s["role"] == "universal"]
        if not universal_splits:
            return _failure_report(
                mode=mode,
                reason="missing_universal_split",
                missing_components=["role:universal"],
            )
        sdk_compatible = [s for s in universal_splits if _sdk_compatible(s, sdk)]
        if not sdk_compatible:
            return _failure_report(
                mode=mode,
                reason="incompatible_sdk",
                missing_components=[f"sdk:{sdk}"],
            )
        chosen_universal: dict[str, Any] | None = None
        if abis:
            for preferred_abi in abis:
                wanted_norm = _normalize_abi(preferred_abi)
                match = next(
                    (
                        s
                        for s in sdk_compatible
                        if s["abi"] is not None and _normalize_abi(s["abi"]) == wanted_norm
                    ),
                    None,
                )
                if match is not None:
                    chosen_universal = match
                    break
            if chosen_universal is None:
                chosen_universal = next((s for s in sdk_compatible if s["abi"] is None), None)
            if chosen_universal is None:
                return _failure_report(
                    mode=mode,
                    reason="missing_abi_split",
                    missing_abis=abis,
                    available_incompatible_abis=sorted(
                        {_normalize_abi(s["abi"]) for s in sdk_compatible if s["abi"] is not None}
                    ),
                )
        else:
            chosen_universal = sdk_compatible[0]
        selected_artifacts = [chosen_universal]
        compressed_total = chosen_universal["compressed_bytes"]
        installed_total = chosen_universal["installed_bytes"]
        total_mib = _mib_from_bytes(compressed_total)
        parity = _compute_bundletool_parity(expected_files, selected_artifacts)
        ok = parity["matches"] is not False
        return {
            "schema": SCHEMA_VERSION,
            "mode": mode,
            "outcome": "passed" if ok else "failed",
            "executable_plan": ok,
            "reason": None if ok else "bundletool_parity_mismatch",
            "selected": [chosen_universal["id"]] if ok else [],
            "selected_artifacts": selected_artifacts if ok else [],
            "total_mib": total_mib if ok else 0,
            "totals": (
                {
                    "compressed_bytes": compressed_total,
                    "installed_bytes": installed_total,
                    "total_mib": total_mib,
                    "artifact_count": 1,
                }
                if ok
                else _empty_totals()
            ),
            "missing_modules": [],
            "missing_abis": [],
            "missing_locales": [],
            "missing_densities": [],
            "missing_components": [],
            "mismatches": [],
            "available_incompatible_abis": [],
            "unsupported_delivery_modes": [],
            "bundletool_parity": parity,
            "live_execution": "not_performed",
        }

    # 4. Index splits by module.
    by_module: dict[str, list[dict[str, Any]]] = {}
    for split in splits:
        by_module.setdefault(split["module"], []).append(split)

    # 5. Resolve transitive required_modules dependencies (cycle-safe BFS).
    ordered_modules: list[str] = []
    visited_modules: set[str] = set()
    missing_modules: list[str] = []
    queue: deque[str] = deque(required_modules)

    while queue:
        module = queue.popleft()
        if module in visited_modules:
            continue
        visited_modules.add(module)
        module_splits = by_module.get(module, [])
        masters = [s for s in module_splits if s["role"] == "master" and _sdk_compatible(s, sdk)]
        if not masters:
            missing_modules.append(module)
            continue
        ordered_modules.append(module)
        for master in masters:
            for dep in master["depends_on"]:
                if dep not in visited_modules:
                    queue.append(dep)

    if missing_modules:
        return _failure_report(
            mode=mode,
            reason="missing_module",
            missing_modules=missing_modules,
        )

    # 6. Select master + compatible ABI + language + density splits per module.
    selected_map: dict[str, dict[str, Any]] = {}
    selected_order: list[dict[str, Any]] = []
    missing_abis: list[str] = []
    available_incompatible_abis: list[str] = []
    missing_locales: list[str] = []
    missing_densities: list[str] = []
    missing_components: list[str] = []

    def add_artifact(split: dict[str, Any]) -> None:
        key = split["path"] or split["id"]
        if key not in selected_map:
            selected_map[key] = split
            selected_order.append(split)

    for module in ordered_modules:
        module_splits = by_module[module]

        # Master split
        masters = [s for s in module_splits if s["role"] == "master" and _sdk_compatible(s, sdk)]
        if not masters:
            missing_modules.append(module)
            missing_components.append(f"module:{module}:sdk:{sdk}")
            continue
        masters.sort(key=lambda s: s["id"])
        add_artifact(masters[0])

        # ABI splits
        abi_splits = [s for s in module_splits if s["role"] == "abi"]
        if abi_splits:
            compatible_abi_splits = [s for s in abi_splits if _sdk_compatible(s, sdk)]
            chosen_abi: dict[str, Any] | None = None
            for pref in abis:
                pref_norm = _normalize_abi(pref)
                match = next(
                    (
                        s
                        for s in compatible_abi_splits
                        if s["abi"] is not None and _normalize_abi(s["abi"]) == pref_norm
                    ),
                    None,
                )
                if match is not None:
                    chosen_abi = match
                    break
            if chosen_abi is not None:
                add_artifact(chosen_abi)
            else:
                if abis:
                    missing_abis.extend(abis)
                    missing_components.extend(f"abi:{module}:{a}" for a in abis)
                else:
                    missing_abis.append("unspecified")
                    missing_components.append(f"abi:{module}:unspecified")
                available_incompatible_abis.extend(
                    _normalize_abi(s["abi"]) for s in abi_splits if s["abi"] is not None
                )

        # Language splits
        lang_splits = [s for s in module_splits if s["role"] == "language"]
        if lang_splits and locales:
            compatible_lang_splits = [s for s in lang_splits if _sdk_compatible(s, sdk)]
            for requested in locales:
                req_norm = _normalize_locale(requested)
                req_base = _base_language(requested)
                exact = next(
                    (
                        s
                        for s in compatible_lang_splits
                        if s["language"] is not None
                        and _normalize_locale(s["language"]) == req_norm
                    ),
                    None,
                )
                chosen_lang = exact or next(
                    (
                        s
                        for s in compatible_lang_splits
                        if s["language"] is not None
                        and _base_language(s["language"]) == req_base
                    ),
                    None,
                )
                if chosen_lang is not None:
                    add_artifact(chosen_lang)
                else:
                    missing_locales.append(requested)
                    missing_components.append(f"locale:{module}:{requested}")

        # Density splits
        density_splits = [s for s in module_splits if s["role"] == "density"]
        if density_splits and device_density is not None:
            target_dpi = _parse_density_dpi(device_density)
            candidates: list[tuple[int, dict[str, Any]]] = []
            for split in density_splits:
                if not _sdk_compatible(split, sdk):
                    continue
                dpi = _parse_density_dpi(split["density"])
                if dpi is not None:
                    candidates.append((dpi, split))
            if target_dpi is None or not candidates:
                missing_densities.append(str(device_density))
                missing_components.append(f"density:{module}:{device_density}")
            else:
                exact_d = [c for c in candidates if c[0] == target_dpi]
                if exact_d:
                    exact_d.sort(key=lambda c: c[1]["id"])
                    add_artifact(exact_d[0][1])
                else:
                    higher = sorted(
                        [c for c in candidates if c[0] >= target_dpi],
                        key=lambda c: (c[0], c[1]["id"]),
                    )
                    chosen_d = (
                        higher[0]
                        if higher
                        else min(
                            candidates,
                            key=lambda c: (abs(c[0] - target_dpi), c[1]["id"]),
                        )
                    )
                    add_artifact(chosen_d[1])

    if missing_modules:
        return _failure_report(
            mode=mode,
            reason="missing_module",
            missing_modules=missing_modules,
            missing_abis=missing_abis,
            missing_locales=missing_locales,
            missing_densities=missing_densities,
            missing_components=missing_components,
            available_incompatible_abis=available_incompatible_abis,
        )
    if missing_abis:
        return _failure_report(
            mode=mode,
            reason="missing_abi_split",
            missing_abis=missing_abis,
            missing_locales=missing_locales,
            missing_densities=missing_densities,
            missing_components=missing_components,
            available_incompatible_abis=available_incompatible_abis,
        )
    if missing_locales:
        return _failure_report(
            mode=mode,
            reason="missing_language_split",
            missing_locales=missing_locales,
            missing_densities=missing_densities,
            missing_components=missing_components,
        )
    if missing_densities:
        return _failure_report(
            mode=mode,
            reason="missing_density_split",
            missing_densities=missing_densities,
            missing_components=missing_components,
        )

    compressed_total = sum(s["compressed_bytes"] for s in selected_order)
    installed_total = sum(s["installed_bytes"] for s in selected_order)
    total_mib = _mib_from_bytes(compressed_total)
    parity = _compute_bundletool_parity(expected_files, selected_order)
    ok = parity["matches"] is not False

    return {
        "schema": SCHEMA_VERSION,
        "mode": mode,
        "outcome": "passed" if ok else "failed",
        "executable_plan": ok,
        "reason": None if ok else "bundletool_parity_mismatch",
        "selected": [s["id"] for s in selected_order] if ok else [],
        "selected_artifacts": selected_order if ok else [],
        "total_mib": total_mib if ok else 0,
        "totals": {
            "compressed_bytes": compressed_total,
            "installed_bytes": installed_total,
            "total_mib": total_mib,
            "artifact_count": len(selected_order),
        }
        if ok
        else _empty_totals(),
        "missing_modules": [],
        "missing_abis": [],
        "missing_locales": [],
        "missing_densities": [],
        "missing_components": [],
        "mismatches": [],
        "available_incompatible_abis": [],
        "unsupported_delivery_modes": [],
        "bundletool_parity": parity,
        "live_execution": "not_performed",
    }


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Plan the smallest valid split install purely in memory."""

    if not isinstance(request, dict):
        raise ValueError("split-plan request must be an object")
    unknown = set(request) - _TOP_LEVEL_KEYS
    if unknown:
        raise ValueError(
            f"split-plan request contains unknown keys: {', '.join(sorted(unknown))}"
        )
    _check_no_secrets(request)

    schema = request.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ValueError("split-plan request requires integer schema 1")

    has_given = "given" in request
    has_top_compact = any(key in request for key in _COMPACT_KEYS)
    has_rich = "device" in request or "archive" in request

    if has_given and (has_top_compact or has_rich):
        raise ValueError("split-plan request must not mix given with other forms")
    if has_top_compact and has_rich:
        raise ValueError("split-plan request must not mix compact keys with device/archive")

    if has_given:
        given = request["given"]
        if not isinstance(given, dict):
            raise ValueError("given must be an object")
        return _evaluate_compact(given)
    if has_top_compact:
        compact = {key: request[key] for key in _COMPACT_KEYS if key in request}
        return _evaluate_compact(compact)
    if has_rich:
        return _evaluate_rich(request)
    raise ValueError("split-plan request must provide given, compact fields, or device/archive")


def _check_no_symlink_ancestors(path: Path) -> None:
    current = Path(os.path.abspath(str(path))).parent
    while current != current.parent:
        if current.is_symlink():
            raise ValueError("path ancestor must not be a symlink")
        current = current.parent


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON value: {value}")


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_request(path: str | Path) -> dict[str, Any]:
    """Load a split-plan request JSON file safely (no symlinks, <= 1 MiB)."""

    source = Path(path)
    _check_no_symlink_ancestors(source)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(source, flags)
    except OSError as exc:
        raise ValueError(
            f"cannot open split-plan request without following symlinks: {source}"
        ) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("split-plan request must be a regular file")
        if st.st_size > _MAX_REQUEST_BYTES:
            raise ValueError("split-plan request exceeds 1 MiB size limit")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(_MAX_REQUEST_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > _MAX_REQUEST_BYTES:
        raise ValueError("split-plan request exceeds 1 MiB size limit")

    try:
        payload = json.loads(
            raw.decode("utf-8"),
            parse_constant=_reject_json_constant,
            object_pairs_hook=_reject_duplicate_json_keys,
        )
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"malformed JSON in split-plan request: {source}") from exc
    if not isinstance(payload, dict):
        raise ValueError("split-plan request JSON must be an object")
    return payload


def _classify_apk_member(member_path: str) -> dict[str, Any]:
    stem = PurePosixPath(member_path).stem
    lower_stem = stem.lower()
    if lower_stem == "universal":
        return {"id": stem, "module": "base", "role": "universal"}
    if "-" not in stem:
        return {"id": stem, "module": stem, "role": "master"}
    module, suffix = stem.split("-", 1)
    suffix_lower = suffix.lower()
    if suffix_lower == "master":
        return {"id": stem, "module": module, "role": "master"}
    if suffix_lower in _ABI_ALIASES:
        return {
            "id": stem,
            "module": module,
            "role": "abi",
            "abi": _ABI_ALIASES[suffix_lower],
        }
    if suffix_lower in _DENSITY_DPI:
        return {
            "id": stem,
            "module": module,
            "role": "density",
            "density": suffix_lower,
        }
    if _LOCALE_RE.fullmatch(suffix):
        return {
            "id": stem,
            "module": module,
            "role": "language",
            "language": suffix.replace("_", "-"),
        }
    return {"id": stem, "module": module, "role": "master"}


def load_apks_inventory(apks_path: str | Path) -> dict[str, Any]:
    """Read bounded split inventory metadata from a local ``.apks`` ZIP archive."""

    source = Path(apks_path)
    _check_no_symlink_ancestors(source)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(source, flags)
    except OSError as exc:
        raise ValueError(
            f"cannot open .apks archive without following symlinks: {source}"
        ) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(".apks archive must be a regular file")
        if st.st_size <= 0 or st.st_size > _MAX_APKS_BYTES:
            raise ValueError(".apks archive exceeds 16 MiB size limit")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            try:
                with zipfile.ZipFile(stream) as archive:
                    infos = archive.infolist()
                    if not infos or len(infos) > _MAX_APKS_ENTRIES:
                        raise ValueError("invalid .apks entry count")
                    seen_names: set[str] = set()
                    total_uncompressed = 0
                    for info in infos:
                        if info.filename in seen_names:
                            raise ValueError("duplicate .apks member")
                        seen_names.add(info.filename)
                        if info.is_dir() or not _is_safe_member_path(info.filename):
                            raise ValueError("unsafe .apks member path")
                        unix_mode = info.external_attr >> 16
                        if stat.S_ISLNK(unix_mode):
                            raise ValueError("symlinked .apks member not allowed")
                        if stat.S_IFMT(unix_mode) not in (0, stat.S_IFREG):
                            raise ValueError("non-regular .apks member not allowed")
                        if info.file_size < 0 or info.file_size > _MAX_APKS_MEMBER_BYTES:
                            raise ValueError(".apks member exceeds size limit")
                        total_uncompressed += info.file_size
                        if total_uncompressed > _MAX_APKS_UNCOMPRESSED_BYTES:
                            raise ValueError(".apks uncompressed size exceeds limit")
                        if (
                            info.file_size > _MAX_REQUEST_BYTES
                            and info.compress_size > 0
                            and info.file_size / info.compress_size > _MAX_COMPRESSION_RATIO
                        ):
                            raise ValueError(".apks member exceeds compression ratio limit")

                    metadata: dict[str, Any] = {}
                    for meta_name in ("toc.pb.json", "toc.json", "manifest.json"):
                        if meta_name in seen_names:
                            with archive.open(meta_name) as meta_stream:
                                raw_meta = meta_stream.read(_MAX_REQUEST_BYTES + 1)
                            if len(raw_meta) > _MAX_REQUEST_BYTES:
                                raise ValueError("metadata entry exceeds 1 MiB limit")
                            parsed_meta = json.loads(
                                raw_meta.decode("utf-8"),
                                parse_constant=_reject_json_constant,
                                object_pairs_hook=_reject_duplicate_json_keys,
                            )
                            if not isinstance(parsed_meta, dict):
                                raise ValueError(f"{meta_name} must be a JSON object")
                            _check_no_secrets(parsed_meta)
                            metadata = parsed_meta
                            break

                    splits: list[dict[str, Any]] = []
                    for info in sorted(infos, key=lambda item: item.filename):
                        if not info.filename.endswith(".apk"):
                            continue
                        if not (info.filename.startswith("splits/") or info.filename == "universal.apk"):
                            continue
                        classified = _classify_apk_member(info.filename)
                        entry: dict[str, Any] = {
                            **classified,
                            "path": info.filename,
                            "delivery_mode": "install_time",
                            "compressed_bytes": info.compress_size,
                            "installed_bytes": info.file_size,
                        }
                        if "package_name" in metadata:
                            entry["package_name"] = metadata["package_name"]
                        if "version_code" in metadata:
                            entry["version_code"] = metadata["version_code"]
                        splits.append(entry)
            except (zipfile.BadZipFile, RuntimeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"cannot read .apks ZIP inventory: {source}") from exc
    finally:
        os.close(fd)

    if not splits:
        raise ValueError(".apks archive contains no APK split members")
    mode = metadata.get("mode")
    if mode is None:
        mode = "universal" if any(s["role"] == "universal" for s in splits) else "split"
    inventory: dict[str, Any] = {
        "mode": mode,
        "splits": splits,
    }
    if "package_name" in metadata:
        inventory["package_name"] = metadata["package_name"]
    if "version_code" in metadata:
        inventory["version_code"] = metadata["version_code"]
    return inventory


def write_report_atomic(path: str | Path, report: dict[str, Any]) -> Path:
    """Write a split-plan report JSON atomically with mode 0o600."""

    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    target = Path(path)
    _check_no_symlink_ancestors(target)
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        raise ValueError("split-plan report output must not be a symlink")
    if target.exists() and target.is_dir():
        raise ValueError("split-plan report output must not be a directory")
    encoded = (
        json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")

    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=parent)
    temporary = Path(tmp_name)
    fd_open = True
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            fd_open = False
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        return target
    except BaseException:
        if fd_open:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise
