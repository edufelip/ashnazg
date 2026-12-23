"""Grade repeated reliability from a frozen task manifest and trial outcomes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..suite_evidence import STATES
from .contracts import SHA256_RE, identifier
from .replay import contains_credential_literal

MAX_REPLICAS = 1000
_VALID_STATUSES = set(STATES)
_REQUEST_KEYS = {"schema", "manifest", "trials"}
_MANIFEST_KEYS = {"tasks", "run_id", "manifest_sha256"}
_TASK_KEYS = {"task_id", "replicas", "seeds"}
_TRIAL_KEYS = {"task_id", "replica", "attempt", "status", "seed"}


@dataclass(frozen=True)
class _TaskSpec:
    task_id: str
    replicas: int
    seeds: tuple[int, ...] | None


def _safe_id(value: Any, name: str) -> str:
    safe = identifier(value)
    if contains_credential_literal(safe):
        raise ValueError(f"credential-like identifier in {name}")
    return safe


def _strict_int(value: Any, name: str) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer")
    return value


def _parse_manifest(manifest: Any) -> list[_TaskSpec]:
    if not isinstance(manifest, dict) or manifest.keys() - _MANIFEST_KEYS:
        raise ValueError("invalid manifest object")
    if "run_id" in manifest and manifest["run_id"] is not None:
        _safe_id(manifest["run_id"], "run_id")
    if "manifest_sha256" in manifest and manifest["manifest_sha256"] is not None:
        digest = manifest["manifest_sha256"]
        if not isinstance(digest, str) or SHA256_RE.fullmatch(digest) is None:
            raise ValueError("manifest_sha256 must be 64 lowercase hexadecimal characters")

    raw_tasks = manifest.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise ValueError("manifest.tasks must be a non-empty list")

    tasks: list[_TaskSpec] = []
    seen_ids: set[str] = set()
    for item in raw_tasks:
        if not isinstance(item, dict) or item.keys() - _TASK_KEYS:
            raise ValueError("invalid task entry in manifest")
        if "task_id" not in item or "replicas" not in item:
            raise ValueError("manifest task requires task_id and replicas")
        task_id = _safe_id(item["task_id"], "task_id")
        if task_id in seen_ids:
            raise ValueError(f"duplicate task_id in manifest: {task_id}")
        replicas = _strict_int(item["replicas"], "replicas")
        if not (1 <= replicas <= MAX_REPLICAS):
            raise ValueError(f"replicas must be between 1 and {MAX_REPLICAS}")
        seeds: tuple[int, ...] | None = None
        if "seeds" in item and item["seeds"] is not None:
            raw_seeds = item["seeds"]
            if not isinstance(raw_seeds, list) or len(raw_seeds) != replicas:
                raise ValueError("task seeds must be a list matching replicas length")
            seeds = tuple(_strict_int(seed, "seed") for seed in raw_seeds)
        seen_ids.add(task_id)
        tasks.append(_TaskSpec(task_id=task_id, replicas=replicas, seeds=seeds))
    return tasks


def _parse_trials(
    raw_trials: Any,
    task_map: dict[str, _TaskSpec],
) -> list[tuple[str, int, int, str, int | None]]:
    if not isinstance(raw_trials, list):
        raise ValueError("trials must be a list")

    parsed: list[tuple[str, int, int, str, int | None]] = []
    for item in raw_trials:
        if not isinstance(item, dict) or item.keys() - _TRIAL_KEYS:
            raise ValueError("invalid trial entry")
        if not {"task_id", "replica", "attempt", "status"} <= item.keys():
            raise ValueError("trial requires task_id, replica, attempt, and status")
        task_id = _safe_id(item["task_id"], "task_id")
        task = task_map.get(task_id)
        if task is None:
            raise ValueError(f"unknown task_id in trial: {task_id}")
        replica = _strict_int(item["replica"], "replica")
        if not (0 <= replica < task.replicas):
            raise ValueError(f"replica out of range for task {task_id}: {replica}")
        attempt = _strict_int(item["attempt"], "attempt")
        if attempt < 1:
            raise ValueError("attempt must be >= 1")
        status = item["status"]
        if not isinstance(status, str) or status not in _VALID_STATUSES:
            raise ValueError(f"invalid trial status: {status}")
        seed: int | None = None
        if "seed" in item and item["seed"] is not None:
            seed = _strict_int(item["seed"], "seed")
        parsed.append((task_id, replica, attempt, status, seed))
    return parsed


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate repeated reliability purely in memory from a manifest and trials."""

    if not isinstance(request, dict) or request.keys() - _REQUEST_KEYS:
        raise ValueError("invalid reliability request")
    if not _REQUEST_KEYS <= request.keys():
        raise ValueError("reliability request requires schema, manifest, and trials")
    if type(request.get("schema")) is not int or request["schema"] != 1:
        raise ValueError("reliability request requires schema 1")

    tasks = _parse_manifest(request["manifest"])
    task_map = {task.task_id: task for task in tasks}
    trials = _parse_trials(request["trials"], task_map)

    seen: dict[tuple[str, int, int], tuple[str, int | None]] = {}
    seen_values: dict[tuple[str, int, int], set[tuple[str, int | None]]] = {}
    retries_by_replica: dict[tuple[str, int], list[int]] = {}
    conflict_set: set[tuple[str, int, int, str]] = set()
    conflicted_attempts: set[tuple[str, int, int]] = set()
    conflicted_replicas: set[tuple[str, int]] = set()
    conflicted_tasks: set[str] = set()
    duplicate_identical_count = 0

    for task_id, replica, attempt, status, seed in trials:
        key = (task_id, replica, attempt)
        rep_key = (task_id, replica)
        task = task_map[task_id]
        expected_seed = task.seeds[replica] if task.seeds is not None else None

        if expected_seed is not None and seed != expected_seed:
            conflict_set.add((
                task_id,
                replica,
                attempt,
                "seed_missing" if seed is None else "seed_mismatch",
            ))
            conflicted_attempts.add(key)
            conflicted_replicas.add(rep_key)
            conflicted_tasks.add(task_id)

        if key in seen:
            if (status, seed) in seen_values[key]:
                duplicate_identical_count += 1
            else:
                seen_values[key].add((status, seed))
                conflict_set.add((task_id, replica, attempt, "conflicting_duplicate"))
                conflicted_attempts.add(key)
                conflicted_replicas.add(rep_key)
                conflicted_tasks.add(task_id)
        else:
            seen[key] = (status, seed)
            seen_values[key] = {(status, seed)}
            if attempt > 1:
                retries_by_replica.setdefault(rep_key, []).append(attempt)

    task_summaries: list[dict[str, Any]] = []
    failed_trials: list[dict[str, Any]] = []
    missing_trials: list[dict[str, Any]] = []
    recovered_retries: list[dict[str, Any]] = []

    for task in tasks:
        first_passes = 0
        first_failures = 0
        missing_count = 0
        conflict_count = 0
        recovered_count = 0

        for replica in range(task.replicas):
            rep_key = (task.task_id, replica)
            first_key = (task.task_id, replica, 1)

            if first_key in conflicted_attempts:
                conflict_count += 1
            else:
                if rep_key in conflicted_replicas:
                    conflict_count += 1
                if first_key not in seen:
                    missing_count += 1
                    missing_trials.append({"task_id": task.task_id, "replica": replica})
                elif seen[first_key][0] == "passed":
                    first_passes += 1
                else:
                    first_failures += 1
                    failed_trials.append({
                        "task_id": task.task_id,
                        "replica": replica,
                        "status": seen[first_key][0],
                    })

            if (
                first_key in seen
                and seen[first_key][0] != "passed"
                and rep_key not in conflicted_replicas
            ):
                passing_retries = [
                    attempt
                    for attempt in retries_by_replica.get(rep_key, ())
                    if (task.task_id, replica, attempt) not in conflicted_attempts
                    and seen[(task.task_id, replica, attempt)][0] == "passed"
                ]
                if passing_retries:
                    recovered_count += 1
                    recovered_retries.append({
                        "task_id": task.task_id,
                        "replica": replica,
                        "attempt": min(passing_retries),
                    })

        all_passed = (
            first_passes == task.replicas
            and missing_count == 0
            and conflict_count == 0
            and task.task_id not in conflicted_tasks
        )
        task_summaries.append({
            "task_id": task.task_id,
            "planned_trials": task.replicas,
            "first_passes": first_passes,
            "first_failures": first_failures,
            "missing_trials": missing_count,
            "conflict_trials": conflict_count,
            "recovered_retries": recovered_count,
            "first_pass_rate": first_passes / task.replicas,
            "all_passed": all_passed,
        })

    planned_tasks = len(tasks)
    planned_trials = sum(task.replicas for task in tasks)
    first_pass_count = sum(summary["first_passes"] for summary in task_summaries)
    all_pass_tasks = sum(1 for summary in task_summaries if summary["all_passed"])

    worst_cases = sorted(
        (
            {
                "task_id": summary["task_id"],
                "first_pass_rate": summary["first_pass_rate"],
                "first_passes": summary["first_passes"],
                "planned_trials": summary["planned_trials"],
                "missing_trials": summary["missing_trials"],
                "conflict_trials": summary["conflict_trials"],
            }
            for summary in task_summaries
            if not summary["all_passed"]
        ),
        key=lambda item: (item["first_pass_rate"], item["task_id"]),
    )

    conflicts = [
        {"task_id": tid, "replica": rep, "attempt": att, "reason": rsn}
        for tid, rep, att, rsn in sorted(conflict_set)
    ]

    if all_pass_tasks == planned_tasks and not missing_trials and not conflicts:
        outcome = "passed"
        reason: str | None = None
    elif missing_trials and not failed_trials and not conflicts:
        outcome = "inconclusive"
        reason = "missing_trials"
    else:
        outcome = "failed"
        if conflicts:
            reason = "conflicting_duplicates"
        elif failed_trials:
            reason = "task_unreliable"
        else:
            reason = "missing_trials"

    return {
        "schema": 1,
        "planned_tasks": planned_tasks,
        "planned_trials": planned_trials,
        "first_pass_count": first_pass_count,
        "first_pass_rate": first_pass_count / planned_trials,
        "all_pass_tasks": all_pass_tasks,
        "all_pass_rate": all_pass_tasks / planned_tasks,
        "duplicate_identical_count": duplicate_identical_count,
        "tasks": task_summaries,
        "failed_trials": failed_trials,
        "missing_trials": missing_trials,
        "recovered_retries": recovered_retries,
        "conflicts": conflicts,
        "worst_cases": worst_cases,
        "outcome": outcome,
        "reason": reason,
        "live_execution": "not_performed",
    }
