# M05 · Own the simulation of app dependencies

[All plans](../README.md) · Runtime architecture · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Prototype deterministic test time, network events and fixture state for owned builds before writing a mobile OS engine.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Lab |
| Effort | X · longer or unresolved |
| Version added | — |
| Date added | — |
| Evidence | — |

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

1. [ ] Create `scripts/dependency_sim.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_dependency_sim.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Review the existing ownership decision first. Limit this experiment to app-owned dependencies. Define one search race with an injectable clock, response barrier and immutable state snapshots. No new OS implementation.
4. [ ] Record every enqueue, release and commit under stable logical times. Replay with identical inputs and a deterministic tie-break. Identify which events still depend on the OS or a human.
5. [ ] Repeat the race in a normal guest using the controlled service. Compare final IDs and assertions. Record integration effort on both sample apps before recommending reuse.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · Reproduce a race from its schedule and independently verify it on a normal guest. Stop if app changes dominate maintenance.
- [ ] **Failure case** · If a guest cannot reproduce the candidate or an app rewrite is required, retain a simulation-only finding and stop expansion.
- [ ] Record a go or stop decision with measured limits and missing evidence. Keep the experiment opt-in. A stop decision belongs under `Deferred` with its rationale.
- [ ] **[Project independence](../README.md#project-independence)** · Replace the service routes and operation labels. Reproduce the same race using the supplied event ordering.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_runtime_decision.py).

```sh
python3 -B -m unittest -v tests.test_dependency_sim
python3 -B -m unittest -v tests.test_runtime_decision
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Antithesis · simulation](https://antithesis.com/docs/resources/deterministic_simulation_testing/) — Controlled exploration and reproducing schedules.
- [WireMock · stateful behavior](https://wiremock.org/docs/stateful-behaviour/) — Scenario states and transitions.
