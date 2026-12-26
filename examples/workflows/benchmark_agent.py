#!/usr/bin/env python3
"""Small no-network JSONL client for the local workflow benchmark.

It is an adapter smoke fixture, not a model and not a device driver.  It
observes before acting, uses the semantic target exposed by the fixture, and
reports synthetic usage only to exercise the protocol fields.
"""

from __future__ import annotations

import json
import re
import sys


def emit(message: dict) -> None:
    print(json.dumps(message, ensure_ascii=False, separators=(",", ":")), flush=True)


def call(number: int, tool: str, arguments: dict) -> dict:
    emit({"type": "call", "id": number, "tool": tool, "arguments": arguments})
    line = sys.stdin.readline()
    if not line:
        raise SystemExit(3)
    reply = json.loads(line)
    if reply.get("type") != "reply" or reply.get("id") != number:
        raise SystemExit(4)
    return reply


def _text(instruction: str, fallback: str = "Done") -> str:
    quoted = re.search(r"(?:saying|named|to|with the text) ([A-Z][^,.]+)", instruction)
    return quoted.group(1).strip() if quoted else fallback


def main() -> int:
    line = sys.stdin.readline()
    if not line:
        return 2
    task = json.loads(line)
    if task.get("type") != "task" or task.get("protocol") != 1:
        return 2
    tools = {item["kind"]: item["name"] for item in task.get("tools", [])}
    observe = tools.get("observe")
    if observe is None:
        return 2
    emit({"type": "usage", "model": "example/semantic-client", "input_tokens": 1, "output_tokens": 1})
    number = 1
    snapshot = call(number, observe, {})
    number += 1
    result = snapshot.get("result", {})
    visible = [item for item in result.get("visible", []) if item not in {"home_tab", "back"}]
    instruction = task["task"].get("instruction", "")
    task_id = task["task"].get("task_id", "")
    if "scroll" in instruction.lower() and "swipe" in tools:
        call(number, tools["swipe"], {"direction": "up"})
    elif "refresh" in instruction.lower() and "swipe" in tools:
        call(number, tools["swipe"], {"direction": "down"})
    elif visible and "tap" in tools:
        target = visible[0]
        # The fixture's initial semantic observation names the next visible
        # control.  This handles the navigation smoke task without guessing.
        call(number, tools["tap"], {"target": target})
        if task_id == "nav.open-help" and "tap" in tools:
            number += 1
            next_snapshot = call(number, observe, {})
            next_visible = [item for item in next_snapshot.get("result", {}).get("visible", [])
                            if item not in {"home_tab", "back"}]
            if next_visible:
                number += 1
                call(number, tools["tap"], {"target": next_visible[0]})
    elif "back" in tools and ("return" in instruction.lower() or "recover" in instruction.lower()):
        call(number, tools["back"], {})
    emit({"type": "finish", "claim": "done"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
