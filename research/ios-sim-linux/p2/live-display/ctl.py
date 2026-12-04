#!/usr/bin/env python3
"""CLI controller and screenshot tool for the SimFramebuffer live viewer."""
from __future__ import annotations

import argparse
import json
import os
import socket
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import viewer

# Absolute defaults so ctl.py works from any cwd (p2/live-display/ -> p2/run/).
RUN_DIR = Path(__file__).resolve().parent.parent / "run"
DEFAULT_SHM = str(RUN_DIR / "fb.shm")
DEFAULT_PIPE = str(RUN_DIR / "hid.pipe")
DEFAULT_INSPECTOR_PORT = int(os.environ.get("SIM_INSPECTOR_PORT", "8790"))


def fetch_tree(port: int, host: str = "127.0.0.1", timeout: float = 5.0) -> dict:
    """Ask SimInspector for the view tree: one connection, one JSON line back."""
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(b"tree\n")
        chunks = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
            if b"\n" in chunk:
                break
    line = b"".join(chunks).split(b"\n", 1)[0]
    try:
        payload = json.loads(line)
    except json.JSONDecodeError:
        raise RuntimeError(f"inspector returned non-JSON: {line[:200]!r}") from None
    if not isinstance(payload, dict):
        raise RuntimeError(f"inspector returned {type(payload).__name__}, expected an object")
    if payload.get("error"):
        raise RuntimeError(f"inspector error: {payload['error']}")
    return payload


def find_element(elements: list, *, element_id: str | None = None, text: str | None = None):
    """Exact `id` match, or case-insensitive substring of the visible strings.

    Several elements can match one label (a cell and its inner title); an
    interactive one wins so a tap lands on the thing that handles it.
    """
    if element_id is not None:
        return next((e for e in elements if e.get("id") == element_id), None)
    if text is None:
        return None
    needle = text.casefold()
    matches = [e for e in elements
               if any(needle in str(e.get(key, "")).casefold()
                      for key in ("label", "text", "placeholder", "id"))]
    for element in matches:
        if element.get("interactive"):
            return element
    return matches[0] if matches else None


def inspector_tree(port: int) -> dict:
    try:
        return fetch_tree(port)
    except OSError as exc:
        raise SystemExit(f"ctl.py: inspector 127.0.0.1:{port}: {exc}") from None


def request_touch(url: str, phase: str, x: float, y: float, timeout: float = 2.0):
    body = json.dumps({"phase": phase, "x": x, "y": y}, separators=(",", ":")).encode()
    req = Request(url.rstrip("/") + "/input/touch", data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=timeout) as response:
        if response.status not in (200, 202, 204):
            raise RuntimeError(f"viewer returned HTTP {response.status}")


def request_key(url: str, usage: int, down: bool, timeout: float = 2.0):
    body = json.dumps({"usage": usage, "down": down}, separators=(",", ":")).encode()
    req = Request(url.rstrip("/") + "/input/key", data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=timeout) as response:
        if response.status not in (200, 202, 204):
            raise RuntimeError(f"viewer returned HTTP {response.status}")


def request_text(url: str, text: str, timeout: float = 2.0):
    body = json.dumps({"text": text}, separators=(",", ":")).encode()
    req = Request(url.rstrip("/") + "/input/text", data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=timeout) as response:
        if response.status not in (200, 202, 204):
            raise RuntimeError(f"viewer returned HTTP {response.status}")


def send_touch(pipe: str, phase: str, x: float, y: float, base_url: str | None = None):
    command = {"phase": phase, "x": x, "y": y}
    # Prefer the viewer endpoint when it is running; its handler is the same
    # append-only transport used by browser input. Fall back to the command
    # file for headless/scripted use when no viewer is listening. The fallback never
    # creates hid.pipe: run-sim.sh owns it, so a stray call after teardown fails loudly.
    if base_url:
        try:
            request_touch(base_url, phase, x, y)
            return
        except HTTPError:
            raise
        except URLError:
            pass
    viewer.append_touch(pipe, command, create=False)


def send_key(pipe: str, usage: int, down: bool, base_url: str | None = None):
    if base_url:
        try:
            request_key(base_url, usage, down)
            return
        except HTTPError:
            raise
        except URLError:
            pass
    viewer.append_key(pipe, usage, down, create=False)


def send_text(pipe: str, text: str, base_url: str | None = None):
    if base_url:
        try:
            request_text(base_url, text)
            return
        except HTTPError:
            raise
        except URLError:
            pass
    viewer.append_text(pipe, text, create=False)


def key(pipe: str, usage: int, down: bool | None = None, base_url: str | None = None):
    if down is not None:
        send_key(pipe, usage, down, base_url)
        return
    send_key(pipe, usage, True, base_url)
    time.sleep(0.02)
    send_key(pipe, usage, False, base_url)


