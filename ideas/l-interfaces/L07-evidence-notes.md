# L07 · Anchor review comments to evidence

[All plans](../README.md) · CLI, desktop, browser and IDE · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Store local annotations against run, step and artifact digest so every comment resolves to the original evidence.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing L07.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use a shared read model with no device authority. Add live input through the session owner only after review.

**Related inputs** · [C01 · Build one offline failure timeline](../c-debugging/C01-failure-timeline.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`
- [`scripts/experience/divergence.py`](../../scripts/experience/divergence.py) · `build_report`, `render_html`
- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`

## Input and expected result

Report digest, step ID, evidence digest and local note → revision-bound annotation history.

**Worked example** · Note N is attached to step 3 in bundle A. Bundle B reuses step 3 but has different bytes. Do not show N as current in B.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"annotation": ["A", 3, "digest1"], "shown": ["B", 3, "digest2"]},
  "expect": {"current_notes": []}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/evidence_notes.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_evidence_notes.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Create a private sidecar keyed by all three identifiers with a stable annotation ID, author alias and edit revision. Store it separately from immutable evidence and exclude sensitive content.
4. [ ] Validate the target on every read. Save atomically with an expected revision, escape note content in HTML and label orphaned notes without moving them automatically.
5. [ ] Create two reports with identical labels and different hashes. Add and edit a note on the first. Confirm it remains attached after reload and does not appear as an approval on the second.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · An annotation follows its original step. A rebuild never silently inherits the old approval.
- [ ] **Failure case** · Two simultaneous edits from one base revision must yield a conflict. A missing or altered target must never silently inherit the note.
- [ ] **[Project independence](../README.md#project-independence)** · Use identical labels across unrelated bundles. Bind each note to the supplied immutable evidence identity.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_contracts.py).

```sh
python3 -B -m unittest -v tests.test_experience_evidence_notes
python3 -B -m unittest -v tests.test_experience_contracts
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Playwright · trace viewer](https://playwright.dev/docs/trace-viewer) — Action timeline with UI state and network context.
- [Chromatic · baselines](https://www.chromatic.com/docs/branching-and-baselines/) — Branch-aware visual review.
