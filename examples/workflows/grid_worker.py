"""Tiny local worker used by the grid contract and stress tests.

It is intentionally a process fixture, not an Android or iOS driver.  The
worker checks the scheduler-provided isolated directories, optionally sleeps,
and emits a caller-selected marker.  Grid receipts hash this output rather
than returning it.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import time


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sleep-ms", type=int, default=0)
    parser.add_argument("--barrier-dir", type=Path)
    parser.add_argument("--barrier-size", type=int)
    parser.add_argument("--marker", default="grid-worker")
    parser.add_argument("--secret", default="")
    args = parser.parse_args()
    if not 0 <= args.sleep_ms <= 30_000:
        parser.error("sleep is outside the fixture bound")
    if (args.barrier_dir is None) != (args.barrier_size is None):
        parser.error("barrier directory and size must be provided together")
    if args.barrier_size is not None and not 1 <= args.barrier_size <= 20:
        parser.error("barrier size is outside the fixture bound")
    required = ("HOME", "TMPDIR", "XDG_CACHE_HOME", "GRID_SESSION_ID", "GRID_HOST_ID")
    if any(not os.environ.get(key) for key in required):
        return 3
    if any(Path(os.environ[key]).is_symlink() for key in ("HOME", "TMPDIR", "XDG_CACHE_HOME")):
        return 4
    if args.barrier_dir is not None:
        # The test supplies an empty, private directory shared only for this
        # rendezvous. A worker cannot finish before every process has started.
        ready = args.barrier_dir / f"{os.getpid()}.ready"
        with ready.open("x", encoding="utf-8") as marker:
            marker.write(os.environ["GRID_SESSION_ID"])
        deadline = time.monotonic() + 6
        while len(list(args.barrier_dir.glob("*.ready"))) < args.barrier_size:
            if time.monotonic() >= deadline:
                return 5
            time.sleep(0.01)
    if args.sleep_ms:
        time.sleep(args.sleep_ms / 1000)
    # This output is deliberately useful for the redaction test.  The grid
    # runner retains only a digest and byte count in its public receipt.
    print(f"{args.marker}:{args.secret}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
