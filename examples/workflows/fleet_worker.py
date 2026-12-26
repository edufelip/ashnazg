"""Deterministic local worker for the fleet orchestration exercise.

It is intentionally not a mobile driver. Its environment is private to one
fleet worker and the emitted receipt is local-process evidence only.
"""

import argparse
import json
import os
from pathlib import Path
import time


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sleep-ms", type=int, default=10)
    args = parser.parse_args()
    if not 0 <= args.sleep_ms <= 60_000:
        raise SystemExit("sleep must be between 0 and 60000 ms")
    worker = os.environ.get("ASHNAZG_FLEET_WORKER", "")
    workspace = os.environ.get("ASHNAZG_FLEET_WORKSPACE", "")
    port = os.environ.get("ASHNAZG_FLEET_PORT", "")
    if not worker or not workspace or not port or not Path(workspace).is_dir():
        raise SystemExit("fleet worker environment is incomplete")
    started_ns = time.monotonic_ns()
    time.sleep(args.sleep_ms / 1000)
    finished_ns = time.monotonic_ns()
    print(json.dumps({
        "worker_id": worker,
        "workspace": workspace,
        "port": int(port),
        "started_ns": started_ns,
        "finished_ns": finished_ns,
        "evidence_scope": "local_process",
        "device_evidence": False,
    }, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
