"""Offline cost-per-correct-task accounting by policy (F04).

Zero import-time side effects. ``evaluate(request)`` is pure in-memory and
never mutates its input or performs filesystem, network, subprocess, or device
I/O. Filesystem access lives exclusively in ``load_request`` and
``write_report_atomic``.
"""

from __future__ import annotations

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
_MAX_REQUEST_BYTES = 1024 * 1024

_TOP_LEVEL_KEYS = frozenset({
    "schema",
    "pricing_version",
    "pricing",
    "attempts",
    "calls",
})
_COMPACT_ATTEMPT_KEYS = frozenset({"tokens", "verified"})
_RICH_ATTEMPT_KEYS = frozenset({
    "attempt_id",
    "policy",
    "goal_id",
    "seed",
    "status",
    "verified",
    "device_time_ms",
    "wall_time_ms",
    "tool_calls",
    "tokens",
})
_CALL_KEYS = frozenset({
    "call_id",
    "attempt_id",
    "policy",
    "model_revision",
    "tool_calls",
    "serialized_bytes",
    "input_tokens",
    "output_tokens",
    "cached_tokens",
    "tokens",
    "wall_time_ms",
})
_PRICE_ENTRY_KEYS = frozenset({
    "input_per_1m_tokens",
    "output_per_1m_tokens",
    "currency",
})
_VALID_ATTEMPT_STATUSES = frozenset({
    "verified",
    "failed",
    "abandoned",
    "repeated",
})

_ALLOWED_TOKEN_METRIC_KEYS = frozenset({
    "tokens",
    "input_tokens",
    "output_tokens",
    "cached_tokens",
    "observed_tokens",
    "tokens_per_goal",
    "input_per_1m_tokens",
    "output_per_1m_tokens",
})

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


def _is_allowed_token_metric_key(key_text: str, path: str) -> bool:
    if key_text not in _ALLOWED_TOKEN_METRIC_KEYS:
        return False
    if path == "attempts[]" and key_text == "tokens":
        return True
    if path == "calls[]" and key_text in {"tokens", "input_tokens", "output_tokens", "cached_tokens"}:
        return True
    if path == "pricing.*" and key_text in {"input_per_1m_tokens", "output_per_1m_tokens"}:
        return True
    return False


def _check_no_secrets(value: Any, path: str = "") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            key_str = str(key)
            key_text = key_str.casefold()
            if any(part in key_text for part in _SECRET_KEY_SUBSTRINGS):
                if not _is_allowed_token_metric_key(key_text, path):
                    raise ValueError(f"credential-like key is not allowed: {key_str}")
            if _TOKEN_PREFIX_RE.search(key_str) is not None:
                raise ValueError("credential token prefix is not allowed in cost-per-goal request")
            if contains_credential_literal(key_str):
                raise ValueError("credential literal is not allowed in cost-per-goal request")
            if path == "" and key_str in {"attempts", "calls"}:
                child_path = f"{key_str}[]"
            elif path == "" and key_str == "pricing":
                child_path = "pricing"
            elif path == "pricing":
                child_path = "pricing.*"
            else:
                child_path = f"{path}.{key_str}" if path else key_str
            _check_no_secrets(item, child_path)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_no_secrets(item, path)
    elif isinstance(value, str):
        if _TOKEN_PREFIX_RE.search(value) is not None:
            raise ValueError("credential token prefix is not allowed in cost-per-goal request")
        if contains_credential_literal(value):
            raise ValueError("credential literal is not allowed in cost-per-goal request")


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


def _optional_int(value: Any, field: str, *, minimum: int = 0) -> int | None:
    if value is None:
        return None
    return _strict_int(value, field, minimum=minimum)


def _strict_non_negative_number(value: Any, field: str) -> int | float:
    if type(value) is bool or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite non-negative number")
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{field} must be a finite non-negative number")
    return value


