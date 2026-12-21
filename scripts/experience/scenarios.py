"""Seeded, isolated mock scenario execution."""

from __future__ import annotations

import concurrent.futures
import hashlib
import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from .http_replay import derive_seed
from .contracts import RECORD_STATUSES


@dataclass(frozen=True)
class Scenario:
    case_id: str
    seed: int
    replica: int
    run: Callable[[Any, int], Any] | None = None


def _make_transport(factory, scenario):
    try:
        return factory(scenario)
    except TypeError:
        return factory()


def _run_one(scenario: Scenario, factory) -> dict[str, Any]:
    child_seed = derive_seed(scenario.seed, scenario.case_id, scenario.replica)
    transport = _make_transport(factory, scenario)
    if getattr(transport, "offline_only", False) is not True:
        raise ValueError("scenario requires an explicit offline transport")
    if type(getattr(transport, "network_calls", 0)) is not int or transport.network_calls != 0:
        raise ValueError("scenario transport reports external calls")
    try:
        if scenario.run is not None:
            result = scenario.run(transport, child_seed)
            if isinstance(result, dict):
                output = dict(result)
            else:
                output = {"value": result}
        else:
            response = transport.request("GET", "/mobile/config", headers={"X-App": "fixture"})
            output = {"assertions": [{"id": "http.config", "status": "passed" if response.status == 200 else "failed"}]}
        if hasattr(transport, "assert_exhausted"):
            transport.assert_exhausted()
        status = output.get("status", "passed")
        if status not in RECORD_STATUSES:
            raise ValueError("scenario returned an unknown evidence status")
        assertions = output.get("assertions")
        if status == "passed" and (not isinstance(assertions, list) or not assertions
                                    or any(not isinstance(row, dict) or row.get("status") != "passed"
                                           for row in assertions)):
            raise ValueError("passed scenario requires passing assertions")
        if type(getattr(transport, "network_calls", 0)) is not int or transport.network_calls != 0:
            raise ValueError("scenario transport reports external calls")
        output.update({"schema": 1, "case_id": scenario.case_id, "replica": scenario.replica,
                       "seed": child_seed, "status": status, "diagnostics": [],
                       "execution_kind": "deterministic_mock", "live_backend": False,
                       "network_calls": 0, "external_calls": 0})
        return output
    except Exception as exc:  # bounded, deterministic worker receipt
        code = type(exc).__name__
        return {"schema": 1, "case_id": scenario.case_id, "replica": scenario.replica,
                "seed": child_seed, "status": "failed", "assertions": [],
                "diagnostics": [f"diagnostics/{scenario.case_id}-{scenario.replica}.json"],
                "failure_code": code, "execution_kind": "deterministic_mock",
                "live_backend": False, "network_calls": 0, "external_calls": 0}


def run_parallel(cases: Iterable[Scenario], *, workers: int, transport_factory: Callable[..., Any]) -> list[dict[str, Any]]:
    cases = list(cases)
    if type(workers) is not int or workers < 1:
        raise ValueError("workers must be a positive integer")
    seen: set[tuple[str, int]] = set()
    for case in cases:
        if not isinstance(case, Scenario) or not isinstance(case.case_id, str) \
                or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", case.case_id) is None \
                or type(case.seed) is not int or type(case.replica) is not int or case.replica < 0:
            raise ValueError("invalid scenario")
        key = (case.case_id, case.replica)
        if key in seen:
            raise ValueError("duplicate scenario replica")
        seen.add(key)
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, max(1, len(cases)))) as executor:
        futures = [executor.submit(_run_one, case, transport_factory) for case in cases]
        rows = [future.result() for future in futures]
    return sorted(rows, key=lambda row: (row["case_id"], row["replica"]))

