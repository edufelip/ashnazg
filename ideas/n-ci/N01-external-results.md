# N01 · Normalize external test evidence

[All plans](../README.md) · CI portability and economics · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Read Detox, Maestro and XCTest reports into one schema with original source, selected cases, skips, retries and cleanup status.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Now |
| Effort | M · 4–10 days |
| Version added | v0.4.0 |
| Date added | 2026-12-22 |
| Evidence | [Tests](../../tests/test_experience_external_results.py) |

**Required when implementing N01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use synthetic workflow files and reports owned by Ashnazg. Read runner names, refs, required cases and triggers from the supplied inputs. Leave external repositories and CI settings untouched.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_junit.py`](../../scripts/suite_junit.py) · `project`
- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`

## Input and expected result

Explicit runner, expected case list, run provenance, original result export and cleanup observation → versioned imported attempts and coverage.

Keep a sidecar such as `imported-results.json` outside the sealed bundle. Store `schema_version`, `origin`, `source_sha256`, `expected_cases`, `attempts`, `missing` and `cleanup`. Key an attempt by `(run_id, case, replica, attempt)`. Read native results through `verify` only. Never write imported data into its manifest.

**Worked example** · Plan [login,search], report only a passing login and exit 0. Report missing search, unknown cleanup and incomplete coverage.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "expected": ["login", "search"],
    "passed": ["login"],
    "exit_code": 0,
    "cleanup": null
  },
  "expect": {"missing": ["search"], "cleanup": "unknown", "coverage": "incomplete"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/external_results.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_external_results.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Check in small synthetic Detox and Maestro JUnit samples plus an XCTest summary generated from the iOS fixture. Keep the common result model independent of the parser. Select parsers explicitly. Preserve runner-specific test identifiers, skipped cases, retries, parser version and raw result digest.
4. [x] Join by stable case identity and planned replica. Flag collisions, empty selections, missing attempts and unsupported report formats. Retain runner exit and first outcome even when a later retry passes. Bound parser size and reject external XML entities.
5. [ ] Write a new imported-result sidecar with origin, per-case rows, omissions and cleanup. Keep native verify inputs and return semantics unchanged. For each supported parser, compare one sanitized report produced by an Ashnazg fixture with the planned counts. The importer must also work offline with just that report and the test plan.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · A zero exit with no executed tests is incomplete. A retried pass keeps its first failure. Missing cleanup stays unknown.
- [x] **Failure case** · A successful empty suite is incomplete. One failure followed by success remains recovered. No teardown evidence must remain unknown and never becomes a verified native pass.
- [x] Exercise a green and a broken consumer fixture. Record any disagreement with the existing result before proposing changes to required checks.
- [x] **[Project independence](../README.md#project-independence)** · Import two fixture suites with unrelated test names and no repository checkout. Derive coverage solely from each supplied plan and report.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_junit.py).

```sh
python3 -B -m unittest -v tests.test_experience_external_results
python3 -B -m unittest -v tests.test_suite_junit
```

## Progress log

### 2026-12-22 · Offline fixtures · Unreleased

```sh
python3 -B -m unittest -v tests.test_experience_external_results tests.test_suite_junit
python3 -B -m scripts.experience import-results examples/external/import-detox.json
```

Checked in synthetic Detox JUnit, Maestro JUnit and XCTest summary fixtures
under `tests/fixtures/experience/external/` plus `examples/external/import-detox.json`.
The green Detox fixture passed when all planned cases passed on attempt 1 with
verified cleanup; the broken Detox retry fixture exited 1 with `outcome: recovered`
and preserved attempt 1's failure despite runner exit code 0, while missing
cleanup stayed `unknown` and `inconclusive`. Empty suites, skipped cases,
collisions, missing attempts, XXE declarations and oversized inputs failed closed.
Writing an imported sidecar inside a sealed native bundle was rejected, leaving
`suite_evidence.verify` unchanged. External consumer CI repos were not modified.

### 2026-12-24 · Release review · v0.4.0

Reopened steps 3 and 5. All the sample reports are synthetic. The XCTest sample names a test target that does not exist in this repository, so it was not generated from the iOS fixture. Next: generate that summary from the fixture, then compare one sanitized fixture report per parser with the planned counts.

## References

- [Maestro · output](https://docs.maestro.dev/maestro-flows/workspace-management/test-reports-and-artifacts) — Reports, screenshots and recordings.
- [Detox · synchronization](https://wix.github.io/Detox/docs/troubleshooting/synchronization/) — Diagnosing busy state during waits.
- [Apple · XCTest attachments](https://developer.apple.com/documentation/xctest/adding-attachments-to-tests-activities-and-issues) — Screenshots and data attached to test results.
