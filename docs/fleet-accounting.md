# Owned process-tree accounting

`scripts/fleet_accounting.py` is a bounded Linux `/proc` observer for I61
evidence. It accounts only for roots supplied by the caller as a PID plus the
root's `/proc/<pid>/stat` start-time jiffies. It does not search by process
name, attach to a device, or discover an unowned service. A reused PID fails
the identity check and produces an `unknown` sample.

## Command

Run it as a module from the repository root. Repeat `--group` for owned worker
roots and `--shared` for explicitly owned shared services such as Metro, a mock
server or a GPU helper. The `START_TIME` value is field 22 of that process's
`/proc/<pid>/stat`; the helper below prints the exact identity needed by the
command:

```sh
python3 - <<'PY' "$METRO_PID"
import sys
from scripts.fleet_accounting import process_identity

identity = process_identity(int(sys.argv[1]))
if identity is None:
    raise SystemExit("process is not present")
print(f"{identity['pid']}:{identity['start_time']}")
PY
```

With those identities captured before the run:

```sh
python3 -B -m scripts.fleet_accounting \
  --group worker-a="$WORKER_A_PID:$WORKER_A_START" \
  --group worker-b="$WORKER_B_PID:$WORKER_B_START" \
  --shared metro="$METRO_PID:$METRO_START" \
  --shared mock="$MOCK_PID:$MOCK_START" \
  --duration 30 --interval .2 --output "$OUT/fleet-accounting.json"
```

The command is bounded to 3,600 seconds, 8,192 samples and 2,000,000
process-member rows. It returns 0 only when every sample is observed and 2
when any sample is unknown. Invalid arguments fail before procfs access. Use a
new private output path; the JSON can contain command lines, cgroup paths and
owned service identifiers.

## Evidence semantics

Each sample contains `groups`, `processes`, `totals` and a monotonic
`at_ns`. Process identity is `(pid, start_time)`. Descendants are discovered
from current PID/PPID relationships, and the observer rereads each member
before accepting its counters. A member that disappears, changes start time,
cannot be read, or is hidden by a bounded inventory is retained as a missing
member and makes that group and sample `unknown`. Unknown CPU, memory and I/O
values are `null`; they are never reported as zero.

The counters are cumulative Linux process counters:

- `cpu_ns` is user plus system CPU ticks converted with `SC_CLK_TCK`.
- `rss_bytes` is resident memory from `/proc/<pid>/statm`; it is not PSS and
  shared pages are not apportioned.
- `rchar_bytes`/`wchar_bytes` are process I/O syscall bytes, while
  `read_bytes`/`write_bytes` are the kernel's storage counters.

If a process appears in an owned worker tree and a shared-service tree, its
identity is read once and included once in `totals`. Group rows still show the
membership and mark it `shared`; `deduplicated_processes` reports the overlap.
Do not add group totals together. The aggregate remains host/process-tree
evidence, not a claim that a worker exclusively caused shared-service cost.

## Focused verification

The test uses only short-lived Python subprocesses created by the test itself.
It verifies descendant discovery, real CPU/RSS/I/O counters, PID/start-time
refusal, shared-process deduplication and the standalone command:

```sh
python3 -B -m unittest discover -s tests -p 'test_fleet_accounting.py' -v
```

This module is intentionally not wired into `fleet_benchmark.py` in this
change. The suite runner's whole-host sampler remains strict and unchanged;
the parent coordinator can retain this JSON as a separate process-tree and
shared-service sidecar, then join it to the same monotonic run interval.

## Remaining I61 scope

This task does not run against Metro or any other existing service, perform the
30-second idle-baseline protocol, attribute GPU helpers, or add macOS physical
footprint collection. The next authorized run should provide only services
owned by that run, retain their PID/start-time identities, and mark any
service that exits during the interval unknown rather than dropping it.
