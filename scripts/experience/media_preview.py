"""Offline campaign media preview and safe-area overlap checker (G03)."""

from __future__ import annotations

import hashlib
import html
import math
import os
import tempfile
from pathlib import Path
from typing import Any

from .contracts import _safe_parent, identifier
from .replay import contains_credential_literal

SCHEMA_VERSION = 1

DEFAULT_GUIDES: dict[str, dict[str, Any]] = {
    "vertical_9x16_v1": {
        "id": "vertical_9x16_v1",
        "version": "1.0",
        "width_px": 1080,
        "height_px": 1920,
        "reserved_regions": [
            {
                "id": "top_bar",
                "label": "Top bar",
                "x": 0,
                "y": 0,
                "width": 1080,
                "height": 120,
            },
            {
                "id": "right_rail",
                "label": "Right rail",
                "x": 940,
                "y": 900,
                "width": 140,
                "height": 820,
            },
            {
                "id": "bottom_bar",
                "label": "Bottom control bar",
                "x": 0,
                "y": 1720,
                "width": 1080,
                "height": 200,
            },
        ],
    },
    "square_1x1_v1": {
        "id": "square_1x1_v1",
        "version": "1.0",
        "width_px": 1080,
        "height_px": 1080,
        "reserved_regions": [
            {
                "id": "bottom_bar",
                "label": "Bottom control bar",
                "x": 0,
                "y": 960,
                "width": 1080,
                "height": 120,
            },
        ],
    },
}

_TOP_LEVEL_KEYS = {
    "schema",
    "guide_id",
    "guide",
    "source",
    "crop_anchor",
    "primary_mode",
    "caption",
    "caption_bounds",
    "handle",
    "logo",
    "regions",
}
_SOURCE_KEYS = {"width_px", "height_px", "rotation_deg"}
_GUIDE_KEYS = {"id", "version", "width_px", "height_px", "reserved_regions", "reserved_bottom_px"}
_REQUIRED_GUIDE_KEYS = {"id", "version", "width_px", "height_px"}
_RESERVED_KEYS = {"id", "label", "x", "y", "width", "height"}
_REGION_KEYS = {"id", "label", "x", "y", "width", "height", "kind"}
_ANCHOR_KEYS = {"x", "y"}
_VALID_ROTATIONS = {0, 90, 180, 270}
_VALID_MODES = {"scale_to_cover", "scale_to_fit"}
_SECRET_KEY_SUBSTRINGS = ("api_key", "apikey", "api-key", "password", "passwd", "secret", "token", "authorization", "cookie")
_MAX_LABEL_CHARS = 256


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
    if contains_credential_literal(value):
        raise ValueError("credential literal is not allowed in media preview request")


def _positive_int(value: Any, field: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{field} must be a positive integer")
    return value


def _finite_number(value: Any, field: str, *, positive: bool = False) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"{field} must be a finite number")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{field} must be finite")
    if positive and num <= 0.0:
        raise ValueError(f"{field} must be positive")
    return num


def _safe_label(value: Any, field: str, default: str) -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    if len(value) > _MAX_LABEL_CHARS:
        raise ValueError(f"{field} exceeds length limit")
    if contains_credential_literal(value):
        raise ValueError(f"{field} must not contain a credential literal")
    return value


