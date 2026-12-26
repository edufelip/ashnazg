# H07 · Test native-to-WebView handoff

[All plans](../README.md) · Resilience and app lifecycle · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Capture origin and browsing context changes during an app-owned help or policy flow and return through Back.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-26 |
| Evidence | [Hybrid tests](../../tests/test_workflow_hybrid.py) · [Android example](../../examples/workflows/hybrid-android/HybridActivity.java) |

**Required when implementing H07.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use controlled test services, local fixtures and approved debug hooks. Do not inject faults into live provider traffic.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_lifecycle_probe.py`](../../scripts/android_lifecycle_probe.py) · `lifecycle_events`, `semantic_state`
- [`scripts/experience/screen_graph.py`](../../scripts/experience/screen_graph.py) · `Graph`, `unexplored`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`

## Input and expected result

Owned native screen, expected HTTPS origin, embedded context ID and return route → transition chain and Back result.

**Worked example** · Expect help.example.test. Reject other.example.test even if both pages are titled Help.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "expected_host": "help.example.test",
    "actual_host": "other.example.test",
    "title": "Help"
  },
  "expect": {"trusted": false, "actions": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/workflows/hybrid.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_workflow_hybrid.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Instrument a test WebView wrapper to expose only committed origin, frame type and context ID. Use a controlled test page and a driver that explicitly supports context changes.
4. [x] Open Help, verify the top-level committed origin using parsed scheme, host and port, switch only to that context and assert a known page marker. Return to native context in cleanup.
5. [x] Check one Back action returns to the original route with one stack entry. Capture separate native, web and return observations. A missing driver capability remains unsupported.
6. [x] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [x] **Acceptance** · A wrong fixture origin or a second stacked screen is identified even if both titles match.
- [x] **Failure case** · A second domain with the same title must fail origin validation. A nested frame or duplicate modal cannot satisfy the expected top-level state.
- [x] **[Project independence](../README.md#project-independence)** · Swap the allowed origins in a second workspace. Trust decisions must follow the active profile.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_lifecycle_probe.py).

```sh
python3 -B -m unittest -v tests.test_workflow_hybrid
python3 -B -m unittest -v tests.test_android_lifecycle_probe
```

## Progress log

- 2026-12-26 · Ran `python3 -B -m unittest -v tests.test_workflow_hybrid tests.test_android_lifecycle_probe` offline. All 15 hybrid tests and 10 lifecycle tests passed. The two [workflow examples](../../docs/workflow-hybrid.md) returned from Help and checkout in separate synthetic apps. Tests rejected a same-title wrong domain, nested frame, duplicate stack, stale session, altered signed replies and undeclared redirects. The adapter closes its connection without a recovery tap on failure.
- 2026-12-26 · `sh examples/workflows/hybrid-android/build.sh` compiled the standalone Android Help app and verified the APK signature with SDK 35. No installation or device test was performed. Verify the one-use bridge and Back behavior on a dedicated emulator before claiming live coverage. Checkout, mock identity, form choice and redirect evidence is replay-only.

## References

- [WireMock · stateful behavior](https://wiremock.org/docs/stateful-behaviour/) — Scenario states and transitions.
- [Appium · contexts](https://appium.io/docs/en/latest/guides/context/) — Transitions between native and web views.
