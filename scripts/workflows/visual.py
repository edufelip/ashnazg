"""Inspect local PNG journeys. Capture cadence is not presentation timing."""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import re
import zlib

from scripts.experience.contracts import identifier, is_relative_path
from scripts.experience.divergence import _pixels, _png_rows
from scripts.suite_io import MIB, decode, read, sha
from scripts.workflows.output import write_json_new


def _require(condition):
    if not condition:
        raise ValueError("invalid visual evidence")


def _number(value):
    _require(value is None or type(value) in (int, float) and 0 <= value <= 10**13)
    return value


def _coordinates(value, size):
    _require(isinstance(value, list) and len(value) == size and
             all(type(v) is int and abs(v) <= 65536 for v in value))
    if size == 4:
        _require(min(value[2:]) > 0)
    return value


def _intersection(a, b):
    x, y, w, h = a
    i, j, u, v = b
    return max(0, min(x + w, i + u) - max(x, i)) * max(0, min(y + h, j + v) - max(y, j))


def _luminance(rgb):
    def linear(c):
        c /= 255
        return c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4
    return sum(linear(c) * weight for c, weight in zip(rgb, (.2126, .7152, .0722)))


def _changed(x, y):
    return abs(x[0] - y[0]) >= 24 or abs(x[1] - y[1]) >= 24 or abs(x[2] - y[2]) >= 24


def _difference(a, b):
    return sum(_changed(x, y) for x, y in zip(a, b)) / len(a)