def text(pipe: str, string: str, base_url: str | None = None):
    send_text(pipe, string, base_url)


def tap(pipe: str, x: float, y: float, base_url: str | None = None):
    send_touch(pipe, "began", x, y, base_url)
    time.sleep(0.06)
    send_touch(pipe, "ended", x, y, base_url)


def swipe(pipe: str, x1: float, y1: float, x2: float, y2: float, milliseconds: int, base_url: str | None = None):
    if milliseconds < 1 or milliseconds > 60000:
        raise ValueError("swipe duration must be 1..60000 ms")
    send_touch(pipe, "began", x1, y1, base_url)
    steps = max(1, min(120, round(milliseconds / 16.67)))
    delay = milliseconds / 1000 / steps
    for i in range(1, steps + 1):
        t = i / steps
        send_touch(pipe, "moved", x1 + (x2 - x1) * t, y1 + (y2 - y1) * t, base_url)
        time.sleep(delay)
    send_touch(pipe, "ended", x2, y2, base_url)


def tap_element(a, *, element_id: str | None = None, text: str | None = None):
    """Tap the centre of the first element matching id/text, or exit non-zero."""
    label = element_id if element_id is not None else text
    element = find_element(inspector_tree(a.inspector_port).get("elements") or [],
                           element_id=element_id, text=text)
    if element is None:
        raise SystemExit(f"ctl.py: no element matching {label!r}")
    tap(a.hid_pipe, element["cx"], element["cy"], a.url)


def screenshot(shm: str, output: str):
    fb = viewer.FrameBuffer(shm)
    try:
        image = viewer.frame_image(fb.snapshot())
        image.save(output, format="PNG")
    finally:
        fb.close()


def status(shm: str, pipe: str):
    fb = viewer.FrameBuffer(shm)
    try:
        result = fb.metadata()
    finally:
        fb.close()
    ts = result["timestamp_ns"]
    result.update({"width": viewer.WIDTH, "height": viewer.HEIGHT, "stride": viewer.STRIDE,
                   "age_ms": max(0, (time.time_ns() - ts) // 1_000_000) if ts else None,
                   "hid_pipe": str(pipe), "hid_pipe_exists": Path(pipe).exists()})
    print(json.dumps(result, indent=2))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--shm", default=DEFAULT_SHM, help="shared framebuffer (default: %(default)s)")
    p.add_argument("--hid-pipe", default=DEFAULT_PIPE, help="HID command pipe (default: %(default)s)")
    p.add_argument("--url", default="http://127.0.0.1:8765")
    p.add_argument("--inspector-port", type=int, default=DEFAULT_INSPECTOR_PORT,
                   help="SimInspector TCP port (default: %(default)s, env SIM_INSPECTOR_PORT)")
    sub = p.add_subparsers(dest="command", required=True)
    sc = sub.add_parser("screenshot"); sc.add_argument("output")
    tp = sub.add_parser("tap"); tp.add_argument("x", type=float); tp.add_argument("y", type=float)
    sw = sub.add_parser("swipe"); sw.add_argument("x1", type=float); sw.add_argument("y1", type=float); sw.add_argument("x2", type=float); sw.add_argument("y2", type=float); sw.add_argument("ms", type=int, nargs="?", default=300)
    ky = sub.add_parser("key"); ky.add_argument("usage", type=int)
    edge = ky.add_mutually_exclusive_group(); edge.add_argument("--down", action="store_true"); edge.add_argument("--up", action="store_true")
    tx = sub.add_parser("text"); tx.add_argument("string")
    sub.add_parser("status")
    sub.add_parser("tree")
    ti = sub.add_parser("tap-id"); ti.add_argument("test_id")
    tt = sub.add_parser("tap-text"); tt.add_argument("text")
    a = p.parse_args()
    try:
        run(a)
    except viewer.HidPipeUnavailable as exc:
        raise SystemExit(f"ctl.py: {exc}") from None


def run(a):
    if a.command == "screenshot": screenshot(a.shm, a.output)
    elif a.command == "tap": tap(a.hid_pipe, a.x, a.y, a.url)
    elif a.command == "swipe": swipe(a.hid_pipe, a.x1, a.y1, a.x2, a.y2, a.ms, a.url)
    elif a.command == "key": key(a.hid_pipe, a.usage, True if a.down else False if a.up else None, a.url)
    elif a.command == "text": text(a.hid_pipe, a.string, a.url)
    elif a.command == "tree": print(json.dumps(inspector_tree(a.inspector_port), indent=2))
    elif a.command == "tap-id": tap_element(a, element_id=a.test_id)
    elif a.command == "tap-text": tap_element(a, text=a.text)
    else: status(a.shm, a.hid_pipe)


if __name__ == "__main__":
    main()
