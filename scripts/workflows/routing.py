"""Fail-closed runtime routing and opt-in Linux iOS pool operations.

The route operation is pure apart from reading its input JSON.  The iOS
operation delegates host work to the existing help-attested x86Sim probe and
is deliberately blocked unless the caller supplies an explicit live opt-in.
Both operations retain evidence limits instead of turning missing observations
into passes.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol


SCHEMA_VERSION = 1
MIN_COST_SAVINGS = 0.50
TARGET_ATTEMPTS = 1000
TARGET_SUCCESSES = 995
MIN_X86SIM_RESERVE_BYTES = 6144 * 1024**2
MAX_INPUT_BYTES = 2 * 1024 * 1024
MAX_ITEMS = 4096
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z", re.ASCII)
_DIGEST = re.compile(r"[0-9a-fA-F]{64}\Z", re.ASCII)
_ASSERTION_STATUSES = frozenset({"passed", "failed", "blocked", "inconclusive", "unsupported"})


class RoutingError(ValueError):
    """An input or evidence contract was not safe to use for routing."""


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise RoutingError(f"{label} must be an object")
    return value


def _identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise RoutingError(f"{label} must be a bounded identifier")
    return value


def _strict_bool(value: Any, label: str) -> bool:
    if type(value) is not bool:
        raise RoutingError(f"{label} must be boolean")
    return value


def _finite_nonnegative(value: Any, label: str) -> float | int:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise RoutingError(f"{label} must be a finite non-negative number")
    return value


def _digest(value: Any, label: str) -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise RoutingError(f"{label} must be a SHA-256 digest")
    return value.lower()


def _status(value: Any, label: str) -> str:
    if not isinstance(value, str) or value not in _ASSERTION_STATUSES:
        raise RoutingError(f"{label} has an invalid status")
    return value


def _canonical(value: Any, label: str) -> str:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise RoutingError(f"{label} is not canonical JSON") from exc


def _assertions(value: Any, label: str) -> dict[str, str]:
    raw = _mapping(value, label)
    if len(raw) > MAX_ITEMS:
        raise RoutingError(f"{label} must be a bounded object")
    result: dict[str, str] = {}
    for key, item in raw.items():
        name = _identifier(key, f"{label} key")
        result[name] = _status(item, f"{label}.{name}")
    return result


def _optional_digest_pair(reference: Mapping[str, Any], candidate: Mapping[str, Any], key: str,
                          divergences: set[str]) -> None:
    reference_value = reference.get(key)
    candidate_value = candidate.get(key)
    if reference_value is None and candidate_value is None:
        divergences.add(f"missing_{key}")
        return
    try:
        reference_digest = _digest(reference_value, f"reference.{key}")
        candidate_digest = _digest(candidate_value, f"candidate.{key}")
    except RoutingError:
        divergences.add(f"missing_{key}")
        return
    if reference_digest != candidate_digest:
        divergences.add(f"{key}_divergence")


def paired_shadow_check(reference: Mapping[str, Any], candidate: Mapping[str, Any]) -> dict[str, Any]:
    """Compare one reference/shadow pair without granting implicit trust.

    The returned mapping is diagnostic only.  ``status == "matched"`` is
    possible only for two passing arms with equal assertion sets, semantic and
    pixel digests, equal recorded effects, and verified cleanup.
    """

    try:
        reference = _mapping(reference, "reference")
        candidate = _mapping(candidate, "candidate")
        reference_status = _status(reference.get("status"), "reference.status")
        candidate_status = _status(candidate.get("status"), "candidate.status")
        reference_assertions = _assertions(reference.get("assertions"), "reference.assertions")
        candidate_assertions = _assertions(candidate.get("assertions"), "candidate.assertions")
    except RoutingError as exc:
        return {
            "status": "inconclusive",
            "divergences": ["invalid_shadow_evidence"],
            "false_passes": [],
            "reasons": [str(exc)],
        }

    false_passes = sorted(
        key for key in set(reference_assertions) & set(candidate_assertions)
        if reference_assertions[key] == "failed" and candidate_assertions[key] == "passed"
    )
    divergences: set[str] = set()
    if false_passes:
        divergences.add("false_pass")
    if set(reference_assertions) != set(candidate_assertions):
        divergences.add("missing_assertion" if set(reference_assertions) - set(candidate_assertions)
                         else "extra_assertion")
    if not reference_assertions or not candidate_assertions:
        divergences.add("missing_assertion")
    for key in set(reference_assertions) & set(candidate_assertions):
        if reference_assertions[key] != candidate_assertions[key]:
            divergences.add("assertion_mismatch")
        if reference_assertions[key] != "passed" or candidate_assertions[key] != "passed":
            # Equal failures are still failures.  Matching an inconclusive or
            # blocked assertion cannot establish a runtime is safe to route.
            divergences.add("non_passing_assertion")
    if reference_status != "passed" or candidate_status != "passed":
        divergences.add("non_passing_arm")

    backend_reference = reference.get("backend_id")
    backend_candidate = candidate.get("backend_id")
    if not isinstance(backend_reference, str) or not isinstance(backend_candidate, str):
        divergences.add("missing_backend_identity")
    elif backend_reference != backend_candidate:
        divergences.add("backend_identity_mismatch")
    comparison_reference = reference.get("comparison_id")
    comparison_candidate = candidate.get("comparison_id")
    if not isinstance(comparison_reference, str) or not comparison_reference:
        divergences.add("missing_comparison_identity")
    elif comparison_candidate != comparison_reference:
        divergences.add("comparison_identity_mismatch")
    controls_reference = reference.get("controls_digest")
    controls_candidate = candidate.get("controls_digest")
    try:
        if _digest(controls_reference, "reference.controls_digest") != _digest(controls_candidate, "candidate.controls_digest"):
            divergences.add("controls_identity_mismatch")
    except RoutingError:
        divergences.add("missing_controls_identity")

    _optional_digest_pair(reference, candidate, "semantics_sha256", divergences)
    _optional_digest_pair(reference, candidate, "pixel_sha256", divergences)

    reference_effects = reference.get("recorded_effects")
    candidate_effects = candidate.get("recorded_effects")
    if not isinstance(reference_effects, list) or not isinstance(candidate_effects, list):
        divergences.add("missing_effects")
    else:
        try:
            ref_effects = sorted(_canonical(item, "reference.recorded_effects") for item in reference_effects)
            cand_effects = sorted(_canonical(item, "candidate.recorded_effects") for item in candidate_effects)
        except RoutingError:
            divergences.add("invalid_effects")
        else:
            if ref_effects != cand_effects:
                divergences.add("effect_divergence")

    if reference.get("cleanup") != "verified" or candidate.get("cleanup") != "verified":
        divergences.add("cleanup_unverified")

    status = "matched" if not divergences else "diverged"
    return {
        "status": status,
        "divergences": sorted(divergences),
        "false_passes": false_passes,
        "assertions": {
            "reference": reference_assertions,
            "candidate": candidate_assertions,
        },
    }


def _qualification_result(value: Mapping[str, Any]) -> tuple[bool, set[str], list[str]]:
    """Normalize an existing claim-registry result or a per-row result."""

    qualified = value.get("qualified") is True and value.get("outcome") == "passed"
    decisions = value.get("decisions")
    if not isinstance(decisions, list) or not decisions:
        return False, set(), ["missing_qualified_claims"]
    eligible_sets: list[set[str]] = []
    for decision in decisions:
        if not isinstance(decision, Mapping) or decision.get("qualified") is not True:
            return False, set(), ["claim_not_qualified"]
        raw_backends = decision.get("eligible_backends")
        if not isinstance(raw_backends, (list, tuple)):
            return False, set(), ["invalid_qualified_backends"]
        current: set[str] = set()
        for backend in raw_backends:
            if not isinstance(backend, str) or _ID.fullmatch(backend) is None:
                return False, set(), ["invalid_qualified_backend"]
            current.add(backend)
        if not current:
            return False, set(), ["missing_qualified_backend"]
        eligible_sets.append(current)
    # A backend must be eligible for every requested claim.  Unioning claim
    # rows would route a mixed workload through a backend that only supports a
    # subset of it.
    eligible = set.intersection(*eligible_sets)
    reasons: list[str] = []
    if not qualified:
        reasons.append("backend_not_qualified")
    if not eligible:
        reasons.append("missing_qualified_backend")
    return qualified, eligible, reasons


def _evaluate_qualification(value: Any) -> tuple[Mapping[str, Any] | None, str | None]:
    if value is None:
        return None, None
    value = _mapping(value, "qualification")
    if "registry" in value and "requests" in value:
        try:
            from scripts.experience.claim_registry import evaluate

            result = evaluate(dict(value))
        except (ValueError, TypeError, KeyError) as exc:
            return None, f"invalid_backend_qualification:{type(exc).__name__}"
        return result, None
    return value, None


def _bind_shadow_identity(reference: Mapping[str, Any], candidate: Mapping[str, Any], backend_id: str) -> list[str]:
    reasons: list[str] = []
    if reference.get("backend_id") != backend_id or candidate.get("backend_id") != backend_id:
        reasons.append("shadow_backend_unbound")
    comparison_id = reference.get("comparison_id")
    if not isinstance(comparison_id, str) or not comparison_id or candidate.get("comparison_id") != comparison_id:
        reasons.append("shadow_comparison_unbound")
    controls_digest = reference.get("controls_digest")
    try:
        controls_digest = _digest(controls_digest, "reference.controls_digest")
        if _digest(candidate.get("controls_digest"), "candidate.controls_digest") != controls_digest:
            reasons.append("shadow_controls_mismatch")
    except RoutingError:
        reasons.append("shadow_controls_unbound")
    return reasons


def _precomputed_shadow(value: Any, backend_id: str) -> tuple[bool, dict[str, Any], list[str]]:
    if not isinstance(value, Mapping):
        return False, {}, ["missing_shadow_evidence"]
    if "reference" in value and "candidate" in value:
        reference = value["reference"]
        candidate = value["candidate"]
        if not isinstance(reference, Mapping) or not isinstance(candidate, Mapping):
            return False, {}, ["invalid_shadow_evidence"]
        identity_reasons = _bind_shadow_identity(reference, candidate, backend_id)
        result = paired_shadow_check(reference, candidate)
        if result.get("status") != "matched" or identity_reasons:
            result["divergences"] = sorted(set(result.get("divergences", ())) | set(identity_reasons))
            return False, result, list(result["divergences"])
        return True, result, []
    return False, dict(value), ["incomplete_shadow_evidence"]


def select_runtime(
    candidates: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...],
    *,
    baseline_cost: int | float | None = None,
    qualification: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Select the cheapest candidate that has complete trust evidence.

    This function is pure and never launches a backend.  Its ``automatic``
    result remains false until measured savings reaches 50 percent.
    """

    if not isinstance(candidates, (list, tuple)) or not candidates or len(candidates) > MAX_ITEMS:
        raise RoutingError("candidates must be a bounded non-empty list")
    if baseline_cost is not None:
        baseline_cost = _finite_nonnegative(baseline_cost, "baseline_cost")
        if baseline_cost <= 0:
            raise RoutingError("baseline_cost must be greater than zero")
    top_qualification, qualification_error = _evaluate_qualification(qualification)
    top_qualified, top_eligible, top_reasons = (False, set(), [])
    if top_qualification is not None:
        top_qualified, top_eligible, top_reasons = _qualification_result(top_qualification)
    rows: list[dict[str, Any]] = []
    eligible: list[tuple[float | int, str, dict[str, Any]]] = []
    evidence_limits: set[str] = set()
    if baseline_cost is None:
        evidence_limits.add("baseline_cost_not_provided")
    if qualification_error:
        evidence_limits.add(qualification_error)

    for index, raw in enumerate(candidates):
        item = _mapping(raw, f"candidates[{index}]")
        try:
            backend_id = _identifier(item.get("backend_id"), f"candidates[{index}].backend_id")
            cost = _finite_nonnegative(item.get("cost_ms"), f"candidates[{index}].cost_ms")
        except RoutingError as exc:
            raise RoutingError(str(exc)) from exc
        reasons: list[str] = []
        if qualification_error:
            # A malformed workload-wide gate cannot be repaired by supplying
            # a narrower candidate-level claim.
            reasons.append(qualification_error)
        if item.get("trusted") is not True:
            reasons.append("untrusted")
        if item.get("reset_verified") is not True:
            reasons.append("reset_unverified")

        row_qualification = item.get("qualification")
        # A candidate-level claim is an additional restriction.  It must not
        # replace the workload-wide intersection, since doing so lets a
        # candidate smuggle in a qualification for only one claim.
        if top_qualification is not None:
            qualification_ok = top_qualified and backend_id in top_eligible
            if not qualification_ok:
                reasons.extend(top_reasons or ["backend_not_qualified"])
        if isinstance(row_qualification, Mapping):
            row_qualified, row_eligible, row_reasons = _qualification_result(row_qualification)
            if not row_qualified or backend_id not in row_eligible:
                reasons.extend(row_reasons or ["backend_not_qualified"])
        elif row_qualification is not None:
            reasons.append("missing_backend_qualification")

        shadow_ok, shadow, shadow_reasons = _precomputed_shadow(item.get("shadow"), backend_id)
        if item.get("shadow_only") is True:
            shadow_ok = False
            shadow_reasons = ["shadow_only_evidence"]
        if not shadow_ok:
            reasons.extend(shadow_reasons)

        row = {
            "backend_id": backend_id,
            "cost_ms": cost,
            "eligible": not reasons,
            "reasons": sorted(set(reasons)),
            "shadow": shadow,
        }
        rows.append(row)
        if reasons:
            evidence_limits.update(f"{backend_id}:{reason}" for reason in sorted(set(reasons)))
        else:
            eligible.append((cost, backend_id, row))

    selected_backend: str | None = None
    selected_cost: float | int | None = None
    if eligible:
        selected_cost, selected_backend, _ = min(eligible, key=lambda entry: (entry[0], entry[1]))
    savings_ratio: float | None = None
    if selected_cost is not None and baseline_cost is not None:
        savings_ratio = round((float(baseline_cost) - float(selected_cost)) / float(baseline_cost), 6)
    cost_target_met = savings_ratio is not None and savings_ratio >= MIN_COST_SAVINGS
    automatic = selected_backend is not None and cost_target_met
    if selected_backend is None:
        recommendation = "defer"
    elif automatic:
        recommendation = "automatic"
    else:
        recommendation = "defer"
    return {
        "schema": SCHEMA_VERSION,
        "selected_backend": selected_backend,
        "selected_cost_ms": selected_cost,
        "cheapest_trusted_backend": selected_backend,
        "savings_ratio": savings_ratio,
        "cost_target_met": bool(cost_target_met),
        "automatic": bool(automatic),
        "recommendation": recommendation,
        "candidates": rows,
        "evidence_limits": sorted(evidence_limits),
        "live_execution": "not_performed",
        "release_gate_authority": False,
    }


