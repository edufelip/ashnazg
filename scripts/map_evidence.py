"""Bounded, dependency-free evidence classifier for Mapbox movement."""

from __future__ import annotations

import struct
import math
from urllib.parse import urlparse
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_PNG_BYTES = 8 * 1024 * 1024
MAX_DIMENSION = 4096
MAX_PIXELS = 16_000_000
DELTA = 12


@dataclass(frozen=True)
class Image:
    width: int
    height: int
    rgb: bytes


def _bytes(source: Path | bytes | bytearray | memoryview | str) -> bytes:
    if isinstance(source, (bytes, bytearray, memoryview)):
        data = bytes(source)
    else:
        path = Path(source)
        if path.is_symlink() or not path.is_file():
            raise ValueError("screenshot path is not a regular file")
        data = path.read_bytes()
    if len(data) > MAX_PNG_BYTES:
        raise ValueError("screenshot exceeds byte limit")
    return data


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _decode(source: Path | bytes | bytearray | memoryview | str) -> Image:
    data = _bytes(source)
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("invalid PNG signature")
    offset = len(PNG_SIGNATURE)
    width = height = bit_depth = color_type = interlace = None
    compressed = bytearray()
    seen_iend = False
    while offset + 12 <= len(data):
        length = struct.unpack_from(">I", data, offset)[0]
        offset += 4
        if length > MAX_PNG_BYTES or offset + length + 8 > len(data):
            raise ValueError("invalid PNG chunk length")
        kind = data[offset : offset + 4]
        offset += 4
        body = data[offset : offset + length]
        offset += length
        expected_crc = struct.unpack_from(">I", data, offset)[0]
        offset += 4
        if zlib.crc32(kind + body) & 0xFFFFFFFF != expected_crc:
            raise ValueError("PNG chunk checksum mismatch")
        if kind == b"IHDR":
            if width is not None or length != 13:
                raise ValueError("invalid PNG header")
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", body)
            if not (0 < width <= MAX_DIMENSION and 0 < height <= MAX_DIMENSION and width * height <= MAX_PIXELS):
                raise ValueError("PNG dimensions exceed limits")
            if bit_depth != 8 or color_type not in {0, 2, 4, 6} or interlace != 0:
                raise ValueError("unsupported PNG encoding")
        elif kind == b"IDAT":
            compressed.extend(body)
        elif kind == b"IEND":
            seen_iend = True
            break
    if width is None or not seen_iend or not compressed:
        raise ValueError("PNG is incomplete")
    try:
        raw = zlib.decompress(bytes(compressed))
    except zlib.error as exc:
        raise ValueError("PNG image data is malformed") from exc
    channels = {0: 1, 2: 3, 4: 2, 6: 4}[color_type]
    row_bytes = width * channels
    expected = height * (row_bytes + 1)
    if len(raw) != expected:
        raise ValueError("PNG row data length is invalid")
    rows: list[bytes] = []
    cursor = 0
    previous = bytearray(row_bytes)
    for _ in range(height):
        filter_type = raw[cursor]
        cursor += 1
        encoded = raw[cursor : cursor + row_bytes]
        cursor += row_bytes
        row = bytearray(row_bytes)
        for index, value in enumerate(encoded):
            left = row[index - channels] if index >= channels else 0
            up = previous[index]
            upper_left = previous[index - channels] if index >= channels else 0
            if filter_type == 0:
                result = value
            elif filter_type == 1:
                result = value + left
            elif filter_type == 2:
                result = value + up
            elif filter_type == 3:
                result = value + ((left + up) // 2)
            elif filter_type == 4:
                result = value + _paeth(left, up, upper_left)
            else:
                raise ValueError("unsupported PNG filter")
            row[index] = result & 0xFF
        rows.append(bytes(row))
        previous = row

    rgb = bytearray(width * height * 3)
    cursor = 0
    for row in rows:
        for x in range(width):
            if color_type == 0:
                channel = row[x]
                pixel = (channel, channel, channel)
            elif color_type == 2:
                start = x * 3
                pixel = tuple(row[start : start + 3])
            elif color_type == 4:
                channel = row[x * 2]
                pixel = (channel, channel, channel)
            else:
                start = x * 4
                pixel = tuple(row[start : start + 3])
            rgb[cursor : cursor + 3] = bytes(pixel)
            cursor += 3
    return Image(width, height, bytes(rgb))


def valid_png(source: Path | bytes | bytearray | memoryview | str) -> bool:
    try:
        _decode(source)
    except (OSError, TypeError, ValueError, zlib.error):
        return False
    return True


def crop(source: Image | Path | bytes | bytearray | memoryview | str, viewport: Mapping[str, Any] | tuple[int, int, int, int]) -> Image:
    image = source if isinstance(source, Image) else _decode(source)
    if isinstance(viewport, Mapping):
        values = [viewport.get(key) for key in ("x", "y", "width", "height")]
    else:
        values = list(viewport) if isinstance(viewport, (tuple, list)) else []
    if len(values) != 4 or any(isinstance(item, bool) or not isinstance(item, int) for item in values):
        raise ValueError("viewport must contain integer x, y, width and height")
    x, y, width, height = values
    if width < 32 or height < 32 or x < 0 or y < 0 or x + width > image.width or y + height > image.height:
        raise ValueError("viewport must be at least 32x32 and fit inside the screenshot")
    pixels = bytearray(width * height * 3)
    destination = 0
    for row in range(y, y + height):
        start = (row * image.width + x) * 3
        end = start + width * 3
        pixels[destination : destination + width * 3] = image.rgb[start:end]
        destination += width * 3
    return Image(width, height, bytes(pixels))


def changed_ratio(before: Image | Path | bytes | bytearray | memoryview | str, after: Image | Path | bytes | bytearray | memoryview | str) -> float:
    first = before if isinstance(before, Image) else _decode(before)
    second = after if isinstance(after, Image) else _decode(after)
    if (first.width, first.height) != (second.width, second.height):
        raise ValueError("screenshots have different dimensions")
    changed = 0
    for index in range(0, len(first.rgb), 3):
        if max(abs(first.rgb[index + channel] - second.rgb[index + channel]) for channel in range(3)) >= DELTA:
            changed += 1
    return changed / (first.width * first.height)


def texture_score(source: Image | Path | bytes | bytearray | memoryview | str) -> float:
    image = source if isinstance(source, Image) else _decode(source)
    count = image.width * image.height
    edges = 0
    for y in range(image.height):
        for x in range(image.width):
            index = (y * image.width + x) * 3
            if x + 1 < image.width:
                right = index + 3
                if max(abs(image.rgb[index + channel] - image.rgb[right + channel]) for channel in range(3)) >= DELTA:
                    edges += 1
            if y + 1 < image.height:
                down = index + image.width * 3
                if max(abs(image.rgb[index + channel] - image.rgb[down + channel]) for channel in range(3)) >= DELTA:
                    edges += 1
    return edges / (2 * count)


def _native_evidence(value: Any) -> bool:
    """Require the two concrete inspector markers in a structured receipt.

    A boolean from a caller is deliberately not accepted.  That value can say
    that a native view was expected without proving that the inspector saw the
    view actually mounted in this run.
    """

    required = ("RNMBXMapViewComponentView #home-map-view", "MapboxMaps.MapView")
    if not isinstance(value, Mapping):
        return False
    values: list[str] = []
    for key in ("markers", "inspector_markers", "inspector_path", "path", "nodes"):
        candidate = value.get(key)
        if isinstance(candidate, str):
            values.append(candidate)
        elif isinstance(candidate, (list, tuple, set)):
            values.extend(item for item in candidate if isinstance(item, str))
        elif isinstance(candidate, Mapping):
            values.extend(str(item) for item in candidate.keys() if isinstance(item, str))
            values.extend(str(item) for item in candidate.values() if isinstance(item, str))
    return all(marker in "\n".join(values) for marker in required)


def _network_evidence(receipts: Any) -> list[dict[str, Any]] | None:
    """Return sanitized actual HTTP-200 tile/style receipts.

    ``tile_200s`` is intentionally not used as evidence: it is a caller
    supplied count and cannot establish that a request was observed.  Every
    accepted row has an explicit actual flag and a bounded, query-free host
    and path (or an equivalent URL that can be reduced to those fields).
    """

    if not isinstance(receipts, (list, tuple)) or not receipts or len(receipts) > 128:
        return None
    output: list[dict[str, Any]] = []
    for receipt in receipts:
        if not isinstance(receipt, Mapping):
            return None
        kind = receipt.get("kind", receipt.get("resource"))
        if not isinstance(kind, str) or kind.lower() not in {"tile", "style"}:
            continue
        status = receipt.get("status")
        if isinstance(status, bool) or status != 200 or receipt.get("actual", True) is not True:
            continue
        if receipt.get("mocked") is True or receipt.get("pending") is True:
            continue
        source = receipt.get("source")
        if isinstance(source, str) and source.lower() in {"mock", "synthetic", "fixture", "pending"}:
            continue
        host = receipt.get("host")
        path = receipt.get("path")
        if host is None or path is None:
            url = receipt.get("url")
            if not isinstance(url, str) or len(url) > 1024:
                continue
            parsed = urlparse(url)
            host, path = parsed.netloc, parsed.path
            if parsed.query or parsed.fragment or parsed.scheme not in {"http", "https"}:
                continue
        if (
            not isinstance(host, str)
            or not host
            or len(host) > 255
            or any(ord(char) < 0x21 or char in "/?#" for char in host)
            or not isinstance(path, str)
            or not path.startswith("/")
            or len(path) > 1024
            or any(ord(char) < 0x20 or char in "?#" for char in path)
        ):
            continue
        output.append({"kind": kind.lower(), "status": 200, "host": host, "path": path})
    return output or None


def _target_is_search_here(value: Any) -> bool:
    if isinstance(value, Mapping) and len(value) == 1:
        value = next(iter(value.values()))
    if not isinstance(value, str):
        return False
    compact = "".join(char for char in value.lower() if char.isalnum())
    return compact == "searchhere"


def _ordered_map_events(events: Any) -> dict[str, Any] | None:
    """Validate the observed Search Here movement sequence in input order."""

    if not isinstance(events, (list, tuple)) or not events or len(events) > 128:
        return None
    normalized: list[tuple[str, str | None, str | None]] = []
    assertion_ids: list[str] = []
    for index, item in enumerate(events):
        if not isinstance(item, Mapping):
            return None
        action = item.get("event", item.get("action", item.get("op")))
        if not isinstance(action, str) or len(action) > 64:
            return None
        action = action.lower().strip().replace("-", "_")
        target = item.get("target", item.get("selector", item.get("id")))
        if target is not None and not isinstance(target, (str, Mapping)):
            return None
        assertion_id = item.get("assertion_id", item.get("assertion"))
        if assertion_id is not None:
            if not isinstance(assertion_id, str) or not assertion_id or len(assertion_id) > 128:
                return None
            assertion_ids.append(assertion_id)
        normalized.append((action, target, assertion_id if isinstance(assertion_id, str) else None))

    absent_before = next(
        (index for index, (action, target, _) in enumerate(normalized)
         if action in {"assert_absent", "absent", "assert_not_visible"} and _target_is_search_here(target)),
        None,
    )
    if absent_before is None:
        return None
    swipe = next((index for index, (action, _, _) in enumerate(normalized) if action in {"swipe", "drag"} and index > absent_before), None)
    if swipe is None:
        return None
    visible = next(
        (index for index, (action, target, _) in enumerate(normalized)
         if action in {"assert_visible", "visible"} and _target_is_search_here(target) and index > swipe),
        None,
    )
    if visible is None:
        return None
    tap = next(
        (index for index, (action, target, _) in enumerate(normalized)
         if action in {"tap", "press"} and _target_is_search_here(target) and index > visible),
        None,
    )
    if tap is None:
        return None
    absent_after = next(
        (index for index, (action, target, _) in enumerate(normalized)
         if action in {"assert_absent", "absent", "assert_not_visible"} and _target_is_search_here(target) and index > tap),
        None,
    )
    if absent_after is None:
        return None
    return {
        "swipe_count": sum(1 for action, _, _ in normalized if action in {"swipe", "drag"}),
        "assertion_ids": assertion_ids,
    }


def _safe_metrics(metrics: Any) -> dict[str, Any]:
    if not isinstance(metrics, Mapping):
        return {}
    output: dict[str, Any] = {}
    for key, value in metrics.items():
        if not isinstance(key, str) or len(key) > 64:
            continue
        if isinstance(value, (bool, int)) or (isinstance(value, float) and math.isfinite(value)):
            output[key] = value
    return output


def classify_map(
    before: Path | bytes | bytearray | memoryview | str,
    after: Path | bytes | bytearray | memoryview | str,
    viewport: Mapping[str, Any] | tuple[int, int, int, int],
    *,
    native_map: Any,
    tile_200s: int,
    network_receipts: Any = None,
    events: Any = None,
    ordered_assertions: Any = None,
    search_here_before: bool,
    search_here_after: bool,
    metrics: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Classify map evidence as pass, fail, or inconclusive."""

    network = _network_evidence(network_receipts)
    sequence = _ordered_map_events(events if events is not None else ordered_assertions)
    if not _native_evidence(native_map) or network is None or sequence is None:
        return {"verdict": "inconclusive", "reason": "missing native or network evidence", "metrics": _safe_metrics(metrics)}
    if not isinstance(search_here_before, bool) or not isinstance(search_here_after, bool):
        return {"verdict": "inconclusive", "reason": "missing movement transition evidence", "metrics": _safe_metrics(metrics)}
    try:
        first = _decode(before)
        second = _decode(after)
        first_view = crop(first, viewport)
        second_view = crop(second, viewport)
        change = changed_ratio(first_view, second_view)
        texture = texture_score(second_view)
    except (OSError, TypeError, ValueError, zlib.error):
        return {"verdict": "fail", "reason": "invalid screenshot", "metrics": _safe_metrics(metrics)}
    if search_here_before or not search_here_after:
        return {"verdict": "fail", "reason": "map movement control did not transition", "metrics": _safe_metrics(metrics)}
    if change < 0.03 or texture < 0.01:
        return {
            "verdict": "fail",
            "reason": "blank or static map viewport",
            "change": change,
            "texture": texture,
            "tile_200s": len(network),
            "network_receipts": network,
            **sequence,
            "metrics": _safe_metrics(metrics),
        }
    return {
        "verdict": "pass",
        "change": change,
        "texture": texture,
        "tile_200s": len(network),
        "network_receipts": network,
        **sequence,
        "metrics": _safe_metrics(metrics),
    }

