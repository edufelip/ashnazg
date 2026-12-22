# D04 · Install an update on yesterday’s binary

[All plans](../README.md) · React Native and daily development · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Run an older compatible native build with a new local JS update and compare first launch and rollback.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing D04.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use opt-in debug builds with source maps and disposable services. Keep instrumentation out of production builds.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_bundle_check.py`](../../scripts/android_bundle_check.py) · `select_expected_members`, `check_bundle`
- [`scripts/android_compatibility.py`](../../scripts/android_compatibility.py) · `validate_row`, `validate_history`. Supply synthetic rows without relying on historical app records.
- [`scripts/dev_app.py`](../../scripts/dev_app.py) · `acceptance_checklist`

## Input and expected result

Test binary, previous and proposed local update, native runtime fingerprints and launch sentinel → update and fallback receipts.

**Worked example** · Binary runtime A with OTA A2 may activate. OTA B1 must stay inactive. An early A2 crash should restore verified A1.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"runtime": "A", "current": "A1", "candidate": "A2", "fault": "early_crash"},
  "expect": {"active": "A1", "rollback": true}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/update_compat.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_update_compat.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Use a local debug-only update provider and synthetic bundles. Validate native runtime compatibility and content digest before changing the selected update. Preserve the last working pointer.
4. [ ] Boot the previous binary, apply a compatible update, wait for the new JS marker and trigger a controlled pre-ready failure on the next isolated run. Capture fallback selection after restart.
5. [ ] Verify marker, fixture data and binary identity on initial, updated and fallback launches. Restore the sample provider configuration. No remote OTA publication is part of the task.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · Reject an incompatible runtime and prove a compatible update can fall back after an induced early crash.
- [ ] **Failure case** · An incompatible runtime version must prevent activation. A crash followed by an old marker cannot qualify the new bundle as healthy.
- [ ] **[Project independence](../README.md#project-independence)** · Use a second runtime naming convention with the same compatibility rules. No app-specific channel or build ID may be assumed.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_bundle_check.py).

```sh
python3 -B -m unittest -v tests.test_update_compat
python3 -B -m unittest -v tests.test_android_bundle_check
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Expo · update compatibility](https://docs.expo.dev/eas-update/runtime-versions/) — Native runtime and update matching.
- [GitHub · workflow artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts) — Build provenance and artifact attestations.