def _normalize_guide(raw_guide: Any) -> dict[str, Any]:
    if not isinstance(raw_guide, dict):
        raise ValueError("guide must be an object")
    if set(raw_guide) - _GUIDE_KEYS:
        raise ValueError("guide contains unknown keys")
    missing = _REQUIRED_GUIDE_KEYS - set(raw_guide)
    if missing:
        raise ValueError(f"guide missing required keys: {', '.join(sorted(missing))}")

    guide_id = identifier(raw_guide["id"])
    version = identifier(raw_guide["version"])
    width_px = _positive_int(raw_guide["width_px"], "guide.width_px")
    height_px = _positive_int(raw_guide["height_px"], "guide.height_px")

    reserved: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    raw_reserved = raw_guide.get("reserved_regions", [])
    if not isinstance(raw_reserved, list):
        raise ValueError("guide.reserved_regions must be a list")
    for item in raw_reserved:
        if not isinstance(item, dict) or set(item) - _RESERVED_KEYS:
            raise ValueError("reserved region must be an object with supported keys")
        missing_item = {"id", "x", "y", "width", "height"} - set(item)
        if missing_item:
            raise ValueError(f"reserved region missing keys: {', '.join(sorted(missing_item))}")
        rid = identifier(item["id"])
        if rid in seen_ids:
            raise ValueError(f"duplicate reserved region id: {rid}")
        seen_ids.add(rid)
        reserved.append(
            {
                "id": rid,
                "label": _safe_label(item.get("label"), f"reserved.{rid}.label", rid),
                "x": _round_num(_finite_number(item["x"], f"reserved.{rid}.x")),
                "y": _round_num(_finite_number(item["y"], f"reserved.{rid}.y")),
                "width": _round_num(_finite_number(item["width"], f"reserved.{rid}.width", positive=True)),
                "height": _round_num(_finite_number(item["height"], f"reserved.{rid}.height", positive=True)),
            }
        )

    if "reserved_bottom_px" in raw_guide and raw_guide["reserved_bottom_px"] is not None:
        bottom_px = _positive_int(raw_guide["reserved_bottom_px"], "guide.reserved_bottom_px")
        if bottom_px > height_px:
            raise ValueError("guide.reserved_bottom_px cannot exceed guide.height_px")
        if "bottom_bar" in seen_ids:
            raise ValueError("guide defines both reserved_bottom_px and reserved region bottom_bar")
        reserved.append(
            {
                "id": "bottom_bar",
                "label": "Bottom control bar",
                "x": 0,
                "y": height_px - bottom_px,
                "width": width_px,
                "height": bottom_px,
            }
        )

    return {
        "id": guide_id,
        "version": version,
        "width_px": width_px,
        "height_px": height_px,
        "reserved_regions": reserved,
    }


def _normalize_source(raw_source: Any) -> dict[str, int]:
    if not isinstance(raw_source, dict):
        raise ValueError("source must be an object")
    if set(raw_source) - _SOURCE_KEYS:
        raise ValueError("source contains unknown keys")
    if "width_px" not in raw_source or "height_px" not in raw_source:
        raise ValueError("source requires width_px and height_px")
    width_px = _positive_int(raw_source["width_px"], "source.width_px")
    height_px = _positive_int(raw_source["height_px"], "source.height_px")
    rotation_deg = raw_source.get("rotation_deg", 0)
    if type(rotation_deg) is not int or rotation_deg not in _VALID_ROTATIONS:
        raise ValueError("source.rotation_deg must be one of 0, 90, 180, 270")
    return {"width_px": width_px, "height_px": height_px, "rotation_deg": rotation_deg}


def _normalize_anchor(raw_anchor: Any) -> dict[str, float]:
    if raw_anchor is None:
        return {"x": 0.5, "y": 0.5}
    if not isinstance(raw_anchor, dict) or set(raw_anchor) != _ANCHOR_KEYS:
        raise ValueError("crop_anchor must be an object with x and y")
    ax = _finite_number(raw_anchor["x"], "crop_anchor.x")
    ay = _finite_number(raw_anchor["y"], "crop_anchor.y")
    if not (0.0 <= ax <= 1.0) or not (0.0 <= ay <= 1.0):
        raise ValueError("crop_anchor x and y must be between 0.0 and 1.0")
    return {"x": _round_num(ax), "y": _round_num(ay)}


