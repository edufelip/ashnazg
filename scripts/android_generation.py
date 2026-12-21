"""Prove that generation fencing stops a delayed MCP tap on the Native fixture.

The outer AndroidWorker holds exclusive device capacity throughout. An inner
test lease controls two successive MCP attachments on that same boot. Only
the test lease rotates. No other application, owner or emulator is touched.
"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

from .agent_session_benchmark import COUNTER, PACKAGE
from .android_control_probe import action_response, check_current, require
from .benchmark import assert_fixture_count, mcp_snapshot_payload
from .integration import find_node, mcp_send
from .suite_android import AndroidWorker
from .suite_io import sha


def session(binary, env, *args):
    outcome = subprocess.run([binary, "session", *args], env=env, stdin=subprocess.DEVNULL,
                             capture_output=True, check=False, timeout=30)
    require(outcome.returncode == 0, "session operation failed: " + args[0])
    return json.loads(outcome.stdout)


def fence(handle, proof, prefix=""):
    return [f"--{prefix}session-id", handle["session_id"],
            f"--{prefix}generation", str(handle["generation"]),
            f"--{prefix}owner-id", handle["owner_id"], f"--{prefix}proof-file", proof]


@contextmanager
def attached(worker, env, handle, proof, ttl):
    binary = worker.binary
    child_env = dict(env, ASHNAZG_AGENT_ADDR=worker.device.agent_addr,
                     ASHNAZG_TOKEN=worker.device.token, ANDROID_SERIAL=worker.serial)
    process = subprocess.Popen([binary, "mcp", *fence(handle, proof, "lease-"),
                                "--lease-ttl-seconds", str(ttl)], env=child_env, text=True,
                               bufsize=1, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL)
    try:
        init = mcp_send(process, {"jsonrpc": "2.0", "method": "initialize", "id": 1,
                        "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                                   "clientInfo": {"name": "lease-control", "version": "1"}}}, 1)
        require("protocolVersion" in init.get("result", {}), "MCP initialization failed")
        mcp_send(process, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        yield SimpleNamespace(process=process, request_id=2)
    finally:
        process.stdin.close()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        process.stdout.close()


def counter_snapshot(mcp):
    seq = mcp.request_id
    mcp.request_id += 1
    response = mcp_send(mcp.process, {"jsonrpc": "2.0", "id": seq, "method": "tools/call",
                        "params": {"name": "ui_snapshot", "arguments": {}}}, seq)
    snapshot = mcp_snapshot_payload(response["result"])
    assert_fixture_count(snapshot, 0, "lease handoff")
    return snapshot["snapshotId"], find_node(snapshot, test_id=COUNTER)["id"]


def verify_delayed(reply):
    error = reply.get("error", {})
    require("result" not in reply and error.get("code") == -32603
            and error.get("message") == "stale_generation",
            "delayed tap was not rejected by the generation fence")


def exercise(worker, path):
    state = path / "state"
    state.mkdir(mode=0o700)
    env = dict(os.environ, ASHNAZG_STATE_ROOT=str(state))
    old_key, fresh_key = path / "old.proof", path / "new.proof"
    with subprocess.Popen([sys.executable, "-I", "-c", "import sys; sys.stdin.buffer.read(1)"],
                          stdin=subprocess.PIPE) as owner:
        try:
            old = session(worker.binary, env, "start", "--backend", "adb", "--mode", "relaunch",
                          "--client-kind", "test", "--owner-id", "first", "--worktree", str(path),
                          "--ttl-seconds", "60", "--owner-pid", str(owner.pid), "--proof-out", old_key)
            with attached(worker, env, old, old_key, 8) as delayed:
                before, original_id = counter_snapshot(delayed)
                check_current(worker)
                drained = session(worker.binary, env, "drain", *fence(old, old_key))
                require(drained["state"] == "draining", "first owner did not drain")
                owner.stdin.close()
                require(owner.wait(timeout=8) == 0, "test supervisor failed")
                # Let only the inner test lease expire. No operations remain in flight.
                time.sleep(8.1)
                check_current(worker)
                new = session(worker.binary, env, "recover", "--session-id", old["session_id"],
                              "--owner-id", "second", "--owner-pid", str(os.getpid()),
                              "--proof-out", fresh_key)
                require(new["session_id"] == old["session_id"] and new["generation"] == 2
                        and old["generation"] == 1 and old_key.read_bytes() != fresh_key.read_bytes(),
                        "expected a new generation and rotated proof")
                with attached(worker, env, new, fresh_key, 60) as current:
                    snapshot_id, current_id = counter_snapshot(current)
                    require(snapshot_id != before and current_id == original_id, "numeric ID did not repeat")
                    # Use the same valid selector in both requests. The lease must be the reason
                    # the first one fails, not an obsolete snapshot or a stale numeric handle.
                    args = {"action": "tap", "target": {"id": original_id, "snapshotId": snapshot_id}}
                    check_current(worker)
                    verify_delayed(action_response(delayed, args))
                    check_current(worker)
                    accepted = mcp_snapshot_payload(action_response(current, args)["result"])
                    require(accepted["dispatch"]["outcome"] == "accepted", "current lease refused")
                    worker._confirm_counter(accepted["snapshot"], 1)
                    worker._confirm_counter(worker._snapshot(), 1)
            session(worker.binary, env, "drain", *fence(new, fresh_key))
            released = session(worker.binary, env, "release", *fence(new, fresh_key))
            require(released["state"] == "released", "test lease not released")
        finally:
            if owner.poll() is None:
                owner.terminate()
                owner.wait(timeout=5)
    return {"generations": [1, 2], "proof_rotated": True, "same_boot": True,
            "same_numeric_id": True, "same_current_selector": True,
            "old_client": "stale_generation", "new_client": "accepted",
            "count_before": 0, "count_after": 1, "pixel_checks": 2, "inner_lease": "released"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable-serial", required=True)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--agent", required=True, type=Path)
    parser.add_argument("--fixture", required=True, type=Path)
    args = parser.parse_args()
    require(re.fullmatch(r"emulator-[1-9][0-9]{3,4}", args.disposable_serial), "emulator required")
    paths = {"binary": args.binary, "agent": args.agent, "fixture": args.fixture}
    pins = {key: sha(path.read_bytes()) for key, path in paths.items()}
    worker = AndroidWorker(str(args.binary.resolve()), args.disposable_serial, [args.agent, args.fixture],
                           {"api": 35, "abi": "x86_64"})
    try:
        worker.acquire(0, {"locks": []})
        worker._start()
        with tempfile.TemporaryDirectory(prefix="ashnazg-hand-off-") as directory:
            report = exercise(worker, Path(directory))
    finally:
        clean = worker.release()
    require(clean and worker.teardown["forward"] == "removed" and
            sorted(worker.teardown["stopped"]) == ["dev.ashnazg.agent", PACKAGE], "unclean release")
    require(all(sha(path.read_bytes()) == pins[key] for key, path in paths.items()), "input changed")
    print(json.dumps(dict(report, schema=1, api=35, abi="x86_64", sha256=pins, cleanup="clean"),
                     indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
