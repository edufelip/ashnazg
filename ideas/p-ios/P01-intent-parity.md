# P01 · Compare an App Intent with its screen action

[All plans](../README.md) · iOS beyond the foreground app · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Invoke a test App Intent out of process and compare the service effect with the matching user journey.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing P01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use fixture apps on a permitted Apple toolchain. Limit findings to the tested fixture and platform.

**Related inputs** · [B01 · Require a durable result](../b-outcomes/B01-durable-result.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`platform/ios/Fixture/ProbeApp.swift`](../../platform/ios/Fixture/ProbeApp.swift) · `ProbeApp`, `ProbeView`
- [`platform/ios/UITests/SimulatorProbeTests.swift`](../../platform/ios/UITests/SimulatorProbeTests.swift) · `SimulatorProbeTests`
- [`platform/ios/project.yml`](../../platform/ios/project.yml) · `Fixture`, `FixtureUITests`
- [`platform/ios/README.md`](../../platform/ios/README.md)

## Input and expected result

Fixture record ID, actor and desired revision → paired UI and App Intent outcomes.

**Worked example** · Actor T edits record W to revision 2 through each route. Actor B must leave revision 1 untouched in both control runs.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "actor": "B",
    "allowed_actor": "T",
    "initial_revision": 1,
    "desired_revision": 2
  },
  "expect": {"intent_revision": 1, "ui_revision": 1, "writes": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Put the fixture behavior in `platform/ios/Fixture/IntentParity.swift`. Expose an opt-in fixture route in `ProbeApp.swift` with stable accessibility identifiers. Preserve the existing counter and text-entry tests. Add any required targets in `project.yml` and regenerate the project.
2. [ ] Create `platform/ios/UITests/IntentParityTests.swift` with `IntentParityTests: XCTestCase`. Reset the fixture state for each case, use bounded XCTest expectations, and attach only sanitized observations. Skip unavailable capabilities with an explicit reason. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Add a fixture-only App Intent and a visible edit control backed by the same test store. Feature-detect the App Intents Testing APIs and configure an appropriate test target without changing shipping targets.
4. [ ] Reset equivalent stores. Exercise the intent out of process and the screen action independently. Read the persisted revision and check the same role restrictions through an independent observer.
5. [ ] Run owner and non-owner scenarios on an approved Mac. Export sanitized XCTest observations with route, revision and policy outcome. A direct in-process intent call covers only its handler.
6. [ ] Check the observed state on a destination supporting the real input path. Record OS, build and route. A mock, build-only pass or simulator skip leaves the platform requirement open. Remove only this test’s fixture data.

## Verification

- [ ] **Acceptance** · Changing a synthetic record through Shortcuts and through the screen yields the same revision and role checks.
- [ ] **Failure case** · An intent that changes another user’s record or applies twice must fail even when the visible UI path is correct.
- [ ] **[Project independence](../README.md#project-independence)** · Change the actor and resource keys in the fixture. Verify both routes against the same independent expectation.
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
  -only-testing:FixtureUITests/IntentParityTests
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Apple · App Intents Testing](https://developer.apple.com/documentation/AppIntentsTesting) — Out-of-process validation of intents and queries.
