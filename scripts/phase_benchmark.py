"""Bounded host/guest phase timing for the opt-in Android MCP trace.

This module is intentionally a consumer of the existing ``benchmark.McpProcess``
contract.  It does not add MCP fields or retain semantic trees, screenshots,
tokens, or guest error payloads in the returned receipt.
"""

from __future__ import annotations

import json
import math
import statistics
import time
from dataclasses import dataclass
from typing import Any, Mapping

from scripts.benchmark import (
    assert_action_result,
    assert_fixture_count,
    mcp_action_payload,
    mcp_snapshot_payload,
)


MAX_SAMPLES = 32
MAX_PHASES = 32
MAX_PHASE_DURATION_MS = 120_000.0
NATIVE_PACKAGE = "dev.ashnazg.fixture"
NATIVE_COUNTER_TEST_ID = "dev.ashnazg.fixture:id/increment"
_PHASE_NAMES = frozenset(
    {
        "snapshot.capture",
        "target.resolve",
        "target.geometry",
        "dispatch",
        "postcondition",
        "snapshot.after",
        "screenshot.capture",
        "screenshot.encode",
    }
)


class PhaseBenchmarkError(RuntimeError):
    """The opt-in phase receipt cannot be trusted."""


@dataclass(frozen=True)
class NativeFixture:
    """The known native counter fixture used by the project runners."""

    package: str = NATIVE_PACKAGE
    counter_test_id: str = NATIVE_COUNTER_TEST_ID


def _bounded_count(value: Any, field: str) -> int:
    if type(value) is not int or value < 0 or value > 65_535:
        raise PhaseBenchmarkError(f"invalid_{field}")
    return value


def _fixture_values(fixture: NativeFixture | Mapping[str, Any]) -> NativeFixture:
    if isinstance(fixture, NativeFixture):
        value = fixture
    elif isinstance(fixture, Mapping):
        value = NativeFixture(
            package=fixture.get("package", NATIVE_PACKAGE),
            counter_test_id=fixture.get("counter_test_id", NATIVE_COUNTER_TEST_ID),
        )
    else:
        raise PhaseBenchmarkError("invalid_fixture")
    if value.package != NATIVE_PACKAGE or value.counter_test_id != NATIVE_COUNTER_TEST_ID:
        raise PhaseBenchmarkError("unexpected_native_fixture")
    return value


