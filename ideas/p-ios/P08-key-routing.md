# P08 · Check hardware keyboard command routing

[All plans](../README.md) · iOS beyond the foreground app · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Capture command availability and focus ownership across sheets, text fields and parent screens.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing P08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use fixture apps on a permitted Apple toolchain. Limit findings to the tested fixture and platform.

Read these existing files in order. Paths below are relative to the repository root.

- [`platform/ios/Fixture/ProbeApp.swift`](../../platform/ios/Fixture/ProbeApp.swift) · `ProbeApp`, `ProbeView`
- [`platform/ios/UITests/SimulatorProbeTests.swift`](../../platform/ios/UITests/SimulatorProbeTests.swift) · `SimulatorProbeTests`
- [`platform/ios/project.yml`](../../platform/ios/project.yml) · `Fixture`, `FixtureUITests`
- [`platform/ios/README.md`](../../platform/ios/README.md)

## Input and expected result

Focused responder, active sheet, command identifier and key events → handler identity and invocation count.

**Worked example** · Issue one shortcut to the parent, one to the modal and one after dismissal. Expect parent count 2 and modal count 1.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"focus": ["parent", "modal", "parent"], "shortcuts_per_focus": 1},
  "expect": {"parent_count": 2, "modal_count": 1}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Put the fixture behavior in `platform/ios/Fixture/KeyRouting.swift`. Expose an opt-in fixture route in `ProbeApp.swift` with stable accessibility identifiers. Preserve the existing counter and text-entry tests. Add any required targets in `project.yml` and regenerate the project.
2. [ ] Create `platform/ios/UITests/KeyRoutingTests.swift` with `KeyRoutingTests: XCTestCase`. Reset the fixture state for each case, use bounded XCTest expectations, and attach only sanitized observations. Skip unavailable capabilities with an explicit reason. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Add a fixture parent screen and modal that both expose the same harmless UIKeyCommand and independent counter. Include a text field to exercise ordinary editing priority.
4. [ ] Record the actual first responder, visible command set and receiver around presentation and dismissal. Send a supported keyboard shortcut through an actual keyboard path. Test direct handler calls separately.
5. [ ] Verify one parent invocation before presentation, one modal invocation while open and a parent invocation after dismissal. Keep keyboard delivery evidence separate from unit dispatch tests.
6. [ ] Check the observed state on a destination supporting the real input path. Record OS, build and route. A mock, build-only pass or simulator skip leaves the platform requirement open. Remove only this test’s fixture data.

## Verification

- [ ] **Acceptance** · A shortcut while a sheet is open affects only its owner. Closing the sheet restores the parent command.
- [ ] **Failure case** · A key pressed with the sheet open may never increment the parent counter. An unavailable keyboard path leaves that acceptance case unverified.
- [ ] **[Project independence](../README.md#project-independence)** · Change shortcut bindings and modal identifiers. Dispatch must follow the active command owner in the test fixture.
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
  -only-testing:FixtureUITests/KeyRoutingTests
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Apple · UIKeyCommand](https://developer.apple.com/documentation/uikit/uikeycommand) — Key commands for hardware keyboards.
