"""Offline target reachability checker (U02)."""

from __future__ import annotations

import json
import math
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

from .contracts import _safe_parent, identifier
from .replay import contains_credential_literal

SCHEMA_VERSION = 1
_MAX_REQUEST_BYTES = 1024 * 1024
_EPS = 1e-9

_TOP_LEVEL_KEYS = {
    "schema",
    "viewport",
    "app_window",
    "insets",
    "target",
    "keyboard",
    "overlays",
    "geometry_state",
    "action_probe",
}
_VIEWPORT_KEYS = {"width", "height", "rotation_deg", "scale"}
_INSET_KEYS = {"top", "bottom", "left", "right"}
_TARGET_KEYS = {"id", "bounds", "z_order", "enabled", "visible_in_tree"}
_KEYBOARD_KEYS = {"visible", "bounds"}
_OVERLAY_KEYS = {"id", "bounds", "z_order", "opacity", "touch_behavior"}
_GEOMETRY_STATE_KEYS = {
    "sampled_generation",
    "current_generation",
    "sampled_frame_id",
    "current_frame_id",
    "keyboard_moved_after_sample",
}
_ACTION_PROBE_KEYS = {
    "permitted",
    "fresh_action_issued",
    "expected_ui_change_observed",
}
_VALID_ROTATIONS = {0, 90, 180, 270}
_VALID_OPACITIES = {"opaque", "translucent", "transparent"}
_VALID_TOUCH_BEHAVIORS = {"blocks", "passthrough", "unknown"}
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
_TOKEN_PREFIXES = (
    "ghp_",
    "gho_",
    "ghs_",
    "ghu_",
    "github_pat_",
    "sk-",
    "AKIA",
    "xoxb-",
    "xoxp-",
    "AIza",
)

Rect = tuple[float, float, float, float]


def _round_num(value: float) -> int | float:
    rounded = round(float(value), 4)
    if rounded == 0.0:
        return 0
    if rounded.is_integer():
        return int(rounded)
    return rounded


