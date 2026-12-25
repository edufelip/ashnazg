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
3. [x] Check in small synthetic Detox and Maestro JUnit samples plus an XCTest summary generated from the iOS fixture. Keep the common result model independent of the parser. Select parsers explicitly. Preserve runner-specific test identifiers, skipped cases, retries, parser version and raw result digest.
4. [x] Join by stable case identity and planned replica. Flag collisions, empty selections, missing attempts and unsupported report formats. Retain runner exit and first outcome even when a later retry passes. Bound parser size and reject external XML entities.
5. [x] Write a new imported-result sidecar with origin, per-case rows, omissions and cleanup. Keep native verify inputs and return semantics unchanged. For each supported parser, compare one sanitized report produced by an Ashnazg fixture with the planned counts. The importer must also work offline with just that report and the test plan.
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

### 2026-12-24 · Real Maestro and Detox reports · Unreleased

Both tools ran on an API 35 google_apis x86_64 emulator.
[`provenance.json`](../../examples/external/provenance.json) lists the version,
command, exit code, removed values and digest of every saved report.

| Tool | App | Result | Import |
| --- | --- | --- | --- |
| Maestro CLI 2.14.0 | Android fixture | 1 of 2 flows passed, exit 1 | `failed`, 2 of 2 planned cases found |
| Detox 20.51.4, Jest 29.7.0, jest-junit 17.0.0 | Copy of the React Native 0.81.5 fixture | 1 passed, 1 failed, 1 passed on retry, exit 1 | `failed`, 3 of 3 planned cases found with both attempts |
| Same, recovering test only | Same | failed, then passed, exit 0 | `recovered` |

```sh
maestro --device emulator-5590 test --no-ansi --format junit --output report.xml fixtures/maestro
detox test -c attached --cleanup --retries 1
python3 -B -m scripts.experience import-results examples/external/import-maestro.json
python3 -B -m scripts.experience import-results examples/external/import-detox.json
python3 -B -m scripts.experience import-results examples/external/import-detox-recovered.json
```

The setup steps are in [`fixtures/detox`](../../fixtures/detox/README.md) and
[`fixtures/maestro`](../../fixtures/maestro/README.md). The Detox steps were
repeated from an empty directory and gave the same results.

The real reports showed two parser errors, now fixed:

- A Maestro case with `status="ERROR"` and no `<failure>` element was read as passed.
- Detox starts Jest again for a retry, and jest-junit replaces the first report
  by default. The first failure disappeared and the run looked clean. Set
  `executions` and list one report per execution. A Detox import without
  `executions` now has `retry_history: unknown` and is at best `inconclusive`,
  which is stricter than v0.4.0.

