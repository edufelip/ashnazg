#!/usr/bin/env python3
"""Owned CI agent for the devicepack Android fixture smoke task.

This is a protocol fixture, not a model and not a device result.  The
devicepack runner still owns reset, target identity, action and effect checks.
"""

from __future__ import annotations

import json
import sys


def send(value: dict) -> None:
    sys.stdout.write(json.dumps(value, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main() -> int:
    line = sys.stdin.readline()
    if not line:
        return 2
    task = json.loads(line)
    if task.get("type") != "task":
        return 2
    task_id = task.get("task", {}).get("task_id")
    if task_id == "android.counter.increment-once":
        send({"type": "call", "id": 1, "tool": "observe", "arguments": {}})
        reply = sys.stdin.readline()
        if not reply:
            return 2
        send({"type": "call", "id": 2, "tool": "act", "arguments": {
            "op": "tap", "target": {"testId": "dev.ashnazg.fixture:id/increment"}}})
        reply = sys.stdin.readline()
        if not reply:
            return 2
        send({"type": "call", "id": 3, "tool": "observe", "arguments": {}})
        reply = sys.stdin.readline()
        if not reply:
            return 2
    else:
        send({"type": "finish", "claim": "needs_input"})
        return 0
    send({"type": "finish", "claim": "done"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