def _non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _seed_value(value: Any, field: str) -> int | str:
    if type(value) is int:
        if value < 0:
            raise ValueError(f"{field} must be >= 0")
        return value
    if isinstance(value, str) and value.strip() and value == value.strip():
        return value
    raise ValueError(f"{field} must be a non-negative integer or non-empty string")


def _ratio(numerator: int | float, denominator: int) -> int | float | None:
    if denominator <= 0:
        return None
    if isinstance(numerator, int) and numerator % denominator == 0:
        return numerator // denominator
    return round(numerator / denominator, 6)


def _is_compact_request(raw_attempts: list[Any], raw_calls: Any) -> bool:
    if raw_calls is not None:
        return False
    if not raw_attempts:
        return True
    return all(
        isinstance(item, dict)
        and set(item).issubset(_COMPACT_ATTEMPT_KEYS)
        and "verified" in item
        for item in raw_attempts
    )


def _evaluate_compact(raw_attempts: list[Any], pricing_version: str | None) -> dict[str, Any]:
    observed_tokens = 0
    verified_goals = 0
    unknown_count = 0
    for index, raw in enumerate(raw_attempts):
        if not isinstance(raw, dict):
            raise ValueError(f"attempts[{index}] must be an object")
        unknown = set(raw) - _COMPACT_ATTEMPT_KEYS
        if unknown:
            raise ValueError(
                f"attempts[{index}] contains unknown keys: {', '.join(sorted(unknown))}"
            )
        if "verified" not in raw:
            raise ValueError(f"attempts[{index}].verified is required")
        verified = _strict_bool(raw["verified"], f"attempts[{index}].verified")
        if verified:
            verified_goals += 1
        tokens = _optional_int(raw.get("tokens"), f"attempts[{index}].tokens", minimum=0)
        if tokens is None:
            unknown_count += 1
        else:
            observed_tokens += tokens

    total_attempts = len(raw_attempts)
    partial_usage = unknown_count > 0 or (total_attempts == 0)
    token_coverage = (
        round((total_attempts - unknown_count) / total_attempts, 6)
        if total_attempts > 0
        else 0.0
    )
    per_goal_defined = verified_goals > 0
    tokens_per_goal = _ratio(observed_tokens, verified_goals) if per_goal_defined else None
    outcome = (
        "passed"
        if per_goal_defined and not partial_usage
        else "inconclusive"
    )
    cost_status = "unknown" if partial_usage else "unpriced"
    return {
        "schema": SCHEMA_VERSION,
        "mode": "compact",
        "outcome": outcome,
        "pricing_version": pricing_version,
        "observed_tokens": observed_tokens,
        "verified_goals": verified_goals,
        "tokens_per_goal": tokens_per_goal,
        "per_goal_defined": per_goal_defined,
        "total_calls": total_attempts,
        "tool_calls": 0,
        "serialized_bytes": 0,
        "device_time_ms": 0,
        "duplicate_receipts_ignored": 0,
        "calls_with_unknown_tokens": unknown_count,
        "missing_price_calls": 0,
        "missing_price_models": [],
        "known_cost_usd": None,
        "total_cost_usd": None,
        "cost_status": cost_status,
        "token_coverage": token_coverage,
        "price_coverage": 0.0,
        "partial_usage": partial_usage,
        "same_frozen_seeds": False,
        "policies": {},
        "policy_comparison": {
            "policies": [],
            "same_frozen_seeds": False,
            "frozen_seed_sets": {},
            "lowest_tokens_per_goal_policy": None,
            "lowest_cost_per_goal_policy": None,
        },
        "live_execution": "not_performed",
    }