def summarize_reliability(attempts: int, successful: int) -> dict[str, Any]:
    """Summarize explicit provision outcomes without inferring missing runs."""

    if type(attempts) is not int or attempts < 0:
        raise RoutingError("attempts must be a non-negative integer")
    if type(successful) is not int or successful < 0 or successful > attempts:
        raise RoutingError("successful must be an integer between zero and attempts")
    rate = (successful / attempts) if attempts else None
    success_rate = round(rate, 6) if rate is not None else None
    target_met = (
        attempts >= TARGET_ATTEMPTS
        and successful >= TARGET_SUCCESSES
        and rate is not None
        and rate >= TARGET_SUCCESSES / TARGET_ATTEMPTS
    )
    return {
        "attempts": attempts,
        "successful": successful,
        "success_rate": success_rate,
        "target_attempts": TARGET_ATTEMPTS,
        "target_successes": TARGET_SUCCESSES,
        "target_met": target_met,
    }


def _recovery_run(run: Mapping[str, Any], required: tuple[str, ...], prefix: str,
                  reasons: list[str]) -> bool:
    ok = True
    for key in required:
        if run.get(key) is not True:
            reasons.append(f"{prefix}.{key}")
            ok = False
    if run.get("cleanup") != "verified":
        reasons.append(f"{prefix}.cleanup")
        ok = False
    return ok