def _normalize_region(raw: Any, *, default_id: str | None = None, default_kind: str = "region") -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) - _REGION_KEYS:
        raise ValueError("region must be an object with supported keys")
    missing = {"x", "y", "width", "height"} - set(raw)
    if missing:
        raise ValueError(f"region missing required keys: {', '.join(sorted(missing))}")
    raw_id = raw.get("id", default_id)
    if raw_id is None:
        raise ValueError("region requires id")
    rid = identifier(raw_id)
    raw_kind = raw.get("kind", default_kind)
    kind = identifier(raw_kind)
    return {
        "id": rid,
        "kind": kind,
        "label": _safe_label(raw.get("label"), f"region.{rid}.label", rid),
        "x": _finite_number(raw["x"], f"region.{rid}.x"),
        "y": _finite_number(raw["y"], f"region.{rid}.y"),
        "width": _finite_number(raw["width"], f"region.{rid}.width", positive=True),
        "height": _finite_number(raw["height"], f"region.{rid}.height", positive=True),
    }


def _rotate_rect(
    rect: dict[str, Any],
    src_w: int,
    src_h: int,
    rotation_deg: int,
) -> dict[str, int | float]:
    x = float(rect["x"])
    y = float(rect["y"])
    w = float(rect["width"])
    h = float(rect["height"])
    if rotation_deg == 0:
        rx, ry, rw, rh = x, y, w, h
    elif rotation_deg == 90:
        rx, ry, rw, rh = src_h - (y + h), x, h, w
    elif rotation_deg == 180:
        rx, ry, rw, rh = src_w - (x + w), src_h - (y + h), w, h
    elif rotation_deg == 270:
        rx, ry, rw, rh = y, src_w - (x + w), h, w
    else:
        raise ValueError("rotation_deg must be one of 0, 90, 180, 270")
    return {
        "x": _round_num(rx),
        "y": _round_num(ry),
        "width": _round_num(rw),
        "height": _round_num(rh),
    }


def _project_rect(
    norm_rect: dict[str, int | float],
    scale: float,
    offset_x: float,
    offset_y: float,
) -> dict[str, int | float]:
    return {
        "x": _round_num(float(norm_rect["x"]) * scale + offset_x),
        "y": _round_num(float(norm_rect["y"]) * scale + offset_y),
        "width": _round_num(float(norm_rect["width"]) * scale),
        "height": _round_num(float(norm_rect["height"]) * scale),
    }


def _compute_overlap(
    region: dict[str, Any],
    projected: dict[str, int | float],
    reserved: dict[str, Any],
) -> dict[str, Any] | None:
    x1 = float(projected["x"])
    y1 = float(projected["y"])
    x2 = x1 + float(projected["width"])
    y2 = y1 + float(projected["height"])

    zx1 = float(reserved["x"])
    zy1 = float(reserved["y"])
    zx2 = zx1 + float(reserved["width"])
    zy2 = zy1 + float(reserved["height"])

    ix1 = max(x1, zx1)
    iy1 = max(y1, zy1)
    ix2 = min(x2, zx2)
    iy2 = min(y2, zy2)
    ow = round(ix2 - ix1, 4)
    oh = round(iy2 - iy1, 4)
    if ow <= 0.0 or oh <= 0.0:
        return None
    ow_num = _round_num(ow)
    oh_num = _round_num(oh)
    depth = _round_num(min(ow, oh))
    area = _round_num(ow * oh)
    return {
        "region_id": region["id"],
        "region_label": region["label"],
        "region_kind": region["kind"],
        "reserved_id": reserved["id"],
        "reserved_label": reserved["label"],
        "intersection": {
            "x": _round_num(ix1),
            "y": _round_num(iy1),
            "width": ow_num,
            "height": oh_num,
        },
        "overlap_width_px": ow_num,
        "overlap_height_px": oh_num,
        "overlap_px": depth,
        "overlap_area_px": area,
    }


