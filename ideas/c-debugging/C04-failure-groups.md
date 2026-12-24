# C04 · Group repeated failures by cause

[All plans](../README.md) · Debugging and reproduction · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Cluster failures using stage, stable stack locations, request class and failed requirement. Preserve each attempt.

| Tracking | Value |
| --- | --- |
| Status | Implemented |
| Priority | Later |
| Effort | S · 1–3 days |
| Version added | v0.4.0 |
| Date added | 2026-12-23 |
| Evidence | [tests/test_experience_failure_groups.py](../../tests/test_experience_failure_groups.py) |

**Required when implementing C04.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Extend the existing journal and verifier. Correlation needs run IDs, clock bounds and consent for richer traces.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/divergence.py`](../../scripts/experience/divergence.py) · `build_report`, `render_html`
- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`
- [`scripts/experience/minimize.py`](../../scripts/experience/minimize.py) · `failure_contract`, `minimize_case`

## Input and expected result

Failed case records containing stage, assertion ID, stack symbols and normalized route class → stable cluster keys and member lists.

**Worked example** · English and Portuguese failures share assertion save.count and stack location Store.save. Group them apart from auth.expired.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "failures": [
      ["en", "save.count", "Store.save"],
      ["pt", "save.count", "Store.save"],
      ["en", "auth.expired", "Auth.check"]
    ]
  },
  "expect": {"group_sizes": [2, 1]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/failure_groups.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_failure_groups.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Normalize build paths, varying digits in request IDs and localization only where a stable typed key is available. Preserve exception class, app stack symbols, endpoint template and assertion ID.
4. [x] Hash canonical versioned fields. Keep unknown signatures separate and group by build family when symbol information differs. Sort members by attempt then case identity.
5. [x] Generate a local summary with a link back to each attempt and separate first-attempt and recovery counts. Test three languages for one failure.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · One crash across three languages groups together while a second error on the same screen stays separate.
- [x] **Failure case** · Two errors on the same screen with different failed assertions must form two groups. Missing stack data may not merge all unknown failures.
- [x] **[Project independence](../README.md#project-independence)** · Use the same assertion label in two independent namespaces. Keep the groups isolated unless the caller explicitly compares those runs.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_divergence.py).

```sh
python3 -B -m unittest -v tests.test_experience_failure_groups
python3 -B -m unittest -v tests.test_experience_divergence
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-23** · Implemented offline failure grouper in `scripts/experience/failure_groups.py` (`evaluate`, `render_summary`, symlink/ancestor/size-safe `load_request`, atomic `0o600` `write_report_atomic`), fixture in `examples/debugging/failure-groups.json`, and tests in `tests/test_experience_failure_groups.py`.
  - Fail-then-pass TDD: `timeout 60s python3 -B -m unittest -v tests.test_experience_failure_groups` failed first with `ImportError: cannot import name 'failure_groups' from 'scripts.experience'`, then passed after implementation (`Ran 11 tests in 0.005s — OK`).
  - Regression: `timeout 60s python3 -B -m unittest -v tests.test_experience_divergence` passed (`Ran 11 tests in 0.007s — OK`).
  - Untested paths: CLI wiring in `scripts/experience/__main__.py` and live device execution were intentionally out of scope (`live_execution: "not_performed"`).

## References

- [OpenTelemetry · traces](https://opentelemetry.io/docs/concepts/signals/traces/) — Spans, events and links.
- [Expo Simulators](https://docs.expo.dev/eas/simulators/how-to/capture-evidence/) — Session activity, logs, recordings and request inspection.
