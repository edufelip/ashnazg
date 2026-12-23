"""Evaluate per-claim backend qualification, expiration, and suspension (M01).

Pure in-memory evaluation via :func:`evaluate`. Optional persistence helpers
(:func:`load_registry`, :func:`write_registry`) live separately so decisions
never touch the filesystem, network, or devices.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..compare_journeys import decide
from ..suite_io import decode, read
from .contracts import SAFE_ID_RE, SHA256_RE, is_relative_path, write_json_atomic
from .replay import contains_credential_literal

SCHEMA_VERSION = 1
REGISTRY_VERSION = 1

_CLAIM_STATUSES = frozenset({"passed", "failed", "blocked", "inconclusive", "unsupported"})

_REQUEST_ROOT_KEYS = frozenset({"schema", "registry", "requests", "current_runtimes"})
_REQUEST_ROOT_REQUIRED = frozenset({"schema", "registry", "requests"})

_REGISTRY_KEYS = frozenset({"registry_version", "entries"})

_ENTRY_REQUIRED_KEYS = frozenset({
    "entry_id",
    "claim_id",
    "app_id",
    "build_fingerprint",
    "backend_id",
    "runtime_version",
    "device_class",
    "observation_method",
    "candidate_status",
    "reference_status",
    "matched",
    "receipts",
    "reset_complete",
})
_ENTRY_OPTIONAL_KEYS = frozenset({"dependencies", "comparison_id"})
_ENTRY_KEYS = _ENTRY_REQUIRED_KEYS | _ENTRY_OPTIONAL_KEYS

_RECEIPT_KEYS = frozenset({"path", "sha256"})

_ROUTE_REQUEST_REQUIRED = frozenset({
    "claim_id",
    "app_id",
    "build_fingerprint",
    "required_observation_method",
})
_ROUTE_REQUEST_OPTIONAL = frozenset({
    "target_backend_id",
    "target_runtime_version",
    "target_device_class",
    "current_dependencies",
    "current_runtimes",
    "fallback_device_class",
})
_ROUTE_REQUEST_KEYS = _ROUTE_REQUEST_REQUIRED | _ROUTE_REQUEST_OPTIONAL


@dataclass(frozen=True)
class _Receipt:
    path: str
    sha256: str


@dataclass(frozen=True)
class _Entry:
    entry_id: str
    claim_id: str
    app_id: str
    build_fingerprint: str
    backend_id: str
    runtime_version: str
    device_class: str
    observation_method: str
    dependencies: tuple[tuple[str, str], ...]
    candidate_status: str
    reference_status: str
    matched: bool
    comparison_id: str | None
    receipts: tuple[_Receipt, ...]
    reset_complete: bool


@dataclass(frozen=True)
class _RouteRequest:
    claim_id: str
    app_id: str
    build_fingerprint: str
    target_backend_id: str | None
    target_runtime_version: str | None
    target_device_class: str | None
    required_observation_method: str
    current_dependencies: dict[str, str]
    current_runtimes: dict[str, str]
    fallback_device_class: str | None


@dataclass(frozen=True)
class _RouteEval:
    backend_id: str
    status: str  # "qualified" | "missing" | "expired" | "suspended" | "ineligible"
    expiration_reasons: tuple[str, ...]
    suspension_reasons: tuple[str, ...]
    ineligible_reasons: tuple[str, ...]
    qualified_device_classes: tuple[str, ...]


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


def _safe_string_map(value: Any, name: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object mapping strings to strings")
    result: dict[str, str] = {}
    for raw_key, raw_val in value.items():
        key = _safe_id(raw_key, f"{name} key")
        val = _safe_id(raw_val, f"{name}[{key}]")
        result[key] = val
    return result


def _parse_receipts(raw: Any, entry_id: str) -> tuple[_Receipt, ...]:
    if not isinstance(raw, list):
        raise ValueError(f"receipts for entry {entry_id} must be a list")
    parsed: list[_Receipt] = []
    for item in raw:
        if not isinstance(item, dict) or item.keys() - _RECEIPT_KEYS or not _RECEIPT_KEYS <= item.keys():
            raise ValueError(f"invalid receipt object in entry {entry_id}")
        path = item["path"]
        if not is_relative_path(path):
            raise ValueError(f"receipt path in entry {entry_id} must be a safe relative path")
        if contains_credential_literal(path):
            raise ValueError(f"credential-like literal in receipt path for entry {entry_id}")
        digest = item["sha256"]
        if not isinstance(digest, str) or SHA256_RE.fullmatch(digest) is None:
            raise ValueError(f"receipt sha256 in entry {entry_id} must be 64 lowercase hex characters")
        parsed.append(_Receipt(path=path, sha256=digest))
    return tuple(parsed)


def _parse_registry(raw: Any) -> tuple[_Entry, ...]:
    if not isinstance(raw, dict) or raw.keys() - _REGISTRY_KEYS or not _REGISTRY_KEYS <= raw.keys():
        raise ValueError("registry must contain exactly registry_version and entries")
    version = _strict_int(raw["registry_version"], "registry.registry_version")
    if version != REGISTRY_VERSION:
        raise ValueError(f"unsupported registry_version: {version}")
    raw_entries = raw["entries"]
    if not isinstance(raw_entries, list):
        raise ValueError("registry.entries must be a list")

    entries: list[_Entry] = []
    seen_ids: set[str] = set()
    for item in raw_entries:
        if not isinstance(item, dict) or item.keys() - _ENTRY_KEYS:
            raise ValueError("invalid entry object in registry.entries")
        missing = _ENTRY_REQUIRED_KEYS - item.keys()
        if missing:
            raise ValueError(f"registry entry missing required keys: {', '.join(sorted(missing))}")
        entry_id = _safe_id(item["entry_id"], "entry.entry_id")
        if entry_id in seen_ids:
            raise ValueError(f"duplicate entry_id in registry: {entry_id}")
        seen_ids.add(entry_id)

        candidate_status = item["candidate_status"]
        if not isinstance(candidate_status, str) or candidate_status not in _CLAIM_STATUSES:
            raise ValueError(f"invalid candidate_status in entry {entry_id}: {candidate_status}")
        reference_status = item["reference_status"]
        if not isinstance(reference_status, str) or reference_status not in _CLAIM_STATUSES:
            raise ValueError(f"invalid reference_status in entry {entry_id}: {reference_status}")

        deps: dict[str, str] = {}
        if "dependencies" in item and item["dependencies"] is not None:
            deps = _safe_string_map(item["dependencies"], f"entry[{entry_id}].dependencies")

        comparison_id: str | None = None
        if "comparison_id" in item and item["comparison_id"] is not None:
            comparison_id = _safe_id(item["comparison_id"], f"entry[{entry_id}].comparison_id")

        entries.append(
            _Entry(
                entry_id=entry_id,
                claim_id=_safe_id(item["claim_id"], f"entry[{entry_id}].claim_id"),
                app_id=_safe_id(item["app_id"], f"entry[{entry_id}].app_id"),
                build_fingerprint=_safe_id(
                    item["build_fingerprint"], f"entry[{entry_id}].build_fingerprint"
                ),
                backend_id=_safe_id(item["backend_id"], f"entry[{entry_id}].backend_id"),
                runtime_version=_safe_id(
                    item["runtime_version"], f"entry[{entry_id}].runtime_version"
                ),
                device_class=_safe_id(item["device_class"], f"entry[{entry_id}].device_class"),
                observation_method=_safe_id(
                    item["observation_method"], f"entry[{entry_id}].observation_method"
                ),
                dependencies=tuple(sorted(deps.items())),
                candidate_status=candidate_status,
                reference_status=reference_status,
                matched=_strict_bool(item["matched"], f"entry[{entry_id}].matched"),
                comparison_id=comparison_id,
                receipts=_parse_receipts(item["receipts"], entry_id),
                reset_complete=_strict_bool(
                    item["reset_complete"], f"entry[{entry_id}].reset_complete"
                ),
            )
        )
    return tuple(entries)


def _parse_requests(raw: Any, top_runtimes: dict[str, str]) -> tuple[_RouteRequest, ...]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("requests must be a non-empty list")

    parsed: list[_RouteRequest] = []
    seen_keys: set[tuple[str, str, str | None]] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, dict) or item.keys() - _ROUTE_REQUEST_KEYS:
            raise ValueError(f"invalid request object at index {idx}")
        missing = _ROUTE_REQUEST_REQUIRED - item.keys()
        if missing:
            raise ValueError(
                f"request at index {idx} missing required keys: {', '.join(sorted(missing))}"
            )
        claim_id = _safe_id(item["claim_id"], f"requests[{idx}].claim_id")
        app_id = _safe_id(item["app_id"], f"requests[{idx}].app_id")
        build_fingerprint = _safe_id(
            item["build_fingerprint"], f"requests[{idx}].build_fingerprint"
        )
        required_observation_method = _safe_id(
            item["required_observation_method"],
            f"requests[{idx}].required_observation_method",
        )

        target_backend_id: str | None = None
        if "target_backend_id" in item and item["target_backend_id"] is not None:
            target_backend_id = _safe_id(
                item["target_backend_id"], f"requests[{idx}].target_backend_id"
            )

        target_runtime_version: str | None = None
        if "target_runtime_version" in item and item["target_runtime_version"] is not None:
            target_runtime_version = _safe_id(
                item["target_runtime_version"], f"requests[{idx}].target_runtime_version"
            )

        target_device_class: str | None = None
        if "target_device_class" in item and item["target_device_class"] is not None:
            target_device_class = _safe_id(
                item["target_device_class"], f"requests[{idx}].target_device_class"
            )

        fallback_device_class: str | None = None
        if "fallback_device_class" in item and item["fallback_device_class"] is not None:
            fallback_device_class = _safe_id(
                item["fallback_device_class"], f"requests[{idx}].fallback_device_class"
            )

        current_dependencies: dict[str, str] = {}
        if "current_dependencies" in item and item["current_dependencies"] is not None:
            current_dependencies = _safe_string_map(
                item["current_dependencies"], f"requests[{idx}].current_dependencies"
            )

        req_runtimes = dict(top_runtimes)
        if "current_runtimes" in item and item["current_runtimes"] is not None:
            req_runtimes.update(
                _safe_string_map(item["current_runtimes"], f"requests[{idx}].current_runtimes")
            )

        if target_backend_id is not None:
            if target_runtime_version is None:
                target_runtime_version = req_runtimes.get(target_backend_id)
            if target_runtime_version is None:
                raise ValueError(
                    f"requests[{idx}] with target_backend_id '{target_backend_id}' "
                    "requires target_runtime_version or current_runtimes entry"
                )
            req_runtimes[target_backend_id] = target_runtime_version

        unique_key = (claim_id, app_id, target_backend_id)
        if unique_key in seen_keys:
            raise ValueError(f"duplicate request for {unique_key}")
        seen_keys.add(unique_key)

        parsed.append(
            _RouteRequest(
                claim_id=claim_id,
                app_id=app_id,
                build_fingerprint=build_fingerprint,
                target_backend_id=target_backend_id,
                target_runtime_version=target_runtime_version,
                target_device_class=target_device_class,
                required_observation_method=required_observation_method,
                current_dependencies=current_dependencies,
                current_runtimes=req_runtimes,
                fallback_device_class=fallback_device_class,
            )
        )
    return tuple(parsed)


def _dimension_mismatches(
    entry: _Entry,
    req: _RouteRequest,
    expected_runtime: str | None,
) -> list[str]:
    reasons: list[str] = []
    if entry.build_fingerprint != req.build_fingerprint:
        reasons.append("build_fingerprint_changed")
    if expected_runtime is None:
        reasons.append("missing_current_runtime")
    elif entry.runtime_version != expected_runtime:
        reasons.append("runtime_version_changed")
    if req.target_device_class is not None and entry.device_class != req.target_device_class:
        reasons.append("device_class_mismatch")
    if entry.observation_method != req.required_observation_method:
        reasons.append("observation_method_mismatch")
    for dep_name, dep_ver in entry.dependencies:
        if req.current_dependencies.get(dep_name) != dep_ver:
            reasons.append(f"dependency_changed:{dep_name}")
    return reasons


def _eval_device_class_group(
    device_class: str,
    group_entries: list[_Entry],
    req: _RouteRequest,
    expected_runtime: str | None,
) -> tuple[str, set[str], set[str], set[str]]:
    """Evaluate a single (claim_id, app_id, backend_id, device_class) route."""

    if expected_runtime is None:
        return "ineligible", set(), set(), {"missing_current_runtime"}

    suspension_reasons: set[str] = set()
    for entry in group_entries:
        if (
            entry.build_fingerprint != req.build_fingerprint
            or entry.runtime_version != expected_runtime
        ):
            continue
        if entry.reset_complete is False:
            suspension_reasons.add("incomplete_reset")
        if (
            entry.observation_method == req.required_observation_method
            and all(req.current_dependencies.get(k) == v for k, v in entry.dependencies)
        ):
            decision = decide(entry.candidate_status, entry.reference_status, entry.matched)
            if decision == "suspend":
                suspension_reasons.add("contradictory_reference_false_pass")
    if suspension_reasons:
        return "suspended", set(), suspension_reasons, set()

    has_qualified = False
    expiration_reasons: set[str] = set()
    ineligible_reasons: set[str] = set()
    has_expired_candidate = False

    for entry in group_entries:
        decision = decide(entry.candidate_status, entry.reference_status, entry.matched)
        mismatches = _dimension_mismatches(entry, req, expected_runtime)
        if decision == "candidate":
            if not mismatches and entry.comparison_id is not None and entry.receipts:
                has_qualified = True
            elif mismatches and entry.comparison_id is not None and entry.receipts:
                has_expired_candidate = True
                expiration_reasons.update(mismatches)
            else:
                if entry.comparison_id is None:
                    ineligible_reasons.add("missing_comparison_id")
                if not entry.receipts:
                    ineligible_reasons.add("missing_receipts")
        else:
            ineligible_reasons.add(f"comparison_{decision}")

    if has_qualified:
        return "qualified", set(), set(), set()
    if has_expired_candidate:
        return "expired", expiration_reasons, set(), set()
    return "ineligible", set(), set(), ineligible_reasons


def _eval_backend(
    backend_id: str,
    entries: tuple[_Entry, ...],
    req: _RouteRequest,
) -> _RouteEval:
    matching = [
        entry
        for entry in entries
        if entry.claim_id == req.claim_id
        and entry.app_id == req.app_id
        and entry.backend_id == backend_id
    ]
    if not matching:
        return _RouteEval(
            backend_id=backend_id,
            status="missing",
            expiration_reasons=(),
            suspension_reasons=(),
            ineligible_reasons=("missing_claim",),
            qualified_device_classes=(),
        )

    expected_runtime = req.current_runtimes.get(backend_id)
    if expected_runtime is None:
        return _RouteEval(
            backend_id=backend_id,
            status="ineligible",
            expiration_reasons=(),
            suspension_reasons=(),
            ineligible_reasons=("missing_current_runtime",),
            qualified_device_classes=(),
        )
    by_device_class: dict[str, list[_Entry]] = {}
    for entry in matching:
        by_device_class.setdefault(entry.device_class, []).append(entry)

    if req.target_device_class is not None:
        if req.target_device_class not in by_device_class:
            # Entries exist on this backend, but only for other device classes.
            any_candidate = any(
                decide(e.candidate_status, e.reference_status, e.matched) == "candidate"
                and e.comparison_id is not None
                and bool(e.receipts)
                for e in matching
            )
            if any_candidate:
                return _RouteEval(
                    backend_id=backend_id,
                    status="expired",
                    expiration_reasons=("device_class_mismatch",),
                    suspension_reasons=(),
                    ineligible_reasons=(),
                    qualified_device_classes=(),
                )
            return _RouteEval(
                backend_id=backend_id,
                status="ineligible",
                expiration_reasons=(),
                suspension_reasons=(),
                ineligible_reasons=("device_class_mismatch",),
                qualified_device_classes=(),
            )
        status, exp_r, susp_r, inel_r = _eval_device_class_group(
            req.target_device_class,
            by_device_class[req.target_device_class],
            req,
            expected_runtime,
        )
        return _RouteEval(
            backend_id=backend_id,
            status=status,
            expiration_reasons=tuple(sorted(exp_r)),
            suspension_reasons=tuple(sorted(susp_r)),
            ineligible_reasons=tuple(sorted(inel_r)),
            qualified_device_classes=(req.target_device_class,) if status == "qualified" else (),
        )

    qualified_dcs: list[str] = []
    all_exp: set[str] = set()
    all_susp: set[str] = set()
    all_inel: set[str] = set()
    statuses: set[str] = set()

    for dc in sorted(by_device_class):
        status, exp_r, susp_r, inel_r = _eval_device_class_group(
            dc, by_device_class[dc], req, expected_runtime
        )
        statuses.add(status)
        if status == "qualified":
            qualified_dcs.append(dc)
        all_exp.update(exp_r)
        all_susp.update(susp_r)
        all_inel.update(inel_r)

    if qualified_dcs:
        overall = "qualified"
    elif "suspended" in statuses:
        overall = "suspended"
    elif "expired" in statuses:
        overall = "expired"
    else:
        overall = "ineligible"

    return _RouteEval(
        backend_id=backend_id,
        status=overall,
        expiration_reasons=tuple(sorted(all_exp)) if overall == "expired" else (),
        suspension_reasons=tuple(sorted(all_susp)) if overall == "suspended" else (),
        ineligible_reasons=tuple(sorted(all_inel)) if overall == "ineligible" else (),
        qualified_device_classes=tuple(sorted(qualified_dcs)),
    )


def _pick_recommended(
    eligible_evals: list[_RouteEval],
    fallback_device_class: str | None,
) -> str | None:
    if not eligible_evals:
        return None
    if fallback_device_class is not None:
        preferred = sorted(
            ev.backend_id
            for ev in eligible_evals
            if fallback_device_class in ev.qualified_device_classes
        )
        if preferred:
            return preferred[0]
    return sorted(ev.backend_id for ev in eligible_evals)[0]


def _evaluate_request(
    req: _RouteRequest,
    entries: tuple[_Entry, ...],
    all_backends: tuple[str, ...],
) -> dict[str, Any]:
    backends_to_check = set(all_backends)
    if req.target_backend_id is not None:
        backends_to_check.add(req.target_backend_id)

    evals: dict[str, _RouteEval] = {
        backend_id: _eval_backend(backend_id, entries, req)
        for backend_id in sorted(backends_to_check)
    }

    eligible_evals = [ev for ev in evals.values() if ev.status == "qualified"]
    eligible_backends = sorted(ev.backend_id for ev in eligible_evals)

    ineligible_backends: list[dict[str, Any]] = []
    for backend_id in sorted(evals):
        ev = evals[backend_id]
        if ev.status == "qualified":
            continue
        if ev.status == "missing" and req.target_backend_id != backend_id:
            continue
        reasons = sorted(set(ev.suspension_reasons) | set(ev.expiration_reasons) | set(ev.ineligible_reasons))
        ineligible_backends.append({
            "backend_id": backend_id,
            "status": ev.status,
            "reasons": reasons,
        })

    if req.target_backend_id is not None:
        target_eval = evals[req.target_backend_id]
        qualified = target_eval.status == "qualified"
        status = target_eval.status
        expiration_reasons = list(target_eval.expiration_reasons)
        suspension_reasons = list(target_eval.suspension_reasons)
        if qualified:
            route_recommendation = "use_target"
            recommended_backend: str | None = req.target_backend_id
        elif eligible_evals:
            route_recommendation = "route_elsewhere"
            recommended_backend = _pick_recommended(eligible_evals, req.fallback_device_class)
        else:
            route_recommendation = "blocked"
            recommended_backend = None
    else:
        if eligible_evals:
            qualified = True
            status = "qualified"
            expiration_reasons = []
            suspension_reasons = []
            route_recommendation = "route_elsewhere"
            recommended_backend = _pick_recommended(eligible_evals, req.fallback_device_class)
        else:
            qualified = False
            non_missing = [ev for ev in evals.values() if ev.status != "missing"]
            if not non_missing:
                status = "missing"
                expiration_reasons = []
                suspension_reasons = []
            elif any(ev.status == "suspended" for ev in non_missing):
                status = "suspended"
                expiration_reasons = []
                suspension_reasons = sorted({
                    r for ev in non_missing for r in ev.suspension_reasons
                })
            elif any(ev.status == "expired" for ev in non_missing):
                status = "expired"
                expiration_reasons = sorted({
                    r for ev in non_missing for r in ev.expiration_reasons
                })
                suspension_reasons = []
            else:
                status = "ineligible"
                expiration_reasons = []
                suspension_reasons = []
            route_recommendation = "blocked"
            recommended_backend = None

    return {
        "claim_id": req.claim_id,
        "app_id": req.app_id,
        "build_fingerprint": req.build_fingerprint,
        "target_backend_id": req.target_backend_id,
        "qualified": qualified,
        "status": status,
        "missing_claim": req.claim_id if status == "missing" else None,
        "expiration_reasons": expiration_reasons,
        "suspension_reasons": suspension_reasons,
        "eligible_backends": eligible_backends,
        "ineligible_backends": ineligible_backends,
        "route_recommendation": route_recommendation,
        "recommended_backend": recommended_backend,
    }


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate claim qualification and routing purely in memory.

    Never mutates *request* and performs zero filesystem, network, or subprocess I/O.
    """

    if not isinstance(request, dict) or request.keys() - _REQUEST_ROOT_KEYS:
        raise ValueError("invalid claim registry request")
    missing = _REQUEST_ROOT_REQUIRED - request.keys()
    if missing:
        raise ValueError(f"claim registry request missing keys: {', '.join(sorted(missing))}")
    _reject_non_finite(request)

    schema = _strict_int(request["schema"], "schema")
    if schema != SCHEMA_VERSION:
        raise ValueError(f"unsupported schema version: {schema}")

    top_runtimes: dict[str, str] = {}
    if "current_runtimes" in request and request["current_runtimes"] is not None:
        top_runtimes = _safe_string_map(request["current_runtimes"], "current_runtimes")

    entries = _parse_registry(request["registry"])
    route_requests = _parse_requests(request["requests"], top_runtimes)
    all_backends = tuple(sorted({entry.backend_id for entry in entries}))

    decisions = [
        _evaluate_request(req, entries, all_backends)
        for req in route_requests
    ]
    decisions.sort(
        key=lambda item: (item["claim_id"], item["target_backend_id"] or "", item["app_id"])
    )

    missing_claims = sorted({d["claim_id"] for d in decisions if d["status"] == "missing"})
    expired_claims = sorted({d["claim_id"] for d in decisions if d["status"] == "expired"})
    suspended_claims = sorted({d["claim_id"] for d in decisions if d["status"] == "suspended"})

    all_qualified = all(d["qualified"] for d in decisions)
    return {
        "schema": SCHEMA_VERSION,
        "registry_version": REGISTRY_VERSION,
        "live_execution": "not_performed",
        "read_only": True,
        "default_router_unchanged": True,
        "outcome": "passed" if all_qualified else "failed",
        "qualified": all_qualified,
        "decisions": decisions,
        "missing_claims": missing_claims,
        "expired_claims": expired_claims,
        "suspended_claims": suspended_claims,
    }


def load_registry(path: str | Path) -> dict[str, Any]:
    """Load a JSON claim-registry request payload from disk."""

    source = Path(path)
    if source.is_symlink() or not source.is_file():
        raise ValueError("registry file must be a regular non-symlink file")
    data = decode(read(source))
    if not isinstance(data, dict):
        raise ValueError("registry file must contain a JSON object")
    return data


def write_registry(path: str | Path, payload: dict[str, Any]) -> Path:
    """Atomically write a canonical JSON claim-registry payload to disk."""

    if not isinstance(payload, dict):
        raise ValueError("registry payload must be a JSON object")
    return write_json_atomic(path, payload)
