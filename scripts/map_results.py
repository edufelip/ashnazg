"""Verify that native map results follow viewport bounds and detail identity.

All device, SDK, and OS interactions stay behind ``MapResultsAdapter``.
Importing this module performs no filesystem, subprocess, or network work.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import copy
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
from typing import Any, Protocol

from . import map_evidence
from .experience.contracts import identifier, resource_key
from .experience.replay import contains_credential_literal

SCHEMA_VERSION = 1
MAX_CONFIG_BYTES = 1024 * 1024
MAX_PAGES = 64
DEFAULT_VIEWPORT_TOLERANCE = 1e-6

EDGES = ("south", "north", "west", "east")
EDGE_MODES = frozenset({"inclusive", "exclusive"})
REFRESH_MODES = frozenset({"button", "auto"})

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
    r"(?:ghp_|gho_|github_pat_|sk-|xox[baprs]-|AIza|AKIA)[A-Za-z0-9_-]*"
)

_REQUEST_KEYS = frozenset({
    "schema",
    "run_id",
    "allow_live_execution",
    "dataset",
    "edge_inclusion",
    "initial_viewport",
    "target_viewport",
    "viewport_tolerance",
    "refresh_mode",
    "refresh_control_id",
    "selected_result_id",
    "tile_crop",
})

_CLI_BUNDLE_KEYS = _REQUEST_KEYS | frozenset({"fixture"})

_POINT_KEYS = frozenset({"id", "lat", "lon"})
_VIEWPORT_KEYS = frozenset({"south", "north", "west", "east"})
_CROP_KEYS = frozenset({"x", "y", "width", "height"})
_FIXTURE_KEYS = frozenset({
    "initial_query_generation",
    "post_pan_query_generation",
    "moved",
    "post_pan_viewport",
    "pages",
    "detail_map",
    "tiles_before",
    "tiles_after",
})


class MapResultsAdapter(Protocol):
    offline_only: bool

    def open_session(self, run_id: str, config: dict[str, Any]) -> dict[str, Any]: ...

    def observe_viewport(self, handle: dict[str, Any]) -> dict[str, Any]: ...

    def pan_to(self, handle: dict[str, Any], target_viewport: dict[str, Any]) -> dict[str, Any]: ...

    def trigger_refresh(self, handle: dict[str, Any], control_id: str) -> dict[str, Any]: ...

    def list_results(self, handle: dict[str, Any], page: int) -> dict[str, Any]: ...

    def select_result(self, handle: dict[str, Any], result_id: int | str) -> dict[str, Any]: ...

    def capture_tiles(self, handle: dict[str, Any]) -> dict[str, Any] | None: ...

    def close_session(self, handle: dict[str, Any]) -> bool: ...


class InMemoryMapResultsAdapter:
    """Offline synthetic adapter for fixtures, tests, and CLI previews."""

    offline_only: bool = True

    def __init__(
        self,
        *,
        initial_viewport: dict[str, float] | None = None,
        initial_query_generation: int = 1,
        post_pan_query_generation: int = 2,
        moved: bool = True,
        post_pan_viewport: dict[str, float] | None = None,
        pages: list[dict[str, Any]] | None = None,
        detail_map: dict[Any, Any] | None = None,
        tiles_before: dict[str, Any] | None = None,
        tiles_after: dict[str, Any] | None = None,
    ) -> None:
        self._initial_viewport = copy.deepcopy(initial_viewport)
        self._initial_gen = initial_query_generation
        self._post_pan_gen = post_pan_query_generation
        self._moved = moved
        self._post_pan_viewport = copy.deepcopy(post_pan_viewport)
        self._pages = copy.deepcopy(pages if pages is not None else [])
        self._detail_map = copy.deepcopy(detail_map if detail_map is not None else {})
        self._tiles_before = copy.deepcopy(tiles_before)
        self._tiles_after = copy.deepcopy(tiles_after)
        self._panned = False
        self._tiles_captured = 0
        self.calls: list[tuple[str, ...]] = []
        self.closed_runs: list[str] = []

    def open_session(self, run_id: str, config: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("open_session", run_id))
        if self._initial_viewport is None and config.get("initial_viewport") is not None:
            self._initial_viewport = copy.deepcopy(config["initial_viewport"])
        if self._post_pan_viewport is None:
            self._post_pan_viewport = copy.deepcopy(config["target_viewport"])
        return {"run_id": run_id, "session": f"offline-{run_id}"}

    def observe_viewport(self, handle: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("observe_viewport", str(handle.get("run_id", ""))))
        vp = self._post_pan_viewport if self._panned else self._initial_viewport
        if vp is None:
            raise ValueError("no viewport configured in offline adapter")
        gen = self._post_pan_gen if self._panned else self._initial_gen
        return {**copy.deepcopy(vp), "query_generation": gen}

    def pan_to(self, handle: dict[str, Any], target_viewport: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("pan_to", str(handle.get("run_id", ""))))
        self._panned = True
        vp = self._post_pan_viewport if self._post_pan_viewport is not None else target_viewport
        return {
            "moved": self._moved,
            "viewport": copy.deepcopy(vp),
            "query_generation": self._post_pan_gen,
        }

    def trigger_refresh(self, handle: dict[str, Any], control_id: str) -> dict[str, Any]:
        self.calls.append(("trigger_refresh", control_id))
        return {
            "refreshed": True,
            "control_id": control_id,
            "query_generation": self._post_pan_gen,
        }

    def list_results(self, handle: dict[str, Any], page: int) -> dict[str, Any]:
        self.calls.append(("list_results", str(page)))
        for entry in self._pages:
            if entry.get("page") == page:
                return copy.deepcopy(entry)
        raise ValueError(f"missing fixture page {page}")

    def select_result(self, handle: dict[str, Any], result_id: int | str) -> dict[str, Any]:
        self.calls.append(("select_result", repr(result_id)))
        if result_id in self._detail_map:
            return {"detail_id": self._detail_map[result_id]}
        str_key = str(result_id)
        if type(result_id) is int and str_key in self._detail_map:
            return {"detail_id": self._detail_map[str_key]}
        return {"detail_id": None}

    def capture_tiles(self, handle: dict[str, Any]) -> dict[str, Any] | None:
        self.calls.append(("capture_tiles", str(handle.get("run_id", ""))))
        self._tiles_captured += 1
        if self._tiles_captured == 1:
            return copy.deepcopy(self._tiles_before)
        if self._tiles_captured == 2:
            return copy.deepcopy(self._tiles_after)
        return None

    def close_session(self, handle: dict[str, Any]) -> bool:
        run_id = str(handle.get("run_id", ""))
        self.calls.append(("close_session", run_id))
        self.closed_runs.append(run_id)
        return True


def _has_secret_key(value: Any) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            key_text = str(key).casefold()
            if any(sub in key_text for sub in _SECRET_KEY_SUBSTRINGS):
                return True
            if _has_secret_key(item):
                return True
        return False
    if isinstance(value, (list, tuple)):
        return any(_has_secret_key(item) for item in value)
    return False


def _has_token_prefix(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(_has_token_prefix(k) or _has_token_prefix(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_has_token_prefix(item) for item in value)
    if isinstance(value, str):
        return _TOKEN_PREFIX_RE.search(value) is not None
    return False


def _reject_secrets(value: Any, name: str) -> None:
    if _has_secret_key(value):
        raise ValueError(f"secret-like key rejected in {name}")
    if _has_token_prefix(value):
        raise ValueError(f"credential-like token prefix rejected in {name}")
    if contains_credential_literal(value):
        raise ValueError(f"credential-like value rejected in {name}")


def _reject_unknown_keys(obj: Any, allowed: frozenset[str], name: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError(f"{name} must be an object")
    extra = set(obj.keys()) - allowed
    if extra:
        raise ValueError(
            f"{name} contains unknown keys: {', '.join(sorted(str(k) for k in extra))}"
        )
    return obj


def _strict_bool(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be boolean")
    return value


def _strict_int(value: Any, name: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _finite_number(value: Any, name: str) -> float:
    if type(value) is bool or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be a finite number")
    return result


def _safe_id(value: Any, name: str) -> str:
    try:
        safe = identifier(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a bounded semantic identifier") from exc
    _reject_secrets(safe, name)
    return safe


def _safe_item_id(value: Any, name: str) -> int | str:
    if type(value) is bool:
        raise ValueError(f"{name} must be an integer or semantic identifier")
    try:
        key = resource_key(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer or semantic identifier") from exc
    if isinstance(key, str):
        _reject_secrets(key, name)
    return key


def _parse_viewport(raw: Any, name: str) -> dict[str, float]:
    obj = _reject_unknown_keys(raw, _VIEWPORT_KEYS, name)
    for edge in EDGES:
        if edge not in obj:
            raise ValueError(f"{name}.{edge} is required")
    south = _finite_number(obj["south"], f"{name}.south")
    north = _finite_number(obj["north"], f"{name}.north")
    west = _finite_number(obj["west"], f"{name}.west")
    east = _finite_number(obj["east"], f"{name}.east")
    if not (-90.0 <= south < north <= 90.0):
        raise ValueError(f"{name} requires -90 <= south < north <= 90")
    if not (-180.0 <= west < east <= 180.0):
        raise ValueError(f"{name} requires -180 <= west < east <= 180")
    return {"south": south, "north": north, "west": west, "east": east}


def _parse_edge_inclusion(raw: Any, name: str) -> dict[str, str]:
    if raw is None:
        return {edge: "inclusive" for edge in EDGES}
    obj = _reject_unknown_keys(raw, frozenset(EDGES), name)
    parsed: dict[str, str] = {}
    for edge in EDGES:
        mode = obj.get(edge, "inclusive")
        if mode not in EDGE_MODES:
            raise ValueError(f"{name}.{edge} must be 'inclusive' or 'exclusive'")
        parsed[edge] = mode
    return parsed


def _parse_dataset(raw: Any, name: str) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{name} must be a non-empty list")
    seen: set[int | str] = set()
    points: list[dict[str, Any]] = []
    for index, entry in enumerate(raw):
        point_name = f"{name}[{index}]"
        obj = _reject_unknown_keys(entry, _POINT_KEYS, point_name)
        if "id" not in obj or "lat" not in obj or "lon" not in obj:
            raise ValueError(f"{point_name} requires id, lat, and lon")
        pid = _safe_item_id(obj["id"], f"{point_name}.id")
        if pid in seen:
            raise ValueError(f"{name} contains duplicate id")
        lat = _finite_number(obj["lat"], f"{point_name}.lat")
        lon = _finite_number(obj["lon"], f"{point_name}.lon")
        if not (-90.0 <= lat <= 90.0):
            raise ValueError(f"{point_name}.lat must be within [-90, 90]")
        if not (-180.0 <= lon <= 180.0):
            raise ValueError(f"{point_name}.lon must be within [-180, 180]")
        seen.add(pid)
        points.append({"id": pid, "lat": lat, "lon": lon})
    return points


def _parse_tile_crop(raw: Any, name: str) -> dict[str, int] | None:
    if raw is None:
        return None
    obj = _reject_unknown_keys(raw, _CROP_KEYS, name)
    for field in ("x", "y", "width", "height"):
        if field not in obj:
            raise ValueError(f"{name}.{field} is required")
    return {
        "x": _strict_int(obj["x"], f"{name}.x", minimum=0),
        "y": _strict_int(obj["y"], f"{name}.y", minimum=0),
        "width": _strict_int(obj["width"], f"{name}.width", minimum=32),
        "height": _strict_int(obj["height"], f"{name}.height", minimum=32),
    }


def _parse_request(request: Any) -> dict[str, Any]:
    if not isinstance(request, dict):
        raise ValueError("request must be an object")
    _reject_secrets(request, "request")
    obj = _reject_unknown_keys(request, _REQUEST_KEYS, "request")
    if type(obj.get("schema")) is not int or obj["schema"] != SCHEMA_VERSION:
        raise ValueError("request.schema must be integer 1")
    run_id = _safe_id(obj.get("run_id"), "request.run_id")
    allow_live = _strict_bool(
        obj.get("allow_live_execution", False), "request.allow_live_execution"
    )
    dataset = _parse_dataset(obj.get("dataset"), "request.dataset")
    edge_inclusion = _parse_edge_inclusion(obj.get("edge_inclusion"), "request.edge_inclusion")
    initial_viewport = (
        _parse_viewport(obj["initial_viewport"], "request.initial_viewport")
        if "initial_viewport" in obj and obj["initial_viewport"] is not None
        else None
    )
    if "target_viewport" not in obj:
        raise ValueError("request.target_viewport is required")
    target_viewport = _parse_viewport(obj["target_viewport"], "request.target_viewport")
    tolerance = _finite_number(
        obj.get("viewport_tolerance", DEFAULT_VIEWPORT_TOLERANCE),
        "request.viewport_tolerance",
    )
    if tolerance < 0.0:
        raise ValueError("request.viewport_tolerance must be >= 0")

    refresh_mode = obj.get("refresh_mode")
    if refresh_mode not in REFRESH_MODES:
        raise ValueError("request.refresh_mode must be 'button' or 'auto'")
    raw_control = obj.get("refresh_control_id")
    if refresh_mode == "button":
        if raw_control is None:
            raise ValueError("request.refresh_control_id is required when refresh_mode='button'")
        refresh_control_id: str | None = _safe_id(raw_control, "request.refresh_control_id")
    else:
        if raw_control is not None:
            raise ValueError("request.refresh_control_id is forbidden when refresh_mode='auto'")
        refresh_control_id = None

    selected_result_id = (
        _safe_item_id(obj["selected_result_id"], "request.selected_result_id")
        if "selected_result_id" in obj and obj["selected_result_id"] is not None
        else None
    )
    tile_crop = _parse_tile_crop(obj.get("tile_crop"), "request.tile_crop")
    return {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "allow_live_execution": allow_live,
        "dataset": dataset,
        "edge_inclusion": edge_inclusion,
        "initial_viewport": initial_viewport,
        "target_viewport": target_viewport,
        "viewport_tolerance": tolerance,
        "refresh_mode": refresh_mode,
        "refresh_control_id": refresh_control_id,
        "selected_result_id": selected_result_id,
        "tile_crop": tile_crop,
    }


def _check_live_guardrails(request: Any, adapter: MapResultsAdapter, live: bool) -> None:
    if type(live) is not bool:
        raise ValueError("live must be boolean")
    adapter_offline = getattr(adapter, "offline_only", None)
    if live is True:
        if adapter_offline is not False:
            raise ValueError("live=True requires an adapter with offline_only=False")
        if not isinstance(request, dict) or request.get("allow_live_execution") is not True:
            raise ValueError("live=True requires allow_live_execution=True")
    else:
        if adapter_offline is not True:
            raise ValueError("live=False requires an adapter with offline_only=True")


def expected_ids_for_viewport(
    dataset: list[dict[str, Any]],
    viewport: Mapping[str, float],
    edge_inclusion: Mapping[str, str] | None = None,
) -> list[int | str]:
    """Return fixture point IDs contained inside *viewport* under *edge_inclusion*."""

    rules = _parse_edge_inclusion(dict(edge_inclusion) if edge_inclusion is not None else None, "edge_inclusion")
    south = float(viewport["south"])
    north = float(viewport["north"])
    west = float(viewport["west"])
    east = float(viewport["east"])
    matched: list[int | str] = []
    for point in dataset:
        lat = float(point["lat"])
        lon = float(point["lon"])
        in_south = lat >= south if rules["south"] == "inclusive" else lat > south
        in_north = lat <= north if rules["north"] == "inclusive" else lat < north
        in_west = lon >= west if rules["west"] == "inclusive" else lon > west
        in_east = lon <= east if rules["east"] == "inclusive" else lon < east
        if in_south and in_north and in_west and in_east:
            matched.append(point["id"])
    return matched


def _viewports_match(
    observed: Mapping[str, float],
    target: Mapping[str, float],
    tolerance: float,
) -> bool:
    return all(abs(float(observed[edge]) - float(target[edge])) <= tolerance for edge in EDGES)


def _extract_image(payload: Any) -> map_evidence.Image | bytes | bytearray | memoryview | Path | str | None:
    if payload is None:
        return None
    if isinstance(payload, map_evidence.Image):
        return payload
    if isinstance(payload, Mapping):
        if "image" in payload:
            return _extract_image(payload["image"])
        if {"width", "height", "rgb"} <= set(payload.keys()):
            width = payload["width"]
            height = payload["height"]
            rgb = payload["rgb"]
            if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
                return None
            if isinstance(rgb, (bytes, bytearray, memoryview)):
                raw = bytes(rgb)
            elif isinstance(rgb, list) and all(type(c) is int and 0 <= c <= 255 for c in rgb):
                raw = bytes(rgb)
            else:
                return None
            if len(raw) != width * height * 3:
                return None
            return map_evidence.Image(width, height, raw)
        return None
    if isinstance(payload, (bytes, bytearray, memoryview, Path, str)):
        return payload
    return None


def _evaluate_tile_evidence(
    before_payload: Any,
    after_payload: Any,
    tile_crop: dict[str, int] | None,
) -> tuple[str, float | None]:
    before_src = _extract_image(before_payload)
    after_src = _extract_image(after_payload)
    if before_src is None or after_src is None:
        return ("not_collected", None)
    try:
        if tile_crop is not None:
            before_view = map_evidence.crop(before_src, tile_crop)
            after_view = map_evidence.crop(after_src, tile_crop)
        elif (
            isinstance(before_src, map_evidence.Image)
            and isinstance(after_src, map_evidence.Image)
            and before_src.width >= 32
            and before_src.height >= 32
            and after_src.width >= 32
            and after_src.height >= 32
        ):
            rect = (0, 0, before_src.width, before_src.height)
            before_view = map_evidence.crop(before_src, rect)
            after_view = map_evidence.crop(after_src, rect)
        else:
            before_view = before_src
            after_view = after_src
        ratio = map_evidence.changed_ratio(before_view, after_view)
    except (OSError, TypeError, ValueError):
        return ("not_collected", None)
    return ("changed" if ratio > 0.0 else "unchanged", ratio)


def _validate_handle(raw: Any, run_id: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("session handle must be an object")
    if raw.get("run_id") != run_id:
        raise ValueError("session handle run_id mismatch")
    return copy.deepcopy(raw)


def _parse_observed_viewport(raw: Any) -> tuple[dict[str, float], int]:
    if not isinstance(raw, Mapping):
        raise ValueError("observe_viewport must return an object")
    vp = _parse_viewport({edge: raw.get(edge) for edge in EDGES}, "observed_viewport")
    gen = _strict_int(raw.get("query_generation"), "observed_viewport.query_generation", minimum=0)
    return vp, gen


def _reconcile_pages(
    adapter: MapResultsAdapter,
    handle: dict[str, Any],
    expected_gen: int,
) -> tuple[list[int | str], list[int | str], bool, bool, int | None]:
    """Fetch bounded pages and check pagination completeness and generation."""

    displayed: list[int | str] = []
    seen_ids: set[int | str] = set()
    duplicates: list[int | str] = []
    seen_pages: set[int] = set()
    total_count: int | None = None
    pagination_complete = False
    generation_current = True
    observed_gen: int | None = None
    page = 1

    while len(seen_pages) < MAX_PAGES:
        if page in seen_pages:
            pagination_complete = False
            break
        seen_pages.add(page)
        resp = adapter.list_results(copy.deepcopy(handle), page)
        if not isinstance(resp, Mapping):
            raise ValueError("list_results must return an object")
        resp_page = _strict_int(resp.get("page"), "list_results.page", minimum=1)
        if resp_page != page:
            pagination_complete = False
            break
        resp_total = _strict_int(resp.get("total_count"), "list_results.total_count", minimum=0)
        if total_count is None:
            total_count = resp_total
        elif resp_total != total_count:
            pagination_complete = False
            break
        resp_gen = _strict_int(resp.get("query_generation"), "list_results.query_generation", minimum=0)
        observed_gen = resp_gen
        if resp_gen != expected_gen:
            generation_current = False
        items = resp.get("items")
        if not isinstance(items, list):
            raise ValueError("list_results.items must be a list")
        for raw_item in items:
            item_id = _safe_item_id(raw_item, "list_results.items[]")
            if item_id in seen_ids:
                duplicates.append(item_id)
            else:
                seen_ids.add(item_id)
            displayed.append(item_id)

        next_page = resp.get("next_page")
        if next_page is None:
            pagination_complete = total_count is not None and len(displayed) == total_count
            break
        next_page_num = _strict_int(next_page, "list_results.next_page", minimum=1)
        if next_page_num in seen_pages or next_page_num != page + 1:
            pagination_complete = False
            break
        page = next_page_num

    return displayed, duplicates, pagination_complete, generation_current, observed_gen


def _same_id(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return False
    return type(left) is type(right) and left == right


def run(
    request: dict[str, Any],
    adapter: MapResultsAdapter,
    *,
    live: bool = False,
) -> dict[str, Any]:
    """Run viewport movement, list refresh, and detail selection verification."""

    _check_live_guardrails(request, adapter, live)
    spec = _parse_request(request)
    run_id = spec["run_id"]
    dataset = spec["dataset"]
    edge_inclusion = spec["edge_inclusion"]
    target_viewport = spec["target_viewport"]
    tolerance = spec["viewport_tolerance"]
    refresh_mode = spec["refresh_mode"]
    refresh_control_id = spec["refresh_control_id"]
    tile_crop = spec["tile_crop"]

    acquired_handle: dict[str, Any] | None = None
    failure_reason: str | None = None
    cleanup_status = "skipped"

    observed_initial_viewport: dict[str, float] | None = None
    observed_viewport: dict[str, float] | None = None
    post_pan_gen: int | None = None
    results_gen: int | None = None
    refresh_completed = False
    movement_verdict = "failed"
    tile_verdict = "not_collected"
    tile_changed_ratio: float | None = None
    list_verdict = "failed"
    detail_verdict = "failed"
    expected_before: list[int | str] = []
    expected_after: list[int | str] = []
    displayed: list[int | str] = []
    missing: list[int | str] = []
    stale: list[int | str] = []
    duplicate_ids: list[int | str] = []
    pagination_complete = False
    tap_id: int | str | None = spec["selected_result_id"]
    observed_detail_id: Any = None

    try:
        try:
            raw_handle = adapter.open_session(run_id, copy.deepcopy(spec))
            acquired_handle = _validate_handle(raw_handle, run_id)
        except Exception:
            failure_reason = "adapter_error"

        if failure_reason is None and acquired_handle is not None:
            try:
                obs_before = adapter.observe_viewport(copy.deepcopy(acquired_handle))
                observed_initial_viewport, initial_gen = _parse_observed_viewport(obs_before)
                expected_before = expected_ids_for_viewport(
                    dataset, observed_initial_viewport, edge_inclusion
                )
                tiles_before = adapter.capture_tiles(copy.deepcopy(acquired_handle))

                pan_resp = adapter.pan_to(
                    copy.deepcopy(acquired_handle), copy.deepcopy(target_viewport)
                )
                if not isinstance(pan_resp, Mapping):
                    raise ValueError("pan_to must return an object")
                moved = _strict_bool(pan_resp.get("moved"), "pan_to.moved")
                pan_vp = _parse_viewport(pan_resp.get("viewport"), "pan_to.viewport")
                pan_gen = max(
                    initial_gen,
                    _strict_int(
                        pan_resp.get("query_generation"), "pan_to.query_generation", minimum=0
                    ),
                )

                if refresh_mode == "button":
                    assert refresh_control_id is not None
                    refresh_resp = adapter.trigger_refresh(
                        copy.deepcopy(acquired_handle), refresh_control_id
                    )
                    if not isinstance(refresh_resp, Mapping):
                        raise ValueError("trigger_refresh must return an object")
                    refreshed = _strict_bool(
                        refresh_resp.get("refreshed"), "trigger_refresh.refreshed"
                    )
                    refresh_completed = refreshed
                    if "query_generation" in refresh_resp:
                        refresh_gen = _strict_int(
                            refresh_resp.get("query_generation"),
                            "trigger_refresh.query_generation",
                            minimum=0,
                        )
                        if refresh_gen < pan_gen:
                            refresh_completed = False
                        pan_gen = max(pan_gen, refresh_gen)
                else:
                    refresh_completed = True

                obs_after = adapter.observe_viewport(copy.deepcopy(acquired_handle))
                observed_viewport, obs_gen = _parse_observed_viewport(obs_after)
                post_pan_gen = max(initial_gen, pan_gen, obs_gen)

                if moved is True and _viewports_match(pan_vp, target_viewport, tolerance) and _viewports_match(observed_viewport, target_viewport, tolerance):
                    movement_verdict = "passed"
                else:
                    movement_verdict = "failed"

                tiles_after = adapter.capture_tiles(copy.deepcopy(acquired_handle))
                tile_verdict, tile_changed_ratio = _evaluate_tile_evidence(
                    tiles_before, tiles_after, tile_crop
                )

                expected_after = expected_ids_for_viewport(
                    dataset, observed_viewport, edge_inclusion
                )

                (
                    displayed,
                    duplicate_ids,
                    pagination_complete,
                    generation_current,
                    results_gen,
                ) = _reconcile_pages(adapter, acquired_handle, post_pan_gen)

                displayed_set = set(displayed)
                expected_after_set = set(expected_after)
                missing = [item for item in expected_after if item not in displayed_set]
                stale = [item for item in displayed if item not in expected_after_set]

                if (
                    not missing
                    and not stale
                    and not duplicate_ids
                    and pagination_complete
                    and generation_current
                    and refresh_completed is True
                ):
                    list_verdict = "passed"
                else:
                    list_verdict = "failed"

                if tap_id is None:
                    if expected_after:
                        tap_id = expected_after[0]
                    elif displayed:
                        tap_id = displayed[0]

                if tap_id is not None:
                    detail_resp = adapter.select_result(copy.deepcopy(acquired_handle), tap_id)
                    if not isinstance(detail_resp, Mapping):
                        raise ValueError("select_result must return an object")
                    observed_detail_id = detail_resp.get("detail_id")
                    detail_verdict = (
                        "passed" if _same_id(observed_detail_id, tap_id) else "failed"
                    )
                elif expected_after == [] and displayed == []:
                    detail_verdict = "not_applicable"
                else:
                    detail_verdict = "failed"
            except Exception:
                failure_reason = "adapter_error"
    finally:
        if acquired_handle is not None:
            try:
                closed = adapter.close_session(copy.deepcopy(acquired_handle))
                cleanup_status = "ok" if (type(closed) is bool and closed is True) else "failed"
            except Exception:
                cleanup_status = "failed"

    if failure_reason is not None:
        outcome = "failed"
        reason: str | None = failure_reason
    elif movement_verdict != "passed":
        outcome = "failed"
        reason = "movement_failed"
    elif list_verdict != "passed":
        outcome = "failed"
        reason = "list_refresh_failed"
    elif detail_verdict not in {"passed", "not_applicable"}:
        outcome = "failed"
        reason = "detail_selection_failed"
    elif cleanup_status != "ok":
        outcome = "failed"
        reason = "cleanup_failed"
    else:
        outcome = "passed"
        reason = None

    return {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "live_execution": "performed" if live else "not_performed",
        "outcome": outcome,
        "reason": reason,
        "exit_code": 0 if outcome == "passed" else 1,
        "cleanup": cleanup_status,
        "checks": {
            "movement": movement_verdict,
            "tile_evidence": tile_verdict,
            "list_refresh": list_verdict,
            "detail_selection": detail_verdict,
        },
        "edge_inclusion": dict(edge_inclusion),
        "refresh_mode": refresh_mode,
        "refresh_control_id": refresh_control_id,
        "refresh_completed": refresh_completed,
        "observed_initial_viewport": observed_initial_viewport,
        "observed_viewport": observed_viewport,
        "target_viewport": target_viewport,
        "query_generation": post_pan_gen,
        "results_query_generation": results_gen,
        "pagination_complete": pagination_complete,
        "duplicate_ids": duplicate_ids,
        "expected_before": expected_before,
        "expected_after": expected_after,
        "displayed": displayed,
        "missing": missing,
        "stale": stale,
        "selected_result_id": tap_id,
        "observed_detail_id": observed_detail_id,
        "tile_changed_ratio": tile_changed_ratio,
    }


def _check_no_symlink_ancestors(path: Path) -> None:
    absolute = Path(os.path.abspath(os.fspath(path)))
    current = absolute.parent
    while current != current.parent:
        if current.is_symlink():
            raise ValueError("symlinked ancestor directory rejected")
        current = current.parent


def _reject_constant(_value: str) -> Any:
    raise ValueError("invalid JSON input")


def _load_json_file(path: Path) -> Any:
    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key rejected")
            result[key] = value
        return result

    _check_no_symlink_ancestors(path)
    try:
        lst = os.lstat(path)
    except OSError as exc:
        raise ValueError("unable to read input file") from exc
    if stat.S_ISLNK(lst.st_mode):
        raise ValueError("symlink input file rejected")
    if not stat.S_ISREG(lst.st_mode):
        raise ValueError("input file must be a regular file")
    if lst.st_size > MAX_CONFIG_BYTES:
        raise ValueError("input file exceeds size limit")

    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, open_flags)
    except OSError as exc:
        raise ValueError("unable to read input file") from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("input file must be a regular file")
        if st.st_size > MAX_CONFIG_BYTES:
            raise ValueError("input file exceeds size limit")
    except ValueError:
        os.close(fd)
        raise
    except OSError as exc:
        os.close(fd)
        raise ValueError("unable to read input file") from exc

    try:
        with os.fdopen(fd, "rb") as handle:
            raw_bytes = handle.read(MAX_CONFIG_BYTES + 1)
    except OSError as exc:
        raise ValueError("unable to read input file") from exc

    if len(raw_bytes) > MAX_CONFIG_BYTES:
        raise ValueError("input file exceeds size limit")

    try:
        raw = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("invalid UTF-8 input") from exc
    try:
        return json.loads(
            raw,
            object_pairs_hook=reject_duplicates,
            parse_constant=_reject_constant,
        )
    except json.JSONDecodeError as exc:
        raise ValueError("invalid JSON input") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="map_results",
        description="Verify map viewport results offline with InMemoryMapResultsAdapter.",
    )
    parser.add_argument("config", help="Schema=1 map results JSON config file.")
    try:
        args = parser.parse_args(argv)
        payload = _load_json_file(Path(args.config))
        if not isinstance(payload, dict):
            raise ValueError("input must be a JSON object")
        _reject_secrets(payload, "request")
        _reject_unknown_keys(payload, _CLI_BUNDLE_KEYS, "request")
        raw_fixture = payload.get("fixture")
        fixture: dict[str, Any] = {}
        if raw_fixture is not None:
            fixture = _reject_unknown_keys(raw_fixture, _FIXTURE_KEYS, "fixture")
        request = {k: v for k, v in payload.items() if k != "fixture"}
        adapter = InMemoryMapResultsAdapter(
            initial_query_generation=fixture.get("initial_query_generation", 1),
            post_pan_query_generation=fixture.get("post_pan_query_generation", 2),
            moved=fixture.get("moved", True),
            post_pan_viewport=fixture.get("post_pan_viewport"),
            pages=fixture.get("pages"),
            detail_map=fixture.get("detail_map"),
            tiles_before=fixture.get("tiles_before"),
            tiles_after=fixture.get("tiles_after"),
        )
        report = run(request, adapter, live=False)
    except (OSError, ValueError, TypeError, RecursionError):
        print(
            json.dumps(
                {
                    "schema": SCHEMA_VERSION,
                    "status": "failed",
                    "error": "invalid map-results request",
                }
            ),
            file=sys.stderr,
        )
        return 2
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else 2
    print(json.dumps(report, sort_keys=True, indent=2))
    return int(report["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
