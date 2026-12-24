"""Detect localization text clipping across locale, font scale, and viewport configs.

All OS, device, and rendering interactions stay behind ``ClippingAdapter``.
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
import tempfile
from typing import Any, Protocol

from .experience.contracts import identifier
from .experience.replay import contains_credential_literal

SCHEMA_VERSION = 1
MAX_CONFIG_BYTES = 1024 * 1024
UNITS = frozenset({"dp", "px"})
EDGES = ("left", "right", "top", "bottom")
EPSILON = 1e-9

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
_LOCALE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_SAFE_REF_RE = re.compile(r"^[A-Za-z0-9_./:-]{1,256}$")

_REQUEST_KEYS = frozenset({
    "schema",
    "run_id",
    "allow_live",
    "unit",
    "configurations",
    "controls",
})
_CLI_BUNDLE_KEYS = _REQUEST_KEYS | frozenset({"fixture"})
_CONFIG_KEYS = frozenset({
    "id",
    "locale",
    "font_scale",
    "width",
    "height",
    "density",
    "theme",
})
_CONTROL_KEYS = frozenset({
    "control_id",
    "role",
    "expected_text",
    "accessibility_label",
    "allowed_truncation",
    "wrap",
    "max_lines",
    "label_width",
    "available_width",
    "unit",
    "scale",
    "density",
    "bounds",
    "ancestors",
})
_RECT_KEYS = frozenset({"x", "y", "width", "height", "unit", "scale", "density"})
_ANCESTOR_KEYS = frozenset({"id", "clips_children", "bounds"})
_MEASUREMENT_KEYS = frozenset({
    "control_id",
    "expected_text",
    "rendered_text",
    "accessibility_label",
    "line_count",
    "max_lines",
    "ellipsized",
    "wrap",
    "allowed_truncation",
    "label_width",
    "available_width",
    "unit",
    "scale",
    "density",
    "bounds",
    "ancestors",
})
_RENDER_RESULT_KEYS = frozenset({
    "settled",
    "pass_index",
    "unit",
    "density",
    "controls",
})
_FIXTURE_KEYS = frozenset({
    "measurements",
    "settled_on_pass2",
    "crop_refs",
})
_CROP_REF_DICT_KEYS = frozenset({"ref", "bounds", "unit"})


class ClippingAdapter(Protocol):
    offline_only: bool

    def acquire_session(self, config: dict[str, Any]) -> dict[str, Any]: ...

    def configure_viewport(self, handle: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]: ...

    def render_and_measure(
        self, handle: dict[str, Any], config: dict[str, Any], pass_index: int
    ) -> dict[str, Any]: ...

    def capture_crop_ref(
        self,
        handle: dict[str, Any],
        config: dict[str, Any],
        control_id: str,
        bounds: dict[str, Any],
    ) -> str | dict[str, Any] | None: ...

    def release_session(self, handle: dict[str, Any]) -> bool: ...


class InMemoryClippingAdapter:
    """Offline synthetic adapter for fixtures, tests, and CLI previews."""

    offline_only: bool = True

    def __init__(
        self,
        measurements: Mapping[str, list[dict[str, Any]]] | None = None,
        *,
        settled_on_pass2: bool = True,
        crop_refs: Mapping[str, str | dict[str, Any]] | None = None,
    ) -> None:
        self._measurements = copy.deepcopy(dict(measurements) if measurements is not None else {})
        self._settled_on_pass2 = settled_on_pass2
        self._crop_refs = copy.deepcopy(dict(crop_refs) if crop_refs is not None else {})
        self.calls: list[tuple[Any, ...]] = []
        self.released_handles: list[dict[str, Any]] = []

    def acquire_session(self, config: dict[str, Any]) -> dict[str, Any]:
        run_id = str(config.get("run_id", ""))
        self.calls.append(("acquire_session", run_id))
        return {"run_id": run_id, "session": f"offline-{run_id}"}

    def configure_viewport(self, handle: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
        cfg_id = str(config.get("id", ""))
        self.calls.append(("configure_viewport", cfg_id))
        return {"configured": True, "id": cfg_id}

    def render_and_measure(
        self, handle: dict[str, Any], config: dict[str, Any], pass_index: int
    ) -> dict[str, Any]:
        cfg_id = str(config.get("id", ""))
        self.calls.append(("render_and_measure", cfg_id, pass_index))
        if cfg_id not in self._measurements:
            raise ValueError(f"missing fixture measurements for configuration {cfg_id}")
        settled = pass_index == 2 and self._settled_on_pass2
        return {
            "settled": settled,
            "pass_index": pass_index,
            "unit": config.get("unit", "dp"),
            "density": config.get("density", 1.0),
            "controls": copy.deepcopy(self._measurements[cfg_id]),
        }

    def capture_crop_ref(
        self,
        handle: dict[str, Any],
        config: dict[str, Any],
        control_id: str,
        bounds: dict[str, Any],
    ) -> str | dict[str, Any] | None:
        cfg_id = str(config.get("id", ""))
        self.calls.append(("capture_crop_ref", cfg_id, control_id))
        key = f"{cfg_id}:{control_id}"
        if key in self._crop_refs:
            return copy.deepcopy(self._crop_refs[key])
        return f"crops/{cfg_id}/{control_id}.png"

    def release_session(self, handle: dict[str, Any]) -> bool:
        run_id = str(handle.get("run_id", ""))
        self.calls.append(("release_session", run_id))
        self.released_handles.append(copy.deepcopy(handle))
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


def _finite_number(
    value: Any, name: str, *, minimum: float | None = None, strictly_positive: bool = False
) -> float:
    if type(value) is bool or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be a finite number")
    if strictly_positive and result <= 0.0:
        raise ValueError(f"{name} must be > 0")
    if minimum is not None and result < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return result


def _safe_id(value: Any, name: str) -> str:
    try:
        safe = identifier(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a bounded semantic identifier") from exc
    _reject_secrets(safe, name)
    return safe


def _scale_text(value: float) -> str:
    if value.is_integer():
        return f"{int(value)}.0"
    return str(value)


def _parse_unit(value: Any, name: str, default: str = "dp") -> str:
    if value is None:
        return default
    if not isinstance(value, str) or value not in UNITS:
        raise ValueError(f"{name} must be 'dp' or 'px'")
    return value


def _parse_localized_text(value: Any, name: str) -> str | dict[str, str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        _reject_secrets(value, name)
        return value
    if isinstance(value, dict):
        parsed: dict[str, str] = {}
        for key, item in value.items():
            if not isinstance(key, str) or not _LOCALE_RE.fullmatch(key):
                raise ValueError(f"{name} has invalid locale key")
            if not isinstance(item, str):
                raise ValueError(f"{name}.{key} must be a string")
            _reject_secrets(item, f"{name}.{key}")
            parsed[key] = item
        return parsed
    raise ValueError(f"{name} must be a string or locale mapping")


def _resolve_text(value: str | dict[str, str] | None, locale: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return value.get(locale)


def _parse_rect(
    raw: Any, name: str, *, default_unit: str, default_density: float | None
) -> dict[str, Any]:
    obj = _reject_unknown_keys(raw, _RECT_KEYS, name)
    for field in ("x", "y", "width", "height"):
        if field not in obj:
            raise ValueError(f"{name}.{field} is required")
    x = _finite_number(obj["x"], f"{name}.x")
    y = _finite_number(obj["y"], f"{name}.y")
    width = _finite_number(obj["width"], f"{name}.width", minimum=0.0)
    height = _finite_number(obj["height"], f"{name}.height", minimum=0.0)
    unit = _parse_unit(obj.get("unit"), f"{name}.unit", default=default_unit)
    raw_scale = obj.get("scale", obj.get("density"))
    scale = (
        _finite_number(raw_scale, f"{name}.scale", strictly_positive=True)
        if raw_scale is not None
        else default_density
    )
    return {
        "x": x,
        "y": y,
        "width": width,
        "height": height,
        "unit": unit,
        "scale": scale,
    }


def _with_default_density(rect: Mapping[str, Any], default_density: float) -> dict[str, Any]:
    resolved = dict(rect)
    if resolved.get("scale") is None:
        resolved["scale"] = default_density
    return resolved


def _to_unit(value: float, src_unit: str, dst_unit: str, density: float) -> float:
    if src_unit == dst_unit:
        return value
    # Convert to dp first, then to target unit.
    in_dp = value if src_unit == "dp" else value / density
    return in_dp if dst_unit == "dp" else in_dp * density


def _rect_to_unit(rect: Mapping[str, Any], dst_unit: str) -> dict[str, float]:
    src_unit = str(rect["unit"])
    density = float(rect["scale"])
    return {
        "x": _to_unit(float(rect["x"]), src_unit, dst_unit, density),
        "y": _to_unit(float(rect["y"]), src_unit, dst_unit, density),
        "width": _to_unit(float(rect["width"]), src_unit, dst_unit, density),
        "height": _to_unit(float(rect["height"]), src_unit, dst_unit, density),
    }


def _parse_ancestors(
    raw: Any, name: str, *, default_unit: str, default_density: float | None
) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"{name} must be a list")
    parsed: list[dict[str, Any]] = []
    for index, entry in enumerate(raw):
        item_name = f"{name}[{index}]"
        obj = _reject_unknown_keys(entry, _ANCESTOR_KEYS, item_name)
        clips = _strict_bool(obj.get("clips_children"), f"{item_name}.clips_children")
        if "bounds" not in obj:
            raise ValueError(f"{item_name}.bounds is required")
        ancestor_id = (
            _safe_id(obj["id"], f"{item_name}.id") if obj.get("id") is not None else f"ancestor_{index}"
        )
        bounds = _parse_rect(
            obj["bounds"],
            f"{item_name}.bounds",
            default_unit=default_unit,
            default_density=default_density,
        )
        parsed.append({"id": ancestor_id, "clips_children": clips, "bounds": bounds})
    return parsed


def _parse_configurations(raw: Any, default_unit: str) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("request.configurations must be a non-empty list")
    configs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, entry in enumerate(raw):
        name = f"request.configurations[{index}]"
        obj = _reject_unknown_keys(entry, _CONFIG_KEYS, name)
        locale = obj.get("locale")
        if not isinstance(locale, str) or not _LOCALE_RE.fullmatch(locale):
            raise ValueError(f"{name}.locale is invalid")
        font_scale = _finite_number(obj.get("font_scale"), f"{name}.font_scale", strictly_positive=True)
        width = _strict_int(obj.get("width"), f"{name}.width", minimum=1)
        height = _strict_int(obj.get("height"), f"{name}.height", minimum=1)
        density = _finite_number(obj.get("density", 1.0), f"{name}.density", strictly_positive=True)
        theme = obj.get("theme", "light")
        if not isinstance(theme, str) or not _LOCALE_RE.fullmatch(theme):
            raise ValueError(f"{name}.theme is invalid")
        cfg_id = obj.get("id")
        if cfg_id is None:
            cfg_id = f"{locale}-{_scale_text(font_scale)}-{width}x{height}"
        else:
            cfg_id = _safe_id(cfg_id, f"{name}.id")
        if cfg_id in seen_ids:
            raise ValueError("request.configurations contains duplicate ids")
        seen_ids.add(cfg_id)
        configs.append({
            "id": cfg_id,
            "locale": locale,
            "font_scale": font_scale,
            "width": width,
            "height": height,
            "density": density,
            "theme": theme,
            "unit": default_unit,
        })
    return configs


def _parse_controls(raw: Any, default_unit: str) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("request.controls must be a non-empty list")
    controls: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, entry in enumerate(raw):
        name = f"request.controls[{index}]"
        obj = _reject_unknown_keys(entry, _CONTROL_KEYS, name)
        control_id = _safe_id(obj.get("control_id"), f"{name}.control_id")
        if control_id in seen_ids:
            raise ValueError("request.controls contains duplicate control_id")
        seen_ids.add(control_id)
        role = obj.get("role")
        if role is not None:
            role = _safe_id(role, f"{name}.role")
        expected_text = _parse_localized_text(obj.get("expected_text"), f"{name}.expected_text")
        a11y_label = _parse_localized_text(
            obj.get("accessibility_label"), f"{name}.accessibility_label"
        )
        allowed_truncation = _strict_bool(
            obj.get("allowed_truncation", False), f"{name}.allowed_truncation"
        )
        wrap = _strict_bool(obj.get("wrap", False), f"{name}.wrap")
        raw_max_lines = obj.get("max_lines")
        max_lines = (
            _strict_int(raw_max_lines, f"{name}.max_lines", minimum=1)
            if raw_max_lines is not None
            else (None if wrap else 1)
        )
        unit = _parse_unit(obj.get("unit"), f"{name}.unit", default=default_unit)
        raw_scale = obj.get("scale", obj.get("density"))
        scale = (
            _finite_number(raw_scale, f"{name}.scale", strictly_positive=True)
            if raw_scale is not None
            else None
        )
        label_width = (
            _finite_number(obj["label_width"], f"{name}.label_width", minimum=0.0)
            if obj.get("label_width") is not None
            else None
        )
        available_width = (
            _finite_number(obj["available_width"], f"{name}.available_width", minimum=0.0)
            if obj.get("available_width") is not None
            else None
        )
        bounds = (
            _parse_rect(obj["bounds"], f"{name}.bounds", default_unit=unit, default_density=scale)
            if obj.get("bounds") is not None
            else None
        )
        ancestors = _parse_ancestors(
            obj.get("ancestors"), f"{name}.ancestors", default_unit=unit, default_density=scale
        )
        controls.append({
            "control_id": control_id,
            "role": role,
            "expected_text": expected_text,
            "accessibility_label": a11y_label,
            "allowed_truncation": allowed_truncation,
            "wrap": wrap,
            "max_lines": max_lines,
            "unit": unit,
            "scale": scale,
            "label_width": label_width,
            "available_width": available_width,
            "bounds": bounds,
            "ancestors": ancestors,
        })
    return controls


def _parse_request(request: Any) -> dict[str, Any]:
    if not isinstance(request, dict):
        raise ValueError("request must be an object")
    _reject_secrets(request, "request")
    obj = _reject_unknown_keys(request, _REQUEST_KEYS, "request")
    if type(obj.get("schema")) is not int or obj["schema"] != SCHEMA_VERSION:
        raise ValueError("request.schema must be integer 1")
    run_id = _safe_id(obj.get("run_id"), "request.run_id")
    allow_live = _strict_bool(obj.get("allow_live", False), "request.allow_live")
    unit = _parse_unit(obj.get("unit"), "request.unit", default="dp")
    configurations = _parse_configurations(obj.get("configurations"), unit)
    controls = _parse_controls(obj.get("controls"), unit)
    return {
        "schema": SCHEMA_VERSION,
        "run_id": run_id,
        "allow_live": allow_live,
        "unit": unit,
        "configurations": configurations,
        "controls": controls,
    }


def _check_live_guardrails(request: Any, adapter: ClippingAdapter, live: bool) -> None:
    if type(live) is not bool:
        raise ValueError("live must be boolean")
    adapter_offline = getattr(adapter, "offline_only", None)
    if live is True:
        if adapter_offline is not False:
            raise ValueError("live=True requires an adapter with offline_only=False")
        if not isinstance(request, dict) or request.get("allow_live") is not True:
            raise ValueError("live=True requires allow_live=True")
    else:
        if adapter_offline is not True:
            raise ValueError("live=False requires an adapter with offline_only=True")


def _validate_handle(raw: Any, run_id: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("session handle must be an object")
    if raw.get("run_id") != run_id:
        raise ValueError("session handle run_id mismatch")
    return copy.deepcopy(raw)


def _validate_render_payload(
    raw: Any, *, expected_pass: int, default_unit: str, default_density: float
) -> dict[str, Any]:
    obj = _reject_unknown_keys(raw, _RENDER_RESULT_KEYS, "render_and_measure")
    settled = _strict_bool(obj.get("settled"), "render_and_measure.settled")
    pass_index = _strict_int(obj.get("pass_index"), "render_and_measure.pass_index", minimum=1)
    if pass_index != expected_pass:
        raise ValueError("render_and_measure pass_index mismatch")
    unit = _parse_unit(obj.get("unit"), "render_and_measure.unit", default=default_unit)
    density = (
        _finite_number(obj["density"], "render_and_measure.density", strictly_positive=True)
        if obj.get("density") is not None
        else default_density
    )
    raw_controls = obj.get("controls")
    if not isinstance(raw_controls, list):
        raise ValueError("render_and_measure.controls must be a list")
    parsed_controls: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(raw_controls):
        name = f"render_and_measure.controls[{index}]"
        _reject_secrets(item, name)
        m = _reject_unknown_keys(item, _MEASUREMENT_KEYS, name)
        cid = _safe_id(m.get("control_id"), f"{name}.control_id")
        if cid in parsed_controls:
            raise ValueError("duplicate control_id in render_and_measure.controls")
        parsed_controls[cid] = m
    return {
        "settled": settled,
        "pass_index": pass_index,
        "unit": unit,
        "density": density,
        "controls": parsed_controls,
    }


def _sanitize_crop_ref(raw: Any, canonical_unit: str) -> str | dict[str, Any] | None:
    if raw is None:
        return None
    _reject_secrets(raw, "crop_ref")
    if isinstance(raw, str):
        if (
            not raw
            or raw.startswith("/")
            or ".." in raw.split("/")
            or not _SAFE_REF_RE.fullmatch(raw)
        ):
            raise ValueError("unsafe crop_ref string")
        return raw
    if isinstance(raw, dict):
        obj = _reject_unknown_keys(raw, _CROP_REF_DICT_KEYS, "crop_ref")
        ref = obj.get("ref")
        if ref is not None:
            if (
                not isinstance(ref, str)
                or ref.startswith("/")
                or ".." in ref.split("/")
                or not _SAFE_REF_RE.fullmatch(ref)
            ):
                raise ValueError("unsafe crop_ref.ref")
        unit = _parse_unit(obj.get("unit"), "crop_ref.unit", default=canonical_unit)
        bounds = (
            _parse_rect(obj["bounds"], "crop_ref.bounds", default_unit=unit, default_density=1.0)
            if obj.get("bounds") is not None
            else None
        )
        return {"ref": ref, "unit": unit, "bounds": bounds}
    raise ValueError("crop_ref must be string, object, or null")


def _clean_num(value: float) -> float:
    return 0.0 if abs(value) <= EPSILON else round(value, 6)


def _evaluate_control(
    control_spec: Mapping[str, Any],
    measurement: Mapping[str, Any],
    config: Mapping[str, Any],
    *,
    canonical_unit: str,
    measure_unit: str,
    measure_density: float,
) -> dict[str, Any]:
    cid = str(control_spec["control_id"])
    locale = str(config["locale"])
    cfg_density = float(config["density"])
    effective_density = measure_density if measure_density else cfg_density

    # Text fields kept strictly separate from accessibility_label.
    expected_text = measurement.get("expected_text")
    if expected_text is None:
        expected_text = _resolve_text(control_spec["expected_text"], locale)
    elif not isinstance(expected_text, str):
        raise ValueError("measurement.expected_text must be a string")

    rendered_text = measurement.get("rendered_text")
    if rendered_text is not None and not isinstance(rendered_text, str):
        raise ValueError("measurement.rendered_text must be a string")

    accessibility_label = measurement.get("accessibility_label")
    if accessibility_label is None:
        accessibility_label = _resolve_text(control_spec["accessibility_label"], locale)
    elif not isinstance(accessibility_label, str):
        raise ValueError("measurement.accessibility_label must be a string")

    spec_allowed = bool(control_spec["allowed_truncation"])
    if "allowed_truncation" in measurement:
        measured_allowed = _strict_bool(measurement["allowed_truncation"], "measurement.allowed_truncation")
        allowed_truncation = spec_allowed and measured_allowed
    else:
        allowed_truncation = spec_allowed
    wrap = (
        _strict_bool(measurement["wrap"], "measurement.wrap")
        if "wrap" in measurement
        else bool(control_spec["wrap"])
    )
    if "max_lines" in measurement:
        raw_ml = measurement["max_lines"]
        max_lines = _strict_int(raw_ml, "measurement.max_lines", minimum=1) if raw_ml is not None else None
    else:
        max_lines = control_spec["max_lines"]

    line_count = _strict_int(measurement.get("line_count", 1), "measurement.line_count", minimum=0)
    ellipsized = _strict_bool(measurement.get("ellipsized", False), "measurement.ellipsized")

    # Resolve geometry into canonical units.
    m_unit = _parse_unit(measurement.get("unit"), "measurement.unit", default=measure_unit)
    raw_scale = measurement.get("scale", measurement.get("density"))
    m_scale = (
        _finite_number(raw_scale, "measurement.scale", strictly_positive=True)
        if raw_scale is not None
        else effective_density
    )

    if measurement.get("bounds") is not None:
        child_raw = _parse_rect(
            measurement["bounds"],
            "measurement.bounds",
            default_unit=m_unit,
            default_density=m_scale,
        )
        if "ancestors" in measurement and measurement["ancestors"] is not None:
            ancestors_raw = _parse_ancestors(
                measurement["ancestors"],
                "measurement.ancestors",
                default_unit=m_unit,
                default_density=m_scale,
            )
        else:
            ancestors_raw = [
                {**anc, "bounds": _with_default_density(anc["bounds"], effective_density)}
                for anc in control_spec["ancestors"]
            ]
    elif (
        measurement.get("label_width") is not None
        and measurement.get("available_width") is not None
    ):
        lw = _finite_number(measurement["label_width"], "measurement.label_width", minimum=0.0)
        aw = _finite_number(measurement["available_width"], "measurement.available_width", minimum=0.0)
        child_raw = {"x": 0.0, "y": 0.0, "width": lw, "height": 20.0, "unit": m_unit, "scale": m_scale}
        ancestors_raw = [
            {
                "id": "container",
                "clips_children": True,
                "bounds": {
                    "x": 0.0,
                    "y": 0.0,
                    "width": aw,
                    "height": 40.0,
                    "unit": m_unit,
                    "scale": m_scale,
                },
            }
        ]
    elif control_spec.get("bounds") is not None:
        child_raw = _with_default_density(control_spec["bounds"], effective_density)
        if "ancestors" in measurement and measurement["ancestors"] is not None:
            ancestors_raw = _parse_ancestors(
                measurement["ancestors"],
                "measurement.ancestors",
                default_unit=m_unit,
                default_density=m_scale,
            )
        else:
            ancestors_raw = [
                {**anc, "bounds": _with_default_density(anc["bounds"], effective_density)}
                for anc in control_spec["ancestors"]
            ]
    elif (
        control_spec.get("label_width") is not None
        and control_spec.get("available_width") is not None
    ):
        lw = float(control_spec["label_width"])
        aw = float(control_spec["available_width"])
        c_unit = str(control_spec["unit"])
        c_scale = float(control_spec["scale"]) if control_spec["scale"] is not None else effective_density
        child_raw = {"x": 0.0, "y": 0.0, "width": lw, "height": 20.0, "unit": c_unit, "scale": c_scale}
        ancestors_raw = [
            {
                "id": "container",
                "clips_children": True,
                "bounds": {
                    "x": 0.0,
                    "y": 0.0,
                    "width": aw,
                    "height": 40.0,
                    "unit": c_unit,
                    "scale": c_scale,
                },
            }
        ]
    else:
        raise ValueError(f"missing layout bounds for control {cid}")

    child = _rect_to_unit(child_raw, canonical_unit)
    child_left = child["x"]
    child_top = child["y"]
    child_right = child_left + child["width"]
    child_bottom = child_top + child["height"]

    clip_left = child_left
    clip_top = child_top
    clip_right = child_right
    clip_bottom = child_bottom

    for ancestor in ancestors_raw:
        if not ancestor["clips_children"]:
            continue
        anc = _rect_to_unit(ancestor["bounds"], canonical_unit)
        anc_left = anc["x"]
        anc_top = anc["y"]
        anc_right = anc_left + anc["width"]
        anc_bottom = anc_top + anc["height"]
        clip_left = max(clip_left, anc_left)
        clip_top = max(clip_top, anc_top)
        clip_right = min(clip_right, anc_right)
        clip_bottom = min(clip_bottom, anc_bottom)

    left_overflow = _clean_num(max(0.0, clip_left - child_left))
    right_overflow = _clean_num(max(0.0, child_right - clip_right))
    top_overflow = _clean_num(max(0.0, clip_top - child_top))
    bottom_overflow = _clean_num(max(0.0, child_bottom - clip_bottom))

    overflow_by_edge = {
        "left": left_overflow,
        "right": right_overflow,
        "top": top_overflow,
        "bottom": bottom_overflow,
    }
    clipped_edges = sorted(edge for edge in EDGES if overflow_by_edge[edge] > EPSILON)
    overflow = _clean_num(max(overflow_by_edge.values()))

    visible_width = _clean_num(max(0.0, clip_right - clip_left))
    visible_height = _clean_num(max(0.0, clip_bottom - clip_top))
    visible_bounds = {
        "x": _clean_num(clip_left),
        "y": _clean_num(clip_top),
        "width": visible_width,
        "height": visible_height,
        "unit": canonical_unit,
    }
    normalized_bounds = {
        "x": _clean_num(child_left),
        "y": _clean_num(child_top),
        "width": _clean_num(child["width"]),
        "height": _clean_num(child["height"]),
        "unit": canonical_unit,
    }

    line_overflow = max_lines is not None and line_count > max_lines
    text_mismatch = (
        rendered_text is not None
        and expected_text is not None
        and rendered_text != expected_text
    )
    visually_truncated = bool(clipped_edges or ellipsized or line_overflow or text_mismatch)

    if visually_truncated:
        if allowed_truncation:
            status = "exempt"
            exempt = True
        else:
            status = "failed"
            exempt = False
    else:
        status = "passed"
        exempt = False

    return {
        "control_id": cid,
        "role": control_spec["role"],
        "config_id": config["id"],
        "locale": config["locale"],
        "font_scale": config["font_scale"],
        "width": config["width"],
        "height": config["height"],
        "unit": canonical_unit,
        "status": status,
        "clipped": visually_truncated,
        "exempt": exempt,
        "allowed_truncation": allowed_truncation,
        "wrap": wrap,
        "clipped_edges": clipped_edges,
        "overflow_by_edge": overflow_by_edge,
        "overflow": overflow,
        "line_count": line_count,
        "max_lines": max_lines,
        "ellipsized": ellipsized,
        "expected_text": expected_text,
        "rendered_text": rendered_text,
        "accessibility_label": accessibility_label,
        "bounds": normalized_bounds,
        "visible_bounds": visible_bounds,
        "crop_ref": None,
    }


def run(
    request: dict[str, Any],
    adapter: ClippingAdapter,
    *,
    live: bool = False,
) -> dict[str, Any]:
    """Run localization clipping detection across configured viewports and scales."""

    _check_live_guardrails(request, adapter, live)
    spec = _parse_request(request)
    run_id = spec["run_id"]
    canonical_unit = spec["unit"]
    configurations = spec["configurations"]
    controls = spec["controls"]

    acquired_handle: dict[str, Any] | None = None
    failure_reason: str | None = None
    cleanup_status = "skipped"

    config_results: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    exemptions: list[dict[str, Any]] = []
    passed_count = 0
    failed_count = 0
    exempt_count = 0
    controls_checked = 0

    try:
        try:
            raw_handle = adapter.acquire_session(
                {
                    "run_id": run_id,
                    "unit": canonical_unit,
                    "configuration_count": len(configurations),
                }
            )
            acquired_handle = _validate_handle(raw_handle, run_id)
        except Exception:
            failure_reason = "adapter_error"

        if failure_reason is None and acquired_handle is not None:
            try:
                for config in configurations:
                    cfg_copy = copy.deepcopy(config)
                    adapter.configure_viewport(copy.deepcopy(acquired_handle), cfg_copy)

                    raw_pass1 = adapter.render_and_measure(
                        copy.deepcopy(acquired_handle), copy.deepcopy(config), 1
                    )
                    _validate_render_payload(
                        raw_pass1,
                        expected_pass=1,
                        default_unit=canonical_unit,
                        default_density=float(config["density"]),
                    )

                    raw_pass2 = adapter.render_and_measure(
                        copy.deepcopy(acquired_handle), copy.deepcopy(config), 2
                    )
                    pass2 = _validate_render_payload(
                        raw_pass2,
                        expected_pass=2,
                        default_unit=canonical_unit,
                        default_density=float(config["density"]),
                    )

                    if pass2["settled"] is not True:
                        failure_reason = "layout_not_settled"
                        config_results.append({
                            "id": config["id"],
                            "locale": config["locale"],
                            "font_scale": config["font_scale"],
                            "width": config["width"],
                            "height": config["height"],
                            "settled": False,
                            "controls": [],
                        })
                        break

                    evaluated_controls: list[dict[str, Any]] = []
                    for control_spec in controls:
                        cid = control_spec["control_id"]
                        if cid not in pass2["controls"]:
                            raise ValueError(f"missing measurement for control {cid}")
                        entry = _evaluate_control(
                            control_spec,
                            pass2["controls"][cid],
                            config,
                            canonical_unit=canonical_unit,
                            measure_unit=pass2["unit"],
                            measure_density=pass2["density"],
                        )
                        if entry["clipped"]:
                            raw_ref = adapter.capture_crop_ref(
                                copy.deepcopy(acquired_handle),
                                copy.deepcopy(config),
                                cid,
                                copy.deepcopy(entry["bounds"]),
                            )
                            entry["crop_ref"] = _sanitize_crop_ref(raw_ref, canonical_unit)

                        controls_checked += 1
                        if entry["status"] == "failed":
                            failed_count += 1
                            findings.append(entry)
                        elif entry["status"] == "exempt":
                            exempt_count += 1
                            exemptions.append(entry)
                        else:
                            passed_count += 1
                        evaluated_controls.append(entry)

                    config_results.append({
                        "id": config["id"],
                        "locale": config["locale"],
                        "font_scale": config["font_scale"],
                        "width": config["width"],
                        "height": config["height"],
                        "settled": True,
                        "controls": evaluated_controls,
                    })
            except Exception:
                failure_reason = "adapter_error"
    finally:
        if acquired_handle is not None:
            try:
                closed = adapter.release_session(copy.deepcopy(acquired_handle))
                cleanup_status = "ok" if (type(closed) is bool and closed is True) else "failed"
            except Exception:
                cleanup_status = "failed"

    max_overflow = _clean_num(max((f["overflow"] for f in findings), default=0.0))

    if failure_reason is not None:
        outcome = "failed"
        reason: str | None = failure_reason
    elif failed_count > 0:
        outcome = "failed"
        reason = "clipping_detected"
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
        "unit": canonical_unit,
        "clipped": failed_count > 0,
        "overflow": max_overflow,
        "summary": {
            "configurations": len(configurations),
            "controls_checked": controls_checked,
            "passed": passed_count,
            "failed": failed_count,
            "exempt": exempt_count,
        },
        "configurations": config_results,
        "findings": findings,
        "exemptions": exemptions,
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


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    _check_no_symlink_ancestors(path)
    if path.is_symlink():
        raise ValueError("symlink output path rejected")
    if path.exists() and path.is_dir():
        raise ValueError("directory output path rejected")
    parent = path.parent
    if not parent.is_dir():
        raise ValueError("output parent directory does not exist")
    encoded = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".clipping-", suffix=".tmp", dir=str(parent))
    fd_open = True
    try:
        with os.fdopen(fd, "wb") as handle:
            fd_open = False
            os.fchmod(handle.fileno(), 0o600)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        if fd_open:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="clipping",
        description="Detect localization clipping offline with InMemoryClippingAdapter.",
    )
    parser.add_argument("--request", required=True, help="Schema=1 clipping JSON request file.")
    parser.add_argument("--out", help="Optional path to write the JSON report atomically (0600).")
    try:
        args = parser.parse_args(argv)
        payload = _load_json_file(Path(args.request))
        if not isinstance(payload, dict):
            raise ValueError("input must be a JSON object")
        _reject_secrets(payload, "request")
        _reject_unknown_keys(payload, _CLI_BUNDLE_KEYS, "request")
        raw_fixture = payload.get("fixture")
        fixture: dict[str, Any] = {}
        if raw_fixture is not None:
            fixture = _reject_unknown_keys(raw_fixture, _FIXTURE_KEYS, "fixture")
        request = {k: v for k, v in payload.items() if k != "fixture"}
        adapter = InMemoryClippingAdapter(
            measurements=fixture.get("measurements"),
            settled_on_pass2=fixture.get("settled_on_pass2", True),
            crop_refs=fixture.get("crop_refs"),
        )
        report = run(request, adapter, live=False)
        if args.out is not None:
            _write_json_atomic(Path(args.out), report)
    except (OSError, ValueError, TypeError, RecursionError):
        print(
            json.dumps(
                {
                    "schema": SCHEMA_VERSION,
                    "status": "failed",
                    "error": "invalid clipping request",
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
