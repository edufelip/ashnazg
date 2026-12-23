"""Run pinned lightweight Android engines in shadow with zero release-gate authority.

All host interactions stay behind ``LightweightShadowAdapter``. Importing this
module performs no filesystem, subprocess, or network work.
"""

from __future__ import annotations

from collections import Counter
import copy
import json
import math
import re
from typing import Any, Protocol

from .experience.contracts import SHA256_RE, identifier
from .experience.replay import contains_credential_literal

SCHEMA_VERSION = 1
MAX_TEXT_LEN = 256
MAX_EFFECT_ITEMS = 256
MAX_UNSUPPORTED_OPS = 256

_PACKAGE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+")

_REFERENCE_STATUSES = frozenset({"passed", "failed", "blocked", "inconclusive"})
_SHADOW_ASSERTION_STATUSES = frozenset({"passed", "failed", "blocked", "inconclusive", "unsupported"})

_REQUEST_KEYS = frozenset({
    "schema",
    "run_id",
    "allow_live_execution",
    "fixture",
    "reference",
    "engines",
})
_FIXTURE_KEYS = frozenset({
    "package",
    "apk_sha256",
    "trusted",
    "abi",
    "requires",
    "required_services",
    "splits",
})
_REFERENCE_KEYS = frozenset({
    "backend_id",
    "status",
    "launch_ms",
    "assertions",
    "semantics_sha256",
    "pixel_sha256",
    "recorded_effects",
})
_ENGINE_KEYS = frozenset({
    "engine_id",
    "engine_family",
    "pinned_version",
    "license",
    "license_approved",
    "host_supported",
    "config_digest",
    "supported_abis",
    "supported_capabilities",
    "supported_services",
    "supported_splits",
})
_PROBE_KEYS = frozenset({
    "engine_id",
    "available",
    "version",
    "host_supported",
    "license_approved",
    "reason",
})
_OBSERVATION_KEYS = frozenset({
    "launch_ms",
    "assertions",
    "semantics_sha256",
    "pixel_sha256",
    "pixel_diff_ratio",
    "recorded_effects",
    "unsupported_operations",
    "setup_cost_ms",
    "maintenance_cost_notes",
})


class LightweightShadowAdapter(Protocol):
    offline_only: bool

    def probe_engine(self, engine: dict[str, Any]) -> dict[str, Any]: ...
    def setup_clean_root(self, engine_id: str, run_id: str) -> dict[str, Any]: ...
    def run_shadow(
        self,
        root: dict[str, Any],
        engine: dict[str, Any],
        fixture: dict[str, Any],
        reference: dict[str, Any],
    ) -> dict[str, Any]: ...
    def cleanup_root(self, root: dict[str, Any]) -> bool: ...


