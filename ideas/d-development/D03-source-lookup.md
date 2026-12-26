# D03 · Jump from a failed control to its component

[All plans](../README.md) · React Native and daily development · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Map a failing semantic target to an app-owned source location using debug metadata.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-26 |
| Evidence | [`controls.py`](../../scripts/workflows/controls.py), [`workflow-controls.md`](../../docs/workflow-controls.md), [`test_workflow_controls.py`](../../tests/test_workflow_controls.py) |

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

1. [x] Implement `scripts/workflows/controls.py::evaluate_locate`, `build_source_index` and `load_source_index`. Parse snapshots and indexes at the boundary; keep lookup decisions in memory.
2. [x] Add `tests/test_workflow_controls.py` coverage for a nested control, duplicate source rows, stale builds, checkout scanning, private outputs and a measured corpus.
3. [x] Accept a development-only instrumentation/source index with test IDs, component paths and line ranges bound to a build digest. The checkout fallback excludes absolute paths, dependencies, build trees and artifacts.
4. [x] Resolve within the visible ancestor chain. Return candidates without jumping when IDs collide or a build/source file is stale; only regular files below the selected root are eligible.
5. [x] Return component, source line, route, handler and recent local commits for a unique nested control. Production bundles are never scanned as source roots.
6. [x] Run lookup repeatedly from fresh temporary repositories. The focused suite asserts deterministic decisions and no device/network execution.

## Verification

- [x] **Acceptance** · Resolve a nested React Native-style button to its project-relative source path; no absolute path is emitted.
- [x] **Failure case** · Stale build digests, missing source files and duplicate rows return no unique location.
- [x] **[Project independence](../README.md#project-independence)** · Component names, test IDs and source roots come only from the supplied snapshot/index or checkout.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_bundle_check.py).

```sh
python3 -B -m unittest -v tests.test_workflow_controls
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-26** · Added `locate` and checkout/instrumentation source-index generation to `scripts/workflows/controls.py`. The focused workflow suite passed 14 tests, including component/line/route/handler/commit mapping, duplicate candidates, stale source and stale-build refusal. No live bundle, device, or release artifact was exercised.

## References

- [Callstack · debugging](https://agent-device.dev/docs/debugging-profiling) — Profiling and React Native runtime inspection.
- [React Native DevTools](https://reactnative.dev/docs/0.83/react-native-devtools) — Performance timeline and network coverage limitations.
