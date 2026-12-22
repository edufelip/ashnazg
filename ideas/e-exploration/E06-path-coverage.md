# E06 · Prove rare paths were reached

[All plans](../README.md) · Autonomous exploration and test design · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Add coverage goals such as observing a genuine retry page before claiming retry recovery.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing E06.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start in explicitly bounded fixture apps. A generator may propose behavior, but only approved rules can decide a pass.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_plan.py`](../../scripts/suite_plan.py) · `freeze`, `expand`
- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`
- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`

## Input and expected result

Ordered required trigger, observation and recovery event IDs per attempt → reached, missed or incomplete coverage.

**Worked example** · Events [start,success] miss recovery. Events [start,error,retry,success] cover it in the same attempt.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"attempt": 1, "events": ["start", "error", "retry", "success"]},
  "expect": {"recovery_covered": true}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/path_coverage.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_path_coverage.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Declare a required error-state marker before a retry and bind it to the same step sequence, app revision and attempt. Separate preconditions from final correctness assertions.
4. [ ] Scan ordered events using a finite-state matcher. Credit recovery only if the trigger, visible error and successful retry occur in order. Detect truncated or contradictory evidence.
5. [ ] Add an independent coverage section to the report with the first missing marker and a replayable synthetic event history.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A run with a successful first request cannot satisfy the recovery scenario.
- [ ] **Failure case** · A healthy first request and successful final screen cannot satisfy retry recovery. A marker from an older attempt cannot fill the gap.
- [ ] **[Project independence](../README.md#project-independence)** · Run a second path specification with different event labels. Coverage must follow the supplied transitions.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_plan.py).

```sh
python3 -B -m unittest -v tests.test_experience_path_coverage
python3 -B -m unittest -v tests.test_suite_plan
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Antithesis · simulation](https://antithesis.com/docs/resources/deterministic_simulation_testing/) — Controlled exploration and reproducing schedules.
- [Hypothesis · stateful testing](https://hypothesis.readthedocs.io/en/latest/stateful.html) — Sequences of rules and invariants.
