# L01 · Explain a run in the terminal

[All plans](../README.md) · CLI, desktop, browser and IDE · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Show the failed user goal, first contradictory evidence, missing proof and a safe next diagnostic using the same verdict as the viewer.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Now |
| Effort | S · 1–3 days |
| Version added | Unreleased |
| Date added | 2026-12-22 |
| Evidence | [Tests](../../tests/test_experience_explain_run.py) |

**Required when implementing L01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use a shared read model with no device authority. Add live input through the session owner only after review.

**Related inputs** · [B01 · Require a durable result](../b-outcomes/B01-durable-result.md) · [N01 · Normalize external test evidence](../n-ci/N01-external-results.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`
- [`scripts/experience/divergence.py`](../../scripts/experience/divergence.py) · `build_report`, `render_html`
- [`scripts/experience/__main__.py`](../../scripts/experience/__main__.py) · `main`

## Input and expected result

Read-only verified or imported result plus optional effect observations → runner result, business outcome, first discrepancy and next safe check.

Add `explain` in `scripts/experience/__main__.py`. Return `runner`, `outcome`, `first_discrepancy`, `missing`, `cleanup` and `next_check`. Put selection in a pure function shared with C01. Read case and step IDs from the evidence. Use `case=fixture.record.survives-reopen` and `step=save.count` only in the test. Compare JSON fields before checking rendered text.

**Worked example** · A runner pass, save.count failure and missing screenshot must lead with save.count in both human and machine output.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"runner": "passed", "failed_requirement": "save.count", "screenshot": null},
  "expect": {
    "first_discrepancy": "save.count",
    "outcome": "failed",
    "missing": ["screenshot"]
  }
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/explain_run.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_explain_run.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Create one shared explanation model. Validate provenance using the appropriate loader. Identify explicit failures, missing required observations and unverified cleanup independently. Never mark a missing observation passed.
4. [x] Choose the earliest relevant failed requirement in planned order with a deterministic tie-break. Map reason codes to read-only next checks. Provide plain text and stable JSON output through an explain subcommand.
5. [x] Create a golden text and JSON pair for a dropped write. Compare step ID with the timeline once available. Verify an offline explanation never launches a worker or performs a new action.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · For a known drop-write fixture the terminal and report name the same failing step and missing state.
- [x] **Failure case** · A runner pass with zero matching saved rows must display the business failure first. Control characters in raw labels may not alter terminal output.
- [x] **[Project independence](../README.md#project-independence)** · Change both the case and failed step IDs. Plain text and JSON must identify the new step with no special case for the example.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_evidence.py).

```sh
python3 -B -m unittest -v tests.test_experience_explain_run
python3 -B -m unittest -v tests.test_suite_evidence
```

## Progress log

### 2026-12-22 · Offline fixtures · Unreleased

```sh
python3 -B -m unittest -v tests.test_experience_explain_run tests.test_suite_evidence
python3 -B -m scripts.experience explain examples/explain/dropped-write.json --text
```

Extracted the shared first-discrepancy selector into `scripts/experience/discrepancy.py`
and wired `python3 -B -m scripts.experience explain` for JSON and `--text` output.
Verified the golden dropped-write text/JSON pair (`save.count` first, missing image,
read-only next check), ANSI/control/bidi stripping in terminal labels, B01/B02 and N01
inputs, native verified bundle loading with tamper rejection, and exact agreement with
C01's failure timeline. No device or network access was exercised.

## References

- [Playwright · trace viewer](https://playwright.dev/docs/trace-viewer) — Action timeline with UI state and network context.
- [Maestro · output](https://docs.maestro.dev/maestro-flows/workspace-management/test-reports-and-artifacts) — Reports, screenshots and recordings.
