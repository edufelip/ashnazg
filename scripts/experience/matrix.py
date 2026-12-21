"""Explicit deterministic UI profile expansion."""

from __future__ import annotations

import itertools
import math
import re
from typing import Any, Mapping


PROFILE_KEYS = ("locale", "font_scale", "theme", "viewport")


def _scale_text(value: int | float) -> str:
    return str(float(value)) if isinstance(value, int) else str(value)


def expand_profiles(matrix: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(matrix, Mapping) or set(matrix) != set(PROFILE_KEYS):
        raise ValueError("locale, font_scale, theme, and viewport are required")
    values = []
    for key in PROFILE_KEYS:
        sequence = matrix[key]
        if not isinstance(sequence, (list, tuple)) or not sequence:
            raise ValueError(f"{key} must be a non-empty list")
        values.append(sequence)
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for locale, scale, theme, viewport in itertools.product(*values):
        if (not isinstance(locale, str) or re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", locale) is None
                or not isinstance(theme, str) or re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", theme) is None):
            raise ValueError("profile values are invalid")
        if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(scale) or scale <= 0:
            raise ValueError("font_scale must be positive")
        if not isinstance(viewport, (list, tuple)) or len(viewport) != 2:
            raise ValueError("viewport must contain width and height")
        width, height = viewport
        if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
            raise ValueError("viewport must be positive integer dimensions")
        profile_id = f"{locale}-{_scale_text(scale)}-{theme}-{width}x{height}"
        if profile_id in seen:
            raise ValueError("matrix contains duplicate profile IDs")
        seen.add(profile_id)
        rows.append({"id": profile_id, "locale": locale, "font_scale": scale,
                     "theme": theme, "viewport": [width, height]})
    return rows