def _compute_clip(
    region: dict[str, Any],
    projected: dict[str, int | float],
    target_w: int,
    target_h: int,
) -> dict[str, Any] | None:
    x = float(projected["x"])
    y = float(projected["y"])
    w = float(projected["width"])
    h = float(projected["height"])
    distances = {
        "left": round(max(0.0, -x), 4),
        "right": round(max(0.0, (x + w) - target_w), 4),
        "top": round(max(0.0, -y), 4),
        "bottom": round(max(0.0, (y + h) - target_h), 4),
    }
    clipped_by = {edge: _round_num(dist) for edge, dist in distances.items() if dist > 0.0}
    if not clipped_by:
        return None
    return {
        "region_id": region["id"],
        "region_label": region["label"],
        "region_kind": region["kind"],
        "projected": projected,
        "clipped_edges": list(clipped_by.keys()),
        "clipped_by_px": clipped_by,
        "clipped_px": _round_num(max(clipped_by.values())),
    }


def _build_projection(
    mode: str,
    norm_w: int,
    norm_h: int,
    guide: dict[str, Any],
    anchor: dict[str, float],
    regions: list[dict[str, Any]],
) -> dict[str, Any]:
    tw = guide["width_px"]
    th = guide["height_px"]
    ax = float(anchor["x"])
    ay = float(anchor["y"])

    if mode == "scale_to_cover":
        scale = max(tw / norm_w, th / norm_h)
        crop_offset_x = (norm_w * scale - tw) * ax
        crop_offset_y = (norm_h * scale - th) * ay
        offset_x = -crop_offset_x
        offset_y = -crop_offset_y
        visible_crop = {
            "x": _round_num(crop_offset_x / scale),
            "y": _round_num(crop_offset_y / scale),
            "width": _round_num(tw / scale),
            "height": _round_num(th / scale),
        }
        content_rect = {
            "x": _round_num(offset_x),
            "y": _round_num(offset_y),
            "width": _round_num(norm_w * scale),
            "height": _round_num(norm_h * scale),
        }
    else:
        scale = min(tw / norm_w, th / norm_h)
        letterbox_x = (tw - norm_w * scale) * ax
        letterbox_y = (th - norm_h * scale) * ay
        offset_x = letterbox_x
        offset_y = letterbox_y
        visible_crop = {
            "x": 0,
            "y": 0,
            "width": norm_w,
            "height": norm_h,
        }
        content_rect = {
            "x": _round_num(letterbox_x),
            "y": _round_num(letterbox_y),
            "width": _round_num(norm_w * scale),
            "height": _round_num(norm_h * scale),
        }

    projected_regions: list[dict[str, Any]] = []
    overlaps: list[dict[str, Any]] = []
    clips: list[dict[str, Any]] = []

    for region in regions:
        projected = _project_rect(region["normalized"], scale, offset_x, offset_y)
        projected_regions.append(
            {
                "id": region["id"],
                "kind": region["kind"],
                "label": region["label"],
                "source": region["source"],
                "normalized": region["normalized"],
                "projected": projected,
            }
        )
        clip = _compute_clip(region, projected, tw, th)
        if clip is not None:
            clips.append(clip)
        for reserved in guide["reserved_regions"]:
            overlap = _compute_overlap(region, projected, reserved)
            if overlap is not None:
                overlaps.append(overlap)

    max_overlap_px = max((item["overlap_px"] for item in overlaps), default=0)
    return {
        "mode": mode,
        "scale": _round_num(scale),
        "offset": {"x": _round_num(offset_x), "y": _round_num(offset_y)},
        "visible_crop": visible_crop,
        "content_rect": content_rect,
        "regions": projected_regions,
        "overlaps": overlaps,
        "clips": clips,
        "max_overlap_px": max_overlap_px,
    }