def verify_ios_recovery(receipt: Mapping[str, Any], *, count: int = 1, count_two: int = 0) -> dict[str, Any]:
    """Verify x86Sim's reacquisition, reset, stale-handle, and cleanup proof."""

    if type(count) is not int or count < 1 or type(count_two) is not int or count_two < 0:
        raise RoutingError("iOS probe counts are invalid")
    reasons: list[str] = []
    one = receipt.get("one") if isinstance(receipt, Mapping) else None
    if not isinstance(one, Mapping):
        reasons.append("one.missing")
    else:
        runs = one.get("runs")
        if not isinstance(runs, list) or len(runs) < count:
            reasons.append("one.runs_incomplete")
        else:
            for index, run in enumerate(runs[:count], start=1):
                if not isinstance(run, Mapping):
                    reasons.append(f"one.run_{index}.invalid")
                    continue
                _recovery_run(run, ("reacquired", "stale_handle_absent", "marker_erased"),
                              f"one.run_{index}", reasons)
        if one.get("cleanup") != "verified":
            reasons.append("one.cleanup")
    if count_two:
        two = receipt.get("two") if isinstance(receipt, Mapping) else None
        if not isinstance(two, Mapping):
            reasons.append("two.missing")
        else:
            runs = two.get("runs")
            if not isinstance(runs, list) or len(runs) < count_two:
                reasons.append("two.runs_incomplete")
            else:
                for index, run in enumerate(runs[:count_two], start=1):
                    if not isinstance(run, Mapping):
                        reasons.append(f"two.run_{index}.invalid")
                        continue
                    _recovery_run(run, ("distinct", "remaining_ready"), f"two.run_{index}", reasons)
                    if isinstance(run, Mapping) and run.get("remaining_ready") is not True:
                        reasons.append("two.remaining_ready")
            if two.get("cleanup") != "verified":
                reasons.append("two.cleanup")
    return {"verified": not reasons, "reasons": sorted(set(reasons))}


