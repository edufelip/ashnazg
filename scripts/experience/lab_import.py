"""Offline cloud device matrix importer and local capability matcher (N05).

Zero import-time side effects. ``evaluate(request)`` is pure in-memory, never
mutates its input, never creates cloud jobs, and performs zero filesystem,
network, subprocess, or device I/O. Filesystem access lives exclusively in
``load_request`` and ``write_report_atomic``.
"""

from __future__ import annotations

import copy
import datetime
import itertools
import json
import math
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any

from .replay import contains_credential_literal

SCHEMA_VERSION = 1
DEFAULT_MAX_COMBINATIONS = 256
HARD_MAX_COMBINATIONS = 1024
_MAX_REQUEST_BYTES = 1024 * 1024
# Every expanded row repeats these, so they are bounded.
_MAX_NAME_CHARS = 256
_MAX_REQUIREMENT_CHARS = 4096

_TOP_LEVEL_KEYS = frozenset({
    "schema",
    "export_format_date",
    "max_combinations",
    "local_capabilities",
    "informational_fields",
    "entries",
    "given",
    "locales",
    "devices",
    "local_supported",
})

_COMPACT_KEYS = frozenset({"locales", "devices", "local_supported"})

_CAPABILITY_KEYS = frozenset({
    "supported_sdks",
    "supported_locales",
    "supported_orientations",
    "supported_test_types",
    "supported_device_classes",
    "supported_hardware_features",
    "supported_options",
})

_KNOWN_ENTRY_KEYS = frozenset({
    "id",
    "devices",
    "locales",
    "orientations",
    "sdks",
    "test_type",
    "requires_physical_device",
    "required_hardware",
    "required_options",
    "extra_fields",
})


def _folded(name: str) -> str:
    """Spell ``test_type``, ``testType`` and ``Test-Type`` the same way."""

    return re.sub(r"[\W_]", "", name.casefold())


# Requirement names that mean something is needed when they appear outside their own
# place in an entry: nested in vendor metadata, or spelled slightly differently.
_REQUIREMENT_NAMES = frozenset(
    _folded(name)
    for name in (_KNOWN_ENTRY_KEYS - {"id", "extra_fields"})
    | {
        "device",
        "hardware",
        "locale",
        "orientation",
        "physical_device",
        "real_device",
        "sdk",
        "test_types",
    }
)

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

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