def _unknown_guide_report(
    guide_id: str,
    source: dict[str, int],
    captions_provided: bool,
) -> dict[str, Any]:
    nw, nh = (
        (source["width_px"], source["height_px"])
        if source["rotation_deg"] in (0, 180)
        else (source["height_px"], source["width_px"])
    )
    unassessed_reasons = ["unknown_platform_guide"]
    if not captions_provided:
        unassessed_reasons.append("absent_caption_bounds")
    return {
        "schema": SCHEMA_VERSION,
        "status": "unassessed",
        "outcome": "inconclusive",
        "reason": "unknown_platform_guide",
        "unassessed_reasons": unassessed_reasons,
        "guide_id": guide_id,
        "guide": None,
        "source_dimensions": source,
        "normalized_dimensions": {"width_px": nw, "height_px": nh},
        "rotation_applied": source["rotation_deg"] != 0,
        "captions_status": "assessed" if captions_provided else "unassessed",
        "primary_mode": None,
        "projections": {},
        "overlaps": [],
        "clips": [],
        "overlap_px": 0,
        "max_overlap_px": 0,
        "needs_review": True,
        "svg_sha256": None,
        "live_execution": "not_performed",
        "outbound_requests": 0,
        "uploads_performed": 0,
        "source_modified": False,
        "drafts_created": 0,
    }


def evaluate(request: dict[str, Any]) -> dict[str, Any]:
    """Evaluate media safe-area overlaps and clipping purely in memory."""

    if not isinstance(request, dict):
        raise ValueError("media preview request must be an object")
    if set(request) - _TOP_LEVEL_KEYS:
        raise ValueError("media preview request contains unknown keys")
    _check_no_secrets(request)

    schema = request.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ValueError("media preview request requires integer schema 1")

    if "source" not in request:
        raise ValueError("media preview request requires source")
    source = _normalize_source(request["source"])

    has_caption = "caption" in request and request["caption"] is not None
    has_caption_bounds = "caption_bounds" in request and request["caption_bounds"] is not None
    if has_caption and has_caption_bounds:
        raise ValueError("provide either caption or caption_bounds, not both")
    raw_caption = request.get("caption") if has_caption else request.get("caption_bounds")
    captions_provided = raw_caption is not None

    raw_guide = request.get("guide")
    raw_guide_id = request.get("guide_id")
    if raw_guide is None and raw_guide_id is None:
        raise ValueError("media preview request requires guide_id or guide")
    if raw_guide is not None:
        guide = _normalize_guide(raw_guide)
        if raw_guide_id is not None and identifier(raw_guide_id) != guide["id"]:
            raise ValueError("guide_id does not match supplied guide.id")
        guide_id = guide["id"]
    else:
        guide_id = identifier(raw_guide_id)
        if guide_id not in DEFAULT_GUIDES:
            return _unknown_guide_report(guide_id, source, captions_provided)
        guide = _normalize_guide(DEFAULT_GUIDES[guide_id])

    anchor = _normalize_anchor(request.get("crop_anchor"))
    primary_mode = request.get("primary_mode", "scale_to_cover")
    if not isinstance(primary_mode, str) or primary_mode not in _VALID_MODES:
        raise ValueError("primary_mode must be scale_to_cover or scale_to_fit")

    raw_regions: list[dict[str, Any]] = []
    seen_region_ids: set[str] = set()
    for slot_name, slot_value in (
        ("handle", request.get("handle")),
        ("logo", request.get("logo")),
        ("caption", raw_caption),
    ):
        if slot_value is not None:
            normalized_item = _normalize_region(slot_value, default_id=slot_name, default_kind=slot_name)
            if normalized_item["id"] in seen_region_ids:
                raise ValueError(f"duplicate region id: {normalized_item['id']}")
            seen_region_ids.add(normalized_item["id"])
            raw_regions.append(normalized_item)

    extra_regions = request.get("regions", [])
    if not isinstance(extra_regions, list):
        raise ValueError("regions must be a list")
    for item in extra_regions:
        normalized_item = _normalize_region(item, default_id=None, default_kind="region")
        if normalized_item["id"] in seen_region_ids:
            raise ValueError(f"duplicate region id: {normalized_item['id']}")
        seen_region_ids.add(normalized_item["id"])
        raw_regions.append(normalized_item)

    src_w = source["width_px"]
    src_h = source["height_px"]
    rot = source["rotation_deg"]
    norm_w, norm_h = (src_w, src_h) if rot in (0, 180) else (src_h, src_w)

    regions: list[dict[str, Any]] = []
    for item in raw_regions:
        src_rect = {
            "x": _round_num(item["x"]),
            "y": _round_num(item["y"]),
            "width": _round_num(item["width"]),
            "height": _round_num(item["height"]),
        }
        regions.append(
            {
                "id": item["id"],
                "kind": item["kind"],
                "label": item["label"],
                "source": src_rect,
                "normalized": _rotate_rect(src_rect, src_w, src_h, rot),
            }
        )

    projections = {
        mode: _build_projection(mode, norm_w, norm_h, guide, anchor, regions)
        for mode in ("scale_to_cover", "scale_to_fit")
    }
    primary = projections[primary_mode]
    overlaps = primary["overlaps"]
    clips = primary["clips"]
    max_overlap_px = primary["max_overlap_px"]

    unassessed_reasons: list[str] = []
    if not captions_provided:
        unassessed_reasons.append("absent_caption_bounds")
    captions_status = "assessed" if captions_provided else "unassessed"
    status = "assessed" if not unassessed_reasons else "unassessed"

    if overlaps or clips:
        outcome = "failed"
    elif status == "unassessed":
        outcome = "inconclusive"
    else:
        outcome = "passed"

    report: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "status": status,
        "outcome": outcome,
        "reason": unassessed_reasons[0] if unassessed_reasons else None,
        "unassessed_reasons": unassessed_reasons,
        "guide_id": guide_id,
        "guide": guide,
        "source_dimensions": source,
        "normalized_dimensions": {"width_px": norm_w, "height_px": norm_h},
        "rotation_applied": rot != 0,
        "crop_anchor": anchor,
        "captions_status": captions_status,
        "primary_mode": primary_mode,
        "projections": projections,
        "overlaps": overlaps,
        "clips": clips,
        "overlap_px": max_overlap_px,
        "max_overlap_px": max_overlap_px,
        "needs_review": outcome != "passed",
        "live_execution": "not_performed",
        "outbound_requests": 0,
        "uploads_performed": 0,
        "source_modified": False,
        "drafts_created": 0,
    }
    report["svg_sha256"] = hashlib.sha256(render_svg(report).encode("utf-8")).hexdigest()
    return report


