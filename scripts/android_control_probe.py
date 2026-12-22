"""Run dispatch and observation checks on one explicitly disposable Native fixture.

The one-shot test transport accepts only the fixed Native counter action.
The owned Android agent receives that request once. The client socket closes
after Android acknowledges it, without delivering the reply to the client.
"""
import argparse
import json
import re
import secrets
import select
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from scripts.agent_session_benchmark import COUNTER, PACKAGE
from scripts.benchmark import McpProcess, assert_fixture_count
from scripts.integration import RpcClient, find_node, mcp_send
from scripts.suite_android import AndroidWorker
from scripts.suite_io import sha


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def tap():
    return {"action": "tap", "target": {"testId": COUNTER}}


def action_response(mcp, args):
    seq = mcp.request_id
    mcp.request_id += 1
    return mcp_send(mcp.process, {
        "jsonrpc": "2.0", "id": seq, "method": "tools/call",
        "params": {"name": "ui_act", "arguments": args},
    }, seq, allow_error=True)


def check_error(reply, expected, code):
    error = reply.get("error", {})
    require("result" not in reply and error.get("code") == code, "unexpected action response")
    outcome = error.get("data", {}).get("dispatch", {}).get("outcome")
    require(outcome == expected, "missing or incorrect error dispatch evidence")


def check_request(raw, token):
    require(raw.endswith(b"\n") and len(raw) <= 2048, "unexpected guest request length")
    request = json.loads(raw)
    require(set(request) == {"jsonrpc", "id", "token", "method", "params"}
            and request.get("jsonrpc") == "2.0" and request.get("token") == token
            and type(request["id"]) is int and request["id"] > 0
            and request.get("method") == "ui_act"
            and request.get("params") in (tap(), dict(tap(), trace=False)),
            "expected only the fixed Native counter tap")
    return request


def check_current(worker):
    worker._check()
    require(worker.boot_id == worker._boot_id(), "unexpected emulator boot")


def drop_response(worker):
    """Deliver the host's one counter action, then close before returning its RPC reply."""
    worker._confirm_counter(worker._snapshot(), 0)
    with socket.create_server(("127.0.0.1", 0), backlog=1) as guest:
        guest.settimeout(10)
        endpoint = SimpleNamespace(token=secrets.token_hex(32), serial=worker.serial,
                                   agent_addr="127.0.0.1:%d" % guest.getsockname()[1])
        with closing(McpProcess(worker.binary, endpoint)) as host, ThreadPoolExecutor(1) as pool:
            pending = pool.submit(action_response, host, tap())
            conn, _ = guest.accept()
            with conn, conn.makefile("rb", buffering=0) as stream:
                conn.settimeout(5)
                request = check_request(stream.readline(2049), endpoint.token)
                check_current(worker)
                with closing(RpcClient(worker.device.token, local_port=worker.device.local_port)) as rpc:
                    rpc.send(request["method"], request["params"], request_id=request["id"])
                    response = rpc.response(expected_id=request["id"])
                accepted = response.get("result", {})
                require("error" not in response and accepted.get("dispatch", {}).get("outcome") == "accepted",
                        "guest did not accept tap")
                assert_fixture_count(accepted["snapshot"], 1, "guest reply")
                require(not pending.done(), "lost-reply client already exited")
                require(not select.select([conn], [], [], 0)[0], "extra input or early EOF")
            # The client loses the reply here, after exactly one guest submission.
            check_error(pending.result(timeout=13), "unknown", -32603)
            worker._confirm_counter(worker._snapshot(), 1)
            require(not select.select([guest], [], [], 0.25)[0], "unexpected guest reconnection")
    worker._confirm_counter(worker._snapshot(), 1)
    return {"transport": "drop_correlated_guest_reply_after_accepted_native_tap",
            "requests": 1, "android": "accepted", "client": "unknown",
            "counter_before": 0, "counter_after": 1, "confirmed_by_pixels": True}