class IosTools(Protocol):
    def provision(self, config: Mapping[str, Any]) -> Mapping[str, Any]: ...


class X86SimTools:
    """Host adapter that delegates to the existing help-derived x86Sim probe."""

    def provision(self, config: Mapping[str, Any]) -> Mapping[str, Any]:
        from scripts.x86sim_pool_probe import documented_commands, run_probe

        required = ("cli", "upstream", "root")
        if any(not isinstance(config.get(key), str) or not config[key] for key in required):
            raise RoutingError("iOS x86Sim config requires cli, upstream, and root")
        cli = Path(config["cli"])
        upstream = Path(config["upstream"])
        root = Path(config["root"])
        if not cli.is_absolute() or cli.name != "x86sim":
            raise RoutingError("x86Sim cli must be an absolute pinned x86sim path")
        try:
            cli_info = cli.lstat()
            docs = upstream / "docs"
            usage = upstream / "docs" / "USAGE.md"
            upstream_info = upstream.lstat()
            docs_info = docs.lstat()
            usage_info = usage.lstat()
            root_info = root.lstat()
        except OSError as exc:
            raise RoutingError("x86Sim host paths are unavailable") from exc
        if (stat.S_ISLNK(cli_info.st_mode) or not stat.S_ISREG(cli_info.st_mode)
                or not os.access(cli, os.X_OK)):
            raise RoutingError("x86Sim cli must be an executable regular file")
        if (stat.S_ISLNK(upstream_info.st_mode) or not stat.S_ISDIR(upstream_info.st_mode)
                or stat.S_ISLNK(docs_info.st_mode) or not stat.S_ISDIR(docs_info.st_mode)
                or stat.S_ISLNK(usage_info.st_mode) or not stat.S_ISREG(usage_info.st_mode)):
            raise RoutingError("x86Sim upstream checkout is not a regular pinned tree")
        if (not root.is_absolute() or stat.S_ISLNK(root_info.st_mode)
                or not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != os.getuid()
                or stat.S_IMODE(root_info.st_mode) != 0o700 or any(root.iterdir())):
            raise RoutingError("x86Sim root must be a fresh private 0700 directory")
        count = config.get("count", 1)
        count_two = config.get("count_two", 0)
        expected_version = config.get("expected_version", "0.13.1")
        receipt = run_probe(
            cli,
            root,
            count=count,
            count_two=count_two,
            documented=documented_commands(upstream),
            upstream=upstream,
            expected_version=expected_version,
        )
        if not isinstance(receipt, Mapping):
            raise RoutingError("x86Sim probe returned a non-object receipt")
        if "schema" in receipt and receipt["schema"] != SCHEMA_VERSION:
            raise RoutingError("x86Sim probe returned an unsupported receipt schema")
        # The existing probe predates the workflow envelope and intentionally
        # has no schema field.  Add only this local envelope; never rewrite its
        # private attestation or run evidence.
        normalized = dict(receipt)
        normalized["schema"] = SCHEMA_VERSION
        return normalized


