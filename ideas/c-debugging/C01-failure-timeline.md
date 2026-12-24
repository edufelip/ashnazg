# C01 · Build one offline failure timeline

[All plans](../README.md) · Debugging and reproduction · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Join actions, screenshots when permitted, assertions, app requests and cleanup under a shared step ID. Link the first contradictory event.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Now |
| Effort | M · 4–10 days |
| Version added | v0.4.0 |
| Date added | 2026-12-22 |
| Evidence | [Tests](../../tests/test_experience_failure_timeline.py) |

**Required when implementing C01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Extend the existing journal and verifier. Correlation needs run IDs, clock bounds and consent for richer traces.

This extends [I52](../../docs/superpowers/plans/2026-12-21-ashnazg/experience.md#i52), [I55](../../docs/superpowers/plans/2026-12-21-ashnazg/experience.md#i55). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

**Related inputs** · [B01 · Require a durable result](../b-outcomes/B01-durable-result.md) · [N01 · Normalize external test evidence](../n-ci/N01-external-results.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/divergence.py`](../../scripts/experience/divergence.py) · `build_report`, `render_html`
- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`
- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`

## Input and expected result

One verified attempt plus optional outcome, request, frame and cleanup records → ordered events, first contradiction and omitted evidence.

Join records by `(run_id, case, replica, attempt, generation, step)`. Use the same selector as L01, extracting it into a shared module if this lands first. With `step=save.count` selected, show expected 1, actual 0, runner passed and outcome failed. Do not replace the existing two-bundle comparison.

**Worked example** · Frame color differs at step 1. The saved count is wrong at step 3. Lead with step 3 and retain step 1 in the timeline.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "events": [[1, "frame_color_changed"], [3, "save.count", "failed"]],
    "image": null
  },
  "expect": {"first_discrepancy": "save.count", "step": 3, "image": "missing"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/failure_timeline.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_failure_timeline.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Load native bundles through existing verification and imported ones through their own parser. Keep run, case, replica, attempt and generation together. Reject mixed attempts. Join on step ID and sequence within a clock domain.
4. [x] Extend the HTML report renderer with an escaped, offline timeline. Prefer failed required predicates over unrelated image changes. Show timestamps, source, missing markers and withheld attachments explicitly.
5. [ ] Open a synthetic lost-write result without networking. Selecting a step must update all panes. Share the first-contradiction selection logic with terminal output and check both on the same data.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · On a lost write, the viewer points to the missing commit even if an earlier frame changed color.
- [x] **Failure case** · Put cosmetic frame drift before a missing save and omit the screenshot. The missing save remains first. HTML embedded in a label must display as text.
- [x] **[Project independence](../README.md#project-independence)** · Change case and step IDs and omit the images. Rank the same failed requirement first in both views using the supplied evidence.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_divergence.py).

```sh
python3 -B -m unittest -v tests.test_experience_failure_timeline
python3 -B -m unittest -v tests.test_experience_divergence
```

## Progress log

### 2026-12-22 · Offline fixtures · Unreleased

```sh
python3 -B -m unittest -v tests.test_experience_failure_timeline tests.test_experience_divergence
python3 -B -m scripts.experience timeline examples/explain/dropped-write.json --html /tmp/timeline.html
```

Implemented `scripts/experience/failure_timeline.py` sharing `scripts/experience/discrepancy.py`
with L01 while leaving `divergence.py` two-bundle comparison unchanged. Verified strict
`(run_id, case_id, replica, attempt, generation)` attempt isolation, native verified bundle
loading with tamper rejection, cross-clock flagging, failed-requirement priority over
earlier cosmetic frame drift, withheld/missing attachment markers, and escaped zero-network
HTML rendering with multi-pane step selection. No browser automation or live device was run.

### 2026-12-24 · Release review · v0.4.0

Reopened step 5. The tests check the generated HTML, and no browser selected a step. Next: open the lost-write result offline and confirm that each pane updates.

## References

- [Playwright · trace viewer](https://playwright.dev/docs/trace-viewer) — Action timeline with UI state and network context.
- [OpenTelemetry · traces](https://opentelemetry.io/docs/concepts/signals/traces/) — Spans, events and links.