Added `report_format: "xcresult-tests"` for Apple's own JSON. Apple publishes no
schema outside `xcresulttool help get test-results tests`. The names come from
copies of that schema in public repositories
([trunk-io/analytics-cli](https://github.com/trunk-io/analytics-cli/blob/main/xcresult/xcrun-xcresulttool-get-test-results-tests-json-schema.json),
`marvin-kolja/capstone-public`, `nehcuh/cmspark`), the
[xcresulttool manual](https://keith.github.io/xcode-man-pages/xcresulttool.1.html)
and [fastlane's reader](https://github.com/fastlane/fastlane/tree/master/trainer/lib/trainer/xcresult).
The parser also read real exports from seven public repositories. They belong to
other projects, so they are not saved here. Unknown node types and results are
rejected, and so are results from more than one destination.

The old XCTest sample is now `xctest-summary.synthetic.json`, and its target is
named `ExampleUITests` so it no longer looks like the iOS fixture.

### 2026-12-24 · Real Apple report from the iOS fixture · Unreleased

[Hosted CI](https://github.com/edufelip/ashnazg/actions/runs/51676381362) ran the
iOS fixture tests at commit `9e428ce` with Xcode 26.6 on an iPhone 17 simulator with
iOS 26.5, and exported them with `xcresulttool`. Only the device list was removed.

```sh
python3 -B -m scripts.experience import-results examples/external/import-xcresult.json
```

It exits 1 with `outcome: incomplete`. All 10 planned tests were found: 8 passed and
2 were skipped, because they need a session that another command starts. The parser
needed no change. This closes steps 3 and 5.

**Still synthetic** · Retries, expected failures, arguments, several configurations
and several destinations in an Apple report. The real one contains none of them.

### 2026-12-24 · Review corrections · Unreleased

Jest 29.7.0 and jest-junit 17.0.0, run without Detox or a device, wrote a
[report](../../examples/external/real/jest-edge-cases.xml) with the cases below.
The importer rejected it as a whole. Now it reads every case.

- Names with quotes, commas, backticks, accents or a word such as "password", and
  very long names, get a fixed ID. `case_map` accepts the original name.
- A `test.todo` is listed like a pass but not counted. It is inconclusive.
- A failed `afterAll` hook and a file that cannot load are listed as failures.
- Two tests with one name in one file used to read as a failure and its retry. They
  are a collision now, so the synthetic single-file "retry" is one as well.

For Apple reports, a case's own result now counts even when it has repetitions,
arguments or configurations, and a recovered test no longer hides a failed suite.
These cases are synthetic.

**Stricter than v0.4.0** · A failure in an unplanned test makes the import `failed`
even with exit code 0. A JUnit file is rejected if its suites are nested or
announce more tests, failures or errors than they list.

**Not visible** · `jest.retryTimes` repeats a test inside one execution, and only
its last result is written. A file that cannot load is listed only with
`JEST_JUNIT_REPORT_TEST_SUITE_ERRORS=true`, which was set for the report above.
`test.failing` is written like a pass.

### 2026-12-24 · Second review · Unreleased

- `explain` and `timeline` did not know the new outcomes. An unplanned failure or a
  failed Apple suite was `failed` in the import and `passed` in `explain`. Both now
  use what the import recorded. The tests chain the real commands.
- An Apple suite, bundle or plan with the result `unknown`, `Skipped` or
  `Expected Failure`, or without one, was ignored if its tests passed. It is listed
  in `unconfirmed` now, and the import is at best `inconclusive`.
- A JUnit element that is not supported, such as `rerunFailure`, was ignored. So were
  the totals of the whole report and of skipped tests. Such a file is rejected now.
- A web page in Jest's console output made the importer reject the file, because the
  text holds `<!DOCTYPE`. Only a real declaration is rejected now.
- A name with an `@` or seven digits in a row gets a fixed ID, because `test.each`
  can put an address or a phone number there.

29 deliberate faults in the changed parts are each caught by a test. The Apple and
`rerunFailure` cases are synthetic.

### 2026-12-24 · Third review · Unreleased

- `timeline` still said `passed` when a declared Detox report was missing. That hid a
  failed first run in the real recovered example. It also accepted a request that
  replaced a failed cleanup. Any gap that is not another planned case now blocks a pass.
  40,000 random imports gave 2,930 passes, and the import supported each one.
- `explain` gave no reason for such a gap. It now names it.
- A planned name with an `@` or seven digits did not match in structured records or in
  the XCTest summary. All formats now use the same fixed ID. Seven digits also work
  directly in `expected_cases`. A name with an `@` still needs `case_map` or its fixed ID.
- An unplanned test with an unknown result, such as a canceled Maestro flow, was only
  named. It is listed in `unconfirmed` now, and the import is at best `inconclusive`.
- A file saved by v0.4.0 was still explained as `passed`. It is `inconclusive` now.

### 2026-12-24 · Fourth review · Unreleased

- `timeline` said `failed` for a case that passed when another planned test failed,
  because the runner has one exit code for the whole run. The real Maestro and Detox
  examples showed it. The exit code still counts when no failed test explains it.
- `timeline` accepted an attempt that the import does not hold. It rejects it now.
- `explain` gave no reason when a request supplied a cleanup that the import did not
  check. The result was `inconclusive` already, and `imported.cleanup` now says why.

### 2026-12-24 · Fifth review · Unreleased

- The fourth review's fix let `timeline` pass a case when Detox was killed during a
  retry (exit 137) and the lost report was not declared. Now a failed test explains only
  the exit codes that say a test failed: 1, and 65 for `xctest`.
- The guide said to set `executions` to the number of files, which hides a lost report. It
  now says how many times Detox started Jest.
- Two tests with one name, of which one failed, explain exit 1 as well. `timeline` said
  `failed` for another case that passed.

A missing attempt of another case still makes `timeline` `incomplete`, because it is not
known what else that attempt held.

### 2026-12-25 · Sixth review · Unreleased

The last fix above went too far. When two tests shared a name, a failure that a retry had
repaired still explained exit 1, so `timeline` could say `passed` for another case although
nothing explained the exit code. Only a failure in the last attempt of a test counts now.

The random check of the fifth review had missed this, because its expected answer used the
same rule as the code. A new check works out the answer from the raw request alone. It
fails on the old code. On the new code, 80,000 random imports gave 3,892 passes, and the
request supported each one.

## References

- [Maestro · output](https://docs.maestro.dev/maestro-flows/workspace-management/test-reports-and-artifacts) — Reports, screenshots and recordings.
- [Detox · synchronization](https://wix.github.io/Detox/docs/troubleshooting/synchronization/) — Diagnosing busy state during waits.
- [Apple · XCTest attachments](https://developer.apple.com/documentation/xctest/adding-attachments-to-tests-activities-and-issues) — Screenshots and data attached to test results.