def _parse_pricing(raw_pricing: Any) -> dict[str, dict[str, Any]]:
    if raw_pricing is None:
        return {}
    if not isinstance(raw_pricing, dict):
        raise ValueError("pricing must be an object")
    pricing: dict[str, dict[str, Any]] = {}
    for model_revision, entry in raw_pricing.items():
        model_key = _non_empty_str(model_revision, "pricing key")
        if not isinstance(entry, dict):
            raise ValueError(f"pricing[{model_key}] must be an object")
        unknown = set(entry) - _PRICE_ENTRY_KEYS
        if unknown:
            raise ValueError(
                f"pricing[{model_key}] contains unknown keys: {', '.join(sorted(unknown))}"
            )
        if "input_per_1m_tokens" not in entry or "output_per_1m_tokens" not in entry:
            raise ValueError(
                f"pricing[{model_key}] requires input_per_1m_tokens and output_per_1m_tokens"
            )
        input_rate = _strict_non_negative_number(
            entry["input_per_1m_tokens"], f"pricing[{model_key}].input_per_1m_tokens"
        )
        output_rate = _strict_non_negative_number(
            entry["output_per_1m_tokens"], f"pricing[{model_key}].output_per_1m_tokens"
        )
        currency = _non_empty_str(entry.get("currency", "USD"), f"pricing[{model_key}].currency")
        pricing[model_key] = {
            "input_per_1m_tokens": float(input_rate),
            "output_per_1m_tokens": float(output_rate),
            "currency": currency,
        }
    return pricing


def _parse_attempt(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"attempts[{index}] must be an object")
    unknown = set(raw) - _RICH_ATTEMPT_KEYS
    if unknown:
        raise ValueError(
            f"attempts[{index}] contains unknown keys: {', '.join(sorted(unknown))}"
        )
    for required in ("attempt_id", "policy", "goal_id", "seed", "status", "verified"):
        if required not in raw:
            raise ValueError(f"attempts[{index}].{required} is required")
    attempt_id = _non_empty_str(raw["attempt_id"], f"attempts[{index}].attempt_id")
    policy = _non_empty_str(raw["policy"], f"attempts[{index}].policy")
    goal_id = _non_empty_str(raw["goal_id"], f"attempts[{index}].goal_id")
    seed = _seed_value(raw["seed"], f"attempts[{index}].seed")
    status = _non_empty_str(raw["status"], f"attempts[{index}].status")
    if status not in _VALID_ATTEMPT_STATUSES:
        raise ValueError(
            f"attempts[{index}].status must be one of {sorted(_VALID_ATTEMPT_STATUSES)}"
        )
    verified = _strict_bool(raw["verified"], f"attempts[{index}].verified")
    if (status == "verified") != verified:
        raise ValueError(
            f"attempts[{index}] status={status!r} conflicts with verified={verified!r}"
        )
    if "device_time_ms" in raw and raw["device_time_ms"] is not None:
        device_time_ms = _strict_non_negative_number(
            raw["device_time_ms"], f"attempts[{index}].device_time_ms"
        )
    elif "wall_time_ms" in raw and raw["wall_time_ms"] is not None:
        device_time_ms = _strict_non_negative_number(
            raw["wall_time_ms"], f"attempts[{index}].wall_time_ms"
        )
    else:
        device_time_ms = 0
    tool_calls = _strict_int(raw.get("tool_calls", 0), f"attempts[{index}].tool_calls", minimum=0)
    tokens = _optional_int(raw.get("tokens"), f"attempts[{index}].tokens", minimum=0)
    return {
        "attempt_id": attempt_id,
        "policy": policy,
        "goal_id": goal_id,
        "seed": seed,
        "status": status,
        "verified": verified,
        "device_time_ms": device_time_ms,
        "tool_calls": tool_calls,
        "tokens": tokens,
    }


