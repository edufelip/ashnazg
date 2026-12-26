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
    parser.add_argument("--marker", default="grid-worker")
    parser.add_argument("--secret", default="")
    args = parser.parse_args()
    if not 0 <= args.sleep_ms <= 30_000:
        parser.error("sleep is outside the fixture bound")
    required = ("HOME", "TMPDIR", "XDG_CACHE_HOME", "GRID_SESSION_ID", "GRID_HOST_ID")
    if any(not os.environ.get(key) for key in required):
        return 3
    if any(Path(os.environ[key]).is_symlink() for key in ("HOME", "TMPDIR", "XDG_CACHE_HOME")):
        return 4
    if args.sleep_ms:
        time.sleep(args.sleep_ms / 1000)
    # This output is deliberately useful for the redaction test.  The grid
    # runner retains only a digest and byte count in its public receipt.
    print(f"{args.marker}:{args.secret}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
