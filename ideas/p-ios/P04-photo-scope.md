# P04 · Test a changing photo allowlist

[All plans](../README.md) · iOS beyond the foreground app · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Exercise partial library access, a newly permitted item and revocation while the editor is open.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing P04.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use fixture apps on a permitted Apple toolchain. Limit findings to the tested fixture and platform.

Read these existing files in order. Paths below are relative to the repository root.

- [`platform/ios/Fixture/ProbeApp.swift`](../../platform/ios/Fixture/ProbeApp.swift) · `ProbeApp`, `ProbeView`
- [`platform/ios/UITests/SimulatorProbeTests.swift`](../../platform/ios/UITests/SimulatorProbeTests.swift) · `SimulatorProbeTests`
- [`platform/ios/project.yml`](../../platform/ios/project.yml) · `Fixture`, `FixtureUITests`
- [`platform/ios/README.md`](../../platform/ios/README.md)

## Input and expected result

Two fixture photos, selected asset aliases and permission transitions → accessible-item set, preview and revocation checks.

**Worked example** · Limited library selection changes from A to A+B to B. A fresh library fetch must move from 1 to 2 to 1 permitted assets.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"selections": [["A"], ["A", "B"], ["B"]]},
  "expect": {"visible_counts": [1, 2, 1], "final_accessible": ["B"]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Put the fixture behavior in `platform/ios/Fixture/PhotoScope.swift`. Expose an opt-in fixture route in `ProbeApp.swift` with stable accessibility identifiers. Preserve the existing counter and text-entry tests. Add any required targets in `project.yml` and regenerate the project.
2. [ ] Create `platform/ios/UITests/PhotoScopeTests.swift` with `PhotoScopeTests: XCTestCase`. Reset the fixture state for each case, use bounded XCTest expectations, and attach only sanitized observations. Skip unavailable capabilities with an explicit reason. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Use a disposable library containing two synthetic images. Add test-only purpose text and a view showing current authorization and sanitized selected-item markers. Keep Photos library rights distinct from picker copies.
4. [ ] Begin with limited access to A, allow B, revoke A and foreground the editor. Refresh from PhotoKit on changes and invalidate prior live-library handles and previews under the specified fixture policy.
5. [ ] Observe each authorization level and fresh read outcome using XCTest or an approved operator step. Keep imported user-owned copies outside this limited-library assertion.
6. [ ] Check the observed state on a destination supporting the real input path. Record OS, build and route. A mock, build-only pass or simulator skip leaves the platform requirement open. Remove only this test’s fixture data.

## Verification

- [ ] **Acceptance** · Only the selected test photo can be read. A revoked item disappears without requesting the entire library.
- [ ] **Failure case** · An app that silently requests full access fails. A cached thumbnail alone cannot prove the revoked original remains readable.
- [ ] **[Project independence](../README.md#project-independence)** · Repeat with different generated test assets in an isolated test library. No personal library contents may be needed.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

On macOS with XcodeGen, run the focused test from the repository root using a dedicated simulator UDID and a fresh result path. The [fixture instructions](../../platform/ios/README.md) cover setup. Use a separate provisioned test configuration for capabilities requiring signing or hardware. The default scheme disables signing.

```sh
cd platform/ios
: "${ASHNAZG_PROBE_SIMULATOR:?set the allocated simulator UDID}"
: "${ASHNAZG_PROBE_RESULT:?set a new absolute xcresult path}"
xcodegen generate
xcodebuild test -project AshnazgSimulatorProbe.xcodeproj \
  -scheme AshnazgSimulatorProbe -parallel-testing-enabled NO \
  -destination "platform=iOS Simulator,id=$ASHNAZG_PROBE_SIMULATOR" \
  -resultBundlePath "$ASHNAZG_PROBE_RESULT" \
  -only-testing:FixtureUITests/PhotoScopeTests
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Apple · PhotoKit privacy](https://developer.apple.com/documentation/photokit/delivering-an-enhanced-privacy-experience-in-your-photos-app) — Limited access to selected items.