def _fmt(num: int | float) -> str:
    return str(_round_num(num))


def render_svg(report: dict[str, Any]) -> str:
    """Render a deterministic, escaped, zero-script offline SVG overlay."""

    if not isinstance(report, dict) or report.get("schema") != SCHEMA_VERSION:
        raise ValueError("invalid media preview report")
    guide = report.get("guide")
    if not isinstance(guide, dict):
        raise ValueError("cannot render SVG without a resolved platform guide")

    tw = int(guide["width_px"])
    th = int(guide["height_px"])
    mode = report.get("primary_mode") or "scale_to_cover"
    projection = report.get("projections", {}).get(mode)
    if not isinstance(projection, dict):
        raise ValueError("media preview report is missing primary projection")

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {tw} {th}" width="{tw}" height="{th}" role="img" aria-label="Campaign media preview">',
        f'<rect x="0" y="0" width="{tw}" height="{th}" fill="#18181b" data-layer="frame"/>',
    ]

    content_rect = projection.get("content_rect")
    if isinstance(content_rect, dict):
        parts.append(
            f'<rect x="{_fmt(content_rect["x"])}" y="{_fmt(content_rect["y"])}" '
            f'width="{_fmt(content_rect["width"])}" height="{_fmt(content_rect["height"])}" '
            f'fill="none" stroke="#38bdf8" stroke-width="4" stroke-dasharray="12 8" data-layer="visible-crop"/>'
        )

    for reserved in guide.get("reserved_regions", []):
        label = html.escape(str(reserved["label"]), quote=True)
        rid = html.escape(str(reserved["id"]), quote=True)
        rx = _fmt(reserved["x"])
        ry = _fmt(reserved["y"])
        rw = _fmt(reserved["width"])
        rh = _fmt(reserved["height"])
        parts.append(
            f'<g data-layer="reserved" data-reserved-id="{rid}">'
            f'<rect x="{rx}" y="{ry}" width="{rw}" height="{rh}" fill="#f59e0b" fill-opacity="0.22" stroke="#f59e0b" stroke-width="3"/>'
            f'<text x="{_fmt(float(reserved["x"]) + 12)}" y="{_fmt(float(reserved["y"]) + 28)}" fill="#fde68a" font-family="monospace" font-size="22">{label}</text>'
            f"</g>"
        )

    for region in projection.get("regions", []):
        rect = region["projected"]
        rid = html.escape(str(region["id"]), quote=True)
        kind = html.escape(str(region["kind"]), quote=True)
        label = html.escape(str(region["label"]), quote=True)
        color = {"caption": "#22c55e", "handle": "#60a5fa", "logo": "#a78bfa"}.get(region["kind"], "#e4e4e7")
        parts.append(
            f'<g data-layer="region" data-region-id="{rid}" data-kind="{kind}">'
            f'<rect x="{_fmt(rect["x"])}" y="{_fmt(rect["y"])}" width="{_fmt(rect["width"])}" height="{_fmt(rect["height"])}" '
            f'fill="{color}" fill-opacity="0.18" stroke="{color}" stroke-width="3"/>'
            f'<text x="{_fmt(float(rect["x"]) + 8)}" y="{_fmt(float(rect["y"]) + 24)}" fill="{color}" font-family="monospace" font-size="20">{label}</text>'
            f"</g>"
        )

    for overlap in projection.get("overlaps", []):
        inter = overlap["intersection"]
        rid = html.escape(str(overlap["region_id"]), quote=True)
        zid = html.escape(str(overlap["reserved_id"]), quote=True)
        warn = html.escape(f'overlap {overlap["overlap_px"]}px ({overlap["region_id"]} / {overlap["reserved_id"]})', quote=True)
        parts.append(
            f'<g data-layer="overlap" data-region-id="{rid}" data-reserved-id="{zid}">'
            f'<rect x="{_fmt(inter["x"])}" y="{_fmt(inter["y"])}" width="{_fmt(inter["width"])}" height="{_fmt(inter["height"])}" '
            f'fill="#ef4444" fill-opacity="0.45" stroke="#ef4444" stroke-width="4"/>'
            f'<text x="{_fmt(float(inter["x"]) + 8)}" y="{_fmt(float(inter["y"]) + 24)}" fill="#fee2e2" font-family="monospace" font-size="20">{warn}</text>'
            f"</g>"
        )

    for clip in projection.get("clips", []):
        rect = clip["projected"]
        rid = html.escape(str(clip["region_id"]), quote=True)
        edges = html.escape(",".join(clip["clipped_edges"]), quote=True)
        parts.append(
            f'<g data-layer="clip" data-region-id="{rid}" data-edges="{edges}">'
            f'<rect x="{_fmt(rect["x"])}" y="{_fmt(rect["y"])}" width="{_fmt(rect["width"])}" height="{_fmt(rect["height"])}" '
            f'fill="none" stroke="#dc2626" stroke-width="5" stroke-dasharray="10 6"/>'
            f"</g>"
        )

    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def write_svg_atomic(path: str | Path, svg_text: str) -> Path:
    """Write a rendered offline SVG overlay atomically with mode 0o600."""

    if not isinstance(svg_text, str):
        raise ValueError("svg_text must be a string")
    target = Path(path)
    parent = _safe_parent(target)
    if target.is_symlink():
        raise ValueError("media preview SVG output must not be a symlink")
    if target.exists() and target.is_dir():
        raise ValueError("media preview SVG output must not be a directory")
    data = svg_text.encode("utf-8")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{target.name}.", suffix=".tmp", dir=parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            os.chmod(temporary, 0o600)
            stream.write(data)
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