def _check_no_secrets(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            key_text = str(key).casefold()
            if any(part in key_text for part in _SECRET_KEY_SUBSTRINGS):
                raise ValueError(f"credential-like key is not allowed: {key}")
            _check_no_secrets(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_no_secrets(item)
    elif isinstance(value, str):
        if any(prefix in value for prefix in _TOKEN_PREFIXES):
            raise ValueError("credential token prefix is not allowed in reachability request")
    if contains_credential_literal(value):
        raise ValueError("credential literal is not allowed in reachability request")


def _strict_int(value: Any, field: str) -> int:
    if type(value) is not int:
        raise ValueError(f"{field} must be an integer")
    return value


def _strict_bool(value: Any, field: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field} must be a boolean")
    return value


def _finite_number(
    value: Any,
    field: str,
    *,
    positive: bool = False,
    non_negative: bool = False,
) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"{field} must be a finite number")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{field} must be finite")
    if positive and num <= 0.0:
        raise ValueError(f"{field} must be positive")
    if non_negative and num < 0.0:
        raise ValueError(f"{field} must be non-negative")
    return num


def _parse_rect(raw: Any, field: str) -> Rect:
    if not isinstance(raw, list) or len(raw) != 4:
        raise ValueError(f"{field} must be a 4-element [x1, y1, x2, y2] list")
    x1 = _finite_number(raw[0], f"{field}[0]")
    y1 = _finite_number(raw[1], f"{field}[1]")
    x2 = _finite_number(raw[2], f"{field}[2]")
    y2 = _finite_number(raw[3], f"{field}[3]")
    if x1 >= x2 or y1 >= y2:
        raise ValueError(f"{field} must be a valid non-empty half-open rect (x1 < x2, y1 < y2)")
    return (x1, y1, x2, y2)


def _normalize_rect(rect: Rect, width: float, height: float, rotation_deg: int, scale: float) -> Rect:
    x1, y1, x2, y2 = rect
    sx1, sy1, sx2, sy2 = x1 * scale, y1 * scale, x2 * scale, y2 * scale
    sw, sh = width * scale, height * scale
    if rotation_deg == 0:
        return (sx1, sy1, sx2, sy2)
    if rotation_deg == 90:
        return (sh - sy2, sx1, sh - sy1, sx2)
    if rotation_deg == 180:
        return (sw - sx2, sh - sy2, sw - sx1, sh - sy1)
    if rotation_deg == 270:
        return (sy1, sw - sx2, sy2, sw - sx1)
    raise ValueError("viewport.rotation_deg must be one of 0, 90, 180, 270")


def _clip_rect(rect: Rect, clip: Rect) -> Rect | None:
    ix1 = max(rect[0], clip[0])
    iy1 = max(rect[1], clip[1])
    ix2 = min(rect[2], clip[2])
    iy2 = min(rect[3], clip[3])
    if ix1 >= ix2 - _EPS or iy1 >= iy2 - _EPS:
        return None
    return (ix1, iy1, ix2, iy2)


def _rects_intersect(a: Rect, b: Rect) -> bool:
    return _clip_rect(a, b) is not None


def _subtract_rect(rect: Rect, blocker: Rect) -> list[Rect]:
    inter = _clip_rect(rect, blocker)
    if inter is None:
        return [rect]
    x1, y1, x2, y2 = rect
    ix1, iy1, ix2, iy2 = inter
    pieces: list[Rect] = []
    if y1 < iy1 - _EPS:
        pieces.append((x1, y1, x2, iy1))
    if iy2 < y2 - _EPS:
        pieces.append((x1, iy2, x2, y2))
    if x1 < ix1 - _EPS:
        pieces.append((x1, iy1, ix1, iy2))
    if ix2 < x2 - _EPS:
        pieces.append((ix2, iy1, x2, iy2))
    return pieces


def _rect_area(rect: Rect) -> float:
    return max(0.0, rect[2] - rect[0]) * max(0.0, rect[3] - rect[1])


def _max_merged_span(intervals: list[tuple[float, float]]) -> float:
    if not intervals:
        return 0.0
    intervals.sort()
    cur_start, cur_end = intervals[0]
    best = cur_end - cur_start
    for start, end in intervals[1:]:
        if start <= cur_end + _EPS:
            if end > cur_end:
                cur_end = end
        else:
            best = max(best, cur_end - cur_start)
            cur_start, cur_end = start, end
    return max(best, cur_end - cur_start)


def _max_contiguous_spans(rects: list[Rect]) -> tuple[float, float]:
    if not rects:
        return 0.0, 0.0
    xs = sorted({x for r in rects for x in (r[0], r[2])})
    ys = sorted({y for r in rects for y in (r[1], r[3])})
    max_height = 0.0
    for i in range(len(xs) - 1):
        x1, x2 = xs[i], xs[i + 1]
        if x2 - x1 <= _EPS:
            continue
        y_intervals = [(r[1], r[3]) for r in rects if r[0] <= x1 + _EPS and r[2] >= x2 - _EPS]
        max_height = max(max_height, _max_merged_span(y_intervals))
    max_width = 0.0
    for j in range(len(ys) - 1):
        y1, y2 = ys[j], ys[j + 1]
        if y2 - y1 <= _EPS:
            continue
        x_intervals = [(r[0], r[2]) for r in rects if r[1] <= y1 + _EPS and r[3] >= y2 - _EPS]
        max_width = max(max_width, _max_merged_span(x_intervals))
    return max_width, max_height


def _format_rect(rect: Rect) -> list[int | float]:
    return [
        _round_num(rect[0]),
        _round_num(rect[1]),
        _round_num(rect[2]),
        _round_num(rect[3]),
    ]


def _normalize_viewport(raw: Any) -> dict[str, int | float]:
    if not isinstance(raw, dict):
        raise ValueError("viewport must be an object")
    if set(raw) - _VIEWPORT_KEYS:
        raise ValueError("viewport contains unknown keys")
    if "width" not in raw or "height" not in raw:
        raise ValueError("viewport requires width and height")
    width = _finite_number(raw["width"], "viewport.width", positive=True)
    height = _finite_number(raw["height"], "viewport.height", positive=True)
    rotation_deg = raw.get("rotation_deg", 0)
    if type(rotation_deg) is not int or rotation_deg not in _VALID_ROTATIONS:
        raise ValueError("viewport.rotation_deg must be one of 0, 90, 180, 270")
    scale = _finite_number(raw.get("scale", 1.0), "viewport.scale", positive=True)
    return {"width": width, "height": height, "rotation_deg": rotation_deg, "scale": scale}


def _normalize_insets(raw: Any, scale: float) -> dict[str, float]:
    if raw is None:
        return {"top": 0.0, "bottom": 0.0, "left": 0.0, "right": 0.0}
    if not isinstance(raw, dict):
        raise ValueError("insets must be an object")
    if set(raw) - _INSET_KEYS:
        raise ValueError("insets contains unknown keys")
    return {
        side: _finite_number(raw.get(side, 0), f"insets.{side}", non_negative=True) * scale
        for side in ("top", "bottom", "left", "right")
    }


def _normalize_target(raw: Any, vp: dict[str, int | float]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("target must be an object")
    if set(raw) - _TARGET_KEYS:
        raise ValueError("target contains unknown keys")
    missing = {"id", "bounds", "enabled", "visible_in_tree"} - set(raw)
    if missing:
        raise ValueError(f"target missing required keys: {', '.join(sorted(missing))}")
    target_id = identifier(raw["id"])
    raw_bounds = _parse_rect(raw["bounds"], "target.bounds")
    bounds = _normalize_rect(
        raw_bounds,
        float(vp["width"]),
        float(vp["height"]),
        int(vp["rotation_deg"]),
        float(vp["scale"]),
    )
    z_order = _strict_int(raw.get("z_order", 0), "target.z_order")
    enabled = _strict_bool(raw["enabled"], "target.enabled")
    visible_in_tree = _strict_bool(raw["visible_in_tree"], "target.visible_in_tree")
    return {
        "id": target_id,
        "bounds": bounds,
        "z_order": z_order,
        "enabled": enabled,
        "visible_in_tree": visible_in_tree,
    }


def _normalize_keyboard(raw: Any, vp: dict[str, int | float]) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("keyboard must be an object")
    if set(raw) - _KEYBOARD_KEYS:
        raise ValueError("keyboard contains unknown keys")
    if "visible" not in raw or "bounds" not in raw:
        raise ValueError("keyboard requires visible and bounds")
    visible = _strict_bool(raw["visible"], "keyboard.visible")
    raw_bounds = _parse_rect(raw["bounds"], "keyboard.bounds")
    bounds = _normalize_rect(
        raw_bounds,
        float(vp["width"]),
        float(vp["height"]),
        int(vp["rotation_deg"]),
        float(vp["scale"]),
    )
    return {"visible": visible, "bounds": bounds}


def _normalize_overlays(raw: Any, vp: dict[str, int | float]) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("overlays must be a list")
    overlays: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"overlays[{index}] must be an object")
        if set(item) - _OVERLAY_KEYS:
            raise ValueError(f"overlays[{index}] contains unknown keys")
        missing = _OVERLAY_KEYS - set(item)
        if missing:
            raise ValueError(
                f"overlays[{index}] missing required keys: {', '.join(sorted(missing))}"
            )
        oid = identifier(item["id"])
        if oid in seen_ids:
            raise ValueError(f"duplicate overlay id: {oid}")
        seen_ids.add(oid)
        raw_bounds = _parse_rect(item["bounds"], f"overlays[{index}].bounds")
        bounds = _normalize_rect(
            raw_bounds,
            float(vp["width"]),
            float(vp["height"]),
            int(vp["rotation_deg"]),
            float(vp["scale"]),
        )
        z_order = _strict_int(item["z_order"], f"overlays[{index}].z_order")
        opacity = item["opacity"]
        if not isinstance(opacity, str) or opacity not in _VALID_OPACITIES:
            raise ValueError(f"overlays[{index}].opacity must be opaque, translucent, or transparent")
        touch_behavior = item["touch_behavior"]
        if not isinstance(touch_behavior, str) or touch_behavior not in _VALID_TOUCH_BEHAVIORS:
            raise ValueError(
                f"overlays[{index}].touch_behavior must be blocks, passthrough, or unknown"
            )
        overlays.append(
            {
                "id": oid,
                "bounds": bounds,
                "z_order": z_order,
                "opacity": opacity,
                "touch_behavior": touch_behavior,
            }
        )
    return overlays


def _is_geometry_stale(raw: Any) -> bool:
    if raw is None:
        return False
    if not isinstance(raw, dict):
        raise ValueError("geometry_state must be an object")
    if set(raw) - _GEOMETRY_STATE_KEYS:
        raise ValueError("geometry_state contains unknown keys")

    has_sg = "sampled_generation" in raw
    has_cg = "current_generation" in raw
    if has_sg != has_cg:
        raise ValueError("geometry_state requires both sampled_generation and current_generation")
    gen_mismatch = False
    if has_sg:
        sg = _strict_int(raw["sampled_generation"], "geometry_state.sampled_generation")
        cg = _strict_int(raw["current_generation"], "geometry_state.current_generation")
        gen_mismatch = sg != cg

    has_sf = "sampled_frame_id" in raw
    has_cf = "current_frame_id" in raw
    if has_sf != has_cf:
        raise ValueError("geometry_state requires both sampled_frame_id and current_frame_id")
    frame_mismatch = False
    if has_sf:
        sf = identifier(raw["sampled_frame_id"])
        cf = identifier(raw["current_frame_id"])
        frame_mismatch = sf != cf

    moved = False
    if "keyboard_moved_after_sample" in raw:
        moved = _strict_bool(
            raw["keyboard_moved_after_sample"], "geometry_state.keyboard_moved_after_sample"
        )

    return gen_mismatch or frame_mismatch or moved


def _normalize_action_probe(raw: Any) -> dict[str, bool] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("action_probe must be an object")
    if set(raw) - _ACTION_PROBE_KEYS:
        raise ValueError("action_probe contains unknown keys")
    missing = _ACTION_PROBE_KEYS - set(raw)
    if missing:
        raise ValueError(f"action_probe missing required keys: {', '.join(sorted(missing))}")
    permitted = _strict_bool(raw["permitted"], "action_probe.permitted")
    fresh_action_issued = _strict_bool(
        raw["fresh_action_issued"], "action_probe.fresh_action_issued"
    )
    expected_ui_change_observed = _strict_bool(
        raw["expected_ui_change_observed"], "action_probe.expected_ui_change_observed"
    )
    if not permitted and fresh_action_issued:
        raise ValueError(
            "fresh_action_issued cannot be true when action_probe.permitted is false"
        )
    return {
        "permitted": permitted,
        "fresh_action_issued": fresh_action_issued,
        "expected_ui_change_observed": expected_ui_change_observed,
    }


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate whether a target is reachable purely in memory."""

    if not isinstance(request, dict):
        raise ValueError("reachability request must be an object")
    if set(request) - _TOP_LEVEL_KEYS:
        raise ValueError("reachability request contains unknown keys")
    _check_no_secrets(request)

    schema = request.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ValueError("reachability request requires integer schema 1")

    if "viewport" not in request:
        raise ValueError("reachability request requires viewport")
    vp = _normalize_viewport(request["viewport"])

    if "target" not in request:
        raise ValueError("reachability request requires target")
    target = _normalize_target(request["target"], vp)

    nw, nh = (
        (float(vp["width"]) * float(vp["scale"]), float(vp["height"]) * float(vp["scale"]))
        if int(vp["rotation_deg"]) in (0, 180)
        else (float(vp["height"]) * float(vp["scale"]), float(vp["width"]) * float(vp["scale"]))
    )

    if "app_window" in request and request["app_window"] is not None:
        raw_window = _parse_rect(request["app_window"], "app_window")
        app_window = _normalize_rect(
            raw_window,
            float(vp["width"]),
            float(vp["height"]),
            int(vp["rotation_deg"]),
            float(vp["scale"]),
        )
    else:
        app_window = (0.0, 0.0, nw, nh)

    insets = _normalize_insets(request.get("insets"), float(vp["scale"]))
    usable_x1 = app_window[0] + insets["left"]
    usable_y1 = app_window[1] + insets["top"]
    usable_x2 = app_window[2] - insets["right"]
    usable_y2 = app_window[3] - insets["bottom"]
    usable_window: Rect | None = (
        (usable_x1, usable_y1, usable_x2, usable_y2)
        if usable_x1 < usable_x2 - _EPS and usable_y1 < usable_y2 - _EPS
        else None
    )

    keyboard = _normalize_keyboard(request.get("keyboard"), vp)
    overlays = _normalize_overlays(request.get("overlays"), vp)
    geometry_stale = _is_geometry_stale(request.get("geometry_state"))
    action_probe = _normalize_action_probe(request.get("action_probe"))

    advice_only = not (action_probe is not None and action_probe["permitted"])
    automatic_input_sent = bool(
        action_probe is not None
        and action_probe["permitted"]
        and action_probe["fresh_action_issued"]
    )

    target_bounds: Rect = target["bounds"]
    target_area = _rect_area(target_bounds)

    if geometry_stale:
        return {
            "schema": SCHEMA_VERSION,
            "target_id": target["id"],
            "status": "unknown",
            "reachable": False,
            "geometry_reachable": False,
            "touchability_proven": False,
            "visible_height": 0,
            "visible_width": 0,
            "visible_area": 0,
            "target_area": _round_num(target_area),
            "unobstructed_regions": [],
            "suggested_tap_point": None,
            "geometry_stale": True,
            "needs_fresh_geometry": True,
            "advice_only": advice_only,
            "automatic_input_sent": automatic_input_sent,
            "reason": "stale_geometry_after_change",
            "outcome": "inconclusive",
            "live_execution": "not_performed",
        }

    remaining: list[Rect] = []
    if usable_window is not None:
        clipped = _clip_rect(target_bounds, usable_window)
        if clipped is not None:
            remaining = [clipped]

    blockers: list[Rect] = []
    unknown_translucent_overlays: list[Rect] = []
    for overlay in overlays:
        if overlay["z_order"] <= target["z_order"]:
            continue
        if overlay["opacity"] == "opaque" or overlay["touch_behavior"] == "blocks":
            blockers.append(overlay["bounds"])
        elif overlay["opacity"] == "translucent" and overlay["touch_behavior"] == "unknown":
            unknown_translucent_overlays.append(overlay["bounds"])

    if keyboard is not None and keyboard["visible"]:
        blockers.append(keyboard["bounds"])

    for blocker in blockers:
        next_remaining: list[Rect] = []
        for rect in remaining:
            next_remaining.extend(_subtract_rect(rect, blocker))
        remaining = next_remaining
        if not remaining:
            break

    remaining.sort(key=lambda r: (r[1], r[0], r[3], r[2]))
    visible_area = sum(_rect_area(r) for r in remaining)
    visible_width, visible_height = _max_contiguous_spans(remaining)

    if visible_area <= _EPS:
        return {
            "schema": SCHEMA_VERSION,
            "target_id": target["id"],
            "status": "fully_covered",
            "reachable": False,
            "geometry_reachable": False,
            "touchability_proven": False,
            "visible_height": 0,
            "visible_width": 0,
            "visible_area": 0,
            "target_area": _round_num(target_area),
            "unobstructed_regions": [],
            "suggested_tap_point": None,
            "geometry_stale": False,
            "needs_fresh_geometry": False,
            "advice_only": advice_only,
            "automatic_input_sent": automatic_input_sent,
            "reason": "target_fully_covered",
            "outcome": "failed",
            "live_execution": "not_performed",
        }

    overlapped_by_unknown_translucent = any(
        _rects_intersect(rect, ov)
        for rect in remaining
        for ov in unknown_translucent_overlays
    )
    if overlapped_by_unknown_translucent:
        return {
            "schema": SCHEMA_VERSION,
            "target_id": target["id"],
            "status": "unknown",
            "reachable": False,
            "geometry_reachable": False,
            "touchability_proven": False,
            "visible_height": _round_num(visible_height),
            "visible_width": _round_num(visible_width),
            "visible_area": _round_num(visible_area),
            "target_area": _round_num(target_area),
            "unobstructed_regions": [_format_rect(r) for r in remaining],
            "suggested_tap_point": None,
            "geometry_stale": False,
            "needs_fresh_geometry": False,
            "advice_only": advice_only,
            "automatic_input_sent": automatic_input_sent,
            "reason": "translucent_overlay_unknown_touch",
            "outcome": "inconclusive",
            "live_execution": "not_performed",
        }

    largest = max(remaining, key=lambda r: (_rect_area(r), -r[1], -r[0], -r[3], -r[2]))
    suggested_tap_point = {
        "x": _round_num((largest[0] + largest[2]) / 2.0),
        "y": _round_num((largest[1] + largest[3]) / 2.0),
    }

    status = "visible" if abs(visible_area - target_area) <= _EPS else "partly_covered"
    geometry_reachable = True

    if not target["enabled"] or not target["visible_in_tree"]:
        return {
            "schema": SCHEMA_VERSION,
            "target_id": target["id"],
            "status": status,
            "reachable": False,
            "geometry_reachable": geometry_reachable,
            "touchability_proven": False,
            "visible_height": _round_num(visible_height),
            "visible_width": _round_num(visible_width),
            "visible_area": _round_num(visible_area),
            "target_area": _round_num(target_area),
            "unobstructed_regions": [_format_rect(r) for r in remaining],
            "suggested_tap_point": suggested_tap_point,
            "geometry_stale": False,
            "needs_fresh_geometry": False,
            "advice_only": advice_only,
            "automatic_input_sent": automatic_input_sent,
            "reason": "target_disabled_or_invisible_in_tree",
            "outcome": "failed",
            "live_execution": "not_performed",
        }

    touchability_proven = False
    reachable = True
    outcome = "passed"
    reason: str | None = None

    if action_probe is not None and action_probe["permitted"] and action_probe["fresh_action_issued"]:
        if action_probe["expected_ui_change_observed"]:
            touchability_proven = True
        else:
            touchability_proven = False
            reachable = False
            outcome = "failed"
            reason = "action_failed_to_change_ui"

    return {
        "schema": SCHEMA_VERSION,
        "target_id": target["id"],
        "status": status,
        "reachable": reachable,
        "geometry_reachable": geometry_reachable,
        "touchability_proven": touchability_proven,
        "visible_height": _round_num(visible_height),
        "visible_width": _round_num(visible_width),
        "visible_area": _round_num(visible_area),
        "target_area": _round_num(target_area),
        "unobstructed_regions": [_format_rect(r) for r in remaining],
        "suggested_tap_point": suggested_tap_point,
        "geometry_stale": False,
        "needs_fresh_geometry": False,
        "advice_only": advice_only,
        "automatic_input_sent": automatic_input_sent,
        "reason": reason,
        "outcome": outcome,
        "live_execution": "not_performed",
    }


def _check_no_symlink_ancestors(path: Path) -> None:
    current = Path(os.path.abspath(str(path))).parent
    while current != current.parent:
        if current.is_symlink():
            raise ValueError("input parent must not be a symlink")
        current = current.parent


def load_request(path: str | Path) -> dict[str, Any]:
    """Load a reachability request JSON file safely (no symlinks, <= 1 MiB)."""

    source = Path(path)
    _check_no_symlink_ancestors(source)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(source, flags)
    except OSError as exc:
        raise ValueError(f"cannot open reachability request without following symlinks: {source}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("reachability request must be a regular file")
        if st.st_size > _MAX_REQUEST_BYTES:
            raise ValueError("reachability request exceeds 1 MiB size limit")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(_MAX_REQUEST_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > _MAX_REQUEST_BYTES:
        raise ValueError("reachability request exceeds 1 MiB size limit")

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
        raise ValueError(f"malformed JSON in reachability request: {source}") from exc
    if not isinstance(payload, dict):
        raise ValueError("reachability request JSON must be an object")
    return payload


def write_report_atomic(path: str | Path, report: dict[str, Any]) -> Path:
    """Write a reachability report JSON atomically with mode 0o600."""

    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    target = Path(path)
    parent = _safe_parent(target)
    if target.is_symlink():
        raise ValueError("reachability report output must not be a symlink")
    if target.exists() and target.is_dir():
        raise ValueError("reachability report output must not be a directory")
    encoded = (
        json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{target.name}.", suffix=".tmp", dir=parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            os.chmod(temporary, 0o600)
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        temporary = None
        return target
    finally:
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