def _check_no_secrets(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            key_str = str(key)
            key_text = key_str.casefold()
            if any(part in key_text for part in _SECRET_KEY_SUBSTRINGS):
                raise ValueError(f"credential-like key is not allowed: {key_str}")
            if _TOKEN_PREFIX_RE.search(key_str) is not None:
                raise ValueError("credential token prefix is not allowed in lab-import request")
            if contains_credential_literal(key_str):
                raise ValueError("credential literal is not allowed in lab-import request")
            _check_no_secrets(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_no_secrets(item)
    elif isinstance(value, str):
        if _TOKEN_PREFIX_RE.search(value) is not None:
            raise ValueError("credential token prefix is not allowed in lab-import request")
        if contains_credential_literal(value):
            raise ValueError("credential literal is not allowed in lab-import request")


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
    if len(value) > _MAX_NAME_CHARS:
        raise ValueError(f"{field} must be at most {_MAX_NAME_CHARS} characters")
    return value


def _str_list(value: Any, field: str, *, allow_empty: bool = False) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list of strings")
    if not allow_empty and not value:
        raise ValueError(f"{field} must be a non-empty list")
    return [_non_empty_str(item, f"{field}[{idx}]") for idx, item in enumerate(value)]


def _int_list(value: Any, field: str, *, allow_empty: bool = False) -> list[int]:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list of integers")
    if not allow_empty and not value:
        raise ValueError(f"{field} must be a non-empty list")
    return [_strict_int(item, f"{field}[{idx}]", minimum=1) for idx, item in enumerate(value)]


def _unique_axis(values: list[Any], field: str) -> list[Any]:
    """Reject repeated axis values, which would double-count expanded rows."""

    if len(set(values)) != len(values):
        raise ValueError(f"{field} must not contain duplicate values")
    return values


def _requires_nothing(value: Any) -> bool:
    # Zero is a value, and equals False, so identity matters here.
    return value is None or value is False or value in ("", [], {})


def _names_a_requirement(key: str) -> bool:
    folded = _folded(key)
    return (
        folded in _REQUIREMENT_NAMES
        or folded.startswith("require")
        or "physicaldevice" in folded
        or "realdevice" in folded
    )


def _untranslated_requirements(value: Any) -> set[str]:
    """Return requirement-like field names found at any depth of *value*."""

    if isinstance(value, dict):
        found = {
            key
            for key, item in value.items()
            if _names_a_requirement(key) and not _requires_nothing(item)
        }
        return found.union(*(_untranslated_requirements(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(_untranslated_requirements(item) for item in value))
    return set()


def _parse_informational_fields(request: dict[str, Any]) -> set[str]:
    """Return the entry fields the user declared to be labels or history, not requirements."""

    raw = request.get("informational_fields")
    names = [] if raw is None else _str_list(raw, "informational_fields", allow_empty=True)
    for name in names:
        # A blanket declaration for a real dimension would hide it in every entry.
        if _folded(name) in _REQUIREMENT_NAMES:
            raise ValueError(f"informational_fields cannot hold the requirement name {name}")
    return set(names)


def _parse_max_combinations(request: dict[str, Any]) -> int:
    if "max_combinations" not in request or request["max_combinations"] is None:
        return DEFAULT_MAX_COMBINATIONS
    max_comb = _strict_int(request["max_combinations"], "max_combinations", minimum=1)
    if max_comb > HARD_MAX_COMBINATIONS:
        raise ValueError(f"max_combinations must be <= {HARD_MAX_COMBINATIONS}")
    return max_comb


def _parse_export_date(request: dict[str, Any]) -> str | None:
    if "export_format_date" not in request or request["export_format_date"] is None:
        return None
    date_str = _non_empty_str(request["export_format_date"], "export_format_date")
    if _DATE_RE.fullmatch(date_str) is None:
        raise ValueError("export_format_date must match YYYY-MM-DD")
    try:
        datetime.date.fromisoformat(date_str)
    except ValueError as exc:
        raise ValueError("export_format_date is not a valid calendar date") from exc
    return date_str


def _evaluate_compact(
    compact: dict[str, Any],
    max_combinations: int,
    export_format_date: str | None,
) -> dict[str, Any]:
    unknown = set(compact) - _COMPACT_KEYS
    if unknown:
        raise ValueError(
            f"compact lab-import payload contains unknown keys: {', '.join(sorted(unknown))}"
        )
    missing = _COMPACT_KEYS - set(compact)
    if missing:
        raise ValueError(
            f"compact lab-import payload missing keys: {', '.join(sorted(missing))}"
        )
    locales = _unique_axis(_str_list(compact["locales"], "locales"), "locales")
    devices = _unique_axis(_str_list(compact["devices"], "devices"), "devices")
    planned = len(locales) * len(devices)
    if planned > max_combinations:
        raise ValueError(
            f"expanded matrix ({planned}) exceeds max_combinations ({max_combinations})"
        )
    local_supported = _strict_int(compact["local_supported"], "local_supported", minimum=0)
    if local_supported > planned:
        raise ValueError("local_supported cannot exceed planned matrix size")

    # The compact form gives a count, so single rows are known only when it is all or none.
    executable = {0: False, planned: True}.get(local_supported)
    classification = {
        True: "local_executable",
        False: "unsupported_locally",
        None: "not_attributed",
    }[executable]
    rows: list[dict[str, Any]] = []
    for idx, (locale, device) in enumerate(itertools.product(locales, devices), start=1):
        rows.append({
            "row_id": f"compact:{idx}",
            "entry_id": "compact",
            "device": device,
            "locale": locale,
            "orientation": None,
            "sdk": None,
            "test_type": None,
            "unspecified_dimensions": [
                "orientation",
                "sdk",
                "test_type",
                "requires_physical_device",
            ],
            "requires_physical_device": None,
            "required_hardware": [],
            "classification": classification,
            "status": "eligible" if executable else classification,
            "reason": {True: None, False: "local_capability_unmet", None: "only_a_count_was_supplied"}[
                executable
            ],
            "executable_locally": executable,
            "downgraded": False,
            "blocked_by_unknown_option": False,
            "unmet_requirements": ["local_capability_unavailable"] if executable is False else [],
        })

    unsupported_locally = planned - local_supported
    return {
        "schema": SCHEMA_VERSION,
        "mode": "compact",
        "export_format_date": export_format_date,
        "max_combinations": max_combinations,
        "outcome": "passed" if planned > 0 and unsupported_locally == 0 else "failed",
        "cloud_jobs_created": 0,
        "source_modified": False,
        "live_execution": "not_performed",
        "planned": planned,
        "local_executable": local_supported,
        "needs_hardware": 0,
        "untranslatable": 0,
        "unsupported_locally": unsupported_locally,
        "preserved_unknown_fields_present": False,
        "unspecified_dimensions_present": True,
        "entry_summaries": [
            {
                "id": "compact",
                "expanded_count": planned,
                "local_executable": local_supported,
                "needs_hardware": 0,
                "untranslatable": 0,
                "unsupported_locally": unsupported_locally,
                "required_options": {},
                "preserved_unknown_fields": {},
                "informational_fields": [],
            }
        ],
        "rows": rows,
    }


def _parse_capabilities(raw: Any) -> dict[str, set[Any]]:
    if not isinstance(raw, dict):
        raise ValueError("local_capabilities must be an object")
    unknown = set(raw) - _CAPABILITY_KEYS
    if unknown:
        raise ValueError(
            f"local_capabilities contains unknown keys: {', '.join(sorted(unknown))}"
        )
    return {
        "supported_sdks": set(_int_list(raw.get("supported_sdks", []), "local_capabilities.supported_sdks", allow_empty=True)),
        "supported_locales": set(_str_list(raw.get("supported_locales", []), "local_capabilities.supported_locales", allow_empty=True)),
        "supported_orientations": set(_str_list(raw.get("supported_orientations", []), "local_capabilities.supported_orientations", allow_empty=True)),
        "supported_test_types": set(_str_list(raw.get("supported_test_types", []), "local_capabilities.supported_test_types", allow_empty=True)),
        "supported_device_classes": set(_str_list(raw.get("supported_device_classes", []), "local_capabilities.supported_device_classes", allow_empty=True)),
        "supported_hardware_features": set(_str_list(raw.get("supported_hardware_features", []), "local_capabilities.supported_hardware_features", allow_empty=True)),
        "supported_options": set(_str_list(raw.get("supported_options", []), "local_capabilities.supported_options", allow_empty=True)),
    }


def _parse_entry(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"entries[{index}] must be an object")
    if "id" not in raw:
        raise ValueError(f"entries[{index}].id is required")
    entry_id = _non_empty_str(raw["id"], f"entries[{index}].id")
    if "devices" not in raw:
        raise ValueError(f"entries[{index}].devices is required")
    if "locales" not in raw:
        raise ValueError(f"entries[{index}].locales is required")

    devices = _unique_axis(
        _str_list(raw["devices"], f"entries[{index}].devices"), f"entries[{index}].devices"
    )
    locales = _unique_axis(
        _str_list(raw["locales"], f"entries[{index}].locales"), f"entries[{index}].locales"
    )

    orientations: list[str] | None = None
    if "orientations" in raw and raw["orientations"] is not None:
        orientations = _unique_axis(
            _str_list(raw["orientations"], f"entries[{index}].orientations"),
            f"entries[{index}].orientations",
        )

    sdks: list[int] | None = None
    if "sdks" in raw and raw["sdks"] is not None:
        sdks = _unique_axis(
            _int_list(raw["sdks"], f"entries[{index}].sdks"), f"entries[{index}].sdks"
        )

    test_type: str | None = None
    if "test_type" in raw and raw["test_type"] is not None:
        test_type = _non_empty_str(raw["test_type"], f"entries[{index}].test_type")

    requires_physical_device: bool | None = None
    if "requires_physical_device" in raw and raw["requires_physical_device"] is not None:
        requires_physical_device = _strict_bool(
            raw["requires_physical_device"], f"entries[{index}].requires_physical_device"
        )

    required_hardware: list[str] = []
    if "required_hardware" in raw and raw["required_hardware"] is not None:
        required_hardware = _str_list(
            raw["required_hardware"], f"entries[{index}].required_hardware", allow_empty=True
        )

    required_options: dict[str, Any] = {}
    if "required_options" in raw and raw["required_options"] is not None:
        if not isinstance(raw["required_options"], dict):
            raise ValueError(f"entries[{index}].required_options must be an object")
        for opt_key in raw["required_options"]:
            _non_empty_str(opt_key, f"entries[{index}].required_options key")
        required_options = copy.deepcopy(raw["required_options"])

    preserved: dict[str, Any] = {}
    if "extra_fields" in raw and raw["extra_fields"] is not None:
        if not isinstance(raw["extra_fields"], dict):
            raise ValueError(f"entries[{index}].extra_fields must be an object")
        misplaced = set(raw["extra_fields"]) & _KNOWN_ENTRY_KEYS
        if misplaced:
            raise ValueError(
                f"entries[{index}].extra_fields holds known fields: {', '.join(sorted(misplaced))}"
            )
        preserved.update(copy.deepcopy(raw["extra_fields"]))
    for key, value in raw.items():
        if key not in _KNOWN_ENTRY_KEYS:
            if key in preserved:
                raise ValueError(
                    f"entries[{index}].{key} is given both directly and in extra_fields"
                )
            preserved[key] = copy.deepcopy(value)

    return {
        "id": entry_id,
        "devices": devices,
        "locales": locales,
        "orientations": orientations,
        "sdks": sdks,
        "test_type": test_type,
        "requires_physical_device": requires_physical_device,
        "required_hardware": required_hardware,
        "required_options": required_options,
        "preserved_unknown_fields": preserved,
    }


def _evaluate_rich(
    request: dict[str, Any],
    max_combinations: int,
    export_format_date: str | None,
) -> dict[str, Any]:
    if "entries" not in request:
        raise ValueError("rich lab-import request requires entries")
    if export_format_date is None:
        raise ValueError("rich lab-import request requires export_format_date")
    if "local_capabilities" not in request:
        raise ValueError("rich lab-import request requires local_capabilities")

    caps = _parse_capabilities(request["local_capabilities"])
    informational_fields = _parse_informational_fields(request)
    raw_entries = request["entries"]
    if not isinstance(raw_entries, list) or not raw_entries:
        raise ValueError("entries must be a non-empty list")

    parsed_entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    total_planned = 0
    for idx, raw in enumerate(raw_entries):
        entry = _parse_entry(raw, idx)
        if entry["id"] in seen_ids:
            raise ValueError(f"duplicate entry id: {entry['id']}")
        seen_ids.add(entry["id"])
        orient_count = len(entry["orientations"]) if entry["orientations"] is not None else 1
        sdk_count = len(entry["sdks"]) if entry["sdks"] is not None else 1
        total_planned += len(entry["devices"]) * len(entry["locales"]) * orient_count * sdk_count
        if total_planned > max_combinations:
            raise ValueError(
                f"expanded matrix ({total_planned}) exceeds max_combinations ({max_combinations})"
            )
        parsed_entries.append(entry)

    rows: list[dict[str, Any]] = []
    entry_summaries: list[dict[str, Any]] = []
    total_local = 0
    total_hw = 0
    total_untranslatable = 0
    any_unspecified = False

    for entry in parsed_entries:
        entry_id = entry["id"]
        orient_iter = entry["orientations"] if entry["orientations"] is not None else [None]
        sdk_iter = entry["sdks"] if entry["sdks"] is not None else [None]
        options = entry["required_options"]
        preserved = entry["preserved_unknown_fields"]
        inspected = [
            {key: value for key, value in preserved.items() if key not in informational_fields},
            *(value for key, value in options.items() if key not in informational_fields),
        ]
        unknown_options = sorted(
            (set(options) - caps["supported_options"]) | _untranslated_requirements(inspected)
        )
        requirement_chars = sum(map(len, [*unknown_options, *entry["required_hardware"]]))
        if requirement_chars > _MAX_REQUIREMENT_CHARS:
            raise ValueError(
                f"entry {entry_id} names more than {_MAX_REQUIREMENT_CHARS} characters of requirements"
            )
        unspecified = [
            name
            for name, value in (
                ("orientation", entry["orientations"]),
                ("sdk", entry["sdks"]),
                ("test_type", entry["test_type"]),
                ("requires_physical_device", entry["requires_physical_device"]),
            )
            if value is None
        ]
        # Leaving a dimension open needs at least one value the lab can offer.
        unavailable = [
            f"{name}:unspecified"
            for name, capability in (
                ("orientation", "supported_orientations"),
                ("sdk", "supported_sdks"),
                ("test_type", "supported_test_types"),
            )
            if name in unspecified and not caps[capability]
        ]
        any_unspecified = any_unspecified or bool(unspecified)
        entry_local = 0
        entry_hw = 0
        entry_untranslatable = 0
        entry_expanded = 0

        for local_idx, (device, locale, orientation, sdk) in enumerate(
            itertools.product(entry["devices"], entry["locales"], orient_iter, sdk_iter),
            start=1,
        ):
            entry_expanded += 1
            unmet: list[str] = []
            blocked_by_unknown_option = False
            needs_hw = False

            for opt in unknown_options:
                unmet.append(f"unknown_option:{opt}")
                blocked_by_unknown_option = True

            if (
                entry["requires_physical_device"]
                and "physical_device" not in caps["supported_hardware_features"]
            ):
                unmet.append("physical_device_required")
                needs_hw = True

            for hw in sorted(set(entry["required_hardware"])):
                if hw not in caps["supported_hardware_features"]:
                    unmet.append(f"hardware:{hw}")
                    needs_hw = True

            if device not in caps["supported_device_classes"]:
                unmet.append(f"device_class:{device}")

            if locale not in caps["supported_locales"]:
                unmet.append(f"locale:{locale}")

            if orientation is not None and orientation not in caps["supported_orientations"]:
                unmet.append(f"orientation:{orientation}")

            if sdk is not None and sdk not in caps["supported_sdks"]:
                unmet.append(f"sdk:{sdk}")

            if entry["test_type"] is not None and entry["test_type"] not in caps["supported_test_types"]:
                unmet.append(f"test_type:{entry['test_type']}")

            unmet.extend(unavailable)

            if blocked_by_unknown_option:
                classification = "untranslatable"
                status = "blocked"
                reason: str | None = "unknown_required_option"
                executable_locally = False
                entry_untranslatable += 1
            elif needs_hw:
                classification = "needs_hardware"
                status = "needs_hardware"
                reason = "physical_requirement_unmet"
                executable_locally = False
                entry_hw += 1
            elif unmet:
                classification = "unsupported_locally"
                status = "unsupported_locally"
                reason = "local_capability_unmet"
                executable_locally = False
            else:
                classification = "local_executable"
                status = "eligible"
                reason = None
                executable_locally = True
                entry_local += 1

            rows.append({
                "row_id": f"{entry_id}:{local_idx}",
                "entry_id": entry_id,
                "device": device,
                "locale": locale,
                "orientation": orientation,
                "sdk": sdk,
                "test_type": entry["test_type"],
                "unspecified_dimensions": list(unspecified),
                "requires_physical_device": entry["requires_physical_device"],
                "required_hardware": list(entry["required_hardware"]),
                "classification": classification,
                "status": status,
                "reason": reason,
                "executable_locally": executable_locally,
                "downgraded": False,
                "blocked_by_unknown_option": blocked_by_unknown_option,
                "unmet_requirements": unmet,
            })

        total_local += entry_local
        total_hw += entry_hw
        total_untranslatable += entry_untranslatable
        entry_summaries.append({
            "id": entry_id,
            "expanded_count": entry_expanded,
            "local_executable": entry_local,
            "needs_hardware": entry_hw,
            "untranslatable": entry_untranslatable,
            "unsupported_locally": entry_expanded - entry_local,
            "required_options": copy.deepcopy(entry["required_options"]),
            "preserved_unknown_fields": copy.deepcopy(preserved),
            "informational_fields": sorted(informational_fields & (set(preserved) | set(options))),
        })

    planned = len(rows)
    unsupported_locally = planned - total_local
    return {
        "schema": SCHEMA_VERSION,
        "mode": "rich",
        "export_format_date": export_format_date,
        "max_combinations": max_combinations,
        "outcome": "passed" if planned > 0 and unsupported_locally == 0 else "failed",
        "cloud_jobs_created": 0,
        "source_modified": False,
        "live_execution": "not_performed",
        "planned": planned,
        "local_executable": total_local,
        "needs_hardware": total_hw,
        "untranslatable": total_untranslatable,
        "unsupported_locally": unsupported_locally,
        "preserved_unknown_fields_present": any(
            bool(item["preserved_unknown_fields"]) for item in entry_summaries
        ),
        "unspecified_dimensions_present": any_unspecified,
        "entry_summaries": entry_summaries,
        "rows": rows,
    }


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Import and classify a cloud device matrix purely in memory."""

    if not isinstance(request, dict):
        raise ValueError("lab-import request must be an object")
    unknown = set(request) - _TOP_LEVEL_KEYS
    if unknown:
        raise ValueError(
            f"lab-import request contains unknown keys: {', '.join(sorted(unknown))}"
        )
    _reject_non_finite(request)
    _check_no_secrets(request)

    schema = request.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ValueError("lab-import request requires integer schema 1")

    max_combinations = _parse_max_combinations(request)
    export_format_date = _parse_export_date(request)

    has_given = "given" in request
    has_compact_top = bool(set(request) & _COMPACT_KEYS)
    has_rich = bool(set(request) & {"local_capabilities", "entries", "informational_fields"})

    if sum((has_given, has_compact_top, has_rich)) > 1:
        raise ValueError("lab-import request cannot mix compact and rich matrix forms")

    if has_given:
        given = request["given"]
        if not isinstance(given, dict):
            raise ValueError("given must be an object")
        return _evaluate_compact(given, max_combinations, export_format_date)
    if has_compact_top:
        compact = {k: request[k] for k in _COMPACT_KEYS if k in request}
        return _evaluate_compact(compact, max_combinations, export_format_date)
    return _evaluate_rich(request, max_combinations, export_format_date)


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
    """Load a lab-import request JSON file safely (no symlinks, <= 1 MiB)."""

    source = Path(path)
    _check_no_symlink_ancestors(source)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(source, flags)
    except OSError as exc:
        raise ValueError(
            f"cannot open lab-import request without following symlinks: {source}"
        ) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("lab-import request must be a regular file")
        if st.st_size > _MAX_REQUEST_BYTES:
            raise ValueError("lab-import request exceeds 1 MiB size limit")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(_MAX_REQUEST_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > _MAX_REQUEST_BYTES:
        raise ValueError("lab-import request exceeds 1 MiB size limit")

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
        raise ValueError(f"malformed JSON in lab-import request: {source}") from exc
    if not isinstance(payload, dict):
        raise ValueError("lab-import request JSON must be an object")
    return payload


def write_report_atomic(path: str | Path, report: dict[str, Any]) -> Path:
    """Write a lab-import report JSON atomically with mode 0o600."""

    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    target = Path(path)
    _check_no_symlink_ancestors(target)
    if target.is_symlink():
        raise ValueError("lab-import report output must not be a symlink")
    if target.exists() and target.is_dir():
        raise ValueError("lab-import report output must not be a directory")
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
