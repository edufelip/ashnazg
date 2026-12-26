# Distributed device grid

`python3 -m scripts.workflows grid` schedules a bounded set of sessions over
trusted, preconfigured hosts.  It is an orchestration contract; it does not
discover devices, manufacture trust, or turn a host process into device
evidence.

The implementation supports four host families:

* `linux_android` — Linux Android emulator/guest capacity;
* `apple_silicon_android` — Apple Silicon Android capacity;
* `mac_ios` — macOS iOS simulator capacity; and
* `physical_android` / `physical_ios` — explicit physical capacity.

Each host names a capacity, capabilities, evidence scope, and runner.  A local
runner executes one argv in a private process group.  An SSH runner uses an
explicit `ssh -T -- HOST` stdio invocation and quotes every remote argv element;
it never invokes a local shell or forwards the parent environment.  The sample
configuration is [grid-hosts.json](../examples/workflows/grid-hosts.json).

## Admission and evidence

Scheduling requires a trusted host whose platform and capabilities cover the
request.  Global admission is capped at 20 sessions, and each host has its own
capacity.  Physical hosts are rejected unless both the request contains
`"physical": true` and the CLI includes `--allow-physical`.  Simulation runs
are reported as `evidence_scope: "host_simulation"`.  A physical host’s
`configured_evidence_scope: "device"` is only an eligibility/configuration
fact; a local process exit does not prove a device ran.  The runner must return
an explicit device attestation before a receipt can report
`evidence_scope: "device"` and `device_evidence: true`.  A mixed run reports
`evidence_scope: "mixed"` and keeps the per-session scope in each receipt.

For example, this runs the fixture locally and records host/simulation
evidence only:

```sh
python3 -m scripts.workflows grid \
  --config examples/workflows/grid-hosts.json \
  --session-id android-smoke-1 \
  --platform linux_android \
  --capability android --capability simulator \
  --command python3 examples/workflows/grid_worker.py --sleep-ms 25 --marker smoke
```

The command, environment, and child output are not included in receipts.
Output is bounded and represented by byte counts and SHA-256 digests.  Host
endpoints are also omitted from public host summaries.

For a batch, replace `--command` with `--requests` and pass either an inline
JSON array or a path to one.  Each object contains `session_id`, `command` (an
argv array), and optional `platform`, `capabilities`, `timeout`, `locks`, and
`physical` fields:

```sh
python3 -m scripts.workflows grid \
  --config examples/workflows/grid-hosts.json \
  --max-sessions 20 \
  --requests '[{"session_id":"smoke-1","platform":"linux_android","capabilities":["android"],"command":["python3","examples/workflows/grid_worker.py"]}]'
```

Local Python fixture paths are resolved from the invoking checkout before the
worker changes into its private cwd.  Remote commands remain remote argv and
are not resolved against the local checkout.

## Leases, fencing, and recovery

SSH scheduling requires an explicit, persistent `--workspace`. Reuse that
directory and the same host IDs for every invocation against the same pool.
Only one scheduler or recovery process can hold a workspace lock at a time.
Session directories are created exclusively. A collision blocks launch and
leaves the existing files untouched.
An outstanding lease blocks reuse of its host until recovery. Recovery checks
the recorded lease, session marker and directory before deleting local state.

Every admitted session receives a unique lease ID and monotonically increasing
fencing token.  A private marker binds the token to the host, session, runner,
owner PID, and child PID.  The runner must prove the child process group is
gone; the scheduler then rechecks the marker before releasing the lease.  A
tampered marker, an unverified stop, or a lost SSH transport keeps the lease
held and quarantines that host.  This prevents a stale session from racing a
new assignment.

Recovery is conservative and never signals a PID.  It removes only a local
marker whose owner and child are both dead (using Linux PID start times when
available).  SSH markers are always preserved because a transport drop does
not prove that the remote process stopped:

```sh
python3 -m scripts.workflows grid --recover --workspace /path/to/private/grid
```

The recovery report separates `removed`, `preserved`, and `uncertain` markers.
An operator must verify a preserved remote lease out of band before deleting
its state.

## Content-addressed build cache

`BuildCache` stores private artifacts under their SHA-256 digest.  Writes are
atomic, duplicate writes are idempotent, reads rehash the artifact, and
materialization requires a fresh destination.  A request can pin a digest with
`--build-digest`; admission fails closed if that object is absent.

```python
from pathlib import Path
from scripts.workflows.grid import BuildCache

cache = BuildCache(Path(".grid-cache"))
digest = cache.put_file(Path("agent.apk"))
cache.materialize(digest, Path("private-copy.apk"))
```

## Scope of verification

`tests/test_workflow_grid.py` runs actual local isolated worker processes,
including a 20-session overlap stress case, admission/capability checks,
secret-output hashing, cache verification, fencing tamper cases, and local/SSH
recovery cases.  Those tests are host-process evidence, including the physical
opt-in case without device attestation.  They do not connect to SSH, start
Android emulators, boot Apple simulators, or exercise physical devices.  A
production device qualification still needs an independently attested device
receipt returned by the runner.