def _reject_unknown_keys(obj: Any, allowed: frozenset[str], name: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError(f"{name} must be an object")
    extra = set(obj.keys()) - allowed
    if extra:
        raise ValueError(f"{name} contains unknown keys: {', '.join(sorted(str(k) for k in extra))}")
    return obj


def _safe_id(value: Any, name: str) -> str:
    safe = identifier(value)
    if contains_credential_literal(safe):
        raise ValueError(f"credential-like identifier in {name}")
    return safe


def _safe_package(value: Any, name: str) -> str:
    safe = _safe_id(value, name)
    if _PACKAGE_RE.fullmatch(safe) is None:
        raise ValueError(f"{name} must be a dotted package identifier")
    return safe


def _safe_text(value: Any, name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    if not allow_empty and not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    if len(value) > MAX_TEXT_LEN:
        raise ValueError(f"{name} exceeds maximum length {MAX_TEXT_LEN}")
    if contains_credential_literal(value):
        raise ValueError(f"credential-like value in {name}")
    return value


def _optional_safe_text(value: Any, name: str) -> str | None:
    if value is None:
        return None
    return _safe_text(value, name, allow_empty=True)


def _safe_sha256(value: Any, name: str) -> str:
    if not isinstance(value, str) or SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{name} must be 64 lowercase hexadecimal characters")
    return value


def _optional_sha256(value: Any, name: str) -> str | None:
    if value is None:
        return None
    return _safe_sha256(value, name)


def _strict_bool(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be boolean")
    return value


def _non_negative_number(value: Any, name: str) -> float | int:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a finite non-negative number")
    return value


def _optional_non_negative_number(value: Any, name: str) -> float | int | None:
    if value is None:
        return None
    return _non_negative_number(value, name)


def _optional_unit_ratio(value: Any, name: str) -> float | None:
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value) or not (0.0 <= float(value) <= 1.0):
        raise ValueError(f"{name} must be a finite number in [0.0, 1.0]")
    return float(value)


def _id_list(value: Any, name: str, *, default: list[str] | None = None) -> list[str]:
    if value is None and default is not None:
        return list(default)
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")
    items = [_safe_id(item, name) for item in value]
    return sorted(set(items))


def _canonical_json(value: Any, name: str) -> str:
    if contains_credential_literal(value):
        raise ValueError(f"credential-like value in {name}")
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be finite JSON-serializable data") from exc


def _validate_effect_item(item: Any, name: str) -> Any:
    if isinstance(item, str):
        return _safe_text(item, name)
    if isinstance(item, dict):
        encoded = _canonical_json(item, name)
        if len(encoded) > MAX_TEXT_LEN * 4:
            raise ValueError(f"{name} entry exceeds maximum size")
        return copy.deepcopy(item)
    raise ValueError(f"{name} entries must be bounded strings or objects")


def _effect_list(value: Any, name: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")
    if len(value) > MAX_EFFECT_ITEMS:
        raise ValueError(f"{name} exceeds maximum count {MAX_EFFECT_ITEMS}")
    validated = [_validate_effect_item(item, name) for item in value]
    return sorted(validated, key=lambda item: _canonical_json(item, name))


def _parse_fixture(raw: Any) -> dict[str, Any]:
    obj = _reject_unknown_keys(raw, _FIXTURE_KEYS, "fixture")
    for required in ("package", "apk_sha256", "trusted", "abi", "requires"):
        if required not in obj:
            raise ValueError(f"fixture missing required field: {required}")
    return {
        "package": _safe_package(obj["package"], "fixture.package"),
        "apk_sha256": _safe_sha256(obj["apk_sha256"], "fixture.apk_sha256"),
        "trusted": _strict_bool(obj["trusted"], "fixture.trusted"),
        "abi": _safe_id(obj["abi"], "fixture.abi"),
        "requires": _id_list(obj["requires"], "fixture.requires"),
        "required_services": _id_list(obj.get("required_services"), "fixture.required_services", default=[]),
        "splits": _id_list(obj.get("splits"), "fixture.splits", default=[]),
    }


def _parse_assertions(raw: Any, allowed: frozenset[str], name: str, *, require_non_empty: bool) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ValueError(f"{name} must be an object")
    if require_non_empty and not raw:
        raise ValueError(f"{name} must be non-empty")
    parsed: dict[str, str] = {}
    for key, value in raw.items():
        safe_key = _safe_id(key, f"{name} key")
        if not isinstance(value, str) or value not in allowed:
            raise ValueError(f"{name}[{safe_key}] has invalid status")
        parsed[safe_key] = value
    return {key: parsed[key] for key in sorted(parsed)}


def _parse_reference(raw: Any) -> dict[str, Any]:
    obj = _reject_unknown_keys(raw, _REFERENCE_KEYS, "reference")
    for required in ("backend_id", "status", "launch_ms", "assertions"):
        if required not in obj:
            raise ValueError(f"reference missing required field: {required}")
    status = obj["status"]
    if not isinstance(status, str) or status not in _REFERENCE_STATUSES:
        raise ValueError("reference.status is invalid")
    return {
        "backend_id": _safe_id(obj["backend_id"], "reference.backend_id"),
        "status": status,
        "launch_ms": _non_negative_number(obj["launch_ms"], "reference.launch_ms"),
        "assertions": _parse_assertions(
            obj["assertions"], _REFERENCE_STATUSES, "reference.assertions", require_non_empty=True
        ),
        "semantics_sha256": _optional_sha256(obj.get("semantics_sha256"), "reference.semantics_sha256"),
        "pixel_sha256": _optional_sha256(obj.get("pixel_sha256"), "reference.pixel_sha256"),
        "recorded_effects": _effect_list(obj.get("recorded_effects"), "reference.recorded_effects"),
    }


def _parse_engine(raw: Any, index: int) -> dict[str, Any]:
    name = f"engines[{index}]"
    obj = _reject_unknown_keys(raw, _ENGINE_KEYS, name)
    for required in (
        "engine_id",
        "engine_family",
        "pinned_version",
        "license",
        "license_approved",
        "host_supported",
        "config_digest",
        "supported_abis",
        "supported_capabilities",
    ):
        if required not in obj:
            raise ValueError(f"{name} missing required field: {required}")
    return {
        "engine_id": _safe_id(obj["engine_id"], f"{name}.engine_id"),
        "engine_family": _safe_id(obj["engine_family"], f"{name}.engine_family"),
        "pinned_version": _safe_text(obj["pinned_version"], f"{name}.pinned_version"),
        "license": _safe_text(obj["license"], f"{name}.license"),
        "license_approved": _strict_bool(obj["license_approved"], f"{name}.license_approved"),
        "host_supported": _strict_bool(obj["host_supported"], f"{name}.host_supported"),
        "config_digest": _safe_sha256(obj["config_digest"], f"{name}.config_digest"),
        "supported_abis": _id_list(obj["supported_abis"], f"{name}.supported_abis"),
        "supported_capabilities": _id_list(obj["supported_capabilities"], f"{name}.supported_capabilities"),
        "supported_services": _id_list(obj.get("supported_services"), f"{name}.supported_services", default=[]),
        "supported_splits": _id_list(obj.get("supported_splits"), f"{name}.supported_splits", default=["base"]),
    }


def _parse_request(request: Any) -> dict[str, Any]:
    obj = _reject_unknown_keys(request, _REQUEST_KEYS, "request")
    if type(obj.get("schema")) is not int or obj["schema"] != SCHEMA_VERSION:
        raise ValueError("request schema must be integer 1")
    run_id = _safe_id(obj.get("run_id"), "run_id")
    allow_live = _strict_bool(obj.get("allow_live_execution", False), "allow_live_execution")
    if "fixture" not in obj or "reference" not in obj or "engines" not in obj:
        raise ValueError("request requires fixture, reference, and engines")
    fixture = _parse_fixture(obj["fixture"])
    reference = _parse_reference(obj["reference"])
    raw_engines = obj["engines"]
    if not isinstance(raw_engines, list) or not raw_engines:
        raise ValueError("engines must be a non-empty list")
    engines = [_parse_engine(item, idx) for idx, item in enumerate(raw_engines)]
    seen_ids: set[str] = set()
    for eng in engines:
        if eng["engine_id"] in seen_ids:
            raise ValueError(f"duplicate engine_id: {eng['engine_id']}")
        seen_ids.add(eng["engine_id"])
    engines.sort(key=lambda item: item["engine_id"])
    return {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "allow_live_execution": allow_live,
        "fixture": fixture,
        "reference": reference,
        "engines": engines,
    }


def _validate_probe(raw: Any) -> dict[str, Any]:
    obj = _reject_unknown_keys(raw, _PROBE_KEYS, "probe")
    for required in ("engine_id", "available", "version", "host_supported", "license_approved", "reason"):
        if required not in obj:
            raise ValueError(f"probe missing required field: {required}")
    return {
        "engine_id": _safe_id(obj["engine_id"], "probe.engine_id"),
        "available": _strict_bool(obj["available"], "probe.available"),
        "version": _optional_safe_text(obj["version"], "probe.version"),
        "host_supported": _strict_bool(obj["host_supported"], "probe.host_supported"),
        "license_approved": _strict_bool(obj["license_approved"], "probe.license_approved"),
        "reason": _optional_safe_text(obj["reason"], "probe.reason"),
    }


def _validate_root(raw: Any, engine_id: str, run_id: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("root handle must be an object")
    _safe_id(raw.get("root_id"), "root.root_id")
    if raw.get("engine_id") != engine_id or raw.get("run_id") != run_id:
        raise ValueError("root handle does not match engine_id or run_id")
    return copy.deepcopy(raw)


def _validate_observation(raw: Any) -> dict[str, Any]:
    obj = _reject_unknown_keys(raw, _OBSERVATION_KEYS, "observation")
    for required in ("launch_ms", "assertions", "semantics_sha256", "pixel_sha256", "recorded_effects", "unsupported_operations"):
        if required not in obj:
            raise ValueError(f"observation missing required field: {required}")
    unsupported_raw = obj["unsupported_operations"]
    if not isinstance(unsupported_raw, list) or len(unsupported_raw) > MAX_UNSUPPORTED_OPS:
        raise ValueError("observation.unsupported_operations must be a bounded list")
    unsupported_ops = sorted({_safe_id(item, "observation.unsupported_operations") for item in unsupported_raw})
    return {
        "launch_ms": _non_negative_number(obj["launch_ms"], "observation.launch_ms"),
        "assertions": _parse_assertions(
            obj["assertions"], _SHADOW_ASSERTION_STATUSES, "observation.assertions", require_non_empty=False
        ),
        "semantics_sha256": _optional_sha256(obj["semantics_sha256"], "observation.semantics_sha256"),
        "pixel_sha256": _optional_sha256(obj["pixel_sha256"], "observation.pixel_sha256"),
        "pixel_diff_ratio": _optional_unit_ratio(obj.get("pixel_diff_ratio"), "observation.pixel_diff_ratio"),
        "recorded_effects": _effect_list(obj["recorded_effects"], "observation.recorded_effects"),
        "unsupported_operations": unsupported_ops,
        "setup_cost_ms": _optional_non_negative_number(obj.get("setup_cost_ms"), "observation.setup_cost_ms"),
        "maintenance_cost_notes": _optional_safe_text(
            obj.get("maintenance_cost_notes"), "observation.maintenance_cost_notes"
        ),
    }


def _missing_capabilities(fixture: dict[str, Any], engine: dict[str, Any]) -> list[str]:
    missing: set[str] = set()
    supported_caps = set(engine["supported_capabilities"])
    for cap in fixture["requires"]:
        if cap not in supported_caps:
            missing.add(cap)
    if fixture["abi"] not in set(engine["supported_abis"]):
        missing.add(f"abi:{fixture['abi']}")
    supported_services = set(engine["supported_services"])
    for svc in fixture["required_services"]:
        if svc not in supported_services:
            missing.add(f"service:{svc}")
    supported_splits = set(engine["supported_splits"])
    for split in fixture["splits"]:
        if split not in supported_splits:
            missing.add(f"split:{split}")
    return sorted(missing)


def _compare_observation(observation: dict[str, Any], reference: dict[str, Any]) -> dict[str, Any]:
    ref_assertions = reference["assertions"]
    shadow_assertions = observation["assertions"]

    false_passes: list[str] = []
    shadow_failures: list[str] = []
    missing_assertions: list[str] = []
    extra_assertions: list[str] = []
    unsupported_assertions: list[str] = []
    by_id: dict[str, dict[str, Any]] = {}

    all_ids = sorted(set(ref_assertions) | set(shadow_assertions))
    for assertion_id in all_ids:
        ref_status = ref_assertions.get(assertion_id)
        shadow_status = shadow_assertions.get(assertion_id)
        if ref_status is not None and shadow_status is None:
            missing_assertions.append(assertion_id)
        elif ref_status is None and shadow_status is not None:
            extra_assertions.append(assertion_id)
        if shadow_status == "unsupported":
            unsupported_assertions.append(assertion_id)
        if ref_status == "failed" and shadow_status == "passed":
            false_passes.append(assertion_id)
        if ref_status == "passed" and shadow_status == "failed":
            shadow_failures.append(assertion_id)
        by_id[assertion_id] = {
            "reference": ref_status,
            "shadow": shadow_status,
            "matched": ref_status == shadow_status,
        }

    assertions_matched = all(entry["matched"] for entry in by_id.values())

    ref_sem = reference.get("semantics_sha256")
    shadow_sem = observation["semantics_sha256"]
    if ref_sem is None:
        semantics_matched: bool | None = None
    elif shadow_sem is None:
        semantics_matched = False
    else:
        semantics_matched = ref_sem == shadow_sem

    ref_px = reference.get("pixel_sha256")
    shadow_px = observation["pixel_sha256"]
    diff_ratio = observation["pixel_diff_ratio"]
    if diff_ratio is not None and diff_ratio > 0.0:
        pixels_matched: bool | None = False
    elif ref_px is not None and shadow_px is None:
        pixels_matched = False
    elif ref_px is not None and shadow_px is not None:
        pixels_matched = ref_px == shadow_px
    else:
        pixels_matched = None

    ref_effects_map: dict[str, Any] = {}
    ref_counter: Counter[str] = Counter()
    for item in reference["recorded_effects"]:
        key = _canonical_json(item, "reference.recorded_effects")
        ref_effects_map.setdefault(key, item)
        ref_counter[key] += 1

    shadow_effects_map: dict[str, Any] = {}
    shadow_counter: Counter[str] = Counter()
    for item in observation["recorded_effects"]:
        key = _canonical_json(item, "observation.recorded_effects")
        shadow_effects_map.setdefault(key, item)
        shadow_counter[key] += 1

    shadow_diff = shadow_counter - ref_counter
    ref_diff = ref_counter - shadow_counter
    shadow_only = [
        copy.deepcopy(shadow_effects_map[k])
        for k in sorted(shadow_diff)
        for _ in range(shadow_diff[k])
    ]
    reference_only = [
        copy.deepcopy(ref_effects_map[k])
        for k in sorted(ref_diff)
        for _ in range(ref_diff[k])
    ]
    effects_matched = not shadow_only and not reference_only

    unsupported_ops = observation["unsupported_operations"]

    divergences: set[str] = set()
    if false_passes:
        divergences.add("false_pass")
    if (
        shadow_failures
        or missing_assertions
        or extra_assertions
        or unsupported_assertions
        or not assertions_matched
    ):
        divergences.add("assertion_mismatch")
    if semantics_matched is False:
        divergences.add("semantic_divergence")
    if pixels_matched is False:
        divergences.add("pixel_divergence")
    if not effects_matched:
        divergences.add("effect_divergence")
    if unsupported_ops:
        divergences.add("unsupported_operation")

    sorted_divergences = sorted(divergences)
    status = "diverged" if sorted_divergences else "matched"

    return {
        "status": status,
        "divergences": sorted_divergences,
        "launch": {
            "shadow_ms": observation["launch_ms"],
            "reference_ms": reference["launch_ms"],
            "delta_ms": round(float(observation["launch_ms"]) - float(reference["launch_ms"]), 3),
        },
        "assertions": {
            "matched": assertions_matched,
            "false_passes": false_passes,
            "shadow_failures": shadow_failures,
            "missing_assertions": missing_assertions,
            "extra_assertions": extra_assertions,
            "unsupported_assertions": unsupported_assertions,
            "by_id": by_id,
        },
        "semantics": {
            "matched": semantics_matched,
            "shadow_sha256": shadow_sem,
            "reference_sha256": ref_sem,
        },
        "pixels": {
            "matched": pixels_matched,
            "shadow_sha256": shadow_px,
            "reference_sha256": ref_px,
            "diff_ratio": diff_ratio,
        },
        "effects": {
            "matched": effects_matched,
            "shadow_only": shadow_only,
            "reference_only": reference_only,
        },
        "unsupported_operations": unsupported_ops,
        "costs": {
            "setup_cost_ms": observation["setup_cost_ms"],
            "maintenance_cost_notes": observation["maintenance_cost_notes"],
        },
    }


def _base_row(engine: dict[str, Any]) -> dict[str, Any]:
    return {
        "engine_id": engine["engine_id"],
        "engine_family": engine["engine_family"],
        "pinned_version": engine["pinned_version"],
        "config_digest": engine["config_digest"],
        "status": "blocked",
        "reason": None,
        "executed": False,
        "missing": [],
        "cleanup_verified": None,
        "shadow_only": True,
        "release_gate_authority": False,
        "excluded_from_release_gates": True,
    }


def _evaluate_engine(
    engine: dict[str, Any],
    fixture: dict[str, Any],
    reference: dict[str, Any],
    run_id: str,
    adapter: LightweightShadowAdapter,
) -> dict[str, Any]:
    row = _base_row(engine)
    engine_id = engine["engine_id"]

    # 1. Descriptor gates before probe or setup.
    if engine["host_supported"] is not True:
        row["status"] = "blocked"
        row["reason"] = "host_unsupported"
        return row
    if engine["license_approved"] is not True:
        row["status"] = "blocked"
        row["reason"] = "license_unapproved"
        return row

    # 2. Capability preclassification before setup or execution.
    missing = _missing_capabilities(fixture, engine)
    if missing:
        row["status"] = "unsupported"
        row["reason"] = "unsupported_capability_gap"
        row["missing"] = missing
        return row

    # 3. Distinct engine probe.
    try:
        raw_probe = adapter.probe_engine(copy.deepcopy(engine))
    except Exception:
        row["status"] = "inconclusive"
        row["reason"] = "adapter_error"
        return row

    try:
        probe = _validate_probe(raw_probe)
    except ValueError:
        row["status"] = "inconclusive"
        row["reason"] = "invalid_probe"
        return row

    if probe["engine_id"] != engine_id:
        row["status"] = "blocked"
        row["reason"] = "probe_engine_mismatch"
        return row
    if probe["host_supported"] is False or probe["available"] is False:
        row["status"] = "blocked"
        row["reason"] = "host_unsupported"
        return row
    if probe["license_approved"] is False:
        row["status"] = "blocked"
        row["reason"] = "license_unapproved"
        return row
    if probe["version"] != engine["pinned_version"]:
        row["status"] = "blocked"
        row["reason"] = "version_probe_mismatch"
        return row

    # 4. Private clean root + shadow run + guaranteed cleanup.
    acquired_root: dict[str, Any] | None = None
    try:
        try:
            raw_root = adapter.setup_clean_root(engine_id, run_id)
        except Exception:
            row["status"] = "inconclusive"
            row["reason"] = "adapter_error"
            return row

        try:
            acquired_root = _validate_root(raw_root, engine_id, run_id)
        except ValueError:
            row["status"] = "inconclusive"
            row["reason"] = "invalid_root_handle"
            return row

        row["executed"] = True
        try:
            raw_observation = adapter.run_shadow(
                copy.deepcopy(acquired_root),
                copy.deepcopy(engine),
                copy.deepcopy(fixture),
                copy.deepcopy(reference),
            )
            observation = _validate_observation(raw_observation)
        except Exception:
            row["status"] = "inconclusive"
            row["reason"] = "adapter_error"
            return row

        comparison = _compare_observation(observation, reference)
        row.update(comparison)
        row["reason"] = None
        return row
    finally:
        if acquired_root is not None:
            try:
                cleaned = adapter.cleanup_root(copy.deepcopy(acquired_root))
                row["cleanup_verified"] = cleaned is True
            except Exception:
                row["cleanup_verified"] = False
            if row["cleanup_verified"] is not True:
                row["cleanup_error"] = "cleanup_failed"


def _build_decision_summary(
    rows: list[dict[str, Any]],
    *,
    live: bool,
    untrusted: bool,
) -> dict[str, Any]:
    measured_limits: set[str] = set()
    missing_evidence: set[str] = set()
    stop_signal = untrusted

    if not live:
        missing_evidence.add("live_host_verification_not_performed")

    for row in rows:
        engine_id = row["engine_id"]
        if row["status"] == "unsupported":
            for gap in row["missing"]:
                measured_limits.add(f"{engine_id}:missing:{gap}")
        elif row["status"] == "blocked":
            if row.get("reason"):
                measured_limits.add(f"{engine_id}:blocked:{row['reason']}")
        elif row["status"] == "diverged":
            for div in row.get("divergences", []):
                measured_limits.add(f"{engine_id}:divergence:{div}")
                if div in {"false_pass", "semantic_divergence", "effect_divergence"}:
                    stop_signal = True
            for op in row.get("unsupported_operations", []):
                measured_limits.add(f"{engine_id}:unsupported_op:{op}")
        elif row["status"] == "inconclusive":
            if row.get("reason"):
                missing_evidence.add(f"{engine_id}:{row['reason']}")
        if row.get("cleanup_verified") is False:
            stop_signal = True
            missing_evidence.add(f"{engine_id}:cleanup_failed")

    if rows and all(row["status"] in {"blocked", "unsupported"} for row in rows):
        stop_signal = True

    return {
        "recommendation": "stop" if stop_signal else "defer",
        "opt_in_only": True,
        "excluded_from_release_gates": True,
        "measured_limits": sorted(measured_limits),
        "missing_evidence": sorted(missing_evidence),
    }


def run(
    request: dict[str, Any],
    adapter: LightweightShadowAdapter,
    *,
    live: bool = False,
) -> dict[str, Any]:
    """Run pinned lightweight engines in shadow and compare against a reference."""

    if type(live) is not bool:
        raise ValueError("live must be boolean")
    if live is False and getattr(adapter, "offline_only", False) is not True:
        raise ValueError("live adapter rejected when live=False")
    if live is True and getattr(adapter, "offline_only", False) is True:
        raise ValueError("offline adapter rejected when live=True")

    spec = _parse_request(request)
    if live is True and spec["allow_live_execution"] is not True:
        raise ValueError("live execution requires allow_live_execution=True")

    fixture = spec["fixture"]
    reference = spec["reference"]
    run_id = spec["run_id"]
    engines = spec["engines"]

    if fixture["trusted"] is not True:
        rows: list[dict[str, Any]] = []
        for engine in engines:
            row = _base_row(engine)
            row["status"] = "blocked"
            row["reason"] = "untrusted_apk_refused"
            rows.append(row)
        return {
            "schema": SCHEMA_VERSION,
            "run_id": run_id,
            "live_execution": "not_performed",
            "execution_mode": "live_adapter" if live else "synthetic_adapter",
            "shadow_only": True,
            "release_gate_authority": False,
            "excluded_from_release_gates": True,
            "fixture": {
                "package": fixture["package"],
                "apk_sha256": fixture["apk_sha256"],
                "abi": fixture["abi"],
                "trusted": fixture["trusted"],
            },
            "reference": {
                "backend_id": reference["backend_id"],
                "status": reference["status"],
                "launch_ms": reference["launch_ms"],
            },
            "engines": rows,
            "decision_summary": _build_decision_summary(rows, live=False, untrusted=True),
            "outcome": "blocked",
            "reason": "untrusted_apk_refused",
        }

    rows = [_evaluate_engine(engine, fixture, reference, run_id, adapter) for engine in engines]

    cleanup_failed = any(row.get("cleanup_verified") is False for row in rows)
    has_inconclusive = any(row["status"] == "inconclusive" for row in rows)
    all_blocked = bool(rows) and all(row["status"] == "blocked" for row in rows)

    if all_blocked:
        outcome = "blocked"
        reason: str | None = "all_engines_blocked"
    elif cleanup_failed:
        outcome = "inconclusive"
        reason = "cleanup_failed"
    elif has_inconclusive:
        outcome = "inconclusive"
        reason = "adapter_error"
    else:
        outcome = "passed"
        reason = None

    live_performed = live and any(row["executed"] for row in rows)
    return {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "live_execution": "performed" if live_performed else "not_performed",
        "execution_mode": "live_adapter" if live else "synthetic_adapter",
        "shadow_only": True,
        "release_gate_authority": False,
        "excluded_from_release_gates": True,
        "fixture": {
            "package": fixture["package"],
            "apk_sha256": fixture["apk_sha256"],
            "abi": fixture["abi"],
            "trusted": fixture["trusted"],
        },
        "reference": {
            "backend_id": reference["backend_id"],
            "status": reference["status"],
            "launch_ms": reference["launch_ms"],
        },
        "engines": rows,
        "decision_summary": _build_decision_summary(rows, live=live_performed, untrusted=False),
        "outcome": outcome,
        "reason": reason,
    }