def _ios_reliability(config: Mapping[str, Any], receipt: Mapping[str, Any]) -> dict[str, Any]:
    one = receipt.get("one")
    if isinstance(one, Mapping) and isinstance(one.get("runs"), list):
        runs = one["runs"]
        successful = sum(
            isinstance(run, Mapping)
            and run.get("reacquired") is True
            and run.get("stale_handle_absent") is True
            and run.get("marker_erased") is True
            and run.get("cleanup") == "verified"
            for run in runs
        )
        # Count observed run records only.  A config-provided denominator or a
        # producer's claimed attempt count cannot manufacture missing receipts.
        return summarize_reliability(len(runs), successful)
    return summarize_reliability(0, 0)


def _qualification_scope(config: Mapping[str, Any]) -> tuple[str, list[str]]:
    value = config.get("qualification")
    if value is None:
        return "pool_only", ["app_qualification_not_provided"]
    if not isinstance(value, Mapping):
        return "invalid", ["qualification_not_an_object"]
    # A caller may provide an already-qualified gate result.  A detailed fresh
    # receipt is checked through the existing qualification_modes validator.
    if {"receipt", "cohort", "mode"} <= set(value):
        try:
            from scripts.qualification_modes import validate_attempt

            validate_attempt(value["receipt"], value["mode"], value["cohort"])
        except (ValueError, TypeError, KeyError) as exc:
            return "invalid", [f"qualification_invalid:{type(exc).__name__}"]
        return "fresh_or_warm_qualified", []
    # A precomputed boolean (or a shorthand status such as ``matched``) is
    # not an app qualification receipt and cannot promote a pool probe.
    return "invalid", ["qualification_not_verified"]


