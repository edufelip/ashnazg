# Scheduler acceptance · 21 December 2026

This record covers the local scheduler and measurement contracts in I19–I24 and
I60–I61. These tests use local processes and synthetic roles. See the
[Android results](evidence/2026-12-21-waves/README.md) for device execution.
The process tests may skip under host pressure. A skip leaves capacity unverified.

## Fresh focused checks

| Area | Command | Result |
|---|---|---|
| Rust admission | `PATH="$HOME/.cargo/bin:$PATH" CARGO_BUILD_JOBS=2 cargo test --locked --lib admission` | 12 passed, 0 failed |
| Longest-ready queue and virtual rebalancing | `python3 -B -m unittest discover -s tests -p 'test_suite_queue.py' -v` | 4 passed, 0 failed |
| Worker orchestration, exclusivity and controlled stalls | `python3 -B -m unittest discover -s tests -p 'test_suite_runner.py' -v` | 20 passed, 0 failed |
| Android lifecycle/status sidecars | `python3 -B -m unittest discover -s tests -p 'test_suite_android*.py' -v` | 11 passed, 0 failed |
| Host sampling and effective concurrency | `python3 -B -m unittest discover -s tests -p 'test_fleet_benchmark.py' -v` | 4 passed, 0 failed |
| Separate CLI invocations | `ASHNAZG_BIN="$PWD/target/debug/ashnazg" python3 -B -m unittest discover -s tests -p 'test_admission_processes.py' -v` | 10 passed with no skips, including fixture identity refusal followed by verified release |

The Rust checks cover incremental headroom, CPU-mask and ancestor-quota
intersection, pressure refusal, the interactive reserve, exclusive resource
keys, the one-boot rule, healthy work during another boot and a persisted
rotating project cursor. The Python checks cover longest-ready selection,
dynamic straggler rebalancing without migration or duplicate dispatch,
dependency blocking, cancellation, and releasing a setup reservation only
after verified teardown. Android lifecycle timestamps and host accounting are
also covered offline. These checks use no device.

The reported generic `limit.memory` is incremental headroom for an already
booted fixture worker. It is bounded by the smallest observed cgroup-v2
`memory.max`/`memory.high` ceiling minus that scope's current usage at every
ancestor, including the cgroup root, then the protected host floor. A kernel
hierarchy root may omit controller files. The sampler still honors any
limits it exposes and refuses to infer unlimited capacity from missing files
in a child scope. The staged emulator launcher takes a fresh sample under
its exclusive boot permit and requires its separately declared 4,608 MiB scope
budget. If the scope or pressure sample is unavailable, admission stays at the
single conservative baseline. A missing sample cannot qualify a startup.

## Separate-process probe

During a pressure-free sample, two independent `ashnazg capacity --hold`
processes used one temporary `HOME` and ledger. The observed sample was
`cap=8`, `memory=7,708,135,424`, `pressure=false`, `reserve=0`; project A
received a lease in 7.195 ms, project B received a distinct lease 309.077 ms
later (after A's `ready` signal), and both `released` successfully. The final
ledger was `held=[]`, `queue=[]`, `last=project-b`.

With the first process intentionally left in its booting phase, the second
project timed out after 1,062.790 ms with `Error: capacity unavailable`. The
first process was then stopped without a ready signal; the ledger retained its
single entry with `booting=true`. This is the required quarantine behavior:
an unverified startup does not free the boot permit or capacity for takeover.

An initial sample reported pressure and no available slots. A subsequent
[process test](../tests/test_admission_processes.py) on the same host used an
isolated local ledger and the development reserve policy. With the batch
slots occupied, another batch client timed out, then the interactive client
started while all earlier clients still held their leases. No client was
evicted. The final held and queued counts were both zero.

One test held an application key and a synthetic role key. A separate
project using that role timed out while a third project acquired an unrelated
key. Once the first holder released the role, the second project successfully
acquired it. These are real CLI processes with synthetic resource names.
They do not measure account service behavior or OS-wide exclusion.

Three checks exercise [targeted recovery](sessions.md#admission-reconciliation).
Reconciliation refused to release a live owner. The dead-holder test required
a matching local verifier receipt. A mismatched receipt quarantined the
target and a corrected receipt cleared that entry. The disposable holders in these
checks own no real guest. The tests establish the ledger transitions only.

### Supervisor loss while waiting

During one [live repeat](evidence/2026-12-21-waves/isolation-quality.json),
the supervisor exited while both helpers were queued. One helper later
acquired a lease that no worker could receive. The run remained incomplete
at six of 16 cases. Independent disposal checks reconciled that exact lease.

The scheduler now checks the grant pipe under the ledger lock immediately
before admission. A disconnected reader cancels the pending request.
A later transaction can drop a dead waiter or one with a reused PID.
Uncertain process identity leaves the request subject to its normal timeout.
The check cannot prevent disconnection after admission. An admitted slot
remains charged until verified release or targeted recovery.

Two [process regressions](../tests/test_admission_processes.py) cover a
reader missing at startup, a reader lost during the wait and a killed
helper. The tests verify that the existing booting reservation stays intact.

## Measurement contract

The runner keeps strict result, recording and cleanup receipts unchanged. An
Android worker may additionally emit an identity-bound `N.timing.json` sidecar
with `monotonic_ns` event timestamps for request through cleanup and an explicit
`unmeasured` list. Admission timeouts are retained as timestamped timeout
records; no missing lifecycle phase is upgraded to a success claim. The same
runner writes `history.json` only after the verdict and summary are persisted;
only verified, passed, first attempts with matching host class, backend version,
profile, app build family, flow digest and seed are eligible for the bounded
history median.

`host-samples.json` samples the current host every 200 ms while the suite is
running. Its optional cgroup fields and effective concurrency remain unknown
when the kernel does not expose them. The summary reports requested and
observed worker overlap, refusal count and a `capacity_shadow` projection; it
does not turn a host sample into an admission guarantee. Preboot, pool refill
and a cooldown interval remain explicitly unmeasured in this runner window.

## Remaining qualification

The 2 GiB estimate for work on an already booted device still needs
calibration. The [AVD launcher](android-avd-baseline.md) separately checks
that all 4,608 MiB of its scope ceiling fit above the protected floor
before starting a new emulator. The [staged trials](evidence/2026-12-21-waves/avd-trials.json)
measure real cold boots, snapshot restores and disposal. They do not
measure pool replenishment. These results do not change
automatic routing or backend eligibility. For an authorized dedicated-host
trial, rebuild the CLI after changing the embedded Python modules, then follow
the explicit-serial execution command in `docs/parallel-testing.md`; retain
the new output directory's `summary.json`, `host-samples.json`, timing
sidecars, and verifier identity for offline review.
