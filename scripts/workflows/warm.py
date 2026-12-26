"""Run one job against a clean ReDroid slot and close its dedicated lease."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import time

from scripts.ci_emulator import process_group_exists, terminate_process_group


def _run(argv, seconds, *, env=None, capture=False):
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True, env=env,
                          stdout=subprocess.PIPE if capture else subprocess.DEVNULL) as child:
        try:
            data, _ = child.communicate(timeout=seconds)
        finally:
            if child.poll() is None or process_group_exists(child.pid):
                terminate_process_group(child, grace_seconds=2)
        if process_group_exists(child.pid):
            raise RuntimeError("worker group still present")
        return child.returncode, data


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="ashnazg workflow warm", description=__doc__, allow_abbrev=False)
    parser.add_argument("--binary", required=True, type=Path, help="trusted ashnazg executable")
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--binder-bootstrap", required=True, type=Path)
    parser.add_argument("--size", type=int, default=1)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--owner-id", required=True)
    parser.add_argument("--generation", required=True, type=int)
    parser.add_argument("--proof-file", required=True, type=Path)
    parser.add_argument("--timeout", type=int, default=120, help="job deadline in seconds")
    parser.add_argument("--command", nargs=argparse.REMAINDER, required=True)
    args = parser.parse_args(argv[1:])
    if not args.command or not 1 <= args.timeout <= 3600:
        parser.error("provide a command and a timeout of 1 through 3600 seconds")
    pool = [str(args.binary.absolute()), "pool", "--state-dir", str(args.state_dir),
            "--binder-bootstrap", str(args.binder_bootstrap), "--size", str(args.size)]
    lease = ["--session-id", args.session_id, "--owner-id", args.owner_id,
             "--generation", str(args.generation), "--proof-file", str(args.proof_file)]
    report = dict(schema=1, operation="warm", status="inconclusive", job_exit=None,
                  cleanup_verified=False, phase="acquire")
    started = time.monotonic()
    try:
        code, raw = _run([*pool, "acquire", *lease, "--mode", "clean"], 300, capture=True)
        if code:
            raise RuntimeError("pool refused acquire")
        try:
            report["acquire_ms"] = round((time.monotonic() - started) * 1000)
            slot = json.loads(raw)
            port = slot["adb_port"]
            if slot["state"] not in ("ready", "active") or type(port) is not int or not 1 <= port <= 65535:
                raise ValueError("missing pool endpoint")
            report["phase"] = "job"
            env = {k: v for k, v in os.environ.items() if not k.startswith("ASHNAZG_")}
            env["ANDROID_SERIAL"] = f"127.0.0.1:{port}"
            report["job_exit"], _ = _run(args.command, args.timeout, env=env)
        finally:
            # The Rust gateway verifies ownership and cleanup and ends this
            # lease. Never release on a failed or uncertain acquisition.
            report["phase"] = "release" if report["job_exit"] is not None else report["phase"]
            code, raw = _run([*pool, "release", *lease], 300, capture=True)
            report["cleanup_verified"] = code == 0 and json.loads(raw)["state"] == "free"
        if report["cleanup_verified"]:
            report.update(phase="complete", status="failed" if report["job_exit"] else "passed")
    except (OSError, KeyError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        report["error"] = type(exc).__name__
    report["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    print(json.dumps(report, sort_keys=True))
    return {"passed": 0, "failed": 1, "inconclusive": 2}[report["status"]]
