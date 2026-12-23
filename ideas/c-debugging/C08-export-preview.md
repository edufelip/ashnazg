# C08 · Show who can see each artifact

[All plans](../README.md) · Debugging and reproduction · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Preview a redacted issue attachment alongside an inventory of omitted data and expiry.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | S · 1–3 days |
| Version added | Unreleased |
| Date added | 2026-12-23 |
| Evidence | [tests/test_experience_export_preview.py](../../tests/test_experience_export_preview.py) |

**Required when implementing C08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Extend the existing journal and verifier. Correlation needs run IDs, clock bounds and consent for richer traces.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`
- [`scripts/experience/divergence.py`](../../scripts/experience/divergence.py) · `build_report`, `render_html`

## Input and expected result

Artifact inventory with type, audience and expiry → preview, exportable copies and omission reasons.

**Worked example** · Put TEST_SECRET_719 in a URL query, a trace and a frame. Search the exported bytes and filenames for zero occurrences.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "marker": "TEST_SECRET_719",
    "placements": ["query", "trace", "frame"],
    "frame_policy": "omit"
  },
  "expect": {"exported_marker_count": 0, "unsafe_names": []}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/export_preview.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_export_preview.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Define an explicit public-field allowlist for fixture reports. Strip user info, query strings, free-form logs, account data and local paths. Withhold raw images unless separately reviewed.
4. [x] Build preview and archive from the same redacted immutable bytes. Render text safely. List type, byte count and reason for every withheld item without copying its contents.
5. [x] Place unique synthetic canaries in nested text, URLs, filenames, metadata and a raw image. Scan every exported member for these markers. Confirm the preview digest matches the export.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · Seed a secret in text, a frame and a URL. Export contains none of it and names all withheld fields.
- [x] **Failure case** · An unrecognized attachment or redaction exception must withhold it. Never fall back to copying the original when sanitization fails.
- [x] **[Project independence](../README.md#project-independence)** · Seed a second bundle with different private field names and paths. Enforce the supplied redaction policy on every export.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_flight_recorder.py).

```sh
python3 -B -m unittest -v tests.test_experience_export_preview
python3 -B -m unittest -v tests.test_experience_flight_recorder
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-23** · Implemented pure in-memory `scripts/experience/export_preview.py` (`evaluate`), added worked example `examples/debugging/export-preview.json`, and added unit tests in `tests/test_experience_export_preview.py`. Offline unit tests (`tests.test_experience_export_preview` and `tests.test_experience_flight_recorder`) passed; live issue-tracker upload remains untested.

## References

- [Sentry · replay privacy](https://docs.sentry.io/platforms/android/session-replay/privacy/) — Masking limitations on custom-drawn content.
- [Playwright · trace viewer](https://playwright.dev/docs/trace-viewer) — Action timeline with UI state and network context.
