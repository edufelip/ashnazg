"""Verify that late stale search responses cannot overwrite newer query intent.

All device, service, and UI interactions stay behind ``SearchOrderAdapter``.
Importing this module performs no filesystem, subprocess, or network work.
"""

from __future__ import annotations

from collections import Counter
import copy
import math
from typing import Any, Protocol

from .experience.contracts import identifier
from .experience.replay import contains_credential_literal

SCHEMA_VERSION = 1
DEFAULT_RENDER_INTERVAL_MS = 150
MAX_RENDER_INTERVAL_MS = 60_000

_MODES = frozenset({"reverse", "normal"})
_DELIVERY_STATUSES = frozenset({"delivered", "canceled"})

_REQUEST_KEYS = frozenset({
    "schema",
    "run_id",
    "allow_live_execution",
    "mode",
    "render_interval_ms",
    "surfaces",
    "queries",
    "completion_order",
})
_QUERY_KEYS = frozenset({
    "query_id",
    "generation",
    "result_ids",
    "viewport_bounds",
})
_VIEWPORT_KEYS = frozenset({"north", "south", "east", "west"})
_RECEIPT_KEYS = frozenset({"query_id", "generation", "receipt_id", "received"})
_DELIVERY_KEYS = frozenset({"query_id", "status", "delivered", "canceled"})
_OBSERVATION_KEYS = frozenset({"selected_generation", "surfaces"})
_SURFACE_ENTRY_KEYS = frozenset({"result_ids", "viewport_bounds"})


class SearchOrderAdapter(Protocol):
    offline_only: bool

    def setup_session(self, run_id: str, surfaces: list[str]) -> dict[str, Any]: ...
    def issue_search(self, session: dict[str, Any], query: dict[str, Any]) -> dict[str, Any]: ...
    def release_response(
        self,
        session: dict[str, Any],
        query_id: str,
        result_ids: list[int | str],
        *,
        viewport_bounds: dict[str, float] | None = None,
    ) -> dict[str, Any]: ...
    def wait_render_interval(self, session: dict[str, Any], interval_ms: int) -> bool: ...
    def read_surfaces(self, session: dict[str, Any], surfaces: list[str]) -> dict[str, Any]: ...
    def cleanup_session(self, session: dict[str, Any]) -> bool: ...


class _InvalidAdapterResponse(ValueError):
    """Raised when an adapter returns a malformed or mismatched payload."""