def _parse_call(raw: Any, index: int, attempts_by_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"calls[{index}] must be an object")
    unknown = set(raw) - _CALL_KEYS
    if unknown:
        raise ValueError(
            f"calls[{index}] contains unknown keys: {', '.join(sorted(unknown))}"
        )
    for required in ("call_id", "attempt_id", "model_revision"):
        if required not in raw:
            raise ValueError(f"calls[{index}].{required} is required")
    call_id = _non_empty_str(raw["call_id"], f"calls[{index}].call_id")
    attempt_id = _non_empty_str(raw["attempt_id"], f"calls[{index}].attempt_id")
    if attempt_id not in attempts_by_id:
        raise ValueError(f"calls[{index}].attempt_id references unknown attempt: {attempt_id}")
    attempt = attempts_by_id[attempt_id]
    policy = (
        _non_empty_str(raw["policy"], f"calls[{index}].policy")
        if "policy" in raw and raw["policy"] is not None
        else attempt["policy"]
    )
    if policy != attempt["policy"]:
        raise ValueError(
            f"calls[{index}].policy={policy!r} does not match attempt {attempt_id!r} policy={attempt['policy']!r}"
        )
    model_revision = _non_empty_str(raw["model_revision"], f"calls[{index}].model_revision")
    tool_calls = _strict_int(raw.get("tool_calls", 0), f"calls[{index}].tool_calls", minimum=0)
    serialized_bytes = _strict_int(
        raw.get("serialized_bytes", 0), f"calls[{index}].serialized_bytes", minimum=0
    )
    input_tokens = _optional_int(raw.get("input_tokens"), f"calls[{index}].input_tokens", minimum=0)
    output_tokens = _optional_int(raw.get("output_tokens"), f"calls[{index}].output_tokens", minimum=0)
    cached_tokens = _optional_int(raw.get("cached_tokens"), f"calls[{index}].cached_tokens", minimum=0)
    tokens = _optional_int(raw.get("tokens"), f"calls[{index}].tokens", minimum=0)
    wall_time_ms = _strict_non_negative_number(
        raw.get("wall_time_ms", 0), f"calls[{index}].wall_time_ms"
    )
    if input_tokens is not None and output_tokens is not None and tokens is not None:
        expected_base = input_tokens + output_tokens
        expected_with_cached = expected_base + (cached_tokens or 0)
        if tokens not in {expected_base, expected_with_cached}:
            raise ValueError(
                f"calls[{index}].tokens={tokens} conflicts with input_tokens + output_tokens"
            )
    elif tokens is not None:
        if input_tokens is not None and tokens < input_tokens:
            raise ValueError(
                f"calls[{index}].tokens={tokens} is less than input_tokens={input_tokens}"
            )
        if output_tokens is not None and tokens < output_tokens:
            raise ValueError(
                f"calls[{index}].tokens={tokens} is less than output_tokens={output_tokens}"
            )
    return {
        "call_id": call_id,
        "attempt_id": attempt_id,
        "policy": policy,
        "model_revision": model_revision,
        "tool_calls": tool_calls,
        "serialized_bytes": serialized_bytes,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cached_tokens": cached_tokens,
        "tokens": tokens,
        "wall_time_ms": wall_time_ms,
    }


def _call_signature(call: dict[str, Any]) -> tuple[Any, ...]:
    return (
        call["call_id"],
        call["attempt_id"],
        call["policy"],
        call["model_revision"],
        call["tool_calls"],
        call["serialized_bytes"],
        call["input_tokens"],
        call["output_tokens"],
        call["cached_tokens"],
        call["tokens"],
        float(call["wall_time_ms"]),
    )


