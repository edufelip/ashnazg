# Parallel test scheduling implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Divide or replicate an exact set of journeys across owned workers without losing a test, crossing session boundaries or exhausting the host.

**Architecture:** A local coordinator expands a frozen manifest, then workers request one runnable case at a time. The Rust session authority owns resource reservations and dispatch rights. Python manages test order and evidence, never direct device access.

**Tech Stack:** Rust, clap, Python 3.10+ standard library, unittest, deterministic clock and process fakes.

---

[Program and interfaces](../2026-12-21-ashnazg.md) · [Sessions](sessions.md) · [Pool](pool.md) · [Evidence](evidence.md)

Each task starts with an offline policy and finishes with a separate integration check. Land worker selection without a device. Keep parallel admission disabled until both session isolation and the shared budget pass. All new commands below are proposed.

## File ownership

| File | Responsibility |
|---|---|
| Create `scripts/suite_plan.py` and `tests/test_suite_plan.py` | Freeze a plan and assign IDs. No imports from a platform driver. |
| Create `scripts/suite_queue.py` and `tests/test_suite_queue.py` | Deterministic ordering of ready cases, dependencies and resource keys. |
| Create `scripts/suite_runner.py` and `tests/test_suite_runner.py` | Worker orchestration, cancellation, append-only dispatch log, record handoff. |
| Create `src/admission.rs` and `src/admission/tests.rs` | One local reservation ledger shared by all cooperating commands under the same user. Register in `src/lib.rs`. |
| Create `src/suite.rs` and modify `src/main.rs` at `CommandLine` and `run` | Typed `test` command. Coordinate changes to the command enum with the session owner. |
| Create `docs/parallel-testing.md` | Manifest, limits, cancellation, split vs repeat and examples. |

<a id="i17"></a>
## Task S1 · Freeze the work before requesting devices

- [ ] Add these cases to `tests/test_suite_plan.py`. Run `python3 -B -m unittest discover -s tests -p 'test_suite_plan.py' -v`. Expect import failure first.

```python
import unittest
from scripts.suite_plan import expand

class PlanTests(unittest.TestCase):
    def test_identity_and_count(self):
        cases = [f"flow-{i}" for i in range(8)]
        self.assertEqual(expand(cases, 4, "split"), tuple((c, 0) for c in cases))
        repeated = expand(cases, 4, "repeat")
        self.assertEqual(len(repeated), 32)
        self.assertEqual(set(repeated), {(c, r) for c in cases for r in range(4)})

    def test_bad_manifest_fails_before_launch(self):
        for cases, count, mode in [([], 1, "split"), (["a", "a"], 1, "split"),
                                    (["a"], 0, "split"), (["a"], 4, "other")]:
            with self.assertRaises(ValueError):
                expand(cases, count, mode)
```

- [ ] Start `scripts/suite_plan.py` with this pure expansion rule. Validate identifiers before using any path. Preserve the requested worker count for repeat even if fewer physical slots are free.

```python
import re

def expand(cases, workers, strategy):
    names = tuple(cases)
    if type(workers) is not int or workers < 1 or strategy not in ("split", "repeat"):
        raise ValueError("invalid worker count or strategy")
    if not names or any(not isinstance(n, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", n) for n in names):
        raise ValueError("invalid case ID")
    if len(set(names)) != len(names):
        raise ValueError("duplicate case ID")
    repeats = workers if strategy == "repeat" else 1
    return tuple((name, replica) for replica in range(repeats) for name in names)
```