def _finite_duration(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PhaseBenchmarkError("invalid_phase_duration")
    duration = float(value)
    if not math.isfinite(duration) or duration < 0 or duration > MAX_PHASE_DURATION_MS:
        raise PhaseBenchmarkError("invalid_phase_duration")
    return duration


def _trace(value: Mapping[str, Any], required: tuple[str, ...]) -> list[tuple[str, float]]:
    trace = value.get("trace")
    if not isinstance(trace, Mapping):
        raise PhaseBenchmarkError("missing_trace")
    phases = trace.get("phases")
    if not isinstance(phases, list) or not phases or len(phases) > MAX_PHASES:
        raise PhaseBenchmarkError("invalid_trace_phases")
    clean: list[tuple[str, float]] = []
    for phase in phases:
        if not isinstance(phase, Mapping):
            raise PhaseBenchmarkError("invalid_trace_phase")
        name = phase.get("name")
        if not isinstance(name, str) or name not in _PHASE_NAMES:
            raise PhaseBenchmarkError("unknown_trace_phase")
        clean.append((name, _finite_duration(phase.get("durationMs"))))
    if tuple(name for name, _ in clean) != required:
        raise PhaseBenchmarkError("incomplete_or_misordered_trace")
    return clean


def _screenshot_metadata(result: Mapping[str, Any]) -> Mapping[str, Any]:
    structured = result.get("structuredContent")
    if isinstance(structured, Mapping):
        return structured
    for item in result.get("content", []):
        if not isinstance(item, Mapping) or item.get("type") != "text":
            continue
        text = item.get("text")
        if not isinstance(text, str):
            continue
        try:
            value = json.loads(text)
        except (TypeError, ValueError):
            continue
        if isinstance(value, Mapping) and "trace" in value:
            return value
    raise PhaseBenchmarkError("missing_screenshot_metadata")


def _distribution(values: list[float]) -> dict[str, float | int]:
    if not values:
        return {"count": 0}
    ordered = sorted(values)
    rank = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return {
        "count": len(ordered),
        "min_ms": round(ordered[0], 3),
        "p50_ms": round(ordered[max(0, math.ceil(0.50 * len(ordered)) - 1)], 3),
        "p95_ms": round(ordered[rank], 3),
        "max_ms": round(ordered[-1], 3),
        "mean_ms": round(statistics.fmean(ordered), 3),
    }


def _record_phase(phases: dict[str, list[float]], trace: list[tuple[str, float]]) -> None:
    for name, duration in trace:
        phases.setdefault(name, []).append(duration)


def _host_duration(elapsed_ns: int) -> float:
    if elapsed_ns <= 0 or elapsed_ns > int(MAX_PHASE_DURATION_MS * 1_000_000):
        raise PhaseBenchmarkError("invalid_host_span")
    return elapsed_ns / 1_000_000


def benchmark_phases(
    mcp: Any,
    fixture: NativeFixture | Mapping[str, Any] = NativeFixture(),
    *,
    iterations: int = 10,
    initial_count: int = 0,
) -> dict[str, Any]:
    """Collect bounded host and guest phase distributions from a live MCP.

    ``mcp`` must be a running ``scripts.benchmark.McpProcess`` (or a test
    double with the same ``call_tool`` method).  ``initial_count`` is explicit
    because another accepted fixture action may have run immediately before
    this helper.  Every completed sample performs exactly one tap; an error
    stops the series and is represented by a short reason code.
    """

    if not callable(getattr(mcp, "call_tool", None)):
        raise PhaseBenchmarkError("invalid_mcp_process")
    fixture = _fixture_values(fixture)
    if type(iterations) is not int or not 1 <= iterations <= MAX_SAMPLES:
        raise PhaseBenchmarkError("invalid_iterations")
    initial_count = _bounded_count(initial_count, "initial_count")

    host: dict[str, list[float]] = {"ui_snapshot": [], "ui_act": [], "ui_screenshot": [], "sample": []}
    guest: dict[str, list[float]] = {}
    guest_operations: dict[str, dict[str, list[float]]] = {
        "ui_snapshot": {}, "ui_act": {}, "ui_screenshot": {},
    }
    errors: list[dict[str, Any]] = []
    completed = 0

    for index in range(iterations):
        expected_before = initial_count + index
        expected_after = expected_before + 1
        if expected_after > 65_535:
            errors.append({"sample": index + 1, "operation": "ui_act", "reason": "counter_bound"})
            break
        sample_started = time.monotonic_ns()
        sample_host: dict[str, float] = {}
        sample_guest: dict[str, list[float]] = {}
        sample_guest_operations: dict[str, dict[str, list[float]]] = {
            "ui_snapshot": {}, "ui_act": {}, "ui_screenshot": {},
        }
        try:
            started = time.monotonic_ns()
            snapshot_result = mcp.call_tool("ui_snapshot", {"trace": True})
            elapsed = time.monotonic_ns() - started
            if elapsed <= 0:
                raise PhaseBenchmarkError("non_monotonic_host_clock")
            snapshot = mcp_snapshot_payload(snapshot_result)
            assert_fixture_count(snapshot, expected_before, "phase benchmark snapshot")
            sample_host["ui_snapshot"] = _host_duration(elapsed)
            snapshot_trace = _trace(snapshot, ("snapshot.capture",))
            _record_phase(sample_guest, snapshot_trace)
            _record_phase(sample_guest_operations["ui_snapshot"], snapshot_trace)

            started = time.monotonic_ns()
            action_result = mcp.call_tool(
                "ui_act",
                {
                    "action": "tap",
                    "target": {"testId": fixture.counter_test_id},
                    "trace": True,
                },
            )
            elapsed = time.monotonic_ns() - started
            if elapsed <= 0:
                raise PhaseBenchmarkError("non_monotonic_host_clock")
            action = mcp_action_payload(action_result)
            assert_action_result(action, expected_after, "phase benchmark action")
            dispatch = action.get("dispatch")
            if not isinstance(dispatch, Mapping) or dispatch.get("outcome") != "accepted":
                raise PhaseBenchmarkError("unconfirmed_dispatch")
            sample_host["ui_act"] = _host_duration(elapsed)
            action_trace = _trace(action, ("target.resolve", "target.geometry", "dispatch",
                                           "postcondition", "snapshot.after"))
            _record_phase(sample_guest, action_trace)
            _record_phase(sample_guest_operations["ui_act"], action_trace)

            started = time.monotonic_ns()
            screenshot_result = mcp.call_tool(
                "ui_screenshot",
                {"format": "png", "somOverlay": False, "trace": True},
            )
            elapsed = time.monotonic_ns() - started
            if elapsed <= 0:
                raise PhaseBenchmarkError("non_monotonic_host_clock")
            sample_host["ui_screenshot"] = _host_duration(elapsed)
            screenshot_trace = _trace(_screenshot_metadata(screenshot_result),
                                      ("screenshot.capture", "screenshot.encode"))
            _record_phase(sample_guest, screenshot_trace)
            _record_phase(sample_guest_operations["ui_screenshot"], screenshot_trace)

            total = time.monotonic_ns() - sample_started
            if total <= 0:
                raise PhaseBenchmarkError("non_monotonic_host_clock")
            sample_host["sample"] = _host_duration(total)
            for operation, duration in sample_host.items():
                host[operation].append(duration)
            for name, values in sample_guest.items():
                guest.setdefault(name, []).extend(values)
            for operation, phases in sample_guest_operations.items():
                for name, values in phases.items():
                    guest_operations[operation].setdefault(name, []).extend(values)
            completed += 1
        except PhaseBenchmarkError as exc:
            errors.append({"sample": index + 1, "operation": "phase", "reason": str(exc)[:64]})
            break
        except Exception as exc:  # Keep user/guest payloads out of the receipt.
            errors.append({"sample": index + 1, "operation": "phase", "reason": type(exc).__name__[:64]})
            break

    return {
        "schema_version": 1,
        "status": "passed" if completed == iterations and not errors else "failed",
        "clock": "host_monotonic_ns",
        "trace_requested": True,
        "metadata_only": True,
        "raw_payloads": False,
        "fixture": {"package": fixture.package, "counter_test_id": fixture.counter_test_id},
        "initial_count": initial_count,
        "final_count": initial_count + completed,
        "iterations_requested": iterations,
        "iterations_completed": completed,
        "host": {"operations": {name: _distribution(values) for name, values in host.items()}},
        "guest": {
            "operations": {
                operation: {"phases": {name: _distribution(values) for name, values in sorted(phases.items())}}
                for operation, phases in guest_operations.items()
            },
            "phases": {name: _distribution(values) for name, values in sorted(guest.items())},
        },
        "errors": errors[:MAX_SAMPLES],
    }


# Descriptive alias for integration runners that prefer an imperative name.
run_phase_benchmark = benchmark_phases