def _summarize_policy(
    policy_attempts: list[dict[str, Any]],
    policy_calls: list[dict[str, Any]],
    duplicate_receipts_ignored: int,
    pricing: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], frozenset[tuple[str, int | str]], int, int]:
    verified_pairs: set[tuple[str, int | str]] = set()
    verified_goal_ids: set[str] = set()
    all_pairs: set[tuple[str, int | str]] = set()
    failed_attempts = 0
    abandoned_attempts = 0
    repeated_attempts = 0
    verified_attempts = 0
    device_time_ms: int | float = 0
    attempt_ids_with_calls = {call["attempt_id"] for call in policy_calls}

    observed_tokens = 0
    tool_calls = 0
    serialized_bytes = 0
    call_wall_time_ms: int | float = 0
    calls_with_unknown_tokens = 0
    missing_price_calls = 0
    missing_price_models: set[str] = set()
    priced_calls = 0
    known_cost_sum = 0.0
    unlinked_attempt_tokens_known = 0
    unlinked_attempt_tokens_unknown = 0

    for attempt in policy_attempts:
        pair = (attempt["goal_id"], attempt["seed"])
        all_pairs.add(pair)
        device_time_ms += attempt["device_time_ms"]
        if attempt["status"] == "verified":
            verified_attempts += 1
            verified_pairs.add(pair)
            verified_goal_ids.add(attempt["goal_id"])
        elif attempt["status"] == "failed":
            failed_attempts += 1
        elif attempt["status"] == "abandoned":
            abandoned_attempts += 1
        elif attempt["status"] == "repeated":
            repeated_attempts += 1
        if attempt["attempt_id"] not in attempt_ids_with_calls:
            tool_calls += attempt["tool_calls"]
            if attempt["tokens"] is not None:
                observed_tokens += attempt["tokens"]
                unlinked_attempt_tokens_known += 1
            else:
                unlinked_attempt_tokens_unknown += 1

    for call in policy_calls:
        tool_calls += call["tool_calls"]
        serialized_bytes += call["serialized_bytes"]
        call_wall_time_ms += call["wall_time_ms"]

        has_split = call["input_tokens"] is not None and call["output_tokens"] is not None
        if has_split:
            observed_tokens += (
                call["tokens"]
                if call["tokens"] is not None
                else call["input_tokens"] + call["output_tokens"]
            )
        elif call["tokens"] is not None:
            observed_tokens += call["tokens"]
        else:
            calls_with_unknown_tokens += 1

        rate = pricing.get(call["model_revision"])
        if rate is None:
            missing_price_calls += 1
            missing_price_models.add(call["model_revision"])
        elif has_split:
            cost = (
                call["input_tokens"] * rate["input_per_1m_tokens"]
                + call["output_tokens"] * rate["output_per_1m_tokens"]
            ) / 1_000_000.0
            known_cost_sum += cost
            priced_calls += 1

    total_calls = len(policy_calls)
    verified_goals = len(verified_pairs)
    per_goal_defined = verified_goals > 0
    total_unlinked = unlinked_attempt_tokens_known + unlinked_attempt_tokens_unknown

    if total_calls > 0:
        known_calls = total_calls - calls_with_unknown_tokens
        total_units = total_calls + total_unlinked
        token_coverage = round((known_calls + unlinked_attempt_tokens_known) / total_units, 6)
        partial_usage = calls_with_unknown_tokens > 0 or unlinked_attempt_tokens_unknown > 0
        price_coverage = round(priced_calls / total_units, 6)
        if (
            calls_with_unknown_tokens == 0
            and missing_price_calls == 0
            and priced_calls == total_calls
            and total_unlinked == 0
        ):
            cost_status = "complete"
        elif priced_calls > 0:
            cost_status = "partial"
        else:
            cost_status = "unknown"
    elif unlinked_attempt_tokens_known > 0:
        token_coverage = round(unlinked_attempt_tokens_known / total_unlinked, 6)
        partial_usage = unlinked_attempt_tokens_unknown > 0
        price_coverage = 0.0
        cost_status = "unpriced" if not partial_usage else "unknown"
    else:
        token_coverage = 0.0
        partial_usage = True
        price_coverage = 0.0
        cost_status = "unknown"

    known_cost_usd = round(known_cost_sum, 8) if priced_calls > 0 else None
    total_cost_usd = known_cost_usd if cost_status == "complete" else None

    summary = {
        "attempt_count": len(policy_attempts),
        "verified_attempts": verified_attempts,
        "failed_attempts": failed_attempts,
        "abandoned_attempts": abandoned_attempts,
        "repeated_attempts": repeated_attempts,
        "verified_goals": verified_goals,
        "distinct_verified_goal_ids": len(verified_goal_ids),
        "per_goal_defined": per_goal_defined,
        "observed_tokens": observed_tokens,
        "tokens_per_goal": _ratio(observed_tokens, verified_goals) if per_goal_defined else None,
        "total_calls": total_calls,
        "calls_per_goal": _ratio(total_calls, verified_goals) if per_goal_defined else None,
        "tool_calls": tool_calls,
        "serialized_bytes": serialized_bytes,
        "bytes_per_goal": _ratio(serialized_bytes, verified_goals) if per_goal_defined else None,
        "device_time_ms": device_time_ms,
        "device_time_per_goal_ms": _ratio(device_time_ms, verified_goals) if per_goal_defined else None,
        "call_wall_time_ms": call_wall_time_ms,
        "duplicate_receipts_ignored": duplicate_receipts_ignored,
        "calls_with_unknown_tokens": calls_with_unknown_tokens,
        "token_coverage": token_coverage,
        "partial_usage": partial_usage,
        "missing_price_calls": missing_price_calls,
        "missing_price_models": sorted(missing_price_models),
        "price_coverage": price_coverage,
        "priced_calls": priced_calls,
        "known_cost_usd": known_cost_usd,
        "total_cost_usd": total_cost_usd,
        "cost_status": cost_status,
        "cost_per_goal_usd": (
            round(total_cost_usd / verified_goals, 8)
            if per_goal_defined and total_cost_usd is not None
            else None
        ),
    }
    return (
        summary,
        frozenset(all_pairs),
        unlinked_attempt_tokens_known,
        unlinked_attempt_tokens_unknown,
    )


