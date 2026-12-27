# M05 · Own the simulation of app dependencies

[All plans](../README.md) · Runtime architecture · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Prototype deterministic test time, network events and fixture state for owned builds before writing a mobile OS engine.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Lab |
| Effort | X · longer or unresolved |
| Version added | Unreleased |
| Date added | 2026-12-26 |
| Evidence | [`scripts/workflows/backend.py`](../../scripts/workflows/backend.py) · [`tests/test_workflow_backend.py`](../../tests/test_workflow_backend.py) · [`docs/workflow-backend.md`](../../docs/workflow-backend.md) |

**Required when implementing M05.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Require the same app, assertions and side effects on a reference backend. Gate experiments on licensing and trusted inputs.

This extends [I80](../../docs/superpowers/plans/2026-12-21-ashnazg.md#i80). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

**Related inputs** · [H02 · Reverse response order](../h-resilience/H02-search-order.md) · [H05 · Advance fixture clocks across boundaries](../h-resilience/H05-fixture-clock.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/runtime_decision.py`](../../scripts/runtime_decision.py) · `decision`
- [`scripts/experience/http_replay.py`](../../scripts/experience/http_replay.py) · `ReplayTransport`, `derive_seed`
- [`scripts/experience/scenarios.py`](../../scripts/experience/scenarios.py) · `Scenario`, `run_parallel`

## Input and expected result

Seeded fixture time, network queue and service state → versioned event schedule, replay and real-guest parity result.

**Worked example** · Release B before A twice from one schedule. The same final result and ordered event list are required for repeatability.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "schedule": ["release_B", "release_A"],
    "repeats": 2,
    "seed": 17,
    "same_initial_state": true
  },
  "expect": {"ordered_events_equal": true, "final_states_equal": true}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/workflows/backend.py` with `run(request, adapter)`. Inject a recording loopback fixture for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_workflow_backend.py` add `unittest.TestCase` coverage. Turn the worked example into a record/replay test, then add fault, concurrency and boundary cases. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Review the existing ownership decision first. Limit this experiment to app-owned dependencies. Define an injectable fixture clock, immutable state snapshots and loopback-only service routes. No new OS implementation.
4. [x] Record every request and response under stable logical times. Replay with identical inputs and deterministic ordering. Identify which events still depend on the OS or a human.
5. [ ] Repeat the race in a normal guest using the controlled service. Compare final IDs and assertions. Record integration effort on both sample apps before recommending reuse.
6. [x] Inject adapter and HTTP faults after setup. Assert fixed reasons and cleanup/reset behavior. Keep any live result separate from the fixture run.

## Verification

- [ ] **Acceptance** · Reproduce a race from its schedule and independently verify it on a normal guest. Stop if app changes dominate maintenance.
- [ ] **Failure case** · If a guest cannot reproduce the candidate or an app rewrite is required, retain a simulation-only finding and stop expansion.
- [ ] Record a go or stop decision with measured limits and missing evidence. Keep the experiment opt-in. A stop decision belongs under `Deferred` with its rationale.
- [x] **[Project independence](../README.md#project-independence)** · Replace the service routes and operation labels. Reproduce the same state transition with generic fixture keys and routes; the test does not depend on an app or account.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_runtime_decision.py).

```sh
python3 -B -m unittest -v tests.test_workflow_backend
python3 -B -m unittest -v tests.test_runtime_decision
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- 2026-12-26 · Added `scripts/workflows/backend.py` and the registered `backend` CLI contract. The loopback fixture records sanitized HTTP rows, uses a per-run logical clock and state reset, rejects public/credential-bearing inputs, and replays without opening a socket. `TMPDIR=/run/user/1000/ash-next10 python3 -B -m unittest -v tests.test_workflow_backend` passed 7 tests, including 128 deterministic fault trials, 24 concurrent isolated runs and an adapter-failure cleanup check. A normal-guest parity run, app integration and production upstream are intentionally untested; M05 remains In review.

## References

- [Antithesis · simulation](https://antithesis.com/docs/resources/deterministic_simulation_testing/) — Controlled exploration and reproducing schedules.
- [WireMock · stateful behavior](https://wiremock.org/docs/stateful-behaviour/) — Scenario states and transitions.