def _read_cgroup_available_bytes() -> tuple[bool, int | None]:
    """Return ``(supported, available)`` for the effective cgroup tree.

    Every ancestor limit constrains the process.  A malformed or contradictory
    cgroup file is treated as invalid evidence instead of being ignored.
    """

    mount = Path("/sys/fs/cgroup")
    try:
        (mount / "memory.max").read_text(encoding="utf-8")
        (mount / "memory.current").read_text(encoding="utf-8")
    except FileNotFoundError:
        return False, None
    except (OSError, UnicodeError):
        return True, None
    try:
        relative = "/"
        for row in Path("/proc/self/cgroup").read_text(encoding="utf-8").splitlines():
            fields = row.split(":", 2)
            if len(fields) == 3 and fields[0] == "0":
                relative = fields[2] or "/"
                break
        parts = [part for part in relative.split("/") if part not in ("", ".")]
        if any(part == ".." for part in parts):
            return True, None
        paths = [mount]
        current = mount
        for part in parts:
            current = current / part
            paths.append(current)
        availabilities: list[int] = []
        for path in paths:
            try:
                maximum_raw = (path / "memory.max").read_text(encoding="utf-8").strip()
                current_raw = (path / "memory.current").read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                continue
            maximum = None if maximum_raw == "max" else int(maximum_raw)
            used = int(current_raw)
            if used < 0 or (maximum is not None and maximum < 0):
                return True, None
            if maximum is not None:
                availabilities.append(max(0, maximum - used))
        # An unlimited cgroup is valid but contributes no finite ceiling.  In
        # that case the host MemAvailable reading remains the live signal.
        return (True, min(availabilities)) if availabilities else (False, None)
    except (OSError, UnicodeError, ValueError, IndexError):
        return True, None