- [ ] Re-run the test command. Both tests pass. Add strict upper bounds to the front end before expansion, initially 64 slots, 10,000 input cases and 100,000 expanded entries. Enforce these again at the library boundary and test each boundary and its successor.
- [ ] Resolve `--workers auto` once at planning time from S3. Require an explicit count for `--repeat`, unless the user supplies a separate replica count. Disallow both strategies together. A split uses one copy of each case. A repeat uses one complete suite per logical replica, with distinct state for each replica. If concurrency falls, queue remaining replicas and report the actual peak.
- [ ] Read versioned flows via [I69](ios.md#i69). Reject missing cases, cycles, unsupported required capabilities, duplicate assertions, ambiguous fixtures, zero required assertions and paths outside the suite before leasing. Dependencies refer to the same replica. Treat a stateful chain as one case containing ordered steps. Each independent case starts from its declared clean seed.
- [ ] Persist `manifest.json` once in a new private run directory. Bind ordered case and replica pairs to assertion IDs, scenario, flow, APK, bundle, dataset, compiler and profile digests, requested slots and strategy. Hash exact bytes with SHA-256, verify at worker handoff and [E1](evidence.md#i57) aggregation. Generate file names from run-local numeric indexes. Reject stale or changed input. Commit boundary — `feat(suite): pin split and repeat manifests`.

<a id="i18"></a>
<a id="i22"></a>
<a id="i24"></a>
## Task S2 · Prefer long ready work without breaking dependencies

- [ ] Add these clock-free fixtures in `tests/test_suite_queue.py`. Run `python3 -B -m unittest discover -s tests -p 'test_suite_queue.py' -v` and confirm a missing module.

```python
import unittest
from scripts.suite_queue import Job, pick

class QueueTests(unittest.TestCase):
    def test_resources_and_history(self):
        jobs = (Job("slow", 90, locks=("acct",)), Job("free", 20),
                Job("child", 100, needs=("slow",)))
        self.assertEqual(pick(jobs, set(), {"acct"}).key, "free")
        self.assertEqual(pick(jobs, set(), set()).key, "slow")
        self.assertIsNone(pick(jobs[2:], set(), set()))
        self.assertEqual(pick(jobs[2:], {"slow"}, set()).key, "child")

    def test_ties_ignore_filesystem_order(self):
        self.assertEqual(pick([Job("z", 1), Job("a", 1)], set(), set()).key, "a")
```

- [ ] Add this decision function to `scripts/suite_queue.py`. Supply a single replica's pending set, or use run-local keys unique across replicas. Never let two replicas claim the same exclusive account key.

```python
from dataclasses import dataclass

@dataclass(frozen=True)
class Job:
    key: str
    estimate_ms: int
    needs: tuple[str, ...] = ()
    locks: tuple[str, ...] = ()

def pick(pending, succeeded, held):
    eligible = (j for j in pending if succeeded.issuperset(j.needs)
                and held.isdisjoint(j.locks))
    return min(eligible, key=lambda j: (-j.estimate_ms, j.key), default=None)
```

- [ ] Re-run the queue tests. Expect both green. Add a virtual-time case with durations `[9, 8, 1, 1, 1]` on two slots. Expect completion at 10 time units with dynamic selection. Compare against the fixed partition `[9,8]` and `[1,1,1]` at 17. Verify no running job migrates when estimates change.
- [ ] Index the last 20 complete first attempts by host class, backend version, profile, app build family, case definition digest and seed. Use median milliseconds, a positive suite median for unseen cases, then 1 if all are new. Ignore malformed history. Use a stable tie-break by key. Write history separately after the verdict.
- [ ] On each completion or capacity change, recompute only unstarted work. Under the coordinator lock mark the selected key reserving, then acquire all sorted resource keys and capacity atomically through S3. On refusal put only undispatched work back. Distinguish waiting from a failed prerequisite. Mark dependents blocked with the failed prerequisite ID and close their receipts.
- [ ] Test two suites fighting over one mock account and a third independent case. Check that the conflicting intervals never overlap, the independent case starts immediately, and failed setup releases the reservation after verified teardown. Commit boundary — `feat(suite): schedule longest ready cases within exclusive resources`.

<a id="i19"></a>
<a id="i20"></a>
<a id="i21"></a>
<a id="i23"></a>
## Task S3 · Admit workers within a shared budget

- [ ] Add `#[cfg(test)] mod tests;` to `src/admission.rs` and put the following test in `src/admission/tests.rs`. Register `pub mod admission;` in `src/lib.rs`. Run `cargo test --locked --lib admission::tests`. Expect unresolved `free_slots`.

```rust
use super::free_slots;

#[test]
fn admission_never_evicts_a_worker_or_spends_the_reserve() {
    assert_eq!(free_slots(6, 4, 2, 1, 6, 2, false), 1);
    assert_eq!(free_slots(6, 4, 2, 0, 6, 2, false), 2);
    assert_eq!(free_slots(6, 4, 4, 1, 6, 2, false), 0);
    assert_eq!(free_slots(6, 4, 1, 0, 6, 2, true), 0);
    assert_eq!(free_slots(6, 4, 1, 0, 6, 0, false), 0);
}
```

- [ ] Implement this pure incremental admission rule. `headroom` already excludes the protected memory floor and committed allocations absent from the latest sample. `cap` is the configured maximum, bounded by CPU and any required GPU capacity. `held` includes booting, running, resetting and quarantined resources still consuming capacity.

```rust
pub fn free_slots(
    requested: u64, cap: u64, held: u64, reserve: u64,
    headroom: u64, per_worker: u64, pressure: bool,
) -> u64 {
    if pressure || per_worker == 0 {
        return 0;
    }
    requested.min(cap.saturating_sub(held).saturating_sub(reserve))
        .min(headroom / per_worker)
}
```

- [ ] Re-run the Rust filter. Expect one passing test. Reserve a single interactive slot on opted-in development hosts with capacity ≥2, never on a one-slot host or CI by default. An existing interactive holder consumes the reservation. A user request never preempts another lease.
- [ ] Under the session authority's private lock persist a bounded FIFO queue per project, a rotating project cursor, held resource keys and one boot permit per host by default. Serialize only the initial high-memory phase. Release the boot permit on a verified ready signal or completed disposal. Continue running healthy work during other boots. Grant all requested keys or none in one transaction. Never hold the lock across a subprocess wait.
- [ ] Refresh resource samples before admission. On Linux intersect effective CPU set and quota and use the smaller of host and cgroup headroom, accounting for ancestor caps. On macOS use host pressure and measured incremental physical footprint. Keep GPU-dependent parallel jobs at one without a qualified cost model. Missing or stale pressure data pauses automatic expansion. A bounded wait returns an explicit capacity error. Never change the host's resource limits or kill a foreign process.
- [ ] Start conservatively at one calibrated slot per backend. Use [I61](evidence.md#i61) measured incremental high-water costs, including startup bursts, and record the model version. Increase one slot at a time after three healthy samples. Shed unused warm capacity first on pressure. Preserve platform-specific limits, including the stricter x86Sim reserve. One user ledger coordinates separate invocations for that user. Other users and unrelated tools count as external load. A multi-user runner needs an explicit shared host service before claiming host-wide exclusion.
- [ ] Run two independent processes against one temporary ledger using interleaved barriers, a fake boot transport and a simulated host clock. Request four workers each at cap three. Expect at most three total, one concurrent boot, both projects served, no duplicate claims and bounded rejection under sustained pressure. Simulate a dead holder and reused PID. Capacity remains held until [I07](sessions.md#i07) verifies recovery. Commit boundary — `feat(scheduler): share reservations and limit concurrent boots`.

## Task S4 · Connect planning to the CLI

- [ ] Add CLI parser tests in `src/suite.rs` for conflicting flags, split default, nonpositive counts, unsupported profiles and no implicit device selection. Add process fakes in `tests/test_suite_runner.py` for cancellation before and after dispatch. Run `cargo test --locked --bin ashnazg suite::` and `python3 -B -m unittest discover -s tests -p 'test_suite_runner.py' -v`. Verify the new named tests run and fail for missing orchestration.
- [ ] In `src/main.rs` add `Test(suite::TestArgs)` and route it to `suite::run`. Resolve the runner from a checked development tree or a manifest-verified distribution. Until packaging is qualified, fail closed on packaged builds with no runner. Pass typed arguments, use no shell, never search a client project for executable scripts. The runner's first working path is `--plan`. Sample acceptance after adding eight independent flows under `examples/suites/eight/` with unique IDs and fixture readiness assertions:

```sh
ashnazg test examples/suites/eight --workers 4 --split --plan
ashnazg test examples/suites/eight --workers 4 --repeat --plan
```

- [ ] Require exactly 8 and 32 work entries respectively and zero runtime calls. Reject a manifest with one duplicate ID before any reservation. Have each worker consume validated input through the owning session, request one case, record the worker assignment durably before dispatch and emit its result through [I57](evidence.md#i57). Track `pending → reserving → leased → dispatched → collected → cleaned`. A crash after dispatch is an uncertain outcome. Never resume it on another worker automatically.
- [ ] Integrate [I09](pool.md#i09) only after the reset tests. On interruption stop admissions, cancel pending work, wait within backend cleanup deadlines, preserve logs and synthesize incomplete results for missing cases. Keep blocked resources quarantined until verified disposal. Run both test commands again, then `make harness-unit`. Add the two CLI outputs to `docs/parallel-testing.md`.
- [ ] On an authorized dedicated host run one, two and four workers against the same fixture, then eight only if admission permits. Test both strategies, worker interruption, distinct session counters and [E3 measurements](evidence.md#i60). Record counts and measured concurrency, including all queued and rejected work. Commit boundary — `feat(cli): run manifest-bound parallel suites`.

**Rollback.** Drain the new coordinator. Disable parallel admission and retain the existing single-session commands. Preserve original manifest, dispatch records, diagnostic files and quarantined reservations for reconciliation. An incomplete run stays incomplete.
