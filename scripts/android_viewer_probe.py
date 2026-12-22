"""Bounded live I74 comparison of an independent screenshot viewer channel.

The probe owns one disposable Native fixture session per independent run.  The action channel is
the worker's MCP process; the viewer channel is a second MCP process that is
only allowed to call ``ui_screenshot``.  Viewer pacing never sleeps the action
loop or sends input to the guest.  A failed or uncertain mutation stops the
comparison instead of replaying it.
"""

from __future__ import annotations

import argparse
from io import BytesIO
import json
import math
import re
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.agent_session_benchmark import COUNTER, PACKAGE, frame_count
from scripts.android_control_probe import check_current
from scripts.benchmark import (
    McpProcess,
    assert_action_result,
    mcp_action_payload,
)
from scripts.experience.viewer_pacing import FrameObservation, FramePacer
from scripts.suite_android import AndroidWorker
from scripts.suite_io import sha


SERIAL_PATTERN = re.compile(r"emulator-[0-9]+")
API = "35"
ABI = "x86_64"
DEFAULT_RATES = (0, 5, 30)
DEFAULT_BLOCKS = 3
DEFAULT_RUNS = 3
DEFAULT_BLOCK_SECONDS = 1.5
MAX_BLOCK_SECONDS = 4.0
MAX_RUNS = 5
MAX_MEASUREMENT_SECONDS = 120.0
MAX_ACTIONS_PER_GROUP = 4
MAX_ERROR_RECORDS = 8


