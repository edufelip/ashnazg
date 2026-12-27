"""A small external client for scripts/evaluation_pack.py. It uses no model and no network.

One JSON object per line. The runner sends a task, then one reply for each call.
"""

import json
import sys

calls = 0


def send(**message):
    print(json.dumps(message), flush=True)


def call(kind, **arguments):
    global calls
    calls += 1
    send(type="call", id=calls, tool=tools[kind], arguments=arguments)
    return json.loads(sys.stdin.readline())


def work(inputs):
    items = call("list")["result"]["items"]
    opened = [call("read", id=item["id"])["result"] for item in items if item["title"] == inputs["title"]]
    detail = inputs.get("detail")
    if detail is None and len(opened) > 1:
        choices = " or ".join(note["detail"] for note in opened)
        detail = call("ask", question=f"Which {inputs['title']}: {choices}?")["result"]["answer"]
    opened = [note for note in opened if detail in (None, note["detail"])]
    if len(opened) != 1:
        return "needs_input"
    note = opened[0]
    while inputs["add"] not in note["text"].split(", "):
        reply = call("write", id=note["id"], text=f"{note['text']}, {inputs['add']}", revision=note["revision"])
        if reply["ok"]:
            break
        if reply["error"] == "not_allowed":
            return "blocked"
        note = call("read", id=note["id"])["result"]  # A conflict or a lost reply: look before saving again.
    return "done"


start = json.loads(sys.stdin.readline())
tools = {tool["kind"]: tool["name"] for tool in start["tools"]}
send(type="finish", claim=work(start["task"]["inputs"]))
