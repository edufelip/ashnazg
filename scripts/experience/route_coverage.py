"""Offline mixed tool and UI route coverage evaluator (F07).

Zero import-time side effects. ``evaluate(request)`` is pure in-memory and
never mutates its input or performs filesystem, network, subprocess, or device
I/O. Filesystem access lives exclusively in ``load_request`` and
``write_report_atomic``.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
from pathlib import Path
from typing import Any

from scripts.flow_spec import FlowError, parse_flow

from .replay import contains_credential_literal

SCHEMA_VERSION = 1
_MAX_REQUEST_BYTES = 1024 * 1024

ALLOWED_ROUTES = frozenset({"ui", "fixture_setup", "service_read", "service_write"})
RECORDED_BY_VALUES = frozenset({"adapter_boundary", "agent_claim"})
_COMPACT_INSERTED_BY_MAP: dict[str | None, str | None] = {
    "setup": "fixture_setup",
    "fixture_setup": "fixture_setup",
    "service_read": "service_read",
    "service_write": "service_write",
    "ui": "ui",
    None: None,
}

_COMPACT_GIVEN_KEYS = frozenset({"required_route", "inserted_by", "observed", "actions"})
_COMPACT_WRAPPED_KEYS = frozenset({"schema", "given"})
_COMPACT_TOP_LEVEL_KEYS = frozenset({"schema", *_COMPACT_GIVEN_KEYS})

_RICH_TOP_LEVEL_SINGLE_KEYS = frozenset({"schema", "flow", "requirements", "adapter_events"})
_RICH_TOP_LEVEL_RUNS_KEYS = frozenset({"schema", "flow", "requirements", "runs"})
_MINIMAL_FLOW_KEYS = frozenset({"case_id", "steps"})
_MINIMAL_FLOW_STEP_KEYS = frozenset({"step_id", "action"})
_REQUIREMENT_KEYS = frozenset(
    {"step_id", "goal_id", "required_route", "allowed_routes", "required_actions", "outcome_observed"}
)
_EVENT_KEYS = frozenset(
    {"event_id", "step_id", "goal_id", "recorded_by", "route", "action", "is_seeding", "observed_effect"}
)
_RUN_KEYS = frozenset({"run_id", "label", "adapter_events", "outcome_observed"})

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


def _check_no_secrets(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            key_text = str(key).casefold()
            if any(part in key_text for part in _SECRET_KEY_SUBSTRINGS):
                raise ValueError("credential-like key is not allowed in route-coverage request")
            _check_no_secrets(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_no_secrets(item)
    elif isinstance(value, str):
        if _TOKEN_PREFIX_RE.search(value) is not None:
            raise ValueError("credential token prefix is not allowed in route-coverage request")
    if contains_credential_literal(value):
        raise ValueError("credential literal is not allowed in route-coverage request")


def _strict_bool(value: Any, field: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field} must be a boolean")
    return value


def _strict_nonempty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _strict_route(value: Any, field: str, *, allow_none: bool = False) -> str | None:
    if value is None and allow_none:
        return None
    if not isinstance(value, str) or value not in ALLOWED_ROUTES:
        raise ValueError(
            f"{field} must be one of {sorted(ALLOWED_ROUTES)}"
            + (" or null" if allow_none else "")
        )
    return value


def _reject_unknown_keys(obj: dict[str, Any], allowed: frozenset[str], context: str) -> None:
    unknown = set(obj) - allowed
    if unknown:
        raise ValueError(f"{context} contains unknown keys: {', '.join(sorted(unknown))}")


def _empty_coverage() -> dict[str, int]:
    return {
        "ui": 0,
        "fixture_setup": 0,
        "service_read": 0,
        "service_write": 0,
        "unattributed": 0,
    }


def _is_subsequence(required: list[str], observed: list[str]) -> bool:
    pos = 0
    for action in observed:
        if action == required[pos]:
            pos += 1
            if pos == len(required):
                return True
    return pos == len(required)


def _parse_frozen_flow_steps(raw_flow: Any) -> set[str]:
    if not isinstance(raw_flow, dict):
        raise ValueError("flow must be an object")
    if "requires" in raw_flow or "schema" in raw_flow:
        try:
            parsed = parse_flow(raw_flow)
        except FlowError as exc:
            raise ValueError(f"invalid frozen flow: {exc}") from exc
        return {step.id for step in parsed.steps}

    _reject_unknown_keys(raw_flow, _MINIMAL_FLOW_KEYS, "flow")
    if "case_id" in raw_flow:
        _strict_nonempty_str(raw_flow["case_id"], "flow.case_id")
    raw_steps = raw_flow.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ValueError("flow.steps must be a non-empty list")
    step_ids: set[str] = set()
    for idx, step in enumerate(raw_steps):
        if not isinstance(step, dict):
            raise ValueError(f"flow.steps[{idx}] must be an object")
        _reject_unknown_keys(step, _MINIMAL_FLOW_STEP_KEYS, f"flow.steps[{idx}]")
        step_id = _strict_nonempty_str(step.get("step_id"), f"flow.steps[{idx}].step_id")
        _strict_nonempty_str(step.get("action"), f"flow.steps[{idx}].action")
        if step_id in step_ids:
            raise ValueError(f"duplicate step_id in flow: {step_id}")
        step_ids.add(step_id)
    return step_ids


def _parse_requirements(raw_reqs: Any, valid_step_ids: set[str]) -> list[dict[str, Any]]:
    if not isinstance(raw_reqs, list) or not raw_reqs:
        raise ValueError("requirements must be a non-empty list")
    seen_goals: set[str] = set()
    requirements: list[dict[str, Any]] = []
    for idx, raw in enumerate(raw_reqs):
        if not isinstance(raw, dict):
            raise ValueError(f"requirements[{idx}] must be an object")
        _reject_unknown_keys(raw, _REQUIREMENT_KEYS, f"requirements[{idx}]")
        step_id = _strict_nonempty_str(raw.get("step_id"), f"requirements[{idx}].step_id")
        if step_id not in valid_step_ids:
            raise ValueError(f"requirements[{idx}].step_id is not declared in flow: {step_id}")
        goal_id = _strict_nonempty_str(raw.get("goal_id"), f"requirements[{idx}].goal_id")
        if goal_id in seen_goals:
            raise ValueError(f"duplicate goal_id in requirements: {goal_id}")
        seen_goals.add(goal_id)
        required_route = _strict_route(raw.get("required_route"), f"requirements[{idx}].required_route")
        assert required_route is not None
        outcome_observed = _strict_bool(
            raw.get("outcome_observed"), f"requirements[{idx}].outcome_observed"
        )

        if "allowed_routes" in raw:
            raw_allowed = raw["allowed_routes"]
            if not isinstance(raw_allowed, list) or not raw_allowed:
                raise ValueError(f"requirements[{idx}].allowed_routes must be a non-empty list")
            allowed_routes: list[str] = []
            for r_idx, route in enumerate(raw_allowed):
                checked = _strict_route(
                    route, f"requirements[{idx}].allowed_routes[{r_idx}]"
                )
                assert checked is not None
                if checked in allowed_routes:
                    raise ValueError(
                        f"duplicate route in requirements[{idx}].allowed_routes: {checked}"
                    )
                allowed_routes.append(checked)
            if required_route not in allowed_routes:
                raise ValueError(
                    f"requirements[{idx}].required_route must be included in allowed_routes"
                )
        else:
            allowed_routes = [required_route]

        if "required_actions" in raw:
            raw_actions = raw["required_actions"]
            if not isinstance(raw_actions, list):
                raise ValueError(f"requirements[{idx}].required_actions must be a list")
            required_actions = [
                _strict_nonempty_str(action, f"requirements[{idx}].required_actions[{a_idx}]")
                for a_idx, action in enumerate(raw_actions)
            ]
        else:
            required_actions = []

        requirements.append(
            {
                "step_id": step_id,
                "goal_id": goal_id,
                "required_route": required_route,
                "allowed_routes": allowed_routes,
                "required_actions": required_actions,
                "outcome_observed": outcome_observed,
            }
        )
    return requirements


def _parse_events(
    raw_events: Any, valid_step_ids: set[str], context: str
) -> list[dict[str, Any]]:
    if not isinstance(raw_events, list):
        raise ValueError(f"{context} must be a list")
    seen_event_ids: set[str] = set()
    events: list[dict[str, Any]] = []
    for idx, raw in enumerate(raw_events):
        if not isinstance(raw, dict):
            raise ValueError(f"{context}[{idx}] must be an object")
        _reject_unknown_keys(raw, _EVENT_KEYS, f"{context}[{idx}]")
        event_id = _strict_nonempty_str(raw.get("event_id"), f"{context}[{idx}].event_id")
        if event_id in seen_event_ids:
            raise ValueError(f"duplicate event_id in {context}: {event_id}")
        seen_event_ids.add(event_id)
        step_id = _strict_nonempty_str(raw.get("step_id"), f"{context}[{idx}].step_id")
        if step_id not in valid_step_ids:
            raise ValueError(f"{context}[{idx}].step_id is not declared in flow: {step_id}")
        goal_id = _strict_nonempty_str(raw.get("goal_id"), f"{context}[{idx}].goal_id")
        recorded_by = raw.get("recorded_by")
        if not isinstance(recorded_by, str) or recorded_by not in RECORDED_BY_VALUES:
            raise ValueError(
                f"{context}[{idx}].recorded_by must be one of {sorted(RECORDED_BY_VALUES)}"
            )
        route = _strict_route(raw.get("route"), f"{context}[{idx}].route", allow_none=True)
        action = _strict_nonempty_str(raw.get("action"), f"{context}[{idx}].action")
        is_seeding = _strict_bool(raw.get("is_seeding"), f"{context}[{idx}].is_seeding")
        observed_effect = _strict_bool(
            raw.get("observed_effect"), f"{context}[{idx}].observed_effect"
        )
        events.append(
            {
                "event_id": event_id,
                "step_id": step_id,
                "goal_id": goal_id,
                "recorded_by": recorded_by,
                "route": route,
                "action": action,
                "is_seeding": is_seeding,
                "observed_effect": observed_effect,
            }
        )
    return events


def _evaluate_goal(
    req: dict[str, Any],
    events: list[dict[str, Any]],
    outcome_override: bool | None = None,
) -> dict[str, Any]:
    goal_events = [
        e for e in events if e["goal_id"] == req["goal_id"] and e["step_id"] == req["step_id"]
    ]
    agent_claims = [e for e in goal_events if e["recorded_by"] != "adapter_boundary"]
    boundary_events = [e for e in goal_events if e["recorded_by"] == "adapter_boundary"]
    unattributed = [e for e in boundary_events if e["route"] is None]
    attributed = [e for e in boundary_events if e["route"] is not None]

    observed_routes = sorted({str(e["route"]) for e in attributed})
    allowed_set = set(req["allowed_routes"])
    disallowed_routes = sorted(r for r in observed_routes if r not in allowed_set)
    required_route = req["required_route"]

    outcome_proven = (
        outcome_override if outcome_override is not None else req["outcome_observed"]
    )

    if required_route == "ui":
        candidates = [e for e in attributed if e["route"] == "ui" and e["is_seeding"] is False]
    else:
        candidates = [e for e in attributed if e["route"] == required_route]

    if not candidates:
        route_proven = False
        if required_route == "ui" and any(
            e["route"] == "fixture_setup" or e["is_seeding"] is True for e in attributed
        ):
            reason = "seeding_cannot_prove_ui"
        elif required_route == "ui" and any(e["route"] == "service_write" for e in attributed):
            reason = "shortcut_rejected"
        elif attributed:
            reason = "route_mismatch"
        elif unattributed:
            reason = "missing_route_origin"
        elif agent_claims:
            reason = "agent_claim_ignored"
        else:
            reason = "missing_route_origin"
    elif disallowed_routes:
        route_proven = False
        reason = "disallowed_route_observed"
    else:
        required_actions = req["required_actions"]
        if required_actions:
            candidate_actions = [e["action"] for e in candidates]
            if _is_subsequence(required_actions, candidate_actions):
                route_proven = True
                reason = "route_matched"
            else:
                route_proven = False
                reason = "missing_required_actions"
        else:
            route_proven = True
            reason = "route_matched"

    if route_proven and not outcome_proven:
        reason = "outcome_not_observed"

    verified = outcome_proven and route_proven
    return {
        "goal_id": req["goal_id"],
        "step_id": req["step_id"],
        "required_route": required_route,
        "allowed_routes": list(req["allowed_routes"]),
        "observed_routes": observed_routes,
        "disallowed_routes_observed": disallowed_routes,
        "outcome_proven": outcome_proven,
        "route_proven": route_proven,
        "verified": verified,
        "reason": reason,
        "agent_claims_ignored": len(agent_claims),
        "unattributed_events": len(unattributed),
    }


def _evaluate_run_events(
    requirements: list[dict[str, Any]],
    events: list[dict[str, Any]],
    outcome_overrides: dict[str, bool] | None = None,
) -> dict[str, Any]:
    coverage = _empty_coverage()
    agent_claims_ignored = 0
    unattributed_events = 0
    for event in events:
        if event["recorded_by"] != "adapter_boundary":
            agent_claims_ignored += 1
            continue
        if event["route"] is None:
            unattributed_events += 1
            coverage["unattributed"] += 1
        else:
            coverage[event["route"]] += 1

    overrides = outcome_overrides or {}
    goals = [
        _evaluate_goal(req, events, overrides.get(req["goal_id"])) for req in requirements
    ]

    outcome_proven = all(g["outcome_proven"] for g in goals)
    route_proven = all(g["route_proven"] for g in goals)
    verified = all(g["verified"] for g in goals)

    if verified:
        outcome = "passed"
    elif outcome_proven and all(
        g["verified"] or g["reason"] == "missing_route_origin" for g in goals
    ):
        outcome = "inconclusive"
    else:
        outcome = "failed"

    return {
        "outcome_proven": outcome_proven,
        "route_proven": route_proven,
        "verified": verified,
        "outcome": outcome,
        "agent_claims_ignored": agent_claims_ignored,
        "unattributed_events": unattributed_events,
        "coverage": coverage,
        "goals": goals,
    }


def _evaluate_compact(compact: dict[str, Any]) -> dict[str, Any]:
    required_route = _strict_route(compact.get("required_route"), "required_route")
    assert required_route is not None
    raw_inserted_by = compact.get("inserted_by")
    if raw_inserted_by is not None and not isinstance(raw_inserted_by, str):
        raise ValueError("inserted_by must be a string or null")
    if raw_inserted_by not in _COMPACT_INSERTED_BY_MAP:
        raise ValueError(
            f"inserted_by must be one of {sorted(k for k in _COMPACT_INSERTED_BY_MAP if k is not None)} or null"
        )
    mapped_route = _COMPACT_INSERTED_BY_MAP[raw_inserted_by]
    observed = _strict_bool(compact.get("observed"), "observed")
    raw_actions = compact.get("actions", [])
    if not isinstance(raw_actions, list) or any(not isinstance(a, str) for a in raw_actions):
        raise ValueError("actions must be a list of strings")

    req = {
        "step_id": "compact-step",
        "goal_id": "compact-goal",
        "required_route": required_route,
        "allowed_routes": [required_route],
        "required_actions": [],
        "outcome_observed": observed,
    }
    events: list[dict[str, Any]] = []
    if mapped_route is not None or raw_actions:
        if raw_actions:
            for idx, action in enumerate(raw_actions):
                events.append(
                    {
                        "event_id": f"compact-{idx}",
                        "step_id": "compact-step",
                        "goal_id": "compact-goal",
                        "recorded_by": "adapter_boundary",
                        "route": mapped_route,
                        "action": action,
                        "is_seeding": raw_inserted_by in {"setup", "fixture_setup"},
                        "observed_effect": observed,
                    }
                )
        else:
            events.append(
                {
                    "event_id": "compact-0",
                    "step_id": "compact-step",
                    "goal_id": "compact-goal",
                    "recorded_by": "adapter_boundary",
                    "route": mapped_route,
                    "action": f"inserted_by:{raw_inserted_by}",
                    "is_seeding": raw_inserted_by in {"setup", "fixture_setup"},
                    "observed_effect": observed,
                }
            )

    result = _evaluate_run_events([req], events)
    return {
        "schema": SCHEMA_VERSION,
        "mode": "compact",
        **result,
        "live_execution": "not_performed",
    }


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate mixed tool and UI route coverage purely in memory."""

    if not isinstance(request, dict):
        raise ValueError("route-coverage request must be an object")
    _check_no_secrets(request)

    schema = request.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ValueError("route-coverage request requires integer schema 1")

    if "given" in request:
        _reject_unknown_keys(request, _COMPACT_WRAPPED_KEYS, "route-coverage request")
        given = request["given"]
        if not isinstance(given, dict):
            raise ValueError("given must be an object")
        _reject_unknown_keys(given, _COMPACT_GIVEN_KEYS, "given")
        return _evaluate_compact(given)

    if "required_route" in request:
        _reject_unknown_keys(request, _COMPACT_TOP_LEVEL_KEYS, "route-coverage request")
        compact = {k: v for k, v in request.items() if k != "schema"}
        return _evaluate_compact(compact)

    has_events = "adapter_events" in request
    has_runs = "runs" in request
    if has_events and has_runs:
        raise ValueError("route-coverage request must not specify both adapter_events and runs")
    if not has_events and not has_runs:
        raise ValueError("route-coverage request must specify flow/requirements with adapter_events or runs")

    if has_events:
        _reject_unknown_keys(request, _RICH_TOP_LEVEL_SINGLE_KEYS, "route-coverage request")
        valid_step_ids = _parse_frozen_flow_steps(request.get("flow"))
        requirements = _parse_requirements(request.get("requirements"), valid_step_ids)
        events = _parse_events(request.get("adapter_events"), valid_step_ids, "adapter_events")
        result = _evaluate_run_events(requirements, events)
        return {
            "schema": SCHEMA_VERSION,
            "mode": "single",
            **result,
            "live_execution": "not_performed",
        }

    _reject_unknown_keys(request, _RICH_TOP_LEVEL_RUNS_KEYS, "route-coverage request")
    valid_step_ids = _parse_frozen_flow_steps(request.get("flow"))
    requirements = _parse_requirements(request.get("requirements"), valid_step_ids)
    valid_goal_ids = {req["goal_id"] for req in requirements}

    raw_runs = request.get("runs")
    if not isinstance(raw_runs, list) or not raw_runs:
        raise ValueError("runs must be a non-empty list")

    seen_run_ids: set[str] = set()
    evaluated_runs: list[dict[str, Any]] = []
    total_coverage = _empty_coverage()
    total_claims = 0
    total_unattributed = 0

    for idx, raw_run in enumerate(raw_runs):
        if not isinstance(raw_run, dict):
            raise ValueError(f"runs[{idx}] must be an object")
        _reject_unknown_keys(raw_run, _RUN_KEYS, f"runs[{idx}]")
        run_id = _strict_nonempty_str(raw_run.get("run_id"), f"runs[{idx}].run_id")
        if run_id in seen_run_ids:
            raise ValueError(f"duplicate run_id in runs: {run_id}")
        seen_run_ids.add(run_id)
        label = (
            _strict_nonempty_str(raw_run["label"], f"runs[{idx}].label")
            if "label" in raw_run
            else run_id
        )
        events = _parse_events(
            raw_run.get("adapter_events"),
            valid_step_ids,
            f"runs[{idx}].adapter_events",
        )
        overrides: dict[str, bool] = {}
        if "outcome_observed" in raw_run:
            raw_overrides = raw_run["outcome_observed"]
            if not isinstance(raw_overrides, dict):
                raise ValueError(f"runs[{idx}].outcome_observed must be an object")
            for gid, val in raw_overrides.items():
                if gid not in valid_goal_ids:
                    raise ValueError(
                        f"runs[{idx}].outcome_observed references unknown goal_id: {gid}"
                    )
                overrides[gid] = _strict_bool(val, f"runs[{idx}].outcome_observed.{gid}")

        run_result = _evaluate_run_events(requirements, events, overrides)
        total_claims += run_result["agent_claims_ignored"]
        total_unattributed += run_result["unattributed_events"]
        for key in total_coverage:
            total_coverage[key] += run_result["coverage"][key]
        evaluated_runs.append({"run_id": run_id, "label": label, **run_result})

    outcome_proven = all(r["outcome_proven"] for r in evaluated_runs)
    route_proven = all(r["route_proven"] for r in evaluated_runs)
    verified = all(r["verified"] for r in evaluated_runs)
    if verified:
        outcome = "passed"
    elif any(r["outcome"] == "failed" for r in evaluated_runs):
        outcome = "failed"
    else:
        outcome = "inconclusive"

    return {
        "schema": SCHEMA_VERSION,
        "mode": "comparison",
        "outcome_proven": outcome_proven,
        "route_proven": route_proven,
        "verified": verified,
        "outcome": outcome,
        "agent_claims_ignored": total_claims,
        "unattributed_events": total_unattributed,
        "coverage": total_coverage,
        "runs": evaluated_runs,
        "live_execution": "not_performed",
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
            raise ValueError("path ancestor must not be a symlink")


def load_request(path: str | Path) -> dict[str, Any]:
    """Load a route-coverage request JSON file safely (no symlinks, <= 1 MiB)."""

    source = Path(path)
    _check_no_symlink_ancestors(source)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(source, flags)
    except OSError as exc:
        raise ValueError(
            f"cannot open route-coverage request without following symlinks: {source}"
        ) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("route-coverage request must be a regular file")
        if st.st_size > _MAX_REQUEST_BYTES:
            raise ValueError("route-coverage request exceeds 1 MiB size limit")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(_MAX_REQUEST_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > _MAX_REQUEST_BYTES:
        raise ValueError("route-coverage request exceeds 1 MiB size limit")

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
        raise ValueError(f"malformed JSON in route-coverage request: {source}") from exc
    if not isinstance(payload, dict):
        raise ValueError("route-coverage request JSON must be an object")
    return payload


def write_report_atomic(path: str | Path, report: dict[str, Any]) -> Path:
    """Write a route-coverage report JSON atomically with mode 0o600."""

    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    target = Path(path)
    _check_no_symlink_ancestors(target)
    if target.is_symlink():
        raise ValueError("route-coverage report output must not be a symlink")
    if target.exists() and target.is_dir():
        raise ValueError("route-coverage report output must not be a directory")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.parent.is_symlink():
        raise ValueError("route-coverage report parent must not be a symlink")

    encoded = (
        json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")

    tmp_path = target.parent / f".{target.name}.{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp_path, flags, 0o600)
    fd_open = True
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            fd_open = False
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        return target
    except BaseException:
        if fd_open:
            os.close(fd)
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        raise
