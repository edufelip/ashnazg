# H05 · Advance fixture clocks across boundaries

[All plans](../README.md) · Resilience and app lifecycle · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Move an injected test clock through local midnight, time-zone changes, renewal and expiry. Leave host time unchanged.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing H05.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use controlled test services, local fixtures and approved debug hooks. Do not inject faults into live provider traffic.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/scenarios.py`](../../scripts/experience/scenarios.py) · `Scenario`, `run_parallel`
- [`scripts/experience/checkpoints.py`](../../scripts/experience/checkpoints.py) · `digest_manifest`, `branch_from_seed`
- [`scripts/experience/http_replay.py`](../../scripts/experience/http_replay.py) · `ReplayTransport`, `derive_seed`

## Input and expected result

Injected UTC clock, IANA zone, fixture schedule and clock revision → ordered local occurrences and business dates.

**Worked example** · On 2026-11-01 in America/New_York, 01:30 occurs twice. A once-per-local-day fixture should emit one scheduled event.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "zone": "America/New_York",
    "local_time": "2026-11-01T01:30",
    "folds": [0, 1],
    "frequency": "daily"
  },
  "expect": {"events": 1}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/fixture_clock.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_fixture_clock.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Add a per-scenario virtual clock used by the fixture service and app test adapter. Keep host time and harness deadlines monotonic and untouched. Declare behavior for skipped or repeated local times.
4. [ ] Advance across midnight, spring gap and autumn repeat. Identify occurrences by schedule ID plus intended business date. Recompute the local display only at controlled instants.
5. [ ] Use a pinned zone with a known DST transition and a UTC control. Compare the expected unique scheduled event IDs and expiry boundaries on either side of the transition.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A scheduled event appears once across a repeated local hour and expires on the intended date.
- [ ] **Failure case** · Moving the wall clock backward must never create a second scheduled event or extend a real harness timeout. Missing timezone data blocks that case.
- [ ] **[Project independence](../README.md#project-independence)** · Run an unrelated recurring event schedule under another zone. Derive expected occurrences from the supplied rule.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_scenarios.py).

```sh
python3 -B -m unittest -v tests.test_experience_fixture_clock
python3 -B -m unittest -v tests.test_experience_scenarios
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [WireMock · stateful behavior](https://wiremock.org/docs/stateful-behaviour/) — Scenario states and transitions.
- [Antithesis · simulation](https://antithesis.com/docs/resources/deterministic_simulation_testing/) — Controlled exploration and reproducing schedules.
