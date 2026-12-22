# E03 · Generate sequences from app rules

[All plans](../README.md) · Autonomous exploration and test design · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Generate valid action sequences from a supplied model of state transitions and expected invariants.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing E03.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start in explicitly bounded fixture apps. A generator may propose behavior, but only approved rules can decide a pass.

**Related inputs** · [O01 · Version fixture people and relationships](../o-fixtures/O01-fixture-people.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/scenarios.py`](../../scripts/experience/scenarios.py) · `Scenario`, `run_parallel`
- [`scripts/experience/minimize.py`](../../scripts/experience/minimize.py) · `failure_contract`, `minimize_case`
- [`scripts/experience/checkpoints.py`](../../scripts/experience/checkpoints.py) · `digest_manifest`, `branch_from_seed`

## Input and expected result

Seed, action limit and independent resource visibility model → generated operation sequence, expected visibility and counterexample.

**Worked example** · Grant access to R, go offline, edit R, revoke access elsewhere, reconnect. A previously revoked reader must have no access.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "steps": ["grant", "offline", "edit", "revoke", "reconnect"],
    "resource_key": "R",
    "reader": "A"
  },
  "expect": {"visible": {"A": []}, "unauthorized_writes": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/plan_sequences.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_plan_sequences.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Accept a set of supported operations with preconditions and state transitions as data. For this fixture define grant, edit, revoke, offline and reconnect. Maintain a reference map of resource revisions and readers independently of the service.
4. [ ] Choose valid operations with a local seeded generator, freeze the sequence and compare authorized visibility at each synchronization point. Keep offline pending state distinct from committed state.
5. [ ] Inject an offline edit that restores revoked access. Minimize only sequences that keep preconditions and the same violation. Reproduce from a fresh seed.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Detect a seeded restoration of revoked access and reproduce the exact operation order on a fresh fixture.
- [ ] **Failure case** · An edit before the first grant is invalid input. A stale local update may never grant access again after the server revocation.
- [ ] **[Project independence](../README.md#project-independence)** · Supply a second transition model with different operations and preconditions. The same generator must reproduce and minimize a seeded violation.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_scenarios.py).

```sh
python3 -B -m unittest -v tests.test_experience_plan_sequences
python3 -B -m unittest -v tests.test_experience_scenarios
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Hypothesis · stateful testing](https://hypothesis.readthedocs.io/en/latest/stateful.html) — Sequences of rules and invariants.
