# F04 · Measure cost per correct task

[All plans](../README.md) · Agent capabilities and evaluation · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Track model calls, context bytes, billed tokens when available, device time and verified outcomes by policy.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing F04.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Give the agent a scoped session and keep permissions, completion checks and budgets in a separate controller.

This extends [I46](../../docs/superpowers/plans/2026-12-21-ashnazg/controls.md#i46). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`
- [`scripts/fleet_accounting.py`](../../scripts/fleet_accounting.py) · `process_identity`, `observe`
- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`

## Input and expected result

Model-call receipts, provider usage when available, raw context bytes, wall times and verified goal IDs → cost and coverage by policy.

**Worked example** · A 100-token success and 40-token failed run with one verified goal cost 140 observed tokens per goal before pricing.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "attempts": [{"tokens": 100, "verified": true}, {"tokens": 40, "verified": false}]
  },
  "expect": {"observed_tokens": 140, "verified_goals": 1, "tokens_per_goal": 140}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/cost_per_goal.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_cost_per_goal.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Join unique call IDs to attempt identities. Record model revision, tool calls, actual serialized bytes, token counters and pricing version separately. Avoid storing prompts or screen content.
4. [ ] Account for failed, repeated and abandoned work in the numerator. Divide by distinct correctly verified goals and mark zero denominators undefined. Show partial usage separately from known charges.
5. [ ] Compare semantic-only and image-assisted policies on exactly the same frozen seeds. Include device occupancy, total calls and missing price coverage alongside cost.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Compare semantic-only and image-assisted runs on identical cases. Unknown token use stays unknown.
- [ ] **Failure case** · A runner omitting token usage cannot produce a zero-dollar estimate. A duplicate receipt must not double-charge a call.
- [ ] **[Project independence](../README.md#project-independence)** · Run two task catalogs and model pricing tables. Results must follow supplied rates and verified goals.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_flight_recorder.py).

```sh
python3 -B -m unittest -v tests.test_experience_cost_per_goal
python3 -B -m unittest -v tests.test_experience_flight_recorder
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [MobileWorld](https://arxiv.org/abs/2512.19432) — User interaction and tool-augmented evaluation.
- [Playwright · trace viewer](https://playwright.dev/docs/trace-viewer) — Action timeline with UI state and network context.
