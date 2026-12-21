"""Compare a passing Native tap and a seeded assertion failure on the same app.

Both labels describe fixture expectation branches, not Git revisions. Only the
counter button crop is retained, in the explicit private output directory.
"""
import argparse
import base64
import json
from pathlib import Path
import re
import tempfile
import time
import zlib

from .agent_session_benchmark import COUNTER
from .android_control_probe import check_current, require
from .benchmark import assert_fixture_count, mcp_snapshot_payload
from .experience.divergence import diff_bundles
from .experience.grid import load_runner_grid
from .suite_android import AndroidWorker
from .suite_evidence import verify
from .suite_io import MIB, decode, encode, persist, read, sha
from .suite_plan import freeze
from .suite_runner import run_suite


def increment_flow(expected):
    target = {"testId": COUNTER}
    return {"schema": 1, "case_id": "fixture.increment", "requires": ["ui.tree", "ui.tap"],
            "steps": [{"op": "assert_text", "id": "count-0", "target": target, "equals": "Count: 0"},
                      {"op": "tap", "id": "increment", "target": target},
                      {"op": "assert_text", "id": "count-1", "target": target,
                       "equals": f"Count: {expected}", "timeout_ms": 1200}]}


def counter_png(data):
    """Discard Android encoder metadata, keeping all original IDAT bytes."""
    require(data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) <= 8 * MIB, "expected bounded PNG")
    raw = bytearray(data[:8])
    offset = 8
    while offset < len(data):
        end = offset + 12 + int.from_bytes(data[offset:offset+4], "big")
        kind = data[offset+4:offset+8]
        require(end <= len(data) and zlib.crc32(data[offset+4:end-4]) ==
                int.from_bytes(data[end-4:end], "big"), "invalid PNG chunk")
        if kind not in (b"sBIT", b"pHYs", b"sRGB", b"gAMA", b"cHRM", b"iCCP"):
            raw.extend(data[offset:end])
        offset = end
    return bytes(raw)


class CounterWorker(AndroidWorker):
    def perform(self, case, cancelled):
        status, assertions = super().perform(case, cancelled)
        if status not in ("passed", "failed") or cancelled.is_set():
            return status, assertions
        # The semantic value changes before the native pressed-state ripple
        # settles. Require independent matching crops without repeating input.
        previous = None
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and not cancelled.wait(0.25):
            image, meta = self._capture_counter()
            if previous == image:
                break
            previous = image
        else:
            raise RuntimeError("counter did not settle")
        record = self.flight.attach("frames/count-1.png", image, kind="frame", retain=True)
        require(record["dimensions"] == [meta["width"], meta["height"]], "wrong crop dimensions")
        self.flight.event("frame", {"id": "count-1", "seq": meta["frameId"],
                                    "width": meta["width"], "height": meta["height"],
                                    "observed_ns": time.monotonic_ns(), "sha256": sha(image)})
        return status, assertions

    def _capture_counter(self):
        before = self._snapshot()
        assert_fixture_count(before, 1, "branch comparison")
        check_current(self)
        result = self.mcp.call_tool("ui_screenshot", {
            "format": "png", "crop": {"target": {"testId": COUNTER}, "paddingPx": 0}})
        meta = mcp_snapshot_payload(result)
        image, = [base64.b64decode(item["data"], validate=True) for item in result["content"]
                  if item.get("type") == "image" and item.get("mimeType") == "image/png"]
        after = self._snapshot()
        assert_fixture_count(after, 1, "branch comparison after frame")
        left, top, right, bottom = meta["cropRect"]
        require(before["snapshotId"] < meta["snapshotId"] < after["snapshotId"]
                and meta["frameId"] > 0 and meta["width"] == right - left
                and meta["height"] == bottom - top, "unexpected counter frame")
        for snapshot in (before, after):
            node, = [n for n in snapshot["nodes"] if n.get("testId") == COUNTER]
            require(node["rect"] == meta["cropRect"], "counter bounds changed")
        return counter_png(image), meta