def _reject_unknown_keys(obj: Any, allowed: frozenset[str], name: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError(f"{name} must be an object")
    extra = set(obj.keys()) - allowed
    if extra:
        raise ValueError(f"{name} contains unknown keys: {', '.join(sorted(str(k) for k in extra))}")
    return obj


def _safe_id(value: Any, name: str) -> str:
    safe = identifier(value)
    if contains_credential_literal(safe):
        raise ValueError(f"credential-like identifier in {name}")
    return safe


def _strict_bool(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be boolean")
    return value


def _strict_int(value: Any, name: str) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer")
    return value


def _parse_viewport_bounds(raw: Any, name: str) -> dict[str, float]:
    obj = _reject_unknown_keys(raw, _VIEWPORT_KEYS, name)
    bounds: dict[str, float] = {}
    for key in ("north", "south", "east", "west"):
        if key not in obj:
            raise ValueError(f"{name} missing required field: {key}")
        value = obj[key]
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f"{name}.{key} must be a finite number")
        bounds[key] = float(value)
    if bounds["south"] > bounds["north"]:
        raise ValueError(f"{name}.south must be <= {name}.north")
    return bounds


def _parse_result_ids(raw: Any, name: str, *, allow_empty: bool = False) -> list[int | str]:
    if not isinstance(raw, list):
        raise ValueError(f"{name} must be a list")
    if not allow_empty and not raw:
        raise ValueError(f"{name} must be non-empty")
    parsed: list[int | str] = []
    for idx, item in enumerate(raw):
        if type(item) is int:
            parsed.append(item)
        elif isinstance(item, str):
            parsed.append(_safe_id(item, f"{name}[{idx}]"))
        else:
            raise ValueError(f"{name}[{idx}] must be an int or safe string")
    return parsed


def _parse_request(request: Any) -> dict[str, Any]:
    obj = _reject_unknown_keys(request, _REQUEST_KEYS, "request")
    if _strict_int(obj.get("schema"), "schema") != SCHEMA_VERSION:
        raise ValueError("request schema must be integer 1")
    run_id = _safe_id(obj.get("run_id"), "run_id")
    allow_live = _strict_bool(obj.get("allow_live_execution", False), "allow_live_execution")

    mode = obj.get("mode", "reverse")
    if not isinstance(mode, str) or mode not in _MODES:
        raise ValueError("mode must be 'reverse' or 'normal'")

    render_interval_ms = _strict_int(
        obj.get("render_interval_ms", DEFAULT_RENDER_INTERVAL_MS),
        "render_interval_ms",
    )
    if not (0 <= render_interval_ms <= MAX_RENDER_INTERVAL_MS):
        raise ValueError(f"render_interval_ms must be in [0, {MAX_RENDER_INTERVAL_MS}]")

    raw_surfaces = obj.get("surfaces")
    if not isinstance(raw_surfaces, list) or not raw_surfaces:
        raise ValueError("surfaces must be a non-empty list")
    surfaces: list[str] = []
    seen_surfaces: set[str] = set()
    for idx, raw_surface in enumerate(raw_surfaces):
        surface = _safe_id(raw_surface, f"surfaces[{idx}]")
        if surface in seen_surfaces:
            raise ValueError(f"duplicate surface: {surface}")
        seen_surfaces.add(surface)
        surfaces.append(surface)

    has_map = "map" in seen_surfaces

    raw_queries = obj.get("queries")
    if not isinstance(raw_queries, list) or len(raw_queries) < 2:
        raise ValueError("queries must contain at least 2 entries")
    queries: list[dict[str, Any]] = []
    seen_query_ids: set[str] = set()
    prev_generation: int | None = None
    for idx, raw_query in enumerate(raw_queries):
        name = f"queries[{idx}]"
        qobj = _reject_unknown_keys(raw_query, _QUERY_KEYS, name)
        for required in ("query_id", "generation", "result_ids"):
            if required not in qobj:
                raise ValueError(f"{name} missing required field: {required}")
        query_id = _safe_id(qobj["query_id"], f"{name}.query_id")
        if query_id in seen_query_ids:
            raise ValueError(f"duplicate query_id: {query_id}")
        seen_query_ids.add(query_id)

        generation = _strict_int(qobj["generation"], f"{name}.generation")
        if generation <= 0:
            raise ValueError(f"{name}.generation must be a positive integer")
        if prev_generation is not None and generation <= prev_generation:
            raise ValueError("query generations must be strictly increasing")
        prev_generation = generation

        result_ids = _parse_result_ids(qobj["result_ids"], f"{name}.result_ids", allow_empty=False)

        raw_vp = qobj.get("viewport_bounds")
        if has_map:
            if raw_vp is None:
                raise ValueError(f"{name}.viewport_bounds is required when 'map' is in surfaces")
            viewport_bounds: dict[str, float] | None = _parse_viewport_bounds(
                raw_vp, f"{name}.viewport_bounds"
            )
        elif raw_vp is not None:
            viewport_bounds = _parse_viewport_bounds(raw_vp, f"{name}.viewport_bounds")
        else:
            viewport_bounds = None

        query_entry: dict[str, Any] = {
            "query_id": query_id,
            "generation": generation,
            "result_ids": result_ids,
        }
        if viewport_bounds is not None:
            query_entry["viewport_bounds"] = viewport_bounds
        queries.append(query_entry)

    search_order = [q["query_id"] for q in queries]
    raw_completion = obj.get("completion_order")
    if not isinstance(raw_completion, list) or len(raw_completion) != len(search_order):
        raise ValueError("completion_order must be an exact permutation of query_ids")
    completion_order = [
        _safe_id(item, f"completion_order[{idx}]")
        for idx, item in enumerate(raw_completion)
    ]
    if sorted(completion_order) != sorted(search_order):
        raise ValueError("completion_order must be an exact permutation of query_ids")
    if mode == "normal" and completion_order != search_order:
        raise ValueError("normal mode requires completion_order to match search_order")
    if mode == "reverse" and completion_order == search_order:
        raise ValueError("reverse mode requires completion_order to differ from search_order")

    return {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "allow_live_execution": allow_live,
        "mode": mode,
        "render_interval_ms": render_interval_ms,
        "surfaces": surfaces,
        "queries": queries,
        "search_order": search_order,
        "completion_order": completion_order,
    }


def _validate_session(raw: Any, run_id: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise _InvalidAdapterResponse("session handle must be an object")
    try:
        _safe_id(raw.get("session_id"), "session.session_id")
    except ValueError as exc:
        raise _InvalidAdapterResponse(str(exc)) from exc
    if raw.get("run_id") != run_id:
        raise _InvalidAdapterResponse("session.run_id does not match request.run_id")
    return copy.deepcopy(raw)


def _validate_receipt(raw: Any, query: dict[str, Any]) -> dict[str, Any]:
    try:
        obj = _reject_unknown_keys(raw, _RECEIPT_KEYS, "receipt")
        for required in ("query_id", "generation", "receipt_id", "received"):
            if required not in obj:
                raise _InvalidAdapterResponse(f"receipt missing required field: {required}")
        if obj["query_id"] != query["query_id"]:
            raise _InvalidAdapterResponse("receipt.query_id mismatch")
        if _strict_int(obj["generation"], "receipt.generation") != query["generation"]:
            raise _InvalidAdapterResponse("receipt.generation mismatch")
        receipt_id = _safe_id(obj["receipt_id"], "receipt.receipt_id")
        received = _strict_bool(obj["received"], "receipt.received")
        if received is not True:
            raise _InvalidAdapterResponse("receipt.received must be True")
    except _InvalidAdapterResponse:
        raise
    except ValueError as exc:
        raise _InvalidAdapterResponse(str(exc)) from exc
    return {
        "query_id": obj["query_id"],
        "generation": obj["generation"],
        "receipt_id": receipt_id,
        "received": True,
    }


def _validate_delivery(raw: Any, query_id: str) -> dict[str, Any]:
    try:
        obj = _reject_unknown_keys(raw, _DELIVERY_KEYS, "delivery")
        for required in ("query_id", "status", "delivered", "canceled"):
            if required not in obj:
                raise _InvalidAdapterResponse(f"delivery missing required field: {required}")
        if obj["query_id"] != query_id:
            raise _InvalidAdapterResponse("delivery.query_id mismatch")
        status = obj["status"]
        if not isinstance(status, str) or status not in _DELIVERY_STATUSES:
            raise _InvalidAdapterResponse("delivery.status must be 'delivered' or 'canceled'")
        delivered = _strict_bool(obj["delivered"], "delivery.delivered")
        canceled = _strict_bool(obj["canceled"], "delivery.canceled")
        if delivered != (status == "delivered") or canceled != (status == "canceled"):
            raise _InvalidAdapterResponse("delivery booleans do not match status")
    except _InvalidAdapterResponse:
        raise
    except ValueError as exc:
        raise _InvalidAdapterResponse(str(exc)) from exc
    return {
        "query_id": query_id,
        "status": status,
        "delivered": delivered,
        "canceled": canceled,
    }


def _validate_observation(raw: Any, surfaces: list[str]) -> dict[str, Any]:
    try:
        obj = _reject_unknown_keys(raw, _OBSERVATION_KEYS, "observation")
        for required in ("selected_generation", "surfaces"):
            if required not in obj:
                raise _InvalidAdapterResponse(f"observation missing required field: {required}")
        selected_generation = _strict_int(obj["selected_generation"], "observation.selected_generation")
        raw_surfaces = obj["surfaces"]
        if not isinstance(raw_surfaces, dict):
            raise _InvalidAdapterResponse("observation.surfaces must be an object")

        parsed_surfaces: dict[str, dict[str, Any]] = {}
        for surface in surfaces:
            if surface not in raw_surfaces:
                raise _InvalidAdapterResponse(f"observation missing declared surface: {surface}")
            entry = _reject_unknown_keys(raw_surfaces[surface], _SURFACE_ENTRY_KEYS, f"observation.surfaces[{surface}]")
            if "result_ids" not in entry:
                raise _InvalidAdapterResponse(f"observation.surfaces[{surface}] missing result_ids")
            result_ids = _parse_result_ids(
                entry["result_ids"],
                f"observation.surfaces[{surface}].result_ids",
                allow_empty=True,
            )
            parsed_entry: dict[str, Any] = {"result_ids": result_ids}
            if surface == "map":
                if "viewport_bounds" not in entry or entry["viewport_bounds"] is None:
                    raise _InvalidAdapterResponse("observation.surfaces[map] missing viewport_bounds")
                parsed_entry["viewport_bounds"] = _parse_viewport_bounds(
                    entry["viewport_bounds"],
                    "observation.surfaces[map].viewport_bounds",
                )
            elif entry.get("viewport_bounds") is not None:
                parsed_entry["viewport_bounds"] = _parse_viewport_bounds(
                    entry["viewport_bounds"],
                    f"observation.surfaces[{surface}].viewport_bounds",
                )
            parsed_surfaces[surface] = parsed_entry
    except _InvalidAdapterResponse:
        raise
    except ValueError as exc:
        raise _InvalidAdapterResponse(str(exc)) from exc

    return {
        "selected_generation": selected_generation,
        "surfaces": parsed_surfaces,
    }


def _same_elements_wrong_order(actual: list[int | str], expected: list[int | str]) -> bool:
    if actual == expected or len(actual) != len(expected):
        return False
    return Counter((type(item), item) for item in actual) == Counter((type(item), item) for item in expected)


def _evaluate_surfaces(
    observation: dict[str, Any],
    surfaces: list[str],
    latest: dict[str, Any],
    older_queries: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], bool, bool]:
    verdicts: dict[str, dict[str, Any]] = {}
    all_passed = True
    any_stale_overwrite = False
    selected_generation = observation["selected_generation"]
    expected_ids = latest["result_ids"]

    for surface in surfaces:
        state = observation["surfaces"][surface]
        visible_ids = state["result_ids"]
        viewport_matched: bool | None = None
        if surface == "map":
            viewport_matched = state["viewport_bounds"] == latest["viewport_bounds"]

        if visible_ids != expected_ids:
            if any(visible_ids == older["result_ids"] for older in older_queries):
                surface_reason: str | None = "stale_overwrite"
                any_stale_overwrite = True
            elif _same_elements_wrong_order(visible_ids, expected_ids):
                surface_reason = "order_mismatch"
            else:
                surface_reason = "result_mismatch"
        elif surface == "map" and viewport_matched is False:
            surface_reason = "viewport_mismatch"
        elif selected_generation != latest["generation"]:
            surface_reason = "generation_mismatch"
        else:
            surface_reason = None

        passed = surface_reason is None
        if not passed:
            all_passed = False
        verdicts[surface] = {
            "status": "passed" if passed else "failed",
            "visible_result_ids": list(visible_ids),
            "expected_result_ids": list(expected_ids),
            "viewport_matched": viewport_matched,
            "reason": surface_reason,
        }

    return verdicts, all_passed, any_stale_overwrite


def run(
    request: dict[str, Any],
    adapter: SearchOrderAdapter,
    *,
    live: bool = False,
) -> dict[str, Any]:
    """Execute a controlled search-response ordering scenario and return a report."""

    if type(live) is not bool:
        raise ValueError("live must be boolean")
    if live is False and getattr(adapter, "offline_only", False) is not True:
        raise ValueError("live adapter rejected when live=False")
    if live is True and getattr(adapter, "offline_only", False) is True:
        raise ValueError("offline adapter rejected when live=True")

    spec = _parse_request(request)
    if live is True and spec["allow_live_execution"] is not True:
        raise ValueError("live execution requires allow_live_execution=True")

    run_id = spec["run_id"]
    mode = spec["mode"]
    render_interval_ms = spec["render_interval_ms"]
    surfaces = spec["surfaces"]
    queries = spec["queries"]
    search_order = spec["search_order"]
    completion_order = spec["completion_order"]
    has_map = "map" in surfaces
    latest = queries[-1]
    older_queries = queries[:-1]
    queries_by_id = {q["query_id"]: q for q in queries}

    request_receipts: list[dict[str, Any]] = []
    delivery_records: list[dict[str, Any]] = []
    stale_delivered_after_latest: list[str] = []
    canceled_before_delivery: list[str] = []
    intermediate_observation: dict[str, Any] | None = None
    final_observation: dict[str, Any] | None = None
    surface_verdicts: dict[str, dict[str, Any]] = {}
    selected_generation: int | None = None
    visible: list[int | str] | None = None
    stale_ignored: list[str] = []
    stale_verified = False

    outcome = "inconclusive"
    reason: str | None = "adapter_error"
    cleanup_verified: bool | None = None
    cleanup_error: str | None = None

    acquired_session: dict[str, Any] | None = None
    try:
        raw_session = adapter.setup_session(run_id, list(surfaces))
        acquired_session = _validate_session(raw_session, run_id)

        # Issue every search before releasing any response barrier.
        for query in queries:
            raw_receipt = adapter.issue_search(copy.deepcopy(acquired_session), copy.deepcopy(query))
            request_receipts.append(_validate_receipt(raw_receipt, query))

        latest_released = False
        for query_id in completion_order:
            query = queries_by_id[query_id]
            vp = copy.deepcopy(query["viewport_bounds"]) if has_map else None
            raw_delivery = adapter.release_response(
                copy.deepcopy(acquired_session),
                query_id,
                list(query["result_ids"]),
                viewport_bounds=vp,
            )
            delivery = _validate_delivery(raw_delivery, query_id)

            if query_id == latest["query_id"]:
                latest_released = True
                delivery["phase"] = "latest"
                delivery_records.append(delivery)
                if delivery["status"] == "canceled":
                    outcome = "failed"
                    reason = "latest_query_canceled"
                    break
                raw_mid = adapter.read_surfaces(copy.deepcopy(acquired_session), list(surfaces))
                intermediate_observation = _validate_observation(raw_mid, surfaces)
                mid_verdicts, mid_passed, _ = _evaluate_surfaces(
                    intermediate_observation, surfaces, latest, older_queries
                )
                if not mid_passed:
                    surface_verdicts = mid_verdicts
                    selected_generation = intermediate_observation["selected_generation"]
                    visible = list(intermediate_observation["surfaces"][surfaces[0]]["result_ids"])
                    outcome = "failed"
                    reason = "latest_selection_not_applied"
                    break
            else:
                if delivery["status"] == "canceled":
                    delivery["phase"] = "canceled_before_delivery"
                    canceled_before_delivery.append(query_id)
                elif latest_released:
                    delivery["phase"] = "delivered_after_latest"
                    stale_delivered_after_latest.append(query_id)
                else:
                    delivery["phase"] = "delivered_before_latest"
                delivery_records.append(delivery)

        if outcome != "failed":
            waited = adapter.wait_render_interval(copy.deepcopy(acquired_session), render_interval_ms)
            if type(waited) is not bool or waited is not True:
                raise _InvalidAdapterResponse("wait_render_interval must return True")

            raw_final = adapter.read_surfaces(copy.deepcopy(acquired_session), list(surfaces))
            final_observation = _validate_observation(raw_final, surfaces)
            selected_generation = final_observation["selected_generation"]
            visible = list(final_observation["surfaces"][surfaces[0]]["result_ids"])

            surface_verdicts, all_passed, any_stale_overwrite = _evaluate_surfaces(
                final_observation, surfaces, latest, older_queries
            )

            if all_passed and selected_generation == latest["generation"]:
                outcome = "passed"
                reason = None
                stale_ignored = list(stale_delivered_after_latest)
                stale_verified = bool(stale_ignored and not any_stale_overwrite)
            else:
                outcome = "failed"
                stale_ignored = []
                stale_verified = False
                first_failure = next(
                    (
                        surface_verdicts[surface]["reason"]
                        for surface in surfaces
                        if surface_verdicts[surface]["status"] == "failed"
                    ),
                    "generation_mismatch",
                )
                reason = first_failure
    except _InvalidAdapterResponse:
        outcome = "inconclusive"
        reason = "invalid_adapter_response"
        visible = None
    except Exception:
        outcome = "inconclusive"
        reason = "adapter_error"
        visible = None
    finally:
        if acquired_session is not None:
            try:
                cleaned = adapter.cleanup_session(copy.deepcopy(acquired_session))
                cleanup_verified = cleaned is True
            except Exception:
                cleanup_verified = False
            if cleanup_verified is not True:
                cleanup_error = "cleanup_failed"
                if outcome != "failed":
                    outcome = "inconclusive"
                    reason = "cleanup_failed"

    report: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "mode": mode,
        "live_execution": "performed" if (live and acquired_session is not None) else "not_performed",
        "execution_mode": "live_adapter" if live else "synthetic_adapter",
        "outcome": outcome,
        "reason": reason,
        "search_order": list(search_order),
        "completion_order": list(completion_order),
        "expected_generation": latest["generation"],
        "selected_generation": selected_generation,
        "visible": visible,
        "stale_ignored": stale_ignored,
        "canceled_before_delivery": canceled_before_delivery,
        "coverage": {
            "stale_response_handling_verified": stale_verified,
            "delivered_stale_queries": list(stale_delivered_after_latest),
            "canceled_before_delivery": list(canceled_before_delivery),
        },
        "surface_verdicts": surface_verdicts,
        "ordering_evidence": {
            "request_receipts": request_receipts,
            "delivery_records": delivery_records,
            "intermediate_observation": intermediate_observation,
            "final_observation": final_observation,
        },
        "cleanup_verified": cleanup_verified,
    }
    if cleanup_error is not None:
        report["cleanup_error"] = cleanup_error
    return report
