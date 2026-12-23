# N08 · Check retirement readiness across live branches

[All plans](../README.md) · CI portability and economics · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

List branch-specific dependencies, fallback paths and the last qualifying Android run before removing a CI device.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-23 |
| Evidence | [tests/test_experience_retirement_audit.py](../../tests/test_experience_retirement_audit.py) |

**Required when implementing N08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use synthetic workflow files and reports owned by Ashnazg. Read runner names, refs, required cases and triggers from the supplied inputs. Leave external repositories and CI settings untouched.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_impact.py`](../../scripts/suite_impact.py) · `select`, `audit`
- [`scripts/qualification_modes.py`](../../scripts/qualification_modes.py) · `validate_attempt`, `QualificationLedger`
- [`.github/workflows/quality.yml`](../../.github/workflows/quality.yml)

## Input and expected result

Active refs, pinned workflow trees, required suites per ref, run evidence and device ownership → per-device keep or eligible-for-review verdict.

**Worked example** · The fixture’s next branch uses Ashnazg. Its stable branch still invokes an AVD on manual dispatch. Report keep with that exact branch and workflow.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "refs": {"next": "ashnazg", "stable": "manual_avd"},
    "location": "android.yml",
    "job": "manual_android"
  },
  "expect": {
    "decision": "keep",
    "blocking_ref": "stable",
    "blocking_workflow": "android.yml",
    "blocking_job": "manual_android"
  }
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/retirement_audit.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_retirement_audit.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Read supplied Git trees without switching branches. Traverse local reusable workflows and referenced scripts. Classify real emulator launches, manual fallback paths and documentation separately. Mark unresolved references unknown.
4. [x] For each asset and ref, read required jobs, full-suite coverage and protection requirements from the supplied policy. Match receipts to the pinned revision and job. Missing policy, incomplete coverage, unknown ownership, active use or a missing rollback path must keep the asset.
5. [x] Build temporary Git histories with one migrated ref and one manual fallback. Add a positive case with all required suites passing, no remaining references, confirmed inactivity and a documented rollback. Print blocking file, ref, job and missing evidence. A clean result is advisory only. Do not delete devices or change triggers.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · Detect a protected workflow that still names an AVD even after another branch has passed an Ashnazg smoke test.
- [x] **Failure case** · A green smoke run on one ref while another still depends on an AVD must keep the shared SDK and affected AVD. An unobservable self-hosted runner must also block retirement.
- [x] Exercise a green and a broken consumer fixture. Record any disagreement with the existing result before proposing changes to required checks.
- [x] **[Project independence](../README.md#project-independence)** · Rename every branch and job and add a third active ref. The same audit must find any remaining fallback without contacting a real repository.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_impact.py).

```sh
python3 -B -m unittest -v tests.test_experience_retirement_audit
python3 -B -m unittest -v tests.test_suite_impact
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-23** · Implemented `scripts/experience/retirement_audit.py` with pure in-memory `evaluate(request)`, read-only `load_git_ref_trees(repo_path, refs)` (no branch switching), bounded symlink-safe `load_request` / `write_report_atomic`, synthetic fixtures `examples/ci/retirement-audit-keep.json` and `examples/ci/retirement-audit-eligible.json`, and `tests/test_experience_retirement_audit.py`. Confirmed tests failed before implementation (`ImportError`), then passed after implementation along with `tests.test_suite_impact`. Untested path: live external repository branch audits were not performed.

## References

- [GitHub · workflow artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts) — Build provenance and artifact attestations.
- [ReDroid](https://github.com/remote-android/redroid-doc) — Linux Android containers and GPU options.
