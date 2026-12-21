"""Independent read-only frame pacing for local viewers.

Sequence and source timestamps are treated as observations, not defaults:
missing, stale, future, or regressing values are never converted into a fresh
frame. A source restart is explicit when both sequence and timestamp reset.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any


@dataclass(frozen=True)
class FrameObservation:
    seq: int
    timestamp: float
    payload: bytes = b""
    display_timestamp: float | None = None
    age: float | None = None
    dropped: int = 0
    reset: bool = False


def _frame_value(frame: Any, key: str, default=None):
    return getattr(frame, key, default) if not isinstance(frame, dict) else frame.get(key, default)


class FramePacer:
    def __init__(self, source: Any, *, fps: int | float, clock: Any):
        if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not 1 <= fps <= 120:
            raise ValueError("fps must be between 1 and 120")
        if not callable(getattr(source, "latest", None)) or not callable(getattr(clock, "now", None)) \
                or not callable(getattr(clock, "sleep", None)):
            raise ValueError("source and clock must provide latest, now, and sleep")
        self.source, self.period, self.clock = source, 1.0 / fps, clock
        self.last_seq = 0
        self.last_timestamp: float | None = None
        self.dropped = 0
        self.status = "unavailable"

    def _latest(self, now: float):
        try:
            return self.source.latest(now=now)
        except TypeError:
            return self.source.latest()

    def sample_until(self, duration: float):
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration < 0:
            raise ValueError("duration must be non-negative")
        start = self.clock.now()
        deadline = start + duration
        next_at = start
        while next_at < deadline:
            now = self.clock.now()
            if next_at > now:
                self.clock.sleep(next_at - now)
            requested_at = self.clock.now()
            if requested_at >= deadline:
                break
            frame = self._latest(requested_at)
            display_time = self.clock.now()
            if display_time > deadline:
                self.dropped += int(frame is not None)
                break
            # A blocking source can miss several ticks. Skip them instead of
            # sending a burst of catch-up requests after the sampling window.
            missed = max(0, math.floor((display_time - next_at) / self.period))
            next_at += missed * self.period
            if frame is None:
                if self.status != "stale":
                    self.status = "unavailable"
                next_at += self.period
                continue
            seq = _frame_value(frame, "seq")
            timestamp = _frame_value(frame, "timestamp")
            if type(seq) is not int or seq < 1:
                raise ValueError("frame sequence is invalid")
            reset = False
            if seq < self.last_seq:
                # A source restart can legitimately reset both its sequence and
                # clock.  A backwards sequence on the same clock is corruption.
                candidate_timestamp = _frame_value(frame, "timestamp")
                if (self.last_timestamp is not None and isinstance(candidate_timestamp, (int, float))
                        and not isinstance(candidate_timestamp, bool) and candidate_timestamp < self.last_timestamp):
                    reset = True
                    self.dropped = 0
                    self.status = "reset"
                else:
                    raise ValueError("frame sequence is not monotonic")
            if seq == self.last_seq:
                self.dropped += 1
                self.status = "stale"
                next_at += self.period
                continue
            if timestamp is None:
                self.dropped += 1
                self.status = "unavailable"
                next_at += self.period
                continue
            if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)) or not math.isfinite(timestamp):
                raise ValueError("frame timestamp is invalid")
            if (self.last_timestamp is not None and timestamp < self.last_timestamp
                    and not reset):
                raise ValueError("frame timestamp is not monotonic")
            if timestamp > display_time:
                self.dropped += 1
                self.status = "stale"
                next_at += self.period
                continue
            age = max(0.0, display_time - timestamp)
            payload = _frame_value(frame, "payload", b"")
            observation = FrameObservation(seq=seq, timestamp=float(timestamp), payload=payload,
                                           display_timestamp=display_time, age=age, dropped=self.dropped,
                                           reset=reset)
            self.last_seq = seq
            self.last_timestamp = float(timestamp)
            self.dropped = 0
            self.status = "reset" if reset else "available"
            yield observation
            next_at += self.period