def _seed_sort_key(pair: tuple[str, int | str]) -> tuple[str, int, str]:
    goal_id, seed = pair
    return (goal_id, 0 if type(seed) is int else 1, str(seed))


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate agent cost per distinct verified goal purely in memory."""

    if not isinstance(request, dict):
        raise ValueError("cost-per-goal request must be an object")
    unknown = set(request) - _TOP_LEVEL_KEYS
    if unknown:
        raise ValueError(
            f"cost-per-goal request contains unknown keys: {', '.join(sorted(unknown))}"
        )
    _check_no_secrets(request)

    schema = request.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ValueError("cost-per-goal request requires integer schema 1")

    pricing_version = (
        _non_empty_str(request["pricing_version"], "pricing_version")
        if "pricing_version" in request and request["pricing_version"] is not None
        else None
    )
    pricing = _parse_pricing(request.get("pricing"))

    raw_attempts = request.get("attempts")
    if not isinstance(raw_attempts, list):
        raise ValueError("attempts must be a list")

    raw_calls = request.get("calls")
    if _is_compact_request(raw_attempts, raw_calls):
        return _evaluate_compact(raw_attempts, pricing_version)

    if raw_calls is None:
        raw_calls = []
    if not isinstance(raw_calls, list):
        raise ValueError("calls must be a list")

    attempts: list[dict[str, Any]] = []
    attempts_by_id: dict[str, dict[str, Any]] = {}
    for index, raw in enumerate(raw_attempts):
        attempt = _parse_attempt(raw, index)
        if attempt["attempt_id"] in attempts_by_id:
            raise ValueError(f"duplicate attempt_id: {attempt['attempt_id']}")
        attempts.append(attempt)
        attempts_by_id[attempt["attempt_id"]] = attempt

    seen_calls: dict[str, tuple[Any, ...]] = {}
    deduped_calls: list[dict[str, Any]] = []
    dup_by_policy: dict[str, int] = {}
    total_dups = 0
    for index, raw in enumerate(raw_calls):
        call = _parse_call(raw, index, attempts_by_id)
        sig = _call_signature(call)
        call_id = call["call_id"]
        if call_id in seen_calls:
            if seen_calls[call_id] != sig:
                raise ValueError(f"conflicting duplicate receipt for call_id: {call_id}")
            total_dups += 1
            dup_by_policy[call["policy"]] = dup_by_policy.get(call["policy"], 0) + 1
            continue
        seen_calls[call_id] = sig
        deduped_calls.append(call)

    policy_names = sorted({a["policy"] for a in attempts})
    attempts_by_policy: dict[str, list[dict[str, Any]]] = {name: [] for name in policy_names}
    calls_by_policy: dict[str, list[dict[str, Any]]] = {name: [] for name in policy_names}
    for attempt in attempts:
        attempts_by_policy[attempt["policy"]].append(attempt)
    for call in deduped_calls:
        calls_by_policy[call["policy"]].append(call)

    policies: dict[str, dict[str, Any]] = {}
    seed_sets: dict[str, frozenset[tuple[str, int | str]]] = {}
    total_unlinked_known = 0
    total_unlinked_unknown = 0
    for name in policy_names:
        summary, seed_set, unlinked_known, unlinked_unknown = _summarize_policy(
            attempts_by_policy[name],
            calls_by_policy[name],
            dup_by_policy.get(name, 0),
            pricing,
        )
        policies[name] = summary
        seed_sets[name] = seed_set
        total_unlinked_known += unlinked_known
        total_unlinked_unknown += unlinked_unknown

    if len(policy_names) >= 2:
        first_set = seed_sets[policy_names[0]]
        same_frozen_seeds = all(seed_sets[name] == first_set for name in policy_names[1:])
    elif len(policy_names) == 1:
        same_frozen_seeds = True
    else:
        same_frozen_seeds = False

    lowest_tokens_policy: str | None = None
    if same_frozen_seeds and policy_names and all(
        policies[name]["per_goal_defined"] and not policies[name]["partial_usage"]
        for name in policy_names
    ):
        lowest_tokens_policy = min(
            policy_names, key=lambda n: (policies[n]["tokens_per_goal"], n)
        )

    lowest_cost_policy: str | None = None
    if same_frozen_seeds and policy_names and all(
        policies[name]["per_goal_defined"] and policies[name]["cost_status"] == "complete"
        for name in policy_names
    ):
        lowest_cost_policy = min(
            policy_names, key=lambda n: (policies[n]["cost_per_goal_usd"], n)
        )

    total_observed_tokens = sum(p["observed_tokens"] for p in policies.values())
    total_verified_goals = sum(p["verified_goals"] for p in policies.values())
    total_calls = sum(p["total_calls"] for p in policies.values())
    total_tool_calls = sum(p["tool_calls"] for p in policies.values())
    total_bytes = sum(p["serialized_bytes"] for p in policies.values())
    total_device_time_ms = sum(p["device_time_ms"] for p in policies.values())
    total_unknown_tokens = sum(p["calls_with_unknown_tokens"] for p in policies.values())
    total_missing_price_calls = sum(p["missing_price_calls"] for p in policies.values())
    total_priced_calls = sum(p["priced_calls"] for p in policies.values())
    missing_price_models = sorted(
        {model for p in policies.values() for model in p["missing_price_models"]}
    )
    total_unlinked = total_unlinked_known + total_unlinked_unknown
    total_units = total_calls + total_unlinked
    partial_usage = (
        any(p["partial_usage"] for p in policies.values())
        or total_unlinked_unknown > 0
        if policies
        else True
    )
    if total_units > 0:
        known_calls = total_calls - total_unknown_tokens
        token_coverage = round((known_calls + total_unlinked_known) / total_units, 6)
        price_coverage = round(total_priced_calls / total_units, 6)
    elif policies:
        token_coverage = round(
            sum(p["token_coverage"] for p in policies.values()) / len(policies), 6
        )
        price_coverage = 0.0
    else:
        token_coverage = 0.0
        price_coverage = 0.0
    known_cost_parts = [
        p["known_cost_usd"] for p in policies.values() if p["known_cost_usd"] is not None
    ]
    known_cost_usd = round(sum(known_cost_parts), 8) if known_cost_parts else None
    all_cost_complete = bool(policies) and all(
        p["cost_status"] == "complete" for p in policies.values()
    )
    if all_cost_complete:
        cost_status = "complete"
        total_cost_usd = known_cost_usd
    elif known_cost_usd is not None:
        cost_status = "partial"
        total_cost_usd = None
    else:
        cost_status = "unknown"
        total_cost_usd = None

    per_goal_defined = total_verified_goals > 0
    tokens_per_goal = (
        _ratio(total_observed_tokens, total_verified_goals) if per_goal_defined else None
    )
    outcome = (
        "passed"
        if (
            policy_names
            and all(
                policies[name]["per_goal_defined"]
                and policies[name]["cost_status"] == "complete"
                and not policies[name]["partial_usage"]
                for name in policy_names
            )
        )
        else "inconclusive"
    )

    frozen_seed_sets = {
        name: [
            {"goal_id": g, "seed": s}
            for g, s in sorted(seed_sets[name], key=_seed_sort_key)
        ]
        for name in policy_names
    }

    return {
        "schema": SCHEMA_VERSION,
        "mode": "receipt",
        "outcome": outcome,
        "pricing_version": pricing_version,
        "observed_tokens": total_observed_tokens,
        "verified_goals": total_verified_goals,
        "tokens_per_goal": tokens_per_goal,
        "per_goal_defined": per_goal_defined,
        "total_calls": total_calls,
        "tool_calls": total_tool_calls,
        "serialized_bytes": total_bytes,
        "device_time_ms": total_device_time_ms,
        "duplicate_receipts_ignored": total_dups,
        "calls_with_unknown_tokens": total_unknown_tokens,
        "missing_price_calls": total_missing_price_calls,
        "missing_price_models": missing_price_models,
        "known_cost_usd": known_cost_usd,
        "total_cost_usd": total_cost_usd,
        "cost_status": cost_status,
        "token_coverage": token_coverage,
        "price_coverage": price_coverage,
        "partial_usage": partial_usage,
        "same_frozen_seeds": same_frozen_seeds,
        "policies": policies,
        "policy_comparison": {
            "policies": policy_names,
            "same_frozen_seeds": same_frozen_seeds,
            "frozen_seed_sets": frozen_seed_sets,
            "lowest_tokens_per_goal_policy": lowest_tokens_policy,
            "lowest_cost_per_goal_policy": lowest_cost_policy,
        },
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
            raise ValueError("path parent must not be a symlink")


def load_request(path: str | Path) -> dict[str, Any]:
    """Load a cost-per-goal request JSON file safely (no symlinks, <= 1 MiB)."""

    source = Path(path)
    _check_no_symlink_ancestors(source)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(source, flags)
    except OSError as exc:
        raise ValueError(
            f"cannot open cost-per-goal request without following symlinks: {source}"
        ) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("cost-per-goal request must be a regular file")
        if st.st_size > _MAX_REQUEST_BYTES:
            raise ValueError("cost-per-goal request exceeds 1 MiB size limit")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(_MAX_REQUEST_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > _MAX_REQUEST_BYTES:
        raise ValueError("cost-per-goal request exceeds 1 MiB size limit")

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
        raise ValueError(f"malformed JSON in cost-per-goal request: {source}") from exc
    if not isinstance(payload, dict):
        raise ValueError("cost-per-goal request JSON must be an object")
    return payload


def write_report_atomic(path: str | Path, report: dict[str, Any]) -> Path:
    """Write a cost-per-goal report JSON atomically with mode 0o600."""

    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    target = Path(path)
    _check_no_symlink_ancestors(target)
    if target.is_symlink():
        raise ValueError("cost-per-goal report output must not be a symlink")
    if target.exists() and target.is_dir():
        raise ValueError("cost-per-goal report output must not be a directory")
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
