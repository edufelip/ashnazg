"""Measure time to verified work and host occupancy efficiency (K01).

Pure in-memory evaluation via :func:`evaluate` and :func:`compare_reports`.
Optional persistence helpers (:func:`load_request`, :func:`write_report`) live
separately so decisions never touch the filesystem, network, or devices.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..suite_io import decode, read
from .contracts import SAFE_ID_RE, write_json_atomic
from .replay import contains_credential_literal

SCHEMA_VERSION = 1

PHASES: tuple[str, ...] = (
    "enqueue",
    "admission",
    "provisioning",
    "build",
    "first_frame",
    "action",
    "independent_verification",
    "cleanup",
    "refill",
)
_LAUNCH_PHASES: tuple[str, ...] = ("admission", "provisioning", "build", "first_frame")
_END_TO_END_PHASES: tuple[str, ...] = (
    "enqueue",
    "admission",
    "provisioning",
    "build",
    "first_frame",
    "action",
    "independent_verification",
    "cleanup",
)
_PHASE_SET = frozenset(PHASES)
_TRIAL_STATUSES = frozenset({"passed", "failed", "blocked", "inconclusive", "canceled"})

_REQUEST_REQUIRED_KEYS = frozenset({
    "schema",
    "workload_id",
    "device_class",
    "starting_state",
    "planned_cases",
    "trials",
})
_REQUEST_OPTIONAL_KEYS = frozenset({
    "synthetic",
    "host_conditions",
    "clock_calibration",
    "baseline",
})
_REQUEST_KEYS = _REQUEST_REQUIRED_KEYS | _REQUEST_OPTIONAL_KEYS

_PLANNED_CASE_KEYS = frozenset({"case_id", "seed"})

_TRIAL_REQUIRED_KEYS = frozenset({
    "trial_id",
    "host_id",
    "case_id",
    "seed",
    "attempt",
    "status",
    "clock_domain",
    "occupied_start_s",
})
_TRIAL_OPTIONAL_KEYS = frozenset({"occupied_end_s", "phases"})
_TRIAL_KEYS = _TRIAL_REQUIRED_KEYS | _TRIAL_OPTIONAL_KEYS

_PHASE_REQUIRED_KEYS = frozenset({"start_s"})
_PHASE_OPTIONAL_KEYS = frozenset({"end_s"})
_PHASE_KEYS = _PHASE_REQUIRED_KEYS | _PHASE_OPTIONAL_KEYS

_CALIBRATION_KEYS = frozenset({"reference_domain", "offsets_seconds", "max_skew_seconds"})
_BASELINE_KEYS = frozenset({
    "first_frame_seconds",
    "end_to_end_seconds",
    "verified_work_per_occupied_hour",
})


@dataclass(frozen=True)
class _PhaseInterval:
    start_s: float
    end_s: float | None

    @property
    def duration_s(self) -> float | None:
        if self.end_s is None:
            return None
        return self.end_s - self.start_s


@dataclass(frozen=True)
class _Trial:
    trial_id: str
    host_id: str
    case_id: str
    seed: int
    attempt: int
    status: str
    clock_domain: str
    occupied_start_s: float
    occupied_end_s: float | None
    phases: dict[str, _PhaseInterval]


@dataclass(frozen=True)
class _Calibration:
    reference_domain: str
    offsets_seconds: dict[str, float]
    max_skew_seconds: float


def _reject_non_finite(value: Any) -> None:
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite float value is not allowed")
    elif isinstance(value, dict):
        for key, item in value.items():
            _reject_non_finite(key)
            _reject_non_finite(item)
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


def _finite_number(value: Any, name: str, *, allow_negative: bool = False) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"{name} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    if not allow_negative and number < 0.0:
        raise ValueError(f"{name} must be non-negative")
    return number


def _safe_id(value: Any, name: str) -> str:
    if not isinstance(value, str) or SAFE_ID_RE.fullmatch(value) is None:
        raise ValueError(f"{name} must be a bounded safe identifier")
    if contains_credential_literal(value):
        raise ValueError(f"credential-like literal in {name}")
    return value


def _parse_host_conditions(raw: Any) -> dict[str, str | int | float | bool]:
    if not isinstance(raw, dict):
        raise ValueError("host_conditions must be an object")
    result: dict[str, str | int | float | bool] = {}
    for raw_key, raw_val in raw.items():
        key = _safe_id(raw_key, "host_conditions key")
        if type(raw_val) is bool or type(raw_val) is int:
            result[key] = raw_val
        elif type(raw_val) is float:
            result[key] = _finite_number(raw_val, f"host_conditions[{key}]", allow_negative=True)
        elif isinstance(raw_val, str):
            result[key] = _safe_id(raw_val, f"host_conditions[{key}]")
        else:
            raise ValueError(f"host_conditions[{key}] must be a safe string, number, or boolean")
    return dict(sorted(result.items()))


def _parse_planned_cases(raw: Any) -> tuple[tuple[str, int], ...]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("planned_cases must be a non-empty list")
    parsed: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, dict) or item.keys() != _PLANNED_CASE_KEYS:
            raise ValueError(f"planned_cases[{idx}] must contain exactly case_id and seed")
        case_id = _safe_id(item["case_id"], f"planned_cases[{idx}].case_id")
        seed = _strict_int(item["seed"], f"planned_cases[{idx}].seed")
        key = (case_id, seed)
        if key in seen:
            raise ValueError(f"duplicate planned case: {key}")
        seen.add(key)
        parsed.append(key)
    return tuple(parsed)


def _parse_phases(raw: Any, trial_id: str) -> dict[str, _PhaseInterval]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"trials[{trial_id}].phases must be an object")
    unknown = raw.keys() - _PHASE_SET
    if unknown:
        raise ValueError(f"unknown phase names in trial {trial_id}: {', '.join(sorted(unknown))}")

    parsed: dict[str, _PhaseInterval] = {}
    prev_end_s: float | None = None
    for name in PHASES:
        if name not in raw:
            continue
        entry = raw[name]
        if not isinstance(entry, dict) or entry.keys() - _PHASE_KEYS:
            raise ValueError(f"invalid phase object '{name}' in trial {trial_id}")
        missing = _PHASE_REQUIRED_KEYS - entry.keys()
        if missing:
            raise ValueError(f"phase '{name}' in trial {trial_id} missing start_s")
        start_s = _finite_number(entry["start_s"], f"trials[{trial_id}].phases[{name}].start_s")
        if prev_end_s is not None and start_s < prev_end_s:
            raise ValueError(f"non-monotonic phase timestamp for '{name}' in trial {trial_id}")
        raw_end = entry.get("end_s")
        if raw_end is None:
            end_s: float | None = None
            prev_end_s = start_s
        else:
            end_s = _finite_number(raw_end, f"trials[{trial_id}].phases[{name}].end_s")
            if end_s < start_s:
                raise ValueError(f"phase '{name}' in trial {trial_id} has end_s < start_s")
            prev_end_s = end_s
        parsed[name] = _PhaseInterval(start_s=start_s, end_s=end_s)
    return parsed


def _parse_trials(raw: Any) -> tuple[_Trial, ...]:
    if not isinstance(raw, list):
        raise ValueError("trials must be a list")
    parsed: list[_Trial] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, dict) or item.keys() - _TRIAL_KEYS:
            raise ValueError(f"invalid trial object at index {idx}")
        missing = _TRIAL_REQUIRED_KEYS - item.keys()
        if missing:
            raise ValueError(
                f"trial at index {idx} missing required keys: {', '.join(sorted(missing))}"
            )
        trial_id = _safe_id(item["trial_id"], f"trials[{idx}].trial_id")
        if trial_id in seen_ids:
            raise ValueError(f"duplicate trial_id: {trial_id}")
        seen_ids.add(trial_id)

        host_id = _safe_id(item["host_id"], f"trials[{trial_id}].host_id")
        case_id = _safe_id(item["case_id"], f"trials[{trial_id}].case_id")
        seed = _strict_int(item["seed"], f"trials[{trial_id}].seed")
        attempt = _strict_int(item["attempt"], f"trials[{trial_id}].attempt")
        if attempt < 1:
            raise ValueError(f"trials[{trial_id}].attempt must be >= 1")
        status = item["status"]
        if not isinstance(status, str) or status not in _TRIAL_STATUSES:
            raise ValueError(f"invalid status in trial {trial_id}: {status}")
        clock_domain = _safe_id(item["clock_domain"], f"trials[{trial_id}].clock_domain")
        occupied_start_s = _finite_number(
            item["occupied_start_s"], f"trials[{trial_id}].occupied_start_s"
        )
        raw_end = item.get("occupied_end_s")
        if raw_end is None:
            occupied_end_s: float | None = None
        else:
            occupied_end_s = _finite_number(raw_end, f"trials[{trial_id}].occupied_end_s")
            if occupied_end_s < occupied_start_s:
                raise ValueError(f"trials[{trial_id}] has occupied_end_s < occupied_start_s")
        phases = _parse_phases(item.get("phases"), trial_id)
        parsed.append(
            _Trial(
                trial_id=trial_id,
                host_id=host_id,
                case_id=case_id,
                seed=seed,
                attempt=attempt,
                status=status,
                clock_domain=clock_domain,
                occupied_start_s=occupied_start_s,
                occupied_end_s=occupied_end_s,
                phases=phases,
            )
        )
    return tuple(sorted(parsed, key=lambda trial: trial.trial_id))


def _parse_calibration(raw: Any, observed_domains: set[str]) -> _Calibration | None:
    if raw is None:
        if len(observed_domains) > 1:
            raise ValueError("mixed clock domains require a clock_calibration record")
        return None
    if not isinstance(raw, dict) or raw.keys() != _CALIBRATION_KEYS:
        raise ValueError(
            "clock_calibration must contain reference_domain, offsets_seconds, and max_skew_seconds"
        )
    reference_domain = _safe_id(raw["reference_domain"], "clock_calibration.reference_domain")
    raw_offsets = raw["offsets_seconds"]
    if not isinstance(raw_offsets, dict) or not raw_offsets:
        raise ValueError("clock_calibration.offsets_seconds must be a non-empty object")
    offsets: dict[str, float] = {}
    for raw_domain, raw_offset in raw_offsets.items():
        domain = _safe_id(raw_domain, "clock_calibration.offsets_seconds key")
        offsets[domain] = _finite_number(
            raw_offset,
            f"clock_calibration.offsets_seconds[{domain}]",
            allow_negative=True,
        )
    max_skew_seconds = _finite_number(
        raw["max_skew_seconds"], "clock_calibration.max_skew_seconds"
    )
    if reference_domain not in offsets:
        raise ValueError(
            f"clock_calibration.reference_domain '{reference_domain}' must appear in offsets_seconds"
        )
    if offsets[reference_domain] != 0.0:
        raise ValueError(
            f"clock_calibration.offsets_seconds[{reference_domain}] must be 0.0"
        )
    missing_domains = observed_domains - offsets.keys()
    if missing_domains:
        raise ValueError(
            "clock_calibration missing offsets for domains: "
            + ", ".join(sorted(missing_domains))
        )
    return _Calibration(
        reference_domain=reference_domain,
        offsets_seconds=offsets,
        max_skew_seconds=max_skew_seconds,
    )


def _parse_baseline(raw: Any) -> dict[str, float | None] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or raw.keys() - _BASELINE_KEYS:
        raise ValueError("invalid baseline metrics object")
    result: dict[str, float | None] = {}
    for key in _BASELINE_KEYS:
        value = raw.get(key)
        if value is None:
            result[key] = None
        else:
            result[key] = _finite_number(value, f"baseline.{key}")
    return result


def _merge_intervals(intervals: list[tuple[float, float]]) -> list[list[float]]:
    if not intervals:
        return []
    ordered = sorted(intervals, key=lambda pair: (pair[0], pair[1]))
    merged: list[list[float]] = [[ordered[0][0], ordered[0][1]]]
    for start_s, end_s in ordered[1:]:
        if start_s <= merged[-1][1]:
            if end_s > merged[-1][1]:
                merged[-1][1] = end_s
        else:
            merged.append([start_s, end_s])
    return merged


def _summarize(values: list[float], missing_count: int) -> dict[str, Any]:
    if not values:
        return {
            "count": 0,
            "missing_count": missing_count,
            "median_seconds": None,
            "mean_seconds": None,
            "min_seconds": None,
            "max_seconds": None,
            "raw_samples": [],
        }
    return {
        "count": len(values),
        "missing_count": missing_count,
        "median_seconds": statistics.median(values),
        "mean_seconds": statistics.fmean(values),
        "min_seconds": min(values),
        "max_seconds": max(values),
        "raw_samples": list(values),
    }


def _extract_metrics(payload: Any, label: str) -> dict[str, float | None]:
    if not isinstance(payload, dict):
        raise ValueError(f"{label} must be an object")
    if "launch_to_first_frame_seconds" in payload:
        if not isinstance(payload["launch_to_first_frame_seconds"], dict) or not isinstance(
            payload.get("end_to_end_seconds"), dict
        ):
            raise ValueError(f"{label} report summary fields must be objects")
        return {
            "first_frame_seconds": payload["launch_to_first_frame_seconds"].get("median_seconds"),
            "end_to_end_seconds": payload["end_to_end_seconds"].get("median_seconds"),
            "verified_work_per_occupied_hour": payload.get("verified_work_per_occupied_hour"),
        }
    return {
        "first_frame_seconds": payload.get("first_frame_seconds"),
        "end_to_end_seconds": payload.get("end_to_end_seconds"),
        "verified_work_per_occupied_hour": payload.get("verified_work_per_occupied_hour"),
    }


def _validate_metric(value: Any, name: str) -> float | None:
    if value is None:
        return None
    return _finite_number(value, name, allow_negative=False)


def compare_reports(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
) -> dict[str, Any]:
    """Compare baseline and candidate timing metrics without masking regressions."""

    base = _extract_metrics(baseline, "baseline")
    cand = _extract_metrics(candidate, "candidate")
    base_ff = _validate_metric(base["first_frame_seconds"], "baseline.first_frame_seconds")
    cand_ff = _validate_metric(cand["first_frame_seconds"], "candidate.first_frame_seconds")
    base_e2e = _validate_metric(base["end_to_end_seconds"], "baseline.end_to_end_seconds")
    cand_e2e = _validate_metric(cand["end_to_end_seconds"], "candidate.end_to_end_seconds")
    base_tph = _validate_metric(
        base["verified_work_per_occupied_hour"], "baseline.verified_work_per_occupied_hour"
    )
    cand_tph = _validate_metric(
        cand["verified_work_per_occupied_hour"], "candidate.verified_work_per_occupied_hour"
    )

    ff_delta = (cand_ff - base_ff) if (cand_ff is not None and base_ff is not None) else None
    e2e_delta = (cand_e2e - base_e2e) if (cand_e2e is not None and base_e2e is not None) else None
    first_frame_improved = (
        cand_ff is not None
        and base_ff is not None
        and cand_ff < base_ff
        and not math.isclose(cand_ff, base_ff, rel_tol=0.0, abs_tol=1e-9)
    )

    if cand_e2e is None or base_e2e is None:
        verdict = "inconclusive"
        reason = "missing_end_to_end_measurement"
        end_to_end_improved = False
    elif math.isclose(cand_e2e, base_e2e, rel_tol=0.0, abs_tol=1e-9):
        verdict = "unchanged"
        reason = "end_to_end_unchanged"
        end_to_end_improved = False
    elif cand_e2e > base_e2e:
        verdict = "regression"
        reason = "end_to_end_slower"
        end_to_end_improved = False
    else:
        verdict = "improved"
        reason = "end_to_end_faster"
        end_to_end_improved = True

    return {
        "baseline_first_frame_seconds": base_ff,
        "candidate_first_frame_seconds": cand_ff,
        "first_frame_delta_seconds": ff_delta,
        "baseline_end_to_end_seconds": base_e2e,
        "candidate_end_to_end_seconds": cand_e2e,
        "end_to_end_delta_seconds": e2e_delta,
        "baseline_verified_work_per_occupied_hour": base_tph,
        "candidate_verified_work_per_occupied_hour": cand_tph,
        "first_frame_improved": first_frame_improved,
        "end_to_end_improved": end_to_end_improved,
        "verdict": verdict,
        "reason": reason,
    }


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate time-to-verified-work metrics purely in memory.

    Never mutates *request* and performs zero filesystem, network, or subprocess I/O.
    """

    if not isinstance(request, dict) or request.keys() - _REQUEST_KEYS:
        raise ValueError("invalid verified-time request")
    missing = _REQUEST_REQUIRED_KEYS - request.keys()
    if missing:
        raise ValueError(f"verified-time request missing keys: {', '.join(sorted(missing))}")
    _reject_non_finite(request)

    schema = _strict_int(request["schema"], "schema")
    if schema != SCHEMA_VERSION:
        raise ValueError(f"unsupported schema version: {schema}")

    workload_id = _safe_id(request["workload_id"], "workload_id")
    device_class = _safe_id(request["device_class"], "device_class")
    starting_state = _safe_id(request["starting_state"], "starting_state")
    synthetic = _strict_bool(request.get("synthetic", True), "synthetic")
    host_conditions = (
        _parse_host_conditions(request["host_conditions"])
        if request.get("host_conditions") is not None
        else {}
    )
    planned_cases = _parse_planned_cases(request["planned_cases"])
    planned_set = set(planned_cases)
    trials = _parse_trials(request["trials"])
    observed_domains = {trial.clock_domain for trial in trials}
    calibration = _parse_calibration(request.get("clock_calibration"), observed_domains)
    baseline = _parse_baseline(request.get("baseline"))

    host_raw_intervals: dict[str, list[tuple[float, float]]] = {}
    incomplete_intervals: list[dict[str, Any]] = []
    missing_measurements: list[str] = []
    exclusions: list[dict[str, Any]] = []

    first_attempts: dict[tuple[str, int], list[_Trial]] = {}
    incomplete_trial_ids: set[str] = set()
    trial_measurements: list[
        tuple[str, dict[str, float], float | None, float | None, float | None]
    ] = []
    queue_values: list[float] = []
    queue_missing = 0
    first_frame_values: list[float] = []
    first_frame_missing = 0
    e2e_values: list[float] = []
    e2e_missing = 0
    phase_values: dict[str, list[float]] = {phase: [] for phase in PHASES}
    phase_missing: dict[str, int] = {phase: 0 for phase in PHASES}
    raw_samples: list[dict[str, Any]] = []

    for trial in trials:
        offset = calibration.offsets_seconds[trial.clock_domain] if calibration else 0.0
        norm_start = trial.occupied_start_s + offset
        norm_end = (trial.occupied_end_s + offset) if trial.occupied_end_s is not None else None

        host_raw_intervals.setdefault(trial.host_id, [])
        if norm_end is None:
            incomplete_trial_ids.add(trial.trial_id)
            incomplete_intervals.append({
                "trial_id": trial.trial_id,
                "host_id": trial.host_id,
                "occupied_start_s": norm_start,
                "occupied_end_s": None,
                "reason": "incomplete_occupancy_interval",
            })
            missing_measurements.append(f"trial:{trial.trial_id}:incomplete_occupancy")
        else:
            host_raw_intervals[trial.host_id].append((norm_start, norm_end))

        case_key = (trial.case_id, trial.seed)
        if case_key not in planned_set:
            exclusions.append({
                "trial_id": trial.trial_id,
                "case_id": trial.case_id,
                "seed": trial.seed,
                "attempt": trial.attempt,
                "reason": "unplanned_case",
            })
        elif trial.attempt >= 2:
            exclusions.append({
                "trial_id": trial.trial_id,
                "case_id": trial.case_id,
                "seed": trial.seed,
                "attempt": trial.attempt,
                "reason": "retry_attempt",
            })
        else:
            first_attempts.setdefault(case_key, []).append(trial)

        phase_durations: dict[str, float] = {}
        for phase_name in PHASES:
            interval = trial.phases.get(phase_name)
            if interval is not None and interval.duration_s is not None:
                phase_durations[phase_name] = interval.duration_s

        queue_latency = phase_durations.get("enqueue")

        launch_present = [name for name in _LAUNCH_PHASES if name in trial.phases]
        launch_incomplete = any(
            trial.phases[name].duration_s is None for name in launch_present
        )
        if "first_frame" in phase_durations and not launch_incomplete:
            launch_to_ff: float | None = sum(
                phase_durations[name] for name in launch_present if name in phase_durations
            )
        else:
            launch_to_ff = None

        verification_s = phase_durations.get("independent_verification")
        cleanup_s = phase_durations.get("cleanup")

        e2e_present = [name for name in _END_TO_END_PHASES if name in trial.phases]
        e2e_incomplete = [
            name for name in e2e_present if trial.phases[name].duration_s is None
        ]
        if cleanup_s is None:
            end_to_end_s: float | None = None
            incomplete_trial_ids.add(trial.trial_id)
            missing_measurements.append(f"trial:{trial.trial_id}:unobserved_cleanup")
            for name in e2e_incomplete:
                if name != "cleanup":
                    missing_measurements.append(f"trial:{trial.trial_id}:incomplete_phase:{name}")
        elif e2e_incomplete:
            end_to_end_s = None
            incomplete_trial_ids.add(trial.trial_id)
            for name in e2e_incomplete:
                missing_measurements.append(f"trial:{trial.trial_id}:incomplete_phase:{name}")
        else:
            end_to_end_s = sum(phase_durations[name] for name in e2e_present)

        trial_measurements.append(
            (trial.trial_id, phase_durations, queue_latency, launch_to_ff, end_to_end_s)
        )

        raw_samples.append({
            "trial_id": trial.trial_id,
            "host_id": trial.host_id,
            "case_id": trial.case_id,
            "seed": trial.seed,
            "attempt": trial.attempt,
            "status": trial.status,
            "clock_domain": trial.clock_domain,
            "occupied_start_s": norm_start,
            "occupied_end_s": norm_end,
            "queue_latency_seconds": queue_latency,
            "launch_to_first_frame_seconds": launch_to_ff,
            "verification_seconds": verification_s,
            "cleanup_seconds": cleanup_s,
            "end_to_end_seconds": end_to_end_s,
            "phases_seconds": {
                name: (
                    trial.phases[name].duration_s
                    if name in trial.phases
                    else None
                )
                for name in PHASES
                if name in trial.phases
            },
        })

    verified_first_attempt_cases = 0
    sampled_trial_ids: set[str] = set()
    for case_key in sorted(first_attempts):
        group = first_attempts[case_key]
        if len(group) > 1:
            has_non_pass = any(t.status != "passed" for t in group)
            reason = "conflicting_first_attempt" if has_non_pass else "duplicate_first_attempt"
            excluded = group if has_non_pass else group[1:]
            for extra in excluded:
                exclusions.append({
                    "trial_id": extra.trial_id,
                    "case_id": extra.case_id,
                    "seed": extra.seed,
                    "attempt": extra.attempt,
                    "reason": reason,
                })
        if all(t.status == "passed" for t in group):
            winner = group[0]
            sampled_trial_ids.add(winner.trial_id)
            if winner.trial_id in incomplete_trial_ids:
                exclusions.append({
                    "trial_id": winner.trial_id,
                    "case_id": winner.case_id,
                    "seed": winner.seed,
                    "attempt": winner.attempt,
                    "reason": "incomplete_trial",
                })
            else:
                verified_first_attempt_cases += 1

    for trial_id, phase_durations, queue_latency, launch_to_ff, end_to_end_s in trial_measurements:
        if trial_id not in sampled_trial_ids:
            continue
        for phase_name in PHASES:
            if phase_name in phase_durations:
                phase_values[phase_name].append(phase_durations[phase_name])
            else:
                phase_missing[phase_name] += 1
        if queue_latency is None:
            queue_missing += 1
        else:
            queue_values.append(queue_latency)
        if launch_to_ff is None:
            first_frame_missing += 1
        else:
            first_frame_values.append(launch_to_ff)
        if end_to_end_s is None:
            e2e_missing += 1
        else:
            e2e_values.append(end_to_end_s)

    per_host_occupancy: dict[str, dict[str, Any]] = {}
    occupied_host_seconds = 0.0
    for host_id in sorted(host_raw_intervals):
        merged = _merge_intervals(host_raw_intervals[host_id])
        host_seconds = sum(end_s - start_s for start_s, end_s in merged)
        occupied_host_seconds += host_seconds
        per_host_occupancy[host_id] = {
            "merged_intervals": merged,
            "occupied_seconds": host_seconds,
            "raw_interval_count": len(host_raw_intervals[host_id]),
        }

    occupied_host_hours = occupied_host_seconds / 3600.0
    verified_work_per_hour: float | None = (
        verified_first_attempt_cases / occupied_host_hours
        if occupied_host_hours > 0.0 and not incomplete_intervals
        else None
    )

    queue_summary = _summarize(queue_values, queue_missing)
    first_frame_summary = _summarize(first_frame_values, first_frame_missing)
    e2e_summary = _summarize(e2e_values, e2e_missing)
    phase_breakdown = {
        phase: _summarize(phase_values[phase], phase_missing[phase])
        for phase in PHASES
    }

    comparison: dict[str, Any] | None = None
    if baseline is not None:
        comparison = compare_reports(
            baseline,
            {
                "first_frame_seconds": first_frame_summary["median_seconds"],
                "end_to_end_seconds": e2e_summary["median_seconds"],
                "verified_work_per_occupied_hour": verified_work_per_hour,
            },
        )

    if comparison is not None and comparison["verdict"] == "regression":
        outcome = "failed"
    elif (
        incomplete_intervals
        or missing_measurements
        or occupied_host_seconds == 0.0
        or (comparison is not None and comparison["verdict"] == "inconclusive")
    ):
        outcome = "inconclusive"
    else:
        outcome = "passed"

    return {
        "schema": SCHEMA_VERSION,
        "live_execution": "not_performed",
        "synthetic_arithmetic_only": synthetic,
        "workload_id": workload_id,
        "device_class": device_class,
        "starting_state": starting_state,
        "host_conditions": host_conditions,
        "clock_calibration": (
            {
                "reference_domain": calibration.reference_domain,
                "offsets_seconds": dict(sorted(calibration.offsets_seconds.items())),
                "max_skew_seconds": calibration.max_skew_seconds,
            }
            if calibration is not None
            else None
        ),
        "units": {
            "time": "seconds",
            "throughput": "verified_tasks_per_occupied_host_hour",
        },
        "occupied_host_seconds": occupied_host_seconds,
        "occupied_host_hours": occupied_host_hours,
        "verified_work_per_occupied_hour": verified_work_per_hour,
        "per_host_occupancy": per_host_occupancy,
        "denominators": {
            "planned_cases": len(planned_cases),
            "verified_first_attempt_cases": verified_first_attempt_cases,
            "occupied_host_seconds": occupied_host_seconds,
            "occupied_host_hours": occupied_host_hours,
        },
        "queue_latency_seconds": queue_summary,
        "launch_to_first_frame_seconds": first_frame_summary,
        "end_to_end_seconds": e2e_summary,
        "phase_breakdown": phase_breakdown,
        "incomplete_intervals": sorted(
            incomplete_intervals, key=lambda item: (item["trial_id"], item["host_id"])
        ),
        "missing_measurements": sorted(set(missing_measurements)),
        "exclusions": sorted(
            exclusions, key=lambda item: (item["trial_id"], item["reason"])
        ),
        "raw_samples": raw_samples,
        "comparison": comparison,
        "outcome": outcome,
    }


def load_request(path: str | Path) -> dict[str, Any]:
    """Load a bounded JSON verified-time request payload from disk."""

    source = Path(path)
    if source.is_symlink() or not source.is_file():
        raise ValueError("request file must be a regular non-symlink file")
    data = decode(read(source))
    if not isinstance(data, dict):
        raise ValueError("request file must contain a JSON object")
    return data


def write_report(path: str | Path, payload: dict[str, Any]) -> Path:
    """Atomically write a canonical JSON verified-time report to disk."""

    if not isinstance(payload, dict):
        raise ValueError("report payload must be a JSON object")
    return write_json_atomic(path, payload)
