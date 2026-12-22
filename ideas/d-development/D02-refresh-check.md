# D02 · Detect stale Fast Refresh state

[All plans](../README.md) · React Native and daily development · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Compare the result after refresh with a fresh launch of the same code to catch preserved state masking bugs.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing D02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use opt-in debug builds with source maps and disposable services. Keep instrumentation out of production builds.

This extends [I37](../../docs/superpowers/plans/2026-12-21-ashnazg/android.md#i37). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

**Related inputs** · [D01 · Classify an edit before retesting](D01-edit-plan.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_bundle_check.py`](../../scripts/android_bundle_check.py) · `select_expected_members`, `check_bundle`
- [`scripts/metro_pair.py`](../../scripts/metro_pair.py) · `BranchService`, `paired_workers`
- [`scripts/android_branch_probe.py`](../../scripts/android_branch_probe.py) · `increment_flow`, `counter_png`
- [`fixtures/reactnative/index.js`](../../fixtures/reactnative/index.js)

## Input and expected result

Identical bundle markers and fixture seed plus refreshed and clean-launch screen outputs → state drift report.

**Worked example** · Change counter initial state from 1 to 5. Preserved 1 on refresh and 5 on cold entry are a drift pair.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"old_initial": 1, "new_initial": 5, "refresh": 1, "cold": 5},
  "expect": {"drift": true, "preserved": 1, "fresh": 5}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/refresh_check.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_refresh_check.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Add a controllable initial counter to the existing RN sample. Establish old state, change the initializer, observe a Fast Refresh and record the served and runtime bundle markers.
4. [ ] Start a clean comparison with equivalent seeded data and the same updated bundle. Compare normalized app values, ignoring only explicit volatile fields. Classify reload separately from true refresh.
5. [ ] Show both values, component identity and update path. Run a label-only edit as the no-drift control and confirm the same bundle actually loaded on both arms.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A changed initial counter is stale only on refresh. Report the discrepancy with both values.
- [ ] **Failure case** · A changed bundle ID on one arm invalidates the comparison. A preserved old counter must be flagged even though the new label is visible.
- [ ] **[Project independence](../README.md#project-independence)** · Change the fixture component and initial values. The same check must catch preserved stale state.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_bundle_check.py).

```sh
python3 -B -m unittest -v tests.test_refresh_check
python3 -B -m unittest -v tests.test_android_bundle_check
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [React Native · Fast Refresh](https://reactnative.dev/docs/fast-refresh) — When an edit retains component state.
- [React Native DevTools](https://reactnative.dev/docs/0.83/react-native-devtools) — Performance timeline and network coverage limitations.
