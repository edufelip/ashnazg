# L06 · Review a PR without booting a device

[All plans](../README.md) · CLI, desktop, browser and IDE · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Package a static walkthrough with changed steps, redacted screenshots, version and terminal verdict.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-23 |
| Evidence | [`scripts/experience/static_review.py`](../../scripts/experience/static_review.py) · [`tests/test_experience_static_review.py`](../../tests/test_experience_static_review.py) · [`examples/review/static-review.json`](../../examples/review/static-review.json) |

**Required when implementing L06.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use a shared read model with no device authority. Add live input through the session owner only after review.

**Related inputs** · [C01 · Build one offline failure timeline](../c-debugging/C01-failure-timeline.md) · [C08 · Show who can see each artifact](../c-debugging/C08-export-preview.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/divergence.py`](../../scripts/experience/divergence.py) · `build_report`, `render_html`
- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`

## Input and expected result

Base and candidate digests, redacted events, selected screenshots and terminal verdict → portable offline walkthrough.

**Worked example** · A changed color precedes an assertion failure. The offline review selects the failed assertion even with its image withheld.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"events": ["color_change", "assertion_failed"], "frame": "withheld"},
  "expect": {"selected_index": 1, "visible_placeholder": "withheld"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/static_review.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_static_review.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Use diff_bundles on approved artifacts. Preserve build identity, original verification status and changed step ordering. Source media from the reviewed export only.
4. [x] Emit one static HTML document with escaped strings and bundled assets. Include first divergence, side-by-side selected frames, missing evidence and a prominent offline label. Avoid runner URLs or credentials.
5. [x] Open with networking disabled on narrow and desktop layouts. Navigate from each difference to the exact assertion and verify the unchanged case is still discoverable.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · An offline reviewer opens the package without any runner credential and can locate a seeded regression.
- [x] **Failure case** · An HTML-shaped log entry must render as text. A missing image must not fall back to fetching the live runner.
- [x] **[Project independence](../README.md#project-independence)** · Open a report from a different workspace offline without the app source or a local device. Preserve the failed step and attachment status.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_divergence.py).

```sh
python3 -B -m unittest -v tests.test_experience_static_review
python3 -B -m unittest -v tests.test_experience_divergence
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- 2026-12-23 · Implemented `scripts/experience/static_review.py`, CLI subcommand `python3 -B -m scripts.experience static-review [--html FILE]`, fixture `examples/review/static-review.json`, and `tests/test_experience_static_review.py`. Verified offline in-memory evaluation, zero-network escaped HTML rendering with CSP and responsive narrow/desktop CSS, behavioral-failure selection over earlier visual changes even when frames are withheld/missing, runner-URL/credential scrubbing, `diff_bundles`/`build_report` integration, project independence (`org.acme.ledger-mobile`), and determinism across `PYTHONHASHSEED=1` vs `2` (`live_execution: "not_performed"`). Live browser opening remains a static HTML output check in unit tests rather than a headed browser run.

## References

- [Limrun · PR previews](https://docs.limrun.com/ci/pr-previews) — Browser previews and saved state on supported flows.
- [Playwright · trace viewer](https://playwright.dev/docs/trace-viewer) — Action timeline with UI state and network context.
