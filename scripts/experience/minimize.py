"""Bounded delta debugging against disposable deterministic mock cases."""

from __future__ import annotations

import copy
import json
import re
from typing import Any, Callable


_CREDENTIAL_KEYS = {"password", "passwd", "secret", "token", "authorization", "cookie", "api_key", "api-key"}
_CREDENTIAL = re.compile(
    r"(?i)\b(?:password|passwd|secret|token|authorization|bearer|api[-_]?key)\b"
    r"(?:\s*(?:=|:)\s*|\s+)\S"
)


def _contains_credential(value: Any, *, _sensitive: bool = False) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            key_text = str(key).casefold()
            if key_text in _CREDENTIAL_KEYS:
                return True
            if _contains_credential(key) or _contains_credential(
                    item, _sensitive=_sensitive or key_text in {"value", "body"}):
                return True
        return False
    if isinstance(value, list):
        return any(_contains_credential(item, _sensitive=_sensitive) for item in value)
    return _sensitive and isinstance(value, str) and _CREDENTIAL.search(value) is not None


def _stable_failure(predicate: Callable[[dict[str, Any]], Any], case: dict[str, Any]) -> bool | None:
    try:
        first, second = predicate(copy.deepcopy(case)), predicate(copy.deepcopy(case))
    except Exception:
        return None
    if type(first) is not bool or type(second) is not bool:
        return None
    if first != second:
        return None
    return first


def failure_contract(case: dict[str, Any]) -> dict[str, Any]:
    """Return the explicit deterministic failure identity for a mock case."""

    flow = case.get("flow") if isinstance(case, dict) else None
    steps = flow.get("steps") if isinstance(flow, dict) else None
    if not isinstance(steps, list) or not steps or not isinstance(steps[-1], dict):
        raise ValueError("case flow must contain a final failure step")
    declared = case.get("failure")
    if declared is not None and not isinstance(declared, dict):
        raise ValueError("failure contract must be an object")
    final = steps[-1]
    failure_id = (declared or {}).get("id", final.get("id"))
    category = (declared or {}).get("category", "assertion" if str(final.get("op", "")).startswith("assert_")
                else final.get("op") or "unknown")
    screen = (declared or {}).get("screen")
    safe = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,127}\Z")
    if not isinstance(failure_id, str) or safe.fullmatch(failure_id) is None \
            or not isinstance(category, str) or safe.fullmatch(category) is None:
        raise ValueError("failure contract requires an id and category")
    if screen is not None and (not isinstance(screen, str) or safe.fullmatch(screen) is None):
        raise ValueError("failure contract screen is invalid")
    contract = {"id": failure_id, "category": category}
    if screen is not None:
        contract["screen"] = screen
    return contract


def predicate_for_failure(case: dict[str, Any]) -> Callable[[dict[str, Any]], bool]:
    """Build the CLI-safe deterministic predicate from a case's failure identity."""

    contract = failure_contract(case)
    expected_seed = case.get("seed")
    flow = case["flow"]
    original_steps = flow["steps"]
    original = next((step for step in original_steps if isinstance(step, dict)
                     and step.get("id") == contract["id"]), None)
    if not isinstance(original, dict):
        raise ValueError("failure ID is not present in the flow")
    expected_op = original.get("op")
    expected_target = original.get("target")

    def predicate(candidate: dict[str, Any]) -> bool:
        if candidate.get("environment") != "disposable-mock" or candidate.get("seed") != expected_seed:
            return False
        candidate_flow = candidate.get("flow")
        steps = candidate_flow.get("steps") if isinstance(candidate_flow, dict) else None
        if not isinstance(steps, list) or not steps or not isinstance(steps[-1], dict) \
                or steps[-1].get("id") != contract["id"]:
            return False
        failure = steps[-1]
        inferred_category = "assertion" if str(failure.get("op", "")).startswith("assert_") else failure.get("op")
        declared = candidate.get("failure")
        if isinstance(declared, dict):
            candidate_category = declared.get("category", inferred_category)
            candidate_screen = declared.get("screen")
            if declared.get("id", contract["id"]) != contract["id"]:
                return False
        else:
            candidate_category = inferred_category
            candidate_screen = candidate.get("screen") or candidate.get("failure_screen")
        return (failure.get("op") == expected_op and failure.get("target") == expected_target
                and candidate_category == contract["category"]
                and (contract.get("screen") is None or candidate_screen == contract.get("screen")))

    return predicate


def minimize_case(case: dict[str, Any], *, predicate: Callable[[dict[str, Any]], Any], max_runs: int,
                  max_output_bytes: int = 1024 * 1024) -> dict[str, Any]:
    if not isinstance(case, dict) or case.get("environment") != "disposable-mock":
        raise ValueError("minimization requires a disposable mock")
    if type(case.get("seed")) is not int:
        raise ValueError("minimization requires a seed")
    if not callable(predicate) or type(max_runs) is not int or max_runs < 2:
        raise ValueError("minimization requires a bounded predicate and max_runs >= 2")
    if _contains_credential(case):
        raise ValueError("credential-like values are not allowed in a fixture")
    contract = failure_contract(case)
    candidate = copy.deepcopy(case)
    flow = candidate.get("flow")
    if not isinstance(flow, dict) or not isinstance(flow.get("steps"), list):
        raise ValueError("case flow must contain steps")
    runs = 2
    original = _stable_failure(predicate, candidate)
    if original is None:
        result = candidate
        result["status"] = "inconclusive"
        result["minimization"] = {"runs": runs, "seed": candidate["seed"], "failure": contract,
                                   "reason": "failure was nondeterministic"}
        return result
    if original is not True:
        raise ValueError("original failure did not reproduce twice")
    changed = True
    while changed:
        changed = False
        steps = candidate["flow"]["steps"]
        for index in range(len(steps)):
            if runs + 2 > max_runs:
                break
            trial = copy.deepcopy(candidate)
            del trial["flow"]["steps"][index]
            result = _stable_failure(predicate, trial)
            runs += 2
            if result is True:
                candidate, changed = trial, True
                break
    candidate["status"] = "failed"
    candidate["minimization"] = {"runs": runs, "seed": candidate["seed"], "predicate": "stable",
                                  "failure": contract, "execution_kind": "deterministic_mock"}
    encoded = json.dumps(candidate, sort_keys=True, separators=(",", ":")).encode()
    if len(encoded) > max_output_bytes:
        raise ValueError("minimized case exceeds output size limit")
    return candidate

