# D01 · Classify an edit before retesting

[All plans](../README.md) · React Native and daily development · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Recommend refresh, restart, reinstall or native rebuild from the changed files and runtime fingerprint.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-23 |
| Evidence | [`scripts/experience/edit_plan.py`](../../scripts/experience/edit_plan.py) · [`tests/test_experience_edit_plan.py`](../../tests/test_experience_edit_plan.py) · [`examples/development/edit-plan.json`](../../examples/development/edit-plan.json) |

**Required when implementing D01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use opt-in debug builds with source maps and disposable services. Keep instrumentation out of production builds.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_bundle_check.py`](../../scripts/android_bundle_check.py) · `select_expected_members`, `check_bundle`
- [`scripts/metro_pair.py`](../../scripts/metro_pair.py) · `BranchService`, `paired_workers`
- [`scripts/dev_app.py`](../../scripts/dev_app.py) · `acceptance_checklist`

## Input and expected result

Base and candidate file lists, native fingerprint and current app state → minimum safe action with reason per changed path.

**Worked example** · A copy edit alone permits refresh. Adding android/app/build.gradle to the same change escalates it to native rebuild.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"changed": ["copy.ts", "android/app/build.gradle"], "native_change": true},
  "expect": {"mode": "native_rebuild", "refresh_only": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/edit_plan.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_edit_plan.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Start with deterministic categories for component-only edits, module initialization, entry points, native dependencies, manifest or Gradle files, and fixture data. Include deletions and both sides of renames.
4. [x] Resolve by highest required action across the edit set. Unknown native impact selects a rebuild. Show data-preserving install and reset as separate decisions. Never issue a reset from the planner.
5. [x] Compare preview output on fixture commits for a text change, Metro config, added native module and changed ABI. Show what would be reused and the invalidation reason.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · A change to a native module never gets a refresh-only result. A copy edit avoids Gradle.
- [x] **Failure case** · A combined label and native change must choose rebuild even when the JS edit is listed first. No host command should run during classification.
- [x] **[Project independence](../README.md#project-independence)** · Change the module layout and source roots. Classification must follow supplied build metadata and conservative fallback rules.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_bundle_check.py).

```sh
python3 -B -m unittest -v tests.test_experience_edit_plan
python3 -B -m unittest -v tests.test_android_bundle_check
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- 2026-12-23 · Implemented `scripts/experience/edit_plan.py`, CLI subcommand `python3 -B -m scripts.experience edit-plan`, fixture `examples/development/edit-plan.json`, and `tests/test_experience_edit_plan.py`. Verified offline in-memory classification across copy/text refresh, Metro config/entry-point/init/fixture restart, asset/state reinstall, native/ABI/unknown-impact rebuild, deletions and both sides of renames, separate `data_preserving_install` vs `reset_recommended` (`reset_issued: false`), custom project-independent layout (`packages/ui/labels/`, `platform-droid/`), and determinism across `PYTHONHASHSEED=1` vs `2` (`live_execution: "not_performed"`). Live Gradle/Metro execution remains outside this read-only planner.

## References

- [React Native · Fast Refresh](https://reactnative.dev/docs/fast-refresh) — When an edit retains component state.
- [Expo · update compatibility](https://docs.expo.dev/eas-update/runtime-versions/) — Native runtime and update matching.
