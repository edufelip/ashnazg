# F07 · Expose mixed tool and UI coverage

[All plans](../README.md) · Agent capabilities and evaluation · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Label each step by whether it used a UI control, fixture helper or service API. Declare which routes are allowed.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing F07.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Give the agent a scoped session and keep permissions, completion checks and budgets in a separate controller.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`
- [`scripts/flow_spec.py`](../../scripts/flow_spec.py) · `FlowSpec`, `parse_flow`. Parse the supplied fixture. Do not use or extend the bundled app profile lists.
- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`

## Input and expected result

Per-step required route and independently recorded executor type → observed UI, service or setup coverage.

**Worked example** · Setup inserts a record. The app shows it, but no Save action ran. A UI-required save test must stay unproved.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "required_route": "ui",
    "inserted_by": "setup",
    "observed": true,
    "actions": []
  },
  "expect": {"route_proven": false, "verified": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/route_coverage.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_route_coverage.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Extend an opt-in assertion companion file with required route such as ui, fixture_setup or service_read. Validate step IDs against the frozen flow and reject unknown routes.
4. [ ] Record route at the actual adapter boundary, never from an agent claim. Keep data seeding distinct from user input. Compare route and outcome as separate dimensions.
5. [ ] Make a direct service write and a real Save tap reach the same final fixture state. Show which route was used for each goal and reject shortcuts in UI-required cases.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A direct service write cannot satisfy a task that must prove the Save button works.
- [ ] **Failure case** · A service mutation followed by a screenshot must not satisfy the required Save gesture. Missing origin remains unverified.
- [ ] **[Project independence](../README.md#project-independence)** · Replace the required UI path with another declared action sequence. A setup-only write must still fail to prove that sequence.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_flight_recorder.py).

```sh
python3 -B -m unittest -v tests.test_experience_route_coverage
python3 -B -m unittest -v tests.test_experience_flight_recorder
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [MobileWorld](https://arxiv.org/abs/2512.19432) — User interaction and tool-augmented evaluation.
- [Appium · contexts](https://appium.io/docs/en/latest/guides/context/) — Transitions between native and web views.
