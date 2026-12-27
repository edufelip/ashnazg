"""Synchronized, non-scoring base/branch comparison reports."""

from __future__ import annotations

import html
import hashlib
import json
import re
import struct
import zlib
from itertools import accumulate
from operator import ne
from pathlib import Path
from typing import Any, Iterable, Iterator

from .contracts import is_relative_path


_STATUSES = {"passed", "failed", "blocked", "inconclusive", "unsupported",
             "canceled", "infrastructure_error", "failed_to_record"}
_SHA = set("0123456789abcdef")
_MAX_FRAME_BYTES = 16 * 1024 * 1024
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}\Z")


def _index(rows: Iterable[dict[str, Any]]) -> dict[tuple[str, int, str], dict[str, Any]]:
    indexed: dict[tuple[str, int, str], dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("divergence rows must be objects")
        case_id, replica, step_id = row.get("case_id"), row.get("replica"), row.get("step_id")
        if (not isinstance(case_id, str) or _ID.fullmatch(case_id) is None
                or type(replica) is not int or replica < 0
                or not isinstance(step_id, str) or _ID.fullmatch(step_id) is None):
            raise ValueError("divergence rows require case_id, zero-based replica, and step_id")
        key = (case_id, replica, step_id)
        if key in indexed:
            raise ValueError("duplicate divergence row")
        indexed[key] = row
    return indexed


def _frame(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    path = row.get("frame_path")
    if path is not None and not is_relative_path(path):
        raise ValueError("frame paths must be relative")
    digest = row.get("frame_sha256")
    if digest is not None and (not isinstance(digest, str) or len(digest) != 64 or set(digest) - _SHA):
        raise ValueError("frame sha256 must be lowercase hexadecimal")
    dimensions = row.get("frame_dimensions")
    if dimensions is not None and (not isinstance(dimensions, (list, tuple)) or len(dimensions) != 2
                                   or any(type(value) is not int or value <= 0 for value in dimensions)):
        raise ValueError("frame dimensions must be positive width and height")
    result = {"path": path, "sha256": digest, "dimensions": list(dimensions) if dimensions else None}
    return result


def _flow_hash(row: dict[str, Any] | None) -> str | None:
    if row is None:
        return None
    value = row.get("flow_sha256")
    if value is not None and (not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None):
        raise ValueError("flow sha256 must be lowercase hexadecimal")
    return value


def _elapsed(row: dict[str, Any] | None) -> int | None:
    if row is None:
        return None
    value = row.get("elapsed_ns")
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("elapsed_ns must be a nonnegative integer")
    return value


def _validate_status(row: dict[str, Any] | None) -> None:
    if row is None:
        return
    status = row.get("status")
    if status not in _STATUSES:
        raise ValueError("divergence status is not an evidence status")
    assertions = row.get("assertions")
    if assertions is not None:
        if not isinstance(assertions, list):
            raise ValueError("divergence assertions must be an array")
        for item in assertions:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) \
                    or _ID.fullmatch(item.get("id")) is None or item.get("status") not in _STATUSES:
                raise ValueError("divergence assertion status is invalid")


def _safe_assertions(row: dict[str, Any] | None) -> list[dict[str, str]] | None:
    if row is None or row.get("assertions") is None:
        return None
    return [{"id": item["id"], "status": item["status"]}
            for item in row["assertions"] if isinstance(item, dict)]


def _change_kind(a: dict[str, Any] | None, b: dict[str, Any] | None,
                 status: dict[str, Any], base_flow: str | None,
                 branch_flow: str | None, base_assertions: Any,
                 branch_assertions: Any, steps: dict[str, Any],
                 base_frame: Any, branch_frame: Any) -> str | None:
    """Classify the first meaningful evidence change without scoring it.

    Status, assertion and flow identity changes are behavioral evidence.  A
    frame hash change is retained as an observational change, but is considered
    only after those semantic differences so fresh-run rendering noise cannot
    hide a controlled assertion failure.
    """

    if a is None or b is None:
        return "missing"
    if status["base"] != status["branch"]:
        return "status"
    if base_flow != branch_flow and (base_flow is not None or branch_flow is not None):
        return "flow_identity"
    if base_assertions != branch_assertions:
        return "assertions"
    if steps["base"] != steps["branch"]:
        return "step"
    if base_frame != branch_frame:
        return "frame"
    return None


def build_report(base: Iterable[dict[str, Any]], branch: Iterable[dict[str, Any]]) -> dict[str, Any]:
    left, right = _index(base), _index(branch)
    rows = []
    for key in sorted(set(left) | set(right)):
        a, b = left.get(key), right.get(key)
        _validate_status(a)
        _validate_status(b)
        status = {"base": None if a is None else a.get("status"), "branch": None if b is None else b.get("status")}
        base_frame, branch_frame = _frame(a), _frame(b)
        base_flow, branch_flow = _flow_hash(a), _flow_hash(b)
        base_elapsed, branch_elapsed = _elapsed(a), _elapsed(b)
        base_assertions, branch_assertions = _safe_assertions(a), _safe_assertions(b)
        steps = {side: None if row is None else row.get("reached_step", row["step_id"])
                 for side, row in (("base", a), ("branch", b))}
        change_kind = _change_kind(a, b, status, base_flow, branch_flow,
                                   base_assertions, branch_assertions, steps,
                                   base_frame, branch_frame)
        if a is None or b is None:
            change = "missing"
        elif status["base"] != status["branch"]:
            change = "changed"
        elif ((base_flow is not None or branch_flow is not None)
              and base_flow != branch_flow):
            change = "changed"
        elif base_assertions != branch_assertions or steps["base"] != steps["branch"]:
            change = "changed"
        elif base_frame is None or branch_frame is None:
            change = "inconclusive"
        elif base_frame != branch_frame:
            change = "changed"
        else:
            change = "same"
        rows.append({"key": list(key), "status": status, "steps": steps, "change": change,
                     "change_kind": change_kind,
                     "frames": {"base": base_frame, "branch": branch_frame},
                     "flow_sha256": {"base": base_flow, "branch": branch_flow},
                     "assertions": {"base": base_assertions, "branch": branch_assertions},
                     "timing": {"base": base_elapsed, "branch": branch_elapsed}})
    semantic_kinds = {"missing", "status", "flow_identity", "assertions", "step"}
    first = next((row for row in rows if row.get("change_kind") in semantic_kinds), None)
    if first is None:
        first = next((row for row in rows if row.get("change_kind") is not None), None)
    first_divergence = None
    if first is not None:
        first_divergence = {"key": first["key"], "kind": first["change_kind"],
                            "status": first["status"],
                            "flow_sha256": first["flow_sha256"],
                            "assertions": first["assertions"],
                            "frames": first["frames"], "timing": first["timing"]}
    return {"schema": 1, "rows": rows, "first_divergence": first_divergence}


def _safe_bundle(root: str | Path) -> Path:
    path = Path(root)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("evidence bundle must be a regular directory")
    return path


def _read_limited(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError("frame must be a regular file")
    if path.stat().st_size > _MAX_FRAME_BYTES:
        raise ValueError("frame exceeds size limit")
    from scripts.suite_io import read
    return read(path, _MAX_FRAME_BYTES)


def _png_rows(data: bytes) -> tuple[int, int, int, bytes]:
    """Return bounded PNG dimensions, channels and validated, still filtered scanlines."""

    if not data.startswith(_PNG_SIGNATURE):
        raise ValueError("frame is not a PNG")
    offset, width, height, bit_depth, color_type = len(_PNG_SIGNATURE), None, None, None, None
    idat = bytearray()
    while offset + 12 <= len(data):
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        offset += 4
        if length > _MAX_FRAME_BYTES or offset + length + 8 > len(data):
            raise ValueError("malformed PNG chunk")
        kind = data[offset:offset + 4]
        chunk = data[offset + 4:offset + 4 + length]
        crc_start = offset + 4 + length
        expected_crc = struct.unpack(">I", data[crc_start:crc_start + 4])[0]
        if zlib.crc32(kind + chunk) & 0xffffffff != expected_crc:
            raise ValueError("PNG checksum is invalid")
        offset += length + 8
        if kind == b"IHDR":
            if length != 13:
                raise ValueError("malformed PNG header")
            width, height, bit_depth, color_type, compression, filtering, interlace = struct.unpack(">IIBBBBB", chunk)
            if (width < 1 or height < 1 or width > 4096 or height > 4096 or bit_depth != 8
                    or color_type not in (0, 2, 4, 6) or compression != 0 or filtering != 0 or interlace != 0):
                raise ValueError("unsupported PNG format")
        elif kind == b"IDAT":
            idat.extend(chunk)
        elif kind == b"IEND":
            break
    if width is None or height is None:
        raise ValueError("PNG has no header")
    channels = {0: 1, 2: 3, 4: 2, 6: 4}[color_type]
    expected = height * (width * channels + 1)
    if expected > 64 * 1024 * 1024:
        raise ValueError("PNG pixel data exceeds memory limit")
    decompressor = zlib.decompressobj()
    raw = decompressor.decompress(bytes(idat), expected + 1)
    if decompressor.unconsumed_tail or len(raw) != expected or not decompressor.eof:
        raise ValueError("PNG pixel data is malformed")
    if max(raw[::width * channels + 1]) > 4:
        raise ValueError("unsupported PNG filter")
    return width, height, channels, raw


def _pixels(width: int, height: int, channels: int, raw: bytes) -> Iterator[bytes]:
    """Undo the scanline filters and yield one RGBA row at a time."""

    size = width * channels
    low = int.from_bytes(b"\x7f" * size, "big")
    high = int.from_bytes(b"\x80" * size, "big")
    previous = bytes(size)
    for start in range(0, len(raw), size + 1):
        kind = raw[start]
        row = raw[start + 1:start + 1 + size]
        if kind == 2:  # Up: add every byte modulo 256 in one integer operation
            a, b = int.from_bytes(row, "big"), int.from_bytes(previous, "big")
            row = (((a & low) + (b & low)) ^ ((a ^ b) & high)).to_bytes(size, "big")
        elif kind:
            out = bytearray(size)
            for channel in range(channels):
                line = row[channel::channels]
                if kind == 1:  # Sub
                    out[channel::channels] = bytes([value & 255 for value in accumulate(line)])
                    continue
                left = corner = 0
                values = []
                for value, up in zip(line, previous[channel::channels]):
                    if kind == 3:  # Average
                        left = (value + (left + up) // 2) & 255
                    else:  # Paeth
                        pa, pb = abs(up - corner), abs(left - corner)
                        pc = abs(left + up - 2 * corner)
                        predictor = left if pa <= pb and pa <= pc else up if pb <= pc else corner
                        left = (value + predictor) & 255
                        corner = up
                    values.append(left)
                out[channel::channels] = bytes(values)
            row = bytes(out)
        previous = row
        if channels != 4:
            rgba = bytearray(b"\xff" * (width * 4))
            for channel in range(3):
                rgba[channel::4] = row[channel::3] if channels == 3 else row[::channels]
            if channels == 2:
                rgba[3::4] = row[1::2]
            row = bytes(rgba)
        yield row


def _pixel_diff(base: bytes, branch: bytes) -> dict[str, Any]:
    left, right = _png_rows(base), _png_rows(branch)
    width, height = left[:2]
    if left[:2] != right[:2]:
        return {"status": "changed", "dimensions": {"base": [width, height], "branch": list(right[:2])},
                "different_pixels": None, "ratio": None}
    different = 0
    # Both frames are fully validated above, so rows can be compared as they are decoded.
    for a, b in zip(_pixels(*left), _pixels(*right)):
        if a != b:
            different += sum(map(ne, memoryview(a).cast("I"), memoryview(b).cast("I")))
    return {"status": "same" if different == 0 else "changed",
            "dimensions": [width, height], "different_pixels": different,
            "ratio": different / (width * height)}


def _bundle_frames(root: Path) -> dict[str, bytes]:
    frames = root / "frames"
    if frames.is_symlink() or (frames.exists() and not frames.is_dir()):
        raise ValueError("frames directory must be regular")
    # A runner stores opt-in frames under recordings/<entry>/frames. A
    # top-level frames directory only exists in standalone comparison bundles.
    result = {}
    total = 0
    candidates = [frames]
    recordings = root / "recordings"
    if recordings.is_dir():
        candidates.extend(directory / "frames" for directory in recordings.iterdir()
                          if directory.is_dir() and not directory.is_symlink())
    for directory in candidates:
        if directory.is_symlink():
            raise ValueError("frames directory must be regular")
        for path in sorted(directory.rglob("*.png")):
            relative = path.relative_to(root).as_posix()
            if not is_relative_path(relative):
                raise ValueError("frame paths must be relative")
            raw = _read_limited(path)
            total += len(raw)
            if total > 64 * 1024 * 1024:
                raise ValueError("comparison frame budget exceeded")
            result[relative] = raw
    return result


def _bundle_rows(root: Path, *, include_frames: bool) -> list[dict[str, Any]]:
    recordings = root / "recordings"
    if not recordings.exists():
        return []
    if recordings.is_symlink() or not recordings.is_dir():
        raise ValueError("recordings directory must be regular")
    from scripts.suite_io import decode, read, sha
    flow_hashes: dict[str, str] = {}
    manifest_path = root / "manifest.json"
    if manifest_path.exists():
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise ValueError("runner manifest must be a regular file")
        manifest = decode(read(manifest_path, 32 * 1024 * 1024))
        cases = manifest.get("cases") if isinstance(manifest, dict) else None
        if isinstance(cases, dict):
            for name, case in cases.items():
                if not isinstance(name, str) or not isinstance(case, dict):
                    raise ValueError("runner manifest case identity is invalid")
                digest = case.get("flow_sha256")
                if digest is not None:
                    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
                        raise ValueError("runner flow hash is invalid")
                    flow_hashes[name] = digest
    rows = []
    for directory in sorted(recordings.iterdir(), key=lambda p: p.name):
        if directory.is_symlink() or not directory.is_dir() or not directory.name.isdigit():
            continue
        receipt_path = directory / "receipt.json"
        if not receipt_path.exists():
            continue
        receipt = decode(read(receipt_path, 8 * 1024 * 1024))
        if not isinstance(receipt, dict):
            raise ValueError("recording receipt must be an object")
        result = None
        result_path = root / f"{directory.name}.result"
        if result_path.exists():
            if result_path.is_symlink() or not result_path.is_file():
                raise ValueError("runner result must be a regular file")
            result = decode(read(result_path, 8 * 1024 * 1024))
            if not isinstance(result, dict):
                raise ValueError("runner result must be an object")
            for field in ("case_id", "replica", "status", "assertions"):
                if field in result and result.get(field) != receipt.get(field):
                    raise ValueError("runner result does not match recording receipt")
            recording = result.get("recording")
            if recording is not None:
                if not isinstance(recording, dict):
                    raise ValueError("runner recording hashes are invalid")
                for name in ("receipt.json", "events.jsonl", "manifest.json"):
                    path = directory / name
                    if recording.get(name) != sha(read(path, 8 * 1024 * 1024)):
                        raise ValueError(f"runner recording hash mismatch: {name}")
        assertions = receipt.get("assertions", [])
        step_id = result.get("failure_stage") if isinstance(result, dict) else None
        if step_id is not None and (not isinstance(step_id, str) or _ID.fullmatch(step_id) is None):
            step_id = None
        if isinstance(assertions, list):
            for assertion in assertions:
                if step_id is None and isinstance(assertion, dict) and assertion.get("status") != "passed":
                    step_id = assertion.get("id")
                    break
            if step_id is None and assertions:
                step_id = assertions[-1].get("id") if isinstance(assertions[-1], dict) else None
        row = {"case_id": receipt.get("case_id"), "replica": receipt.get("replica"),
               "step_id": step_id or "receipt", "status": receipt.get("status"),
               "assertions": assertions,
               "flow_sha256": flow_hashes.get(receipt.get("case_id"))}
        if isinstance(result, dict):
            row["status"] = result.get("status", row["status"])
            elapsed_ns = result.get("elapsed_ns")
            if elapsed_ns is not None:
                if type(elapsed_ns) is not int or elapsed_ns < 0:
                    raise ValueError("runner elapsed_ns is invalid")
                row["elapsed_ns"] = elapsed_ns
        events_path = directory / "events.jsonl"
        if events_path.exists():
            for line in read(events_path, 8 * 1024 * 1024).splitlines():
                event = decode(line)
                if isinstance(event, dict) and event.get("kind") == "frame":
                    payload = event.get("payload")
                    if isinstance(payload, dict) and isinstance(payload.get("id"), str):
                        if _ID.fullmatch(payload["id"]) is None:
                            raise ValueError("recording frame ID is invalid")
                        candidate = f"recordings/{directory.name}/frames/{payload['id']}.png"
                        digest = payload.get("sha256")
                        if digest is not None and (not isinstance(digest, str) or len(digest) != 64
                                                   or set(digest) - _SHA):
                            raise ValueError("recording frame hash is invalid")
                        dimensions = payload.get("dimensions")
                        if dimensions is None and "width" in payload and "height" in payload:
                            dimensions = [payload["width"], payload["height"]]
                        row.pop("frame_path", None)
                        row.update(frame_sha256=digest,
                                   frame_dimensions=dimensions if isinstance(dimensions, (list, tuple)) else None)
                        if include_frames:
                            frame_path = root / candidate
                            if frame_path.exists():
                                raw = _read_limited(frame_path)
                                actual_digest = hashlib.sha256(raw).hexdigest()
                                if digest is not None and actual_digest != digest:
                                    raise ValueError("recording frame hash does not match retained PNG")
                                row.update(frame_path=candidate, frame_sha256=actual_digest,
                                           frame_dimensions=list(_png_rows(raw)[:2]))
        if isinstance(receipt.get("attachments"), list):
            for attachment in receipt["attachments"]:
                if not isinstance(attachment, dict) or attachment.get("kind") != "frame":
                    continue
                digest = attachment.get("sha256")
                path = attachment.get("path")
                if digest is not None and (not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
                    raise ValueError("recording frame attachment hash is invalid")
                if path is not None and (not isinstance(path, str) or not is_relative_path(path)
                                         or not path.startswith("frames/") or not path.endswith(".png")):
                    raise ValueError("recording frame attachment path is invalid")
                candidate = None
                if attachment.get("retained") is True:
                    if path is None or digest is None:
                        raise ValueError("retained attachment needs a path and hash")
                    candidate = f"recordings/{directory.name}/{path}"
                    if include_frames and hashlib.sha256(_read_limited(root / candidate)).hexdigest() != digest:
                        raise ValueError("retained attachment hash mismatch")
                if row.get("frame_sha256") is None:
                    row.update(frame_sha256=digest, frame_dimensions=attachment.get("dimensions"),
                               frame_path=candidate)
        rows.append(row)
    return rows


def _align_steps(base: list[dict[str, Any]], branch: list[dict[str, Any]]) -> None:
    """Give both runs of one case replica the same key.

    A runner row is named after the step that run stopped at. The same case
    that passes in one bundle and fails in the other therefore has two names,
    which would read as two missing rows instead of one changed result.
    """

    _index(base)
    _index(branch)
    runs = {(row["case_id"], row["replica"]): row for row in base}
    for row in branch:
        other = runs.get((row["case_id"], row["replica"]))
        if other is None or other["step_id"] == row["step_id"]:
            continue
        stopped = row if row["status"] != "passed" else other
        step_id = stopped["step_id"]
        for item in (row, other):
            item["reached_step"] = item["step_id"]
            item["step_id"] = step_id


def diff_bundles(base_root: str | Path, branch_root: str | Path, *, include_frames: bool = False) -> dict[str, Any]:
    """Compare two runner bundles; raw frame reads happen only with opt-in."""

    if type(include_frames) is not bool:
        raise ValueError("include_frames must be boolean")
    base, branch = _safe_bundle(base_root), _safe_bundle(branch_root)
    base_rows = _bundle_rows(base, include_frames=include_frames)
    branch_rows = _bundle_rows(branch, include_frames=include_frames)
    _align_steps(base_rows, branch_rows)
    report = build_report(base_rows, branch_rows)
    frame_diff: dict[str, Any] = {"requested": include_frames, "status": "not_requested"}
    if include_frames:
        left, right = _bundle_frames(base), _bundle_frames(branch)
        entries = []
        for path in sorted(set(left) | set(right)):
            if path not in left or path not in right:
                entries.append({"path": path, "status": "missing", "different_pixels": None, "ratio": None})
                continue
            if hashlib.sha256(left[path]).digest() == hashlib.sha256(right[path]).digest():
                entries.append({"path": path, "status": "same", "different_pixels": 0, "ratio": 0.0})
            else:
                diff = _pixel_diff(left[path], right[path])
                entries.append({"path": path, **diff})
        frame_diff = {"requested": True, "status": "compared", "frames": entries,
                      "changed": sum(entry["status"] != "same" for entry in entries)}
    report["frame_diff"] = frame_diff
    report["comparison_kind"] = "evidence_bundle_diff"
    report["live_execution"] = "not_performed"
    return report


bundle_diff = diff_bundles
compare_bundles = diff_bundles


def render_html(report: dict[str, Any]) -> str:
    if report.get("schema") != 1 or not isinstance(report.get("rows"), list):
        raise ValueError("invalid divergence report")
    body: list[str] = []
    for row in report["rows"]:
        key = html.escape(" / ".join(map(str, row.get("key", []))))
        base_frame = row.get("frames", {}).get("base") or {}
        branch_frame = row.get("frames", {}).get("branch") or {}
        links = []
        for label, frame in (("base", base_frame), ("branch", branch_frame)):
            path = frame.get("path")
            if path is not None:
                if not is_relative_path(path):
                    raise ValueError("frame paths must be relative")
                links.append(f"{label}: <a href=\"{html.escape(path, quote=True)}\">frame</a>")
        assertions = html.escape(json.dumps(row.get("assertions"), sort_keys=True, separators=(",", ":")))
        timing = html.escape(json.dumps(row.get("timing"), sort_keys=True, separators=(",", ":")))
        body.append(f"<tr><td>{key}</td><td>{html.escape(str(row.get('change')))}</td>"
                    f"<td>{html.escape(json.dumps(row.get('status'), sort_keys=True))}</td>"
                    f"<td>{assertions}</td><td>{timing}</td><td>{' ; '.join(links)}</td></tr>")
    return "<table><thead><tr><th>key</th><th>change</th><th>status</th><th>assertions</th><th>timing</th><th>frames</th></tr></thead><tbody>" \
           + "".join(body) + "</tbody></table>"
