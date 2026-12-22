# H03 · Exercise real upgrade paths

[All plans](../README.md) · Resilience and app lifecycle · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Create data on a previous test build, upgrade in place and verify the new local schema against fixture expectations.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing H03.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use controlled test services, local fixtures and approved debug hooks. Do not inject faults into live provider traffic.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/dev_app.py`](../../scripts/dev_app.py) · `acceptance_checklist`
- [`scripts/android_compatibility.py`](../../scripts/android_compatibility.py) · `validate_row`, `validate_history`. Supply synthetic rows without relying on historical app records.
- [`scripts/android_bundle_check.py`](../../scripts/android_bundle_check.py) · `select_expected_members`, `check_bundle`

## Input and expected result

Old and new test builds, expected signing identity, version and schema fixtures → migration and recovery observations.

**Worked example** · Seed records [4,17] on schema 1. Open a compatible schema 2 build. Expect the same two records without a reset.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"from_schema": 1, "to_schema": 2, "records": [4, 17]},
  "expect": {"records": [4, 17], "reset": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/upgrade_path.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_upgrade_path.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Verify package, compatible test signer and supported version direction on one disposable device. Install the old build and create a draft and a committed record through fixture setup.
4. [ ] Close the app, update in place without clearing data, then launch and inspect resulting schema and visible values. Keep one independent pre-upgrade fixture copy for comparison.
5. [ ] Run a successful migration and a controlled interruption between staged write and commit. Check recovery on the next launch. Do not uninstall to conceal migration failure.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · Committed records and drafts survive a supported upgrade. A failed migration preserves recoverable data.
- [ ] **Failure case** · An incompatible signer or empty user database blocks success. A partial migration cannot count as preserving data even if Home renders.
- [ ] **[Project independence](../README.md#project-independence)** · Repeat with different fixture package and schema identifiers. Derive migration expectations from the supplied versions and seed.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_dev_app.py).

```sh
python3 -B -m unittest -v tests.test_upgrade_path
python3 -B -m unittest -v tests.test_dev_app
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Hypothesis · stateful testing](https://hypothesis.readthedocs.io/en/latest/stateful.html) — Sequences of rules and invariants.
- [Expo · update compatibility](https://docs.expo.dev/eas-update/runtime-versions/) — Native runtime and update matching.
