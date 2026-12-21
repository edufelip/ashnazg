"""Exercise a one-action handoff on a reserved disposable Native fixture."""
import argparse
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
import uuid

from .agent_session_benchmark import COUNTER
from .android_control_probe import check_current, require
from .benchmark import assert_fixture_count, mcp_snapshot_payload
from .experience.handoff import request_handoff, resume_once
from .suite_android import AndroidWorker
from .suite_io import MIB, persist, read, sha


def exercise(worker, output, simulated):
    before = worker._snapshot()
    worker._confirm_counter(before, 0)
    path = output.resolve() / "request.json"
    request = request_handoff(
        path, handoff_id=uuid.uuid4().hex, reason="Check that the Native counter shows zero",
        expected_input="resume", expires_at=time.time() + 60)
    calls = []

    def tap(observation):
        assert_fixture_count(observation, 0, "handoff precondition")
        node, = [n for n in observation["nodes"] if n.get("testId") == COUNTER]
        target = {"snapshotId": observation["snapshotId"], "id": node["id"]}
        calls.append(target["snapshotId"])
        reply = mcp_snapshot_payload(worker.mcp.call_tool("ui_act", {"action": "tap", "target": target}))
        check_current(worker)
        require(reply["dispatch"]["outcome"] == "accepted" and reply["settled"] is True,
                "unconfirmed handoff action")
        worker._confirm_counter(reply["snapshot"], 1)

    def attempt():
        return resume_once(path, request, previous_snapshot_id=before["snapshotId"],
                           check_lease=lambda: check_current(worker), snapshot=worker._snapshot, dispatch=tap)

    require(not attempt() and not calls, "input while waiting for handoff")
    command = [sys.executable, "-B", "-m", "scripts.experience", "handoff", "ack", str(path),
               "--id", request["id"], "--expected-revision", request["revision"],
               "--expected-response", "resume", "--response", "resume"]
    if simulated:
        subprocess.run(command, check=True, capture_output=True, timeout=10)
    else:
        print(request["reason"], "Expires at Unix time", request["expires_at"], file=sys.stderr)
        print(shlex.join(command), file=sys.stderr, flush=True)
    deadline = time.monotonic() + 60
    while not attempt():
        if time.monotonic() >= deadline:
            raise TimeoutError("handoff timed out")
        time.sleep(0.1)
    try:
        attempt()
    except ValueError as error:
        if "unconsumed resume" not in str(error):
            raise
    else:
        raise RuntimeError("duplicate resume was not refused")
    require(len(calls) == 1 and calls[0] > before["snapshotId"], "wrong handoff input count")
    worker._confirm_counter(worker._snapshot(), 1)
    return {"schema": 1, "scope": "Native fixture worker", "api": 35, "abi": "x86_64",
            "acknowledgement": "simulated_cli" if simulated else "local_cli",
            "waiting_inputs": 0, "fresh_snapshot": True, "accepted_inputs": len(calls),
            "duplicate_resume": "refused", "count_before": 0, "count_after": 1, "pixel_checks": 3}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable-serial", required=True)
    parser.add_argument("--simulate-ack", action="store_true", help="Fixture tests only")
    for name in ("binary", "agent", "fixture", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    require(re.fullmatch(r"emulator-[1-9][0-9]{3,4}", args.disposable_serial), "emulator required")
    args.output.mkdir(mode=0o700, exist_ok=False)
    paths = {"binary": args.binary, "agent": args.agent, "fixture": args.fixture}
    pins = {key: sha(read(path, 128 * MIB)) for key, path in paths.items()}
    worker = AndroidWorker(str(args.binary.resolve()), args.disposable_serial, [args.agent, args.fixture],
                           {"api": 35, "abi": "x86_64"})
    try:
        worker.acquire(0, {"locks": []})
        worker._start()
        report = exercise(worker, args.output, args.simulate_ack)
    finally:
        clean = worker.release()
    require(clean is True and all(sha(read(path, 128 * MIB)) == pins[key] for key, path in paths.items()),
            "handoff cleanup or input integrity failed")
    report.update(cleanup="clean", sha256=pins)
    persist(args.output / "report.json", (json.dumps(report, indent=2, sort_keys=True) + "\n").encode())


if __name__ == "__main__":
    main()