def _read_live_available_bytes() -> int | None:
    """Read current host/cgroup memory availability immediately before a run."""

    try:
        rows = Path("/proc/meminfo").read_text(encoding="utf-8").splitlines()
        values: dict[str, int] = {}
        for row in rows:
            fields = row.split()
            if len(fields) >= 2 and fields[0].endswith(":"):
                value = int(fields[1])
                multiplier = 1024 if len(fields) >= 3 and fields[2].lower() == "kb" else 1
                values[fields[0][:-1]] = value * multiplier
        available = values.get("MemAvailable")
    except (OSError, UnicodeError, ValueError, IndexError):
        return None
    if type(available) is not int or available < 0:
        return None

    cgroup_supported, cgroup_available = _read_cgroup_available_bytes()
    if cgroup_supported:
        if cgroup_available is None:
            return None
        available = min(available, cgroup_available)
    return available


def _host_reserve(
    config: Mapping[str, Any],
    *,
    memory_reader: Callable[[], int | None] | None = None,
) -> tuple[bool, list[str]]:
    reserve = config.get("host_reserve")
    if not isinstance(reserve, Mapping):
        return False, ["host_reserve_not_provided"]
    if reserve.get("admitted") is not True:
        return False, ["host_reserve_not_admitted"]
    try:
        available = reserve.get("available_bytes")
        required = reserve.get("required_bytes")
        if type(available) is not int or type(required) is not int or available < required or required < MIN_X86SIM_RESERVE_BYTES:
            return False, ["host_reserve_insufficient"]
        reader = memory_reader if memory_reader is not None else _read_live_available_bytes
        live_available = reader()
        if type(live_available) is not int or live_available < 0:
            return False, ["live_host_memory_unavailable"]
        if live_available < required:
            return False, ["live_host_memory_insufficient"]
        if "load_1m" in reserve:
            load = _finite_nonnegative(reserve["load_1m"], "host_reserve.load_1m")
            if load > 1000:
                return False, ["host_load_unbounded"]
    except (RoutingError, OSError, TypeError, ValueError):
        return False, ["host_reserve_invalid"]
    return True, []