def _read_frame(root, name, budget):
    if name is None:
        return None
    _require(is_relative_path(name) and len(name) <= 256 and
             re.fullmatch(r"(?:[a-zA-Z0-9_-][a-zA-Z0-9_.-]*/)*[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\.png", name))
    path = root / name
    _require(not any(p.is_symlink() for p in (path, *path.parents)))
    try:
        data = read(path, 16 * MIB)
    except FileNotFoundError:
        return None
    budget["bytes"] -= len(data)
    _require(budget["bytes"] >= 0)
    try:
        width, height, channels, raw = _png_rows(data)
    except (ValueError, zlib.error):
        return None
    # The divergence decoder validates CRCs but does not interpret tRNS.
    offset = 8
    while offset + 12 <= len(data):
        kind = data[offset + 4:offset + 8]
        if kind == b"IEND":
            if offset + 12 != len(data):
                return None
            break
        if kind in (b"tRNS", b"acTL"):
            return None
        offset += 12 + int.from_bytes(data[offset:offset + 4], "big")
    else:
        return None
    budget["pixels"] -= width * height
    _require(budget["pixels"] >= 0)
    # Keep just the current decoded frame for exact semantic samples.
    rows = list(_pixels(width, height, channels, raw))
    if any(row[3::4].count(255) != width for row in rows):
        return None
    step_x, step_y = math.ceil(width / 80), math.ceil(height / 80)
    grid = [row[x:x+3] for row in rows[step_y//2::step_y]
            for x in range(4 * (step_x//2), width * 4, step_x * 4)]
    return [width, height], sha(data), rows, grid


def _sample(rows, point):
    if point is None:
        return None
    x, y = _coordinates(point, 2)
    if 0 <= y < len(rows) and 0 <= 4*x < len(rows[y]):
        return list(rows[y][4*x:4*x+3])
    return None


def _location(row):
    return {key: row[key] for key in ("frame", "timestamp_ms", "action", "png")}


def _geometry(source, row, rows, previous, theme, findings, missing):
    width, height = row["dimensions"]
    viewport = [0, 0, width, height]
    keyboard = source.get("keyboard")
    if keyboard is not None:
        _coordinates(keyboard, 4)
        _require(_intersection(viewport, keyboard) > 0)
    if theme == "dark":
        surface = _sample(rows, source.get("surface"))
        if surface is None or (keyboard and _intersection(keyboard, [*source["surface"], 1, 1])):
            missing.add("dark_surface")
        else:
            row.update(surface=source["surface"], surface_rgb=surface)
            if _luminance(surface) > .5:
                findings.append(dict(_location(row), kind="dark_mode", surface_rgb=surface))
    controls = source.get("controls", [])
    _require(isinstance(controls, list) and len(controls) <= 64)
    if not controls:
        missing.add("controls")
    row.update(controls=[], keyboard=keyboard, keyboard_observed="keyboard" in source)
    seen = {}
    for control in controls:
        _require(isinstance(control, dict) and control.keys() <= {
            "id", "bounds", "clip", "role", "stable", "foreground", "background",
        })
        name = identifier(control.get("id"))
        _require(name not in seen and type(control.get("stable", True)) is bool)
        seen[name] = None
        if control.get("bounds") is None:
            missing.add("bounds")
            continue
        bounds = _coordinates(control["bounds"], 4)
        role = control.get("role")
        _require(role in (None, "text", "large_text", "icon"))
        item = dict(id=name, bounds=bounds, role=role)
        row["controls"].append(item)
        location = dict(_location(row), control=name, bounds=bounds)
        clip = _coordinates(control.get("clip", viewport), 4)
        if any(_intersection(bounds, rect) < bounds[2] * bounds[3] for rect in (viewport, clip)):
            findings.append(dict(location, kind="clipping", clip=clip))
        if keyboard and (area := _intersection(bounds, keyboard)):
            findings.append(dict(location, kind="keyboard_overlap", overlap_px2=area, keyboard=keyboard))
        seen[name] = bounds if control.get("stable", True) else None
        old = previous.get(name)
        if old and seen[name]:
            shift = max(abs(a - b) for a, b in zip(old, bounds))
            if shift >= max(8, .05 * min(width, height)):
                findings.append(dict(location, kind="layout_shift", previous_bounds=old, shift_px=shift))
        if role is None:
            missing.add("role")
            continue
        fg, bg = (_sample(rows, control.get(k)) for k in ("foreground", "background"))
        if (fg is None or bg is None or control["foreground"] == control["background"]
                or not _intersection(bounds, [*control["foreground"], 1, 1])
                or not _intersection(clip, [*control["foreground"], 1, 1])):
            missing.add("contrast_samples")
            continue
        if keyboard and any(_intersection(keyboard, [*control[point], 1, 1])
                            for point in ("foreground", "background")):
            missing.add("obscured_contrast_samples")
            continue
        low, high = sorted((_luminance(fg), _luminance(bg)))
        ratio = (high + .05) / (low + .05)
        minimum = 4.5 if role == "text" else 3
        item.update(foreground=control["foreground"], background=control["background"],
                    foreground_rgb=fg, background_rgb=bg, contrast_ratio=ratio, minimum=minimum)
        if ratio < minimum:
            findings.append(dict(location, kind="contrast", ratio=ratio, minimum=minimum))
    return seen


def _timing(frames):
    groups = defaultdict(list)
    for row in frames:
        groups[row["action"]].append(row)

    def summary(group):
        misses = [r["miss_ms"] for r in group if r["miss_ms"] is not None]
        count = sum(m > 0 for m in misses)
        return dict(frames=len(group), measured=len(misses), late=count if misses else None,
                    late_rate=count / len(group) if misses and len(misses) == len(group) else None,
                    longest_miss_ms=max(misses, default=None))

    return dict(overall=summary(frames), actions={k: summary(v) for k, v in groups.items()})


def _sequence(sources, root, report, budget, *, baseline=False):
    _require(isinstance(sources, list) and len(sources) <= 512)
    rows, grids, missing = [], [], set()
    findings, cadence = report["findings"], report["cadence_ms"]
    if len(sources) < 3:
        missing.add("short_sequence")
    previous = {}
    last_time = None
    for index, source in enumerate(sources):
        _require(isinstance(source, dict) and source.keys() <= {
            "png", "action", "timestamp_ms", "deadline_ms", "surface", "keyboard", "controls",
        })
        time = _number(source.get("timestamp_ms"))
        if time is None:
            missing.add("timestamp")
        else:
            _require(last_time is None or time > last_time)
            last_time = time
        action = identifier(source.get("action", "journey"))
        row = dict(frame=index, timestamp_ms=time, png=source.get("png"), action=action)
        prior = rows[-1] if rows else None
        if prior and time is not None and prior["timestamp_ms"] is not None:
            delta = time - prior["timestamp_ms"]
            row["interval_ms"] = delta
            if cadence and delta > 1.5 * cadence:
                row["gap"] = True
                missing.add("sample_gap")
                report["gaps"].append(dict(_location(row), baseline=baseline, duration_ms=delta))
        if not baseline:
            deadline = _number(source.get("deadline_ms"))
            miss = None
            if report["clock"] == "presentation" and time is not None and deadline is not None:
                miss = max(0, time - deadline)
                if miss:
                    findings.append(dict(_location(row), kind="jank", miss_ms=miss, deadline_ms=deadline))
            else:
                missing.add("presentation_timing")
            row.update(deadline_ms=deadline, miss_ms=miss)
        rows.append(row)
        decoded = _read_frame(root, row["png"], budget)
        if decoded is None:
            row["sha256"] = None
            missing.add("unavailable_png")
            grids.append(None)
            previous = {}
            continue
        dimensions, digest, pixels, grid = decoded
        if dimensions != report.setdefault("dimensions", dimensions):
            missing.add("viewport_mismatch")
            grids.append(None)
            row.update(dimensions=dimensions, sha256=digest)
            previous = {}
            continue
        row.update(dimensions=dimensions, sha256=digest)
        if grids and grids[-1] is not None:
            row["changed_fraction"] = _difference(grids[-1], grid)
        grids.append(grid)
        if baseline:
            continue
        if all(max(channel) - min(channel) <= 5 for channel in zip(*grid)):
            findings.append(dict(_location(row), kind="blank"))
        if prior and prior["action"] != action:
            previous = {}
        previous = _geometry(source, row, pixels, previous, report["theme"], findings, missing)
    return rows, grids, missing


def _transients(report, grids, expect_motion):
    rows = report["frames"]
    start = 0
    for i, row in enumerate(rows):
        duplicate = row.get("changed_fraction") == 0
        if duplicate:
            row["duplicate"] = True
        if (not duplicate or row["action"] != rows[i-1]["action"] or row.get("gap")
                or "interval_ms" not in row or not report["cadence_ms"]):
            start = i
        elif expect_motion:
            held = row["timestamp_ms"] - rows[start]["timestamp_ms"]
            # Only one finding, at the first observed crossing of the threshold.
            if held >= 50 > held - row["interval_ms"]:
                report["findings"].append(dict(_location(row), kind="stutter", first_frame=start,
                                               duration_ms=held))
        if not (0 < i < len(rows) - 1 and row.get("changed_fraction", 0) >= .15
                and rows[i+1].get("changed_fraction", 0) >= .15):
            continue
        # Match returning pixels locally so a moving keyboard elsewhere on
        # the screen cannot hide a stale card or a disappearing toolbar.
        returned = sum(not _changed(a, c) and _changed(a, b) and _changed(b, c)
                       for a, b, c in zip(*grids[i-1:i+2])) / len(grids[i])
        duration = rows[i+1].get("interval_ms")
        if returned >= .15 and duration is not None and duration <= 100:
            report["findings"].append(dict(_location(row), kind="flash", duration_ms=duration,
                                           returned_fraction=returned))


def _motion(report, grids, reference, missing):
    """Compare time spent between endpoints, allowing unequal sequence lengths."""
    if (missing or not reference or _difference(reference[0], grids[0]) > .03
            or _difference(reference[-1], grids[-1]) > .03
            or {r["action"] for r in report["frames"] + report["baseline"]} !=
            {report["frames"][0]["action"]}):
        return None

    def exposure(rows, sequence):
        return [min(_difference(grid, sequence[0]), _difference(grid, sequence[-1]))
                * rows[i + 1]["interval_ms"] for i, grid in enumerate(sequence[:-1])]
    normal = sum(exposure(report["baseline"], reference))
    reduced = exposure(report["frames"], grids)
    if normal < 1:
        return None
    metrics = dict(normal_px_fraction_ms=normal, reduced_px_fraction_ms=sum(reduced))
    if sum(reduced) > normal * .5:
        peak = reduced.index(max(reduced))
        report["findings"].append(dict(_location(report["frames"][peak]), kind="reduced_motion", **metrics))
    return metrics


def analyze(path: Path) -> dict:
    path = Path(path)
    _require(not any(p.is_symlink() for p in (path, *path.parents)))
    data = read(path, 4 * MIB)
    request = decode(data)
    _require(isinstance(request, dict) and type(request.get("schema")) is int and request["schema"] == 1)
    _require(request.keys() <= {
        "schema", "clock", "theme", "motion", "cadence_ms", "expect_motion", "frames", "baseline",
    })
    clock, theme, motion = (request.get(k) for k in ("clock", "theme", "motion"))
    cadence = _number(request.get("cadence_ms"))
    expect_motion = request.get("expect_motion", False)
    _require(clock in (None, "capture", "presentation") and theme in (None, "light", "dark", "high_contrast")
             and motion in (None, "normal", "reduced") and type(expect_motion) is bool
             and (cadence is None or cadence > 0))
    report = dict(schema=1, input_sha256=sha(data), clock=clock, theme=theme, motion=motion,
                  cadence_ms=cadence, expect_motion=expect_motion, findings=[], gaps=[])
    budget = dict(bytes=256 * MIB, pixels=256_000_000)
    rows, grids, missing = _sequence(request.get("frames", []), path.parent, report, budget)
    report.update(frames=rows, timing=_timing(rows))
    _transients(report, grids, expect_motion)
    if cadence is None:
        missing.add("cadence")
    if theme is None:
        missing.add("theme")
    if motion == "reduced" or "baseline" in request:
        base, reference, limits = _sequence(request.get("baseline", []), path.parent,
                                            report, budget, baseline=True)
        report["baseline"] = base
        missing.update("baseline_" + k for k in limits)
        unreliable = limits or missing.intersection({
            "short_sequence", "unavailable_png", "timestamp", "sample_gap", "cadence", "viewport_mismatch",
        })
        if motion != "reduced" or not (metrics := _motion(report, grids, reference, unreliable)):
            missing.add("motion_comparison")
        else:
            report["motion_comparison"] = metrics
    skipped = []
    keyboards = ["keyboard" in frame for frame in request.get("frames", [])]
    if not any(keyboards):
        skipped.append("keyboard_overlap")
    elif not all(keyboards):
        missing.add("keyboard_state")
    if not expect_motion:
        skipped.append("stutter")
    if theme and theme != "dark":
        skipped.append("dark_mode")
    if motion != "reduced" and "baseline" not in request:
        skipped.append("reduced_motion")
    report["not_requested"] = skipped
    report["findings"].sort(key=lambda hit: hit["frame"])
    report["missing"] = sorted(missing)
    report["status"] = "failed" if report["findings"] else "inconclusive" if missing else "passed"
    return report


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="ashnazg workflow visual", description=__doc__)
    parser.add_argument("--input", "--request", type=Path, required=True, help="local journey JSON")
    parser.add_argument("--output", type=Path, help="new private report file (default stdout)")
    try:
        args = parser.parse_args(argv[1:])
        report = analyze(args.input)
        if args.output:
            path = args.output.expanduser()
            _require(not any(p.is_symlink() for p in path.parents))
            write_json_new(path, report)
        else:
            print(json.dumps(report, sort_keys=True, indent=2))
        return {"passed": 0, "failed": 1, "inconclusive": 2}[report["status"]]
    except SystemExit as exc:
        return exc.code
    except (OSError, ValueError) as exc:
        print(json.dumps(dict(schema=1, status="blocked", reason=type(exc).__name__)))
        return 2