def inspect_trial(root, identity, label, expected_status):
    verdict = verify(root, **identity)
    require(verdict["status"] == expected_status and verdict["expected"] == 1,
            "unexpected fixture branch verdict")
    assignment = decode(read(root / "0.assigned"))
    grid = load_runner_grid(root)
    row, = grid["workers"]
    require(not grid["issues"] and grid["state"] == "complete" and row["branch"] == label
            and row["owner_id"] == assignment["owner_id"] and row["worker_id"] == assignment["worker_id"]
            and row["status"] == expected_status and row["frame_id"] == "count-1",
            "grid did not resolve the verified owner and frame")
    if expected_status == "failed":
        require(row["step_id"] == "count-1", "missing failed step")
    receipt = decode(read(root / "recordings/0/receipt.json"))
    frame, = receipt["attachments"]
    path = "recordings/0/frames/count-1.png"
    require(frame["retained"] is True and frame["path"] == "frames/count-1.png"
            and sha(read(root / path, 8 * MIB)) == frame["sha256"], "unmatched crop")
    return dict(identity, branch=label, status=expected_status, owner_matches=True,
                worker=row["worker_id"], step=row["step_id"], frame=row["frame_id"],
                sha256=frame["sha256"], dimensions=frame["dimensions"])


def run(args):
    require(re.fullmatch(r"emulator-[1-9][0-9]{3,4}", args.disposable_serial), "emulator required")
    output = args.output
    output.mkdir(mode=0o700, exist_ok=False)
    pins = {key: sha(read(getattr(args, key), 128 * MIB)) for key in ("agent", "fixture", "binary")}
    inputs = dict(api=35, abi="x86_64", mode="relaunch", backend="adb",
                  profile="android-35-x86_64", cleanup_protocol="adb-v1",
                  agent=pins["agent"], fixture=pins["fixture"])
    rows = []
    with tempfile.TemporaryDirectory() as temporary:
        tmp = Path(temporary)
        apks = []
        for key in ("agent", "fixture"):
            data = read(getattr(args, key), 128 * MIB)
            require(sha(data) == pins[key], "changed APK")
            apks.append(tmp / (key + ".apk"))
            persist(apks[-1], data)
        for label, expected, verdict in (("baseline", 1, "passed"), ("wrong-count", 2, "failed")):
            suite = tmp / label
            suite.mkdir(mode=0o700)
            persist(suite / "increment.json", encode(increment_flow(expected)))
            plan = freeze(suite, 1, "split", platform="android", inputs=inputs)
            plan["branch"] = label
            target = output / label
            worker = CounterWorker(str(args.binary.resolve()), args.disposable_serial, apks, inputs)
            result = run_suite(plan, target, [worker])
            identity = {key: result[key] for key in ("run_id", "manifest_sha256")}
            rows.append(inspect_trial(target, identity, label, verdict))
    diff = diff_bundles(output / "baseline", output / "wrong-count", include_frames=True)
    delta = diff["first_divergence"]
    require(delta["key"] == ["fixture.increment", 0, "count-1"] and delta["kind"] == "status",
            "wrong first divergence")
    pixels, = diff["frame_diff"]["frames"]
    require(pixels["path"] == "recordings/0/frames/count-1.png" and pixels["status"] == "same",
            "fixture state differed between the two expectation branches")
    require(sha(read(args.binary, 128 * MIB)) == pins["binary"], "host changed")
    return {"schema": 1, "scope": "Native fixture expectation branches on Android API 35 x86_64",
            "sha256": pins, "trials": rows, "first_divergence": delta["key"],
            "frame_comparison": pixels, "observed_count": 1, "expected_counts": [1, 2]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable-serial", required=True)
    for key in ("agent", "fixture", "binary", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    report = run(args)
    persist(args.output / "report.json", (json.dumps(report, indent=2, sort_keys=True) + "\n").encode())


if __name__ == "__main__":
    main()