class ViewerProbeError(RuntimeError):
    """The live comparison cannot make a qualified claim."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ViewerProbeError(message)


def tap() -> dict[str, Any]:
    return {"action": "tap", "target": {"testId": COUNTER}}


def _valid_rates(rates: Iterable[int | float]) -> tuple[int, ...]:
    values = tuple(rates)
    if len(values) != 3:
        raise ViewerProbeError("exactly three distinct viewer rates are required")
    if any(isinstance(value, bool) or not isinstance(value, (int, float))
           or not 0 <= value <= 120 or int(value) != value for value in values):
        raise ViewerProbeError("viewer rates must be integer Hz values from 0 to 120")
    normalized = tuple(int(value) for value in values)
    if len(set(normalized)) != 3:
        raise ViewerProbeError("exactly three distinct viewer rates are required")
    return normalized


def balanced_orders(rates: Iterable[int | float], blocks: int = DEFAULT_BLOCKS) -> list[tuple[int, ...]]:
    """Return cyclic blocks in which every rate occupies every block position."""

    values = _valid_rates(rates)
    if type(blocks) is not int or blocks < len(values) or blocks > 6 or blocks % len(values):
        raise ViewerProbeError("blocks must be a positive multiple of the three rates")
    return [tuple(values[(position + block) % len(values)] for position in range(len(values)))
            for block in range(blocks)]


def _distribution(samples: list[float]) -> dict[str, float | int]:
    if not samples:
        return {"count": 0}
    ordered = sorted(float(value) for value in samples)
    rank = lambda percentile: ordered[max(0, (len(ordered) * percentile + 99) // 100 - 1)]
    return {
        "count": len(ordered),
        "min_ms": round(ordered[0], 3),
        "p50_ms": round(rank(50), 3),
        "p95_ms": round(rank(95), 3),
        "max_ms": round(ordered[-1], 3),
        "mean_ms": round(sum(ordered) / len(ordered), 3),
    }


def _semantic_observation(snapshot: dict[str, Any], expected_count: int, context: str,
                          *, minimum_snapshot_id: int | None = None,
                          expected_counter_id: int | None = None) -> dict[str, int]:
    """Validate one complete, unchanged semantic observation.

    A missing or truncated tree is not a zero-sized observation.  Snapshot and
    node identities are required so an action cannot be paired with a stale or
    recycled semantic result.
    """
    require(isinstance(snapshot, dict), f"{context} omitted semantic snapshot")
    require(snapshot.get("truncated") is False, f"{context} semantic snapshot is truncated")
    snapshot_id = snapshot.get("snapshotId")
    require(type(snapshot_id) is int and snapshot_id > 0,
            f"{context} semantic snapshot ID is missing")
    if minimum_snapshot_id is not None:
        require(snapshot_id > minimum_snapshot_id,
                f"{context} semantic snapshot did not advance")
    node = _counter_node(snapshot)
    counter_id = node["id"]
    if expected_counter_id is not None:
        require(counter_id == expected_counter_id,
                f"{context} semantic counter identity changed")
    expected_label = f"Count: {expected_count}"
    require(node.get("text") == expected_label,
            f"{context} counter did not show fixture {expected_label}")
    return {"snapshot_id": snapshot_id, "counter_id": counter_id, "count": expected_count}


def _validate_png(image: bytes) -> None:
    """Reject signature-only, short, or truncated PNG responses."""
    try:
        from PIL import Image

        with Image.open(BytesIO(image), formats=("PNG",)) as decoded:
            require(decoded.format == "PNG" and 1 <= decoded.width <= 4096
                    and 1 <= decoded.height <= 4096, "viewer PNG dimensions are invalid")
            decoded.verify()
        with Image.open(BytesIO(image), formats=("PNG",)) as decoded:
            decoded.load()
    except Exception as error:
        if isinstance(error, ViewerProbeError):
            raise
        raise ViewerProbeError("viewer PNG is missing, short, or truncated") from error


def _counter_node(snapshot: dict[str, Any]) -> dict[str, Any]:
    nodes = snapshot.get("nodes")
    require(isinstance(nodes, list), "snapshot omitted semantic nodes")
    matches = [node for node in nodes if isinstance(node, dict) and node.get("testId") == COUNTER]
    require(len(matches) == 1 and type(matches[0].get("id")) is int and matches[0]["id"] > 0,
            "native counter node ID is missing or ambiguous")
    return matches[0]


def _error_type(error: BaseException) -> str:
    return type(error).__name__[:64]


class _MonotonicClock:
    @staticmethod
    def now() -> float:
        return time.monotonic()

    @staticmethod
    def sleep(seconds: float) -> None:
        time.sleep(seconds)


@dataclass
class _ViewerFrameSource:
    """Read-only source adapter for FramePacer; never retains screenshot bytes."""

    mcp: Any
    sequence: int = 0
    attempts: int = 0
    screenshot_successes: int = 0
    bytes: int = 0
    traffic_bytes: int = 0
    valid_bytes: int = 0
    errors: list[str] | None = None

    def __post_init__(self) -> None:
        if self.errors is None:
            self.errors = []

    def latest(self, *, now: float | None = None) -> FrameObservation | None:
        self.attempts += 1
        try:
            image = self.mcp.screenshot("png")
            if isinstance(image, bytes):
                self.traffic_bytes += len(image)
                self.bytes = self.traffic_bytes
            require(isinstance(image, bytes) and image.startswith(b"\x89PNG\r\n\x1a\n"),
                    "viewer screenshot was not a PNG")
            _validate_png(image)
        except Exception as error:
            if len(self.errors or []) < MAX_ERROR_RECORDS:
                self.errors.append(_error_type(error))
            return None
        self.sequence += 1
        self.screenshot_successes += 1
        self.valid_bytes += len(image)
        # FramePacer only needs sequence/timestamp.  The image is deliberately
        # not placed in the observation or returned receipt.
        timestamp = time.monotonic() if now is None else now
        return FrameObservation(seq=self.sequence, timestamp=timestamp)


def _viewer_block(mcp: McpProcess, rate: int, duration: float) -> dict[str, Any]:
    started = time.monotonic()
    if rate == 0:
        time.sleep(duration)
        return {
            "status": "disabled",
            "claimable": True,
            "hz": rate,
            "sample_count": 0,
            "late_frames": 0,
            "screenshot_successes": 0,
            "requests": 0,
            "traffic_bytes": 0,
            "valid_bytes": 0,
            "bytes": 0,
            "pacer_status": "disabled",
            "elapsed_seconds": max(0.0, time.monotonic() - started),
            "errors": [],
        }
    source = _ViewerFrameSource(mcp)
    pacer = FramePacer(source, fps=rate, clock=_MonotonicClock())
    try:
        frames = list(pacer.sample_until(duration))
    except Exception as error:
        return {
            "status": "inconclusive",
            "claimable": False,
            "hz": rate,
            "sample_count": source.sequence,
            "late_frames": pacer.dropped,
            "screenshot_successes": source.screenshot_successes,
            "requests": source.attempts,
            "traffic_bytes": source.traffic_bytes,
            "valid_bytes": source.valid_bytes,
            "bytes": source.traffic_bytes,
            "pacer_status": pacer.status,
            "elapsed_seconds": max(0.0, time.monotonic() - started),
            "errors": [*source.errors[:MAX_ERROR_RECORDS], _error_type(error)][:MAX_ERROR_RECORDS],
        }
    errors = list(source.errors[:MAX_ERROR_RECORDS])
    claimable = not errors and bool(frames)
    return {
        "status": "passed" if claimable else "inconclusive",
        "claimable": claimable,
        "hz": rate,
        "sample_count": len(frames),
        # The pacer never shows a capture that finishes after the deadline.
        "late_frames": pacer.dropped,
        "screenshot_successes": source.screenshot_successes,
        "requests": source.attempts,
        "traffic_bytes": source.traffic_bytes,
        "valid_bytes": source.valid_bytes,
        "bytes": source.traffic_bytes,
        "pacer_status": pacer.status,
        "elapsed_seconds": max(0.0, time.monotonic() - started),
        "errors": errors,
    }


def _action_sample(worker: AndroidWorker, expected_count: int,
                   *, minimum_snapshot_id: int | None = None) -> dict[str, Any]:
    before = worker._snapshot()
    before_observation = _semantic_observation(
        before, expected_count, "viewer probe action precondition",
        minimum_snapshot_id=minimum_snapshot_id)
    check_current(worker)
    started = time.monotonic_ns()
    # This is the only mutating request in the sample.  Never retry it after a
    # transport, dispatch, or settlement ambiguity.
    result = mcp_action_payload(worker.mcp.call_tool("ui_act", tap()))
    elapsed = time.monotonic_ns() - started
    worker._check()
    require(elapsed > 0, "non-monotonic action clock")
    assert_action_result(result, expected_count + 1, "viewer probe action")
    require(result.get("dispatch", {}).get("outcome") == "accepted",
            "action dispatch outcome was not accepted")
    after = result["snapshot"]
    after_observation = _semantic_observation(
        after, expected_count + 1, "viewer probe action result",
        minimum_snapshot_id=before_observation["snapshot_id"],
        expected_counter_id=before_observation["counter_id"])
    return {
        "duration_ms": elapsed / 1_000_000,
        "counter_before": expected_count,
        "counter_after": expected_count + 1,
        "counter_id_before": before_observation["counter_id"],
        "counter_id_after": after_observation["counter_id"],
        "snapshot_id_before": before_observation["snapshot_id"],
        "snapshot_id_after": after_observation["snapshot_id"],
    }


def _confirm_pixels(viewer: McpProcess, worker: AndroidWorker, expected_count: int,
                    *, minimum_snapshot_id: int | None = None,
                    expected_counter_id: int | None = None) -> dict[str, Any]:
    snapshot = worker._snapshot()
    observation = _semantic_observation(
        snapshot, expected_count, "viewer probe final semantic state",
        minimum_snapshot_id=minimum_snapshot_id, expected_counter_id=expected_counter_id)
    attempts = 0
    total_bytes = 0
    errors: list[str] = []
    deadline = time.monotonic() + 2.0
    while attempts < 4 and time.monotonic() < deadline:
        attempts += 1
        try:
            image = viewer.screenshot("png")
            require(isinstance(image, bytes), "viewer final screenshot was not bytes")
            total_bytes += len(image)
            observed = frame_count(image, snapshot)
            if observed == expected_count:
                return {
                    "success": True,
                    "attempts": attempts,
                    "bytes": total_bytes,
                    "counter": expected_count,
                    "counter_id": observation["counter_id"],
                    "snapshot_id": observation["snapshot_id"],
                    "errors": errors,
                }
            errors.append("pixel_counter_mismatch")
        except Exception as error:
            if len(errors) < MAX_ERROR_RECORDS:
                errors.append(_error_type(error))
    return {
        "success": False,
        "attempts": attempts,
        "bytes": total_bytes,
        "counter": expected_count,
        "counter_id": observation["counter_id"],
        "snapshot_id": observation["snapshot_id"],
        "errors": errors[:MAX_ERROR_RECORDS],
    }


def _run_group(worker: AndroidWorker, viewer: McpProcess, rate: int, block_seconds: float,
               expected_count: int, actions_per_group: int) -> tuple[dict[str, Any], int]:
    viewer_result: dict[str, Any] = {}
    check_current(worker)

    def sample_viewer() -> None:
        nonlocal viewer_result
        viewer_result = _viewer_block(viewer, rate, block_seconds)

    thread = threading.Thread(target=sample_viewer, name=f"viewer-{rate}", daemon=True)
    thread.start()
    actions: list[dict[str, Any]] = []
    action_error: str | None = None
    try:
        for _ in range(actions_per_group):
            previous = actions[-1]["snapshot_id_after"] if actions else None
            actions.append(_action_sample(
                worker, expected_count + len(actions), minimum_snapshot_id=previous))
    except Exception as error:
        action_error = _error_type(error)
    thread.join(timeout=block_seconds + 2.0)
    if thread.is_alive():
        # A blocked read-only viewer must not keep the owned worker alive.
        viewer.close()
        thread.join(timeout=5.0)
        if thread.is_alive():
            action_error = action_error or "viewer_thread_did_not_close"
    final_count = expected_count + len(actions)
    confirmation = None
    confirmation_error: str | None = None
    if action_error is None and not thread.is_alive():
        last = actions[-1] if actions else None
        try:
            confirmation = _confirm_pixels(
                viewer, worker, final_count,
                minimum_snapshot_id=last["snapshot_id_after"] if last else None,
                expected_counter_id=last["counter_id_after"] if last else None)
        except Exception as error:
            confirmation_error = _error_type(error)
    viewer_ok = viewer_result.get("status") in ("passed", "disabled")
    pixels_ok = confirmation is not None and confirmation.get("success") is True
    status = "passed" if action_error is None and viewer_ok and pixels_ok else "inconclusive"
    group = {
        "status": status,
        "claimable": status == "passed",
        "viewer": viewer_result,
        "actions": {
            "count": len(actions),
            "timing": _distribution([sample["duration_ms"] for sample in actions]),
            "semantic_latency_samples_ms": [round(sample["duration_ms"], 3) for sample in actions],
            "counter_ids": [sample["counter_id_after"] for sample in actions],
            "snapshot_ids": [sample["snapshot_id_after"] for sample in actions],
        },
        "semantic": {
            "complete": bool(actions) and action_error is None
            and confirmation is not None and confirmation.get("success") is True,
            "changed": bool(actions) and any(
                sample["counter_id_before"] != sample["counter_id_after"]
                or sample["snapshot_id_after"] <= sample["snapshot_id_before"]
                for sample in actions),
        },
        "counter": {
            "before": expected_count,
            "after": final_count,
            "before_id": actions[0]["counter_id_before"] if actions else None,
            "after_id": actions[-1]["counter_id_after"] if actions else None,
            "final_id": confirmation.get("counter_id") if confirmation else None,
            "final_pixels_confirmed": pixels_ok,
        },
        "confirmation": confirmation,
        "errors": ([{"stage": "action", "type": action_error}] if action_error else [])
        + ([{"stage": "viewer", "type": "viewer_inconclusive"}] if not viewer_ok else [])
        + ([{"stage": "pixels", "type": confirmation_error or "pixel_confirmation_failed"}]
           if not pixels_ok else []),
    }
    return group, final_count


def _empty_rate_summary() -> dict[str, Any]:
    return {
        "status": "inconclusive",
        "runs": 0,
        "groups": 0,
        "actions": None,
        "semantic_latency_ms": None,
        "traffic_bytes": None,
        "valid_bytes": None,
        "screenshots": None,
        "late_frames": None,
        "viewer_requests": None,
        "elapsed_seconds": None,
        "traffic_bytes_per_second": None,
    }


def aggregate_runs(run_reports: list[dict[str, Any]], rates: Iterable[int | float], *,
                   runs: int, blocks: int, actions_per_group: int) -> dict[str, Any]:
    """Aggregate only complete, matched multi-run observations.

    The function deliberately returns an inconclusive summary instead of
    filling missing groups with zero.  A rate is claimable only when every
    requested run/block has the expected order, semantic work, complete
    viewer observations, and confirmed pixels.
    """
    values = _valid_rates(rates)
    if type(runs) is not int or not 1 <= runs <= MAX_RUNS:
        raise ViewerProbeError("runs is outside the safe bound")
    if type(blocks) is not int or blocks < len(values) or blocks > 6 or blocks % len(values):
        raise ViewerProbeError("blocks must be a positive multiple of the three rates")
    if type(actions_per_group) is not int or not 1 <= actions_per_group <= MAX_ACTIONS_PER_GROUP:
        raise ViewerProbeError("actions_per_group is outside the safe bound")

    summaries = {str(rate): _empty_rate_summary() for rate in values}
    samples: dict[int, dict[str, list[float] | int]] = {
        rate: {"latency": [], "traffic": 0, "valid": 0, "screenshots": 0,
               "late": 0, "requests": 0, "elapsed": 0.0, "groups": 0, "runs": 0}
        for rate in values
    }
    errors: list[str] = []
    valid = len(run_reports) == runs
    rate_valid = {rate: valid for rate in values}
    if not valid:
        errors.append(f"expected {runs} runs, observed {len(run_reports)}")

    expected_orders = balanced_orders(values, blocks)
    for run_index in range(runs):
        run = run_reports[run_index] if run_index < len(run_reports) else None
        run_valid = isinstance(run, dict) and run.get("status") == "passed" \
            and run.get("claimable") is True and run.get("clean") is True
        if not run_valid:
            valid = False
            for rate in values:
                rate_valid[rate] = False
            errors.append(f"run {run_index} is missing a clean passing receipt")
        run_blocks = run.get("blocks") if isinstance(run, dict) else None
        if not isinstance(run_blocks, list) or len(run_blocks) != blocks:
            valid = False
            for rate in values:
                rate_valid[rate] = False
            errors.append(f"run {run_index} has missing or short blocks")
            continue
        for block_index, expected_order in enumerate(expected_orders):
            block = run_blocks[block_index]
            groups = block.get("groups") if isinstance(block, dict) else None
            if (not isinstance(block, dict) or block.get("index") != block_index
                    or block.get("order_hz") != list(expected_order)
                    or not isinstance(groups, list) or len(groups) != len(values)):
                valid = False
                for rate in values:
                    rate_valid[rate] = False
                errors.append(f"run {run_index} block {block_index} changed, missing, or short")
                continue
            for position, rate in enumerate(expected_order):
                group = groups[position]
                target = samples[rate]
                target["groups"] += 1
                target["runs"] = max(target["runs"], run_index + 1)
                group_valid = isinstance(group, dict) and group.get("status") == "passed" \
                    and group.get("claimable") is True and not group.get("errors")
                viewer = group.get("viewer") if isinstance(group, dict) else None
                actions = group.get("actions") if isinstance(group, dict) else None
                semantic = group.get("semantic") if isinstance(group, dict) else None
                counter = group.get("counter") if isinstance(group, dict) else None
                if not isinstance(viewer, dict) or not isinstance(actions, dict) \
                        or not isinstance(semantic, dict) or not isinstance(counter, dict):
                    group_valid = False
                else:
                    expected_viewer_status = "disabled" if rate == 0 else "passed"
                    elapsed = viewer.get("elapsed_seconds")
                    screenshots = viewer.get("screenshot_successes")
                    late = viewer.get("late_frames")
                    requests = viewer.get("requests")
                    traffic = viewer.get("traffic_bytes")
                    valid_bytes = viewer.get("valid_bytes")
                    numeric_elapsed = (isinstance(elapsed, (int, float))
                                       and not isinstance(elapsed, bool)
                                       and math.isfinite(float(elapsed)) and elapsed > 0)
                    numeric_bytes = all(isinstance(value, int) and not isinstance(value, bool)
                                        and value >= 0
                                        for value in (screenshots, requests, traffic, valid_bytes))
                    if (viewer.get("hz") != rate or viewer.get("status") != expected_viewer_status
                            or viewer.get("claimable") is not True or viewer.get("errors")
                            or not numeric_elapsed or not numeric_bytes):
                        group_valid = False
                    expected_samples = 0 if rate == 0 else viewer.get("sample_count")
                    sample_shape = (isinstance(expected_samples, int)
                                    and not isinstance(expected_samples, bool)
                                    and expected_samples >= 0)
                    if not sample_shape:
                        group_valid = False
                    elif not numeric_bytes:
                        group_valid = False
                    elif type(late) is not int or late not in ((0,) if rate == 0 else (0, 1)):
                        group_valid = False
                    elif (screenshots != expected_samples + late or requests < expected_samples
                          or valid_bytes != traffic
                          or (rate == 0 and (traffic != 0 or expected_samples != 0))
                          or (rate > 0 and (expected_samples <= 0 or traffic <= 0))):
                        group_valid = False
                    latencies = actions.get("semantic_latency_samples_ms")
                    if (actions.get("count") != actions_per_group or not isinstance(latencies, list)
                            or len(latencies) != actions_per_group
                            or any(isinstance(value, bool) or not isinstance(value, (int, float))
                                   or not math.isfinite(float(value)) or value < 0 for value in latencies)):
                        group_valid = False
                    if (semantic.get("complete") is not True or semantic.get("changed") is not False
                            or counter.get("final_pixels_confirmed") is not True):
                        group_valid = False
                if not group_valid:
                    valid = False
                    rate_valid[rate] = False
                    errors.append(f"run {run_index} block {block_index} {rate}Hz group is incomplete")
                    continue
                target["latency"].extend(float(value) for value in actions["semantic_latency_samples_ms"])
                target["traffic"] += int(viewer["traffic_bytes"])
                target["valid"] += int(viewer["valid_bytes"])
                target["screenshots"] += int(viewer["screenshot_successes"])
                target["late"] += viewer["late_frames"]
                target["requests"] += int(viewer["requests"])
                target["elapsed"] += float(viewer["elapsed_seconds"])

    for rate in values:
        key = str(rate)
        target = samples[rate]
        summary = summaries[key]
        if (rate_valid[rate] and target["groups"] == runs * blocks and
                len(target["latency"]) == runs * blocks * actions_per_group):
            elapsed = float(target["elapsed"])
            summary.update({
                "status": "passed",
                "runs": runs,
                "groups": target["groups"],
                "actions": len(target["latency"]),
                "semantic_latency_ms": _distribution(target["latency"]),
                "traffic_bytes": target["traffic"],
                "valid_bytes": target["valid"],
                "screenshots": target["screenshots"],
                "late_frames": target["late"],
                "viewer_requests": target["requests"],
                "elapsed_seconds": round(elapsed, 6),
                "traffic_bytes_per_second": round(target["traffic"] / elapsed, 3)
                if elapsed > 0 else None,
            })
        else:
            summary["runs"] = target["runs"]
            summary["groups"] = target["groups"]

    if len(errors) > MAX_ERROR_RECORDS:
        errors = errors[:MAX_ERROR_RECORDS]
    return {
        "status": "passed" if valid else "inconclusive",
        "claimable": valid,
        "runs": runs,
        "blocks_per_run": blocks,
        "actions_per_group": actions_per_group,
        "by_rate": summaries,
        "errors": errors,
    }


def _run_once(binary: Path, serial: str, agent: Path, fixture: Path, values: tuple[int, ...],
              blocks: int, block_seconds: float, actions_per_group: int,
              run_index: int) -> dict[str, Any]:
    worker = AndroidWorker(str(binary.resolve()), serial, [agent, fixture],
                           {"api": API, "abi": ABI})
    viewer: McpProcess | None = None
    report: dict[str, Any] = {
        "index": run_index,
        "status": "inconclusive",
        "claimable": False,
        "blocks": [],
        "errors": [],
    }
    expected_count = 0
    try:
        worker.acquire(0, {"locks": []})
        worker._start()
        viewer = McpProcess(worker.binary, worker.device)
        initial = worker._snapshot()
        initial_observation = _semantic_observation(initial, 0, "viewer probe initial fixture")
        report["initial"] = initial_observation
        stopped = False
        for block_index, order in enumerate(balanced_orders(values, blocks)):
            block = {"index": block_index, "order_hz": list(order), "groups": []}
            for rate in order:
                if stopped:
                    break
                group, expected_count = _run_group(
                    worker, viewer, rate, float(block_seconds), expected_count, actions_per_group)
                block["groups"].append(group)
                if group["status"] != "passed":
                    report["errors"].append({"stage": "group", "block": block_index,
                                             "hz": rate, "type": "inconclusive"})
                    stopped = True
            report["blocks"].append(block)
            if stopped:
                break
        report["final_count"] = expected_count
        report["status"] = ("passed" if len(report["blocks"]) == blocks
                             and all(group["status"] == "passed"
                                     for block in report["blocks"] for group in block["groups"])
                             else "inconclusive")
        report["claimable"] = report["status"] == "passed"
    except Exception as error:
        report["errors"].append({"stage": "setup_or_probe", "type": _error_type(error)})
    finally:
        if viewer is not None:
            try:
                viewer.close()
            except Exception as error:
                report["errors"].append({"stage": "viewer_close", "type": _error_type(error)})
        try:
            clean = worker.release()
        except Exception as error:
            report["errors"].append({"stage": "worker_release", "type": _error_type(error)})
            clean = False
    report["cleanup"] = {
        "released": bool(clean),
        "forward_removed": bool(clean and worker.teardown
                                and worker.teardown.get("forward") == "removed"),
        "packages_stopped": sorted(worker.teardown.get("stopped", []))
        if worker.teardown else [],
    }
    report["clean"] = bool(clean and report["cleanup"]["forward_removed"]
                           and report["cleanup"]["packages_stopped"] == ["dev.ashnazg.agent", PACKAGE])
    if not report["clean"]:
        report["claimable"] = False
        report["status"] = "inconclusive"
    return report


def run(binary: Path, serial: str, agent: Path, fixture: Path, *,
        rates: Iterable[int | float] = DEFAULT_RATES, blocks: int = DEFAULT_BLOCKS,
        runs: int = DEFAULT_RUNS, block_seconds: float = DEFAULT_BLOCK_SECONDS,
        actions_per_group: int = 2) -> dict[str, Any]:
    """Run matched semantic work in independent disposable viewer sessions."""

    if not SERIAL_PATTERN.fullmatch(serial):
        raise ViewerProbeError("explicit disposable emulator serial is required")
    values = _valid_rates(rates)
    orders = balanced_orders(values, blocks)
    if type(runs) is not int or not 1 <= runs <= MAX_RUNS:
        raise ViewerProbeError("runs is outside the safe bound")
    if (isinstance(block_seconds, bool) or not isinstance(block_seconds, (int, float))
            or not 0.1 <= block_seconds <= MAX_BLOCK_SECONDS):
        raise ViewerProbeError("block_seconds is outside the safe bound")
    if type(actions_per_group) is not int or not 1 <= actions_per_group <= MAX_ACTIONS_PER_GROUP:
        raise ViewerProbeError("actions_per_group is outside the safe bound")
    estimated_seconds = runs * len(orders) * len(values) * float(block_seconds)
    if estimated_seconds > MAX_MEASUREMENT_SECONDS:
        raise ViewerProbeError("viewer measurement exceeds the bounded duration")
    paths = {"binary": binary, "agent": agent, "fixture": fixture}
    pins = {name: sha(path.read_bytes()) for name, path in paths.items()}
    report: dict[str, Any] = {
        "schema_version": 2,
        "status": "inconclusive",
        "claimable": False,
        "api": int(API),
        "abi": ABI,
        "package": PACKAGE,
        "counter_test_id": COUNTER,
        "channels": {"actions": "worker_mcp", "viewer": "second_mcp_read_only"},
        "rates_hz": list(values),
        "runs_requested": runs,
        "blocks_requested": len(orders),
        "groups_requested": runs * len(orders) * len(values),
        "block_seconds": float(block_seconds),
        "actions_per_group": actions_per_group,
        "measurement_budget_seconds": estimated_seconds,
        "runs": [],
        "blocks": [],
        "sha256": pins,
        "metadata_only": True,
        "raw_content": False,
        "errors": [],
    }
    for run_index in range(runs):
        run_report = _run_once(binary, serial, agent, fixture, values, blocks,
                               float(block_seconds), actions_per_group, run_index)
        report["runs"].append(run_report)
        report["blocks"].extend({**block, "run": run_index}
                                for block in run_report.get("blocks", []))
        if run_report.get("status") != "passed":
            report["errors"].extend(run_report.get("errors", [])[:MAX_ERROR_RECORDS])
            break
    aggregate = aggregate_runs(report["runs"], values, runs=runs, blocks=blocks,
                               actions_per_group=actions_per_group)
    report["by_rate"] = aggregate["by_rate"]
    report["aggregation"] = {key: value for key, value in aggregate.items() if key != "by_rate"}
    report["errors"].extend(aggregate["errors"])
    report["errors"] = report["errors"][:MAX_ERROR_RECORDS]
    report["final_counts"] = [item.get("final_count") for item in report["runs"]]
    report["final_count"] = report["final_counts"][0] if len(report["runs"]) == 1 else None
    report["clean"] = bool(len(report["runs"]) == runs
                           and all(item.get("clean") is True for item in report["runs"]))
    report["claimable"] = bool(aggregate["claimable"] and report["clean"] and not report["errors"])
    report["status"] = "passed" if report["claimable"] else "inconclusive"
    require(all(pins[name] == sha(path.read_bytes()) for name, path in paths.items()),
            "input artifact changed during verification")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--disposable-serial", required=True)
    parser.add_argument("--rates", type=int, nargs=3, default=DEFAULT_RATES,
                        metavar=("ZERO", "LOW", "HIGH"))
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    parser.add_argument("--blocks", type=int, default=DEFAULT_BLOCKS)
    parser.add_argument("--block-seconds", type=float, default=DEFAULT_BLOCK_SECONDS)
    parser.add_argument("--actions-per-group", type=int, default=2)
    for name in ("agent", "fixture"):
        parser.add_argument("--" + name, type=Path,
                            default=Path(f"agent-android/{name}/build/outputs/apk/debug/{name}-debug.apk"))
    args = parser.parse_args()
    try:
        report = run(args.binary, args.disposable_serial, args.agent, args.fixture,
                     rates=args.rates, runs=args.runs, blocks=args.blocks,
                     block_seconds=args.block_seconds,
                     actions_per_group=args.actions_per_group)
    except Exception as error:
        report = {"schema_version": 2, "status": "inconclusive", "claimable": False,
                  "metadata_only": True, "raw_content": False,
                  "errors": [{"stage": "validation", "type": _error_type(error)}]}
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0 if report.get("status") == "passed" and report.get("claimable") else 1


if __name__ == "__main__":
    raise SystemExit(main())
