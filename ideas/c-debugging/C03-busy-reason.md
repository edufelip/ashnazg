# C03 · Explain why an app stayed busy

[All plans](../README.md) · Debugging and reproduction · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Show pending animation, timer, request or JS work at the timeout using available app diagnostics.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing C03.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Extend the existing journal and verifier. Correlation needs run IDs, clock bounds and consent for richer traces.

Read these existing files in order. Paths below are relative to the repository root.

- [`tests/fixtures/experience/support.py`](../../tests/fixtures/experience/support.py) · `FakeGuest`, `FakeClock`
- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`
- [`scripts/suite_android.py`](../../scripts/suite_android.py) · `AndroidWorker`, `matches`

## Input and expected result

Sanitized Detox resource snapshots with step interval, timer IDs, JS tasks, animations and request lifetimes → pending work at timeout.

**Worked example** · Timer t1 ends at 40 ms. Request r2 is busy at the 100 ms timeout. Report r2 only.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "deadline_ms": 100,
    "end_ms": {"t1": 40, "r2": null},
    "busy_at_timeout": ["r2"]
  },
  "expect": {"busy": ["r2"]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/busy_reason.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_busy_reason.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Implement a versioned parser for a redacted sample of supported busy-resource records. Pair begin and end events and retain explicit still-busy observations. Treat unknown log formats as unavailable.
4. [ ] Intersect pending intervals with the timed-out step. Rank longest overlap and show source and duration. Do not disable synchronization or classify correlation as cause.
5. [ ] Feed a looping animation and a delayed request in separate fixture runs. Show the pending type beside the corresponding step and keep the native failure intact.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Seed a repeating timer and a stalled request separately. Identify each without disabling synchronization.
- [ ] **Failure case** · A timer cancelled before the timeout must not be blamed. A partial log provides no definitive busy list.
- [ ] **[Project independence](../README.md#project-independence)** · Parse a second sanitized resource log with different task names and request routes. Use lifecycle observations to identify pending work.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_flight_recorder.py).

```sh
python3 -B -m unittest -v tests.test_experience_busy_reason
python3 -B -m unittest -v tests.test_experience_flight_recorder
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Detox · synchronization](https://wix.github.io/Detox/docs/troubleshooting/synchronization/) — Diagnosing busy state during waits.
- [React Native DevTools](https://reactnative.dev/docs/0.83/react-native-devtools) — Performance timeline and network coverage limitations.
