"""Deterministic support objects used by the experience-layer tests.

Nothing in this module opens a process, socket, device, or network connection.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts.experience.http_replay import ReplayTransport


class FakeGuest:
    offline_only = True
    network_calls = 0

    def __init__(self, visible: dict[str, bool] | None = None, *, platform: str = "android"):
        self._visible = dict(visible or {})
        self.platform = platform
        self.input_calls: list[tuple[str, str]] = []

    def tap(self, test_id: str):
        self.input_calls.append(("tap", test_id))
        if not self._visible.get(test_id, False):
            raise ValueError(f"target is not visible: {test_id}")
        if test_id == "login-guest-cta":
            self._visible["home-feed"] = True
            self._visible["home-location-place"] = True

    def visible(self, test_id: str) -> bool:
        return self._visible.get(test_id, False)


@dataclass(frozen=True)
class Frame:
    seq: int
    timestamp: float
    payload: bytes = b""


class FakeFrameSource:
    def __init__(self, frames: list[tuple[int, float]] | list[Frame]):
        self.frames = [frame if isinstance(frame, Frame) else Frame(*frame) for frame in frames]
        self.input_calls: list[Any] = []
        self._last_now: float | None = None

    def latest(self, *, now: float | None = None):
        if not self.frames:
            return None
        if now is None:
            return self.frames.pop(0)
        self._last_now = now
        # A frame stamped exactly at the display boundary is observed on the
        # following tick; this makes boundary sampling deterministic.
        available = [frame for frame in self.frames if frame.timestamp <= now if now == 0 or frame.timestamp < now]
        if not available:
            return None
        selected = available[-1]
        self.frames = [frame for frame in self.frames if frame.timestamp >= now]
        return selected


class FakeClock:
    def __init__(self, now: float = 0.0):
        self.current = now
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.current

    def sleep(self, seconds: float):
        if seconds < 0:
            raise ValueError("fake clock cannot sleep backwards")
        self.sleeps.append(seconds)
        self.current += seconds


def make_seed(path: str | Path) -> Path:
    root = Path(path)
    root.mkdir(parents=True, exist_ok=False)
    (root / "data.json").write_text('{"count":0}\n', encoding="utf-8")
    (root / "screen.json").write_text(
        json.dumps({"screen": "home", "visible": ["counter"]}, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    files = []
    for name in ("data.json", "screen.json"):
        raw = (root / name).read_bytes()
        files.append({"path": name, "sha256": hashlib.sha256(raw).hexdigest()})
    state_sha256 = hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    (root / "checkpoint.json").write_text(json.dumps(
        {"schema": 1, "source_kind": "disposable_mock", "files": files, "state_sha256": state_sha256},
        sort_keys=True) + "\n", encoding="utf-8")
    return root


def record(run_id: str, case_id: str, replica: int, step_id: str, frame_id: str, status: str):
    return {
        "run_id": run_id,
        "case_id": case_id,
        "replica": replica,
        "step_id": step_id,
        "frame_id": frame_id,
        "status": status,
        "frame_path": f"frames/{frame_id}.png",
    }


def make_android_run():
    return {
        "platform": "android",
        "assertions": [{"id": "ready", "status": "passed"}],
        "tree": {
            "schema": 1,
            "nodes": [
                {"testId": "home-feed", "role": "list", "visible": True, "enabled": True,
                 "bounds": [0, 0, 402, 874], "label": "Home"},
            ],
        },
        "frame": {"path": "frames/android.png", "sha256": "a" * 64,
                  "width": 402, "height": 874},
    }


def make_ios_run_without_tree():
    return {
        "platform": "ios",
        "assertions": [{"id": "ready", "status": "passed"}],
        "frame": {"path": "frames/ios.png", "sha256": "b" * 64,
                  "width": 402, "height": 874},
    }


def fixture_transport():
    return ReplayTransport([
        {
            "request": {"method": "GET", "path": "/mobile/config", "headers": {"X-App": "fixture"}},
            "response": {"status": 200, "headers": {"content-type": "application/json"},
                         "body": {"fixture": True}},
        }
    ])


def fixture_predicate(case: dict[str, Any]) -> bool:
    """Only the seeded, original assertion failure is a reproducible failure."""

    if case.get("environment") != "disposable-mock" or case.get("seed") != 23:
        return False
    flow = case.get("flow")
    if not isinstance(flow, dict) or not isinstance(flow.get("steps"), list):
        return False
    steps = flow["steps"]
    ids = [step.get("id") for step in steps if isinstance(step, dict)]
    return "submit" in ids and "original-failure" in ids and ids[-1] == "original-failure"

