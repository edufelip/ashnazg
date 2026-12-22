# D03 · Jump from a failed control to its component

[All plans](../README.md) · React Native and daily development · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Map a failing semantic target to an app-owned source location using debug metadata.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing D03.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use opt-in debug builds with source maps and disposable services. Keep instrumentation out of production builds.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_bundle_check.py`](../../scripts/android_bundle_check.py) · `select_expected_members`, `check_bundle`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`
- [`scripts/experience/divergence.py`](../../scripts/experience/divergence.py) · `build_report`, `render_html`
- [`fixtures/reactnative/index.js`](../../fixtures/reactnative/index.js)

## Input and expected result

Debug bundle digest, stable test ID and component ancestry → unique project-relative source location or candidates.

**Worked example** · Two controls share Save. The selected parent is row7. Open only the matching source entry for row7 and the current bundle.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "label": "Save",
    "parent": "row7",
    "matches": ["row6", "row7"],
    "bundle_matches": true
  },
  "expect": {"resolved_parent": "row7", "source_count": 1}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/source_lookup.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_source_lookup.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] In the React Native fixture generate a development-only map of test IDs, component paths and line ranges at transform time. Bind it to the bundle digest. Exclude absolute paths and production assets.
4. [ ] Resolve within the visible ancestor chain. Return candidates without jumping when IDs collide or source maps are stale. Link only regular files below the selected root.
5. [ ] Render a source link for a failed nested button. Confirm the release artifact has neither the source map table nor machine-specific paths.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Resolve a nested React Native button to its source path. A release app exposes no paths.
- [ ] **Failure case** · Rebuild with shifted lines or place the same button in two rows. The old line must not be opened as a unique match.
- [ ] **[Project independence](../README.md#project-independence)** · Change component names, test IDs and source root. Resolve against the supplied map for that build only.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_bundle_check.py).

```sh
python3 -B -m unittest -v tests.test_experience_source_lookup
python3 -B -m unittest -v tests.test_android_bundle_check
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Callstack · debugging](https://agent-device.dev/docs/debugging-profiling) — Profiling and React Native runtime inspection.
- [React Native DevTools](https://reactnative.dev/docs/0.83/react-native-devtools) — Performance timeline and network coverage limitations.