def run_ios(
    config: Mapping[str, Any],
    *,
    tools: IosTools | None = None,
    live: bool = False,
    memory_reader: Callable[[], int | None] | None = None,
) -> dict[str, Any]:
    """Run the explicit Linux iOS operation through an injectable tool."""

    config = _mapping(config, "iOS config")
    if type(live) is not bool:
        raise RoutingError("live must be boolean")
    base: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "live_execution": "not_performed",
        "outcome": "blocked",
        "qualification_scope": "unknown",
        "provisioning": {"status": "not_performed"},
        "recovery": {"verified": False, "reasons": ["live_execution_not_requested"]},
        "reliability": summarize_reliability(0, 0),
        "evidence_limits": [],
        "release_gate_authority": False,
    }
    if not live:
        base["evidence_limits"] = ["live_execution_not_performed"]
        return base
    if config.get("allow_live_execution") is not True:
        base["evidence_limits"] = ["explicit_allow_live_execution_required"]
        return base
    reserve_ok, reserve_limits = _host_reserve(config, memory_reader=memory_reader)
    if not reserve_ok:
        base["qualification_scope"] = "pool_only"
        base["evidence_limits"] = reserve_limits
        base["recovery"] = {"verified": False, "reasons": reserve_limits}
        return base
    scope, scope_limits = _qualification_scope(config)
    base["qualification_scope"] = scope
    base["evidence_limits"] = list(scope_limits)
    if scope == "invalid":
        base["evidence_limits"] = sorted(set(base["evidence_limits"]))
        return base
    adapter = tools if tools is not None else X86SimTools()
    try:
        receipt = adapter.provision(dict(config))
    except Exception as exc:
        base["live_execution"] = "performed"
        base["outcome"] = "inconclusive"
        base["provisioning"] = {"status": "error", "error": type(exc).__name__}
        base["recovery"] = {"verified": False, "reasons": ["provisioning_error"]}
        base["evidence_limits"] = sorted(set(base["evidence_limits"] + ["provisioning_error"]))
        return base
    if not isinstance(receipt, Mapping) or receipt.get("schema") != SCHEMA_VERSION:
        base["live_execution"] = "performed"
        base["outcome"] = "inconclusive"
        base["provisioning"] = {"status": "invalid_receipt"}
        base["recovery"] = {"verified": False, "reasons": ["invalid_receipt"]}
        return base
    count = config.get("count", 1)
    count_two = config.get("count_two", 0)
    try:
        recovery = verify_ios_recovery(receipt, count=count, count_two=count_two)
        reliability = _ios_reliability(config, receipt)
    except (RoutingError, TypeError, ValueError) as exc:
        recovery = {"verified": False, "reasons": ["invalid_probe_contract"]}
        reliability = summarize_reliability(0, 0)
        base["evidence_limits"].append(type(exc).__name__)
    base["live_execution"] = "performed"
    base["provisioning"] = {"status": "observed", "receipt_schema": receipt.get("schema")}
    base["recovery"] = recovery
    base["reliability"] = reliability
    if not recovery["verified"]:
        base["outcome"] = "failed"
    elif scope in {"invalid", "unknown"}:
        base["outcome"] = "inconclusive"
    elif scope == "pool_only":
        base["outcome"] = "inconclusive"
    elif not reliability["target_met"]:
        base["outcome"] = "inconclusive"
        base["evidence_limits"].append("reliability_target_not_met")
    else:
        base["outcome"] = "passed"
    base["evidence_limits"] = sorted(set(base["evidence_limits"]))
    return base


def _read_json(path: str | Path) -> dict[str, Any]:
    source = Path(path)
    try:
        info = source.lstat()
    except OSError as exc:
        raise RoutingError("input JSON is unavailable") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise RoutingError("input JSON must be a regular non-symlink file")
    if info.st_size > MAX_INPUT_BYTES:
        raise RoutingError("input JSON exceeds the size limit")

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise RoutingError("input JSON contains duplicate keys")
            result[key] = value
        return result

    try:
        value = json.loads(source.read_text(encoding="utf-8"), object_pairs_hook=pairs)
    except (OSError, UnicodeError, json.JSONDecodeError, RoutingError) as exc:
        if isinstance(exc, RoutingError):
            raise
        raise RoutingError("input JSON is malformed") from exc
    return dict(_mapping(value, "input JSON"))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="verb", required=True)
    route = commands.add_parser("route", help="select the cheapest trusted runtime")
    route.add_argument("--input", type=Path, required=True)
    ios = commands.add_parser("ios", help="run the opt-in Linux iOS x86Sim probe")
    ios.add_argument("--input", type=Path, required=True)
    ios.add_argument("--live", action="store_true", help="explicitly permit host execution")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    try:
        args = parser.parse_args(argv)
        payload = _read_json(args.input)
        if args.verb == "route":
            if payload.get("schema") != SCHEMA_VERSION:
                raise RoutingError("unsupported route schema")
            result = select_runtime(
                payload.get("candidates"),
                baseline_cost=payload.get("baseline_cost"),
                qualification=payload.get("qualification"),
            )
            code = 0 if result["automatic"] else 2
        else:
            result = run_ios(payload, live=args.live)
            code = 0 if result["outcome"] == "passed" else 2
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        return code
    except (RoutingError, ValueError, TypeError, KeyError, OSError) as exc:
        print(json.dumps({"error": str(exc)[:256]}, sort_keys=True, separators=(",", ":")))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
