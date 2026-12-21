"""Android Views acceptance for a strictly app-local UI profile matrix."""
import argparse
import base64
import io
import json
import re
import time
from pathlib import Path

from .agent_session_benchmark import PACKAGE
from .benchmark import mcp_snapshot_payload
from .android_control_probe import check_current, require
from .experience.matrix import expand_profiles
from .integration import find_node
from .suite_android import AndroidWorker
from .suite_io import MIB, decode, persist, read, sha

LABEL = {"en-US": "Continue", "pt-BR": "Continuar"}
TITLE = PACKAGE + ":id/fixture_title"
CONTROL = PACKAGE + ":id/profile_continue"


def profiles(viewport):
    return expand_profiles({"locale": list(LABEL), "font_scale": [1.0, 1.25],
                            "theme": ["light", "dark"], "viewport": [viewport]})


def observe(profile, snapshot, png):
    """Require app configuration readback, independent PNG bounds and a complete tree."""
    from PIL import Image
    require(snapshot.get("truncated") is False, "cannot infer an absent control from a partial tree")
    title = find_node(snapshot, test_id=TITLE)
    require(title["text"] == profile["id"], "applied profile does not match the request")
    width, height = profile["viewport"]
    with Image.open(io.BytesIO(png), formats=["PNG"]) as image:
        require(image.format == "PNG" and image.size == (width, height), "unmatched frame size")
        image.load()
        # An empty area of the profile fixture has a solid app-controlled background.
        expected = 24 if profile["theme"] == "dark" else 255
        require(image.convert("RGB").getpixel((width // 2, height * 3 // 4)) == (expected,) * 3,
                "theme or visible surface does not match the request")
    nodes = [n for n in snapshot["nodes"] if n.get("testId") == CONTROL]
    if not nodes:
        return "missing"
    require(len(nodes) == 1 and nodes[0].get("enabled") is True, "ambiguous or disabled control")
    require(nodes[0]["text"] == LABEL[profile["locale"]], "localization mismatch")
    left, top, right, bottom = nodes[0]["rect"]
    require(0 <= left < right <= width and 0 <= top < bottom <= height, "unusable control bounds")
    return "visible"


def screenshot(mcp, viewport):
    result = mcp.call_tool("ui_screenshot", {"format": "png", "somOverlay": False})
    metadata = mcp_snapshot_payload(result)
    require([metadata.get("width"), metadata.get("height")] == viewport and not metadata.get("marks"),
            "unexpected frame metadata")
    images = [entry for entry in result["content"] if entry.get("type") == "image"]
    require(len(images) == 1 and images[0].get("mimeType") == "image/png", "expected one PNG")
    return base64.b64decode(images[0]["data"], validate=True), metadata["snapshotId"]


def check_button_pixels(png, rect, missing):
    from PIL import Image
    with Image.open(io.BytesIO(png), formats=["PNG"]) as image:
        left, top, right, bottom = rect
        require(0 <= left < right <= image.width and 0 <= top < bottom <= image.height,
                "invalid button region")
        low, high = image.crop(tuple(rect)).convert("L").getextrema()
        # The seeded removal leaves the same rectangle uniformly empty.
        require(high == low if missing else high - low >= 64, "button region contradicts the tree")


def capture(worker, directory, profile, seed, baseline_rect=None):
    require(profile in profiles(profile["viewport"]), "unsupported profile")
    check_current(worker)
    worker.device.adb_cmd("shell", "am", "start", "-W", "-S", "-n", f"{PACKAGE}/.MainActivity",
                          "--es", "profileLocale", profile["locale"],
                          "--ef", "profileScale", str(profile["font_scale"]),
                          "--es", "profileTheme", profile["theme"],
                          "--ez", "profileMissing", str(seed).lower(), timeout=60)
    name = profile["id"] + ("-missing" if seed else "")
    # am start -W can finish before SurfaceFlinger has retired the splash screen.
    # Re-read only. Never relaunch the activity to repair an assertion.
    deadline = time.monotonic() + 12
    stable = None
    for sample in range(1, 26):
        check_current(worker)
        snapshot = mcp_snapshot_payload(worker.mcp.call_tool("ui_snapshot", {}))
        worker._check()
        png, capture_id = screenshot(worker.mcp, profile["viewport"])
        check_current(worker)
        after = mcp_snapshot_payload(worker.mcp.call_tool("ui_snapshot", {}))
        if time.monotonic() > deadline:
            raise RuntimeError("profile capture deadline exceeded")
        try:
            observed = observe(profile, snapshot, png)
            require(snapshot["snapshotId"] < capture_id < after["snapshotId"]
                    and observe(profile, after, png) == observed,
                    "inconsistent profile observations")
            rect = baseline_rect if seed else find_node(snapshot, test_id=CONTROL)["rect"]
            if not seed:
                require(rect == find_node(after, test_id=CONTROL)["rect"], "button position changed")
            check_button_pixels(png, rect, seed)
        except RuntimeError:
            stable = None
        else:
            if stable == observed:
                break
            stable = observed
        time.sleep(.1)
    else:
        raise RuntimeError("profile never produced two matching observations")
    persist(directory / (name + ".png"), png)
    return {"id": name, "seeded_missing": seed, "sample_count": sample,
            "frame": {"profile": profile, "sha256": sha(png), "file": name + ".png",
                      "dimensions": profile["viewport"], "button_rect": rect,
                      "snapshot_ids": [snapshot["snapshotId"], capture_id, after["snapshotId"]]},
            "assertion": {"id": "continue_visible", "profile": profile, "observed": observed,
                          "result": "passed" if observed == "visible" else "failed"}}


def verify(rows, viewport):
    matrix = profiles(viewport)
    expected = [(item, False) for item in matrix] + [(matrix[-1], True)]
    require(len(rows) == len(expected), "incomplete profile matrix")
    hashes = set()
    for row, (profile, seeded) in zip(rows, expected):
        assertion = row["assertion"]
        require(row["seeded_missing"] is seeded and row["frame"]["profile"] == profile
                and row["id"] == profile["id"] + ("-missing" if seeded else "")
                and assertion["profile"] == profile and assertion["id"] == "continue_visible",
                "mismatched profile evidence")
        require((assertion["observed"], assertion["result"]) ==
                (("missing", "failed") if seeded else ("visible", "passed")),
                "unexpected profile assertion")
        digest = row["frame"]["sha256"]
        require(re.fullmatch(r"[a-f0-9]{64}", digest) and digest not in hashes,
                "missing or reused profile frame")
        hashes.add(digest)


def verify_retained(directory, rows, viewport):
    from PIL import Image
    verify(rows, viewport)
    previous = 0
    for row in rows:
        name = row["id"]
        frame = row["frame"]
        require(row == decode(read(directory / (name + ".json"))),
                "persisted profile evidence changed")
        require(frame["file"] == name + ".png" and frame["dimensions"] == viewport,
                "frame identity mismatch")
        first, captured, last = frame["snapshot_ids"]
        require(previous < first < captured < last, "stale snapshot or unrelated screenshot")
        previous = last
        png = read(directory / frame["file"], 8 * MIB)
        require(sha(png) == frame["sha256"], "changed screenshot")
        with Image.open(io.BytesIO(png), formats=["PNG"]) as image:
            require(list(image.size) == viewport, "frame viewport mismatch")
            image.verify()
        if row["seeded_missing"]:
            require(frame["button_rect"] == rows[-2]["frame"]["button_rect"], "control region mismatch")
        check_button_pixels(png, frame["button_rect"], row["seeded_missing"])


def run(binary, serial, agent, fixture, output, viewport):
    from PIL import Image  # Require the pixel decoder before acquiring or installing.
    require(re.fullmatch(r"emulator-[0-9]+", serial), "explicit disposable emulator required")
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    worker = AndroidWorker(str(binary.resolve()), serial, [agent, fixture],
                           {"api": "35", "abi": "x86_64"})
    pins = {name: sha(path.read_bytes()) for name, path in
            (("agent", agent), ("fixture", fixture), ("binary", binary))}
    rows = []
    try:
        worker.acquire(0, {"locks": []})
        worker._start()
        matrix = profiles(viewport)
        for row, seed in [(p, False) for p in matrix] + [(matrix[-1], True)]:
            evidence = capture(worker, output, row, seed, rows[-1]["frame"]["button_rect"] if seed else None)
            persist(output / (evidence["id"] + ".json"), json.dumps(evidence).encode())
            rows.append(evidence)
        verify_retained(output, rows, viewport)
    finally:
        clean = worker.release()
    require(clean and worker.teardown["forward"] == "removed"
            and sorted(worker.teardown["stopped"]) == ["dev.ashnazg.agent", PACKAGE],
            "unverified teardown")
    require(all(sha(path.read_bytes()) == pins[name] for name, path in
                (("agent", agent), ("fixture", fixture), ("binary", binary))), "input changed")
    return {"schema": 1, "scope": "Native fixture configuration context", "api": 35,
            "abi": "x86_64", "sha256": pins, "rows": rows, "teardown": "clean"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=Path("target/release/ashnazg"))
    parser.add_argument("--disposable-serial", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--viewport", type=int, nargs=2, required=True)
    for name in ("agent", "fixture"):
        parser.add_argument("--" + name, type=Path,
                            default=Path(f"agent-android/{name}/build/outputs/apk/debug/{name}-debug.apk"))
    args = parser.parse_args()
    summary = run(args.binary, args.disposable_serial, args.agent, args.fixture,
                  args.output, args.viewport)
    persist(args.output / "report.json", (json.dumps(summary, indent=2, sort_keys=True) + "\n").encode())


if __name__ == "__main__":
    main()