def stale_target(worker):
    old = worker._snapshot()
    node_id = find_node(old, test_id=COUNTER)["id"]
    fresh = worker._snapshot()
    require(old["snapshotId"] != fresh["snapshotId"] and
            node_id == find_node(fresh, test_id=COUNTER)["id"], "expected a recycled numeric ID")
    check_current(worker)
    reply = action_response(worker.mcp, {"action": "tap",
                            "target": {"id": node_id, "snapshotId": old["snapshotId"]}})
    check_error(reply, "not_attempted", -32602)
    require("stale" in reply["error"]["message"].lower(), "unrelated selector failure")
    worker._confirm_counter(worker._snapshot(), 0)
    return {"numeric_id_reused": True, "dispatch": "not_attempted", "counter_after": 0}


def moving_target(worker):
    check_current(worker)
    worker.device.adb_cmd("shell", "am", "start", "-W", "-S", "-n", f"{PACKAGE}/.MainActivity",
                          "--ez", "movingCounter", "true", timeout=60)
    deadline = time.monotonic() + 5
    positions = set()
    while len(positions) < 3 and time.monotonic() < deadline:
        node = find_node(worker._snapshot(), test_id=COUNTER)
        positions.add(node["rect"][0])
    require(len(positions) == 3, "fixture motion was not observed")
    check_current(worker)
    start = time.monotonic_ns()
    reply = action_response(worker.mcp, tap())
    elapsed = (time.monotonic_ns() - start) / 1_000_000
    check_error(reply, "not_attempted", -32000)
    require("geometry" in reply["error"]["message"] or "deadline before input" in reply["error"]["message"],
            "unrelated rejection while target moved")
    worker._confirm_counter(worker._snapshot(), 0)
    return {"distinct_positions": len(positions), "dispatch": "not_attempted",
            "duration_ms": round(elapsed, 3), "counter_after": 0, "confirmed_by_pixels": True}


def run(binary, serial, agent, fixture, phases=False):
    require(re.fullmatch(r"emulator-[0-9]+", serial), "explicit disposable emulator required")
    worker = AndroidWorker(str(binary.resolve()), serial, [agent, fixture],
                           {"api": "35", "abi": "x86_64"})
    paths = {"binary": binary, "agent": agent, "fixture": fixture}
    pins = {name: sha(path.read_bytes()) for name, path in paths.items()}
    try:
        worker.acquire(0, {"locks": []})
        worker._start()
        report = {"version": 1, "api": 35, "abi": "x86_64", "sha256": pins}
        report["stale"] = stale_target(worker)
        report["lost_reply"] = drop_response(worker)
        if phases:
            from scripts.phase_benchmark import benchmark_phases
            check_current(worker)
            stats = benchmark_phases(worker.mcp, initial_count=1)
            require(stats["status"] == "passed", "phase sample incomplete " + str(stats["errors"]))
            worker._confirm_counter(worker._snapshot(), stats["final_count"])
            report["phases"] = stats
        report["moving"] = moving_target(worker)
    finally:
        clean = worker.release()
    require(clean and worker.teardown["forward"] == "removed"
            and sorted(worker.teardown["stopped"]) == ["dev.ashnazg.agent", PACKAGE],
            "could not verify Android cleanup")
    require(all(pins[name] == sha(path.read_bytes()) for name, path in paths.items()),
            "input changed during verification")
    report["cleanup"] = {"released": True, "forward_removed": True, "packages_stopped": 2}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=Path("target/release/ashnazg"))
    parser.add_argument("--disposable-serial", required=True)
    parser.add_argument("--phases", action="store_true")
    for name in ("agent", "fixture"):
        parser.add_argument("--" + name, type=Path,
                            default=Path(f"agent-android/{name}/build/outputs/apk/debug/{name}-debug.apk"))
    args = parser.parse_args()
    print(json.dumps(run(args.binary, args.disposable_serial, args.agent, args.fixture, args.phases),
                     sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
