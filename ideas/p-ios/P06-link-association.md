# P06 · Diagnose real universal link associations

[All plans](../README.md) · iOS beyond the foreground app · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Compare entitlements, the approved association file and a real user-originated tap to distinguish misconfiguration from routing failure.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing P06.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use fixture apps on a permitted Apple toolchain. Limit findings to the tested fixture and platform.

Read these existing files in order. Paths below are relative to the repository root.

- [`platform/ios/Fixture/ProbeApp.swift`](../../platform/ios/Fixture/ProbeApp.swift) · `ProbeApp`, `ProbeView`
- [`platform/ios/UITests/SimulatorProbeTests.swift`](../../platform/ios/UITests/SimulatorProbeTests.swift) · `SimulatorProbeTests`
- [`platform/ios/project.yml`](../../platform/ios/project.yml) · `Fixture`, `FixtureUITests`
- [`platform/ios/README.md`](../../platform/ios/README.md)

## Input and expected result

Approved test domain, app identifier, entitlements, association document and tapped URL path → association and routing diagnoses.

**Worked example** · An owned fixture domain includes /items/17 but excludes /private/17. A genuine external tap should open only the first in the app.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "include": ["/items/*"],
    "exclude": ["/private/*"],
    "external_taps": ["/items/17", "/private/17"],
    "association_verified": true
  },
  "expect": {"destinations": ["app", "browser"]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Put the fixture behavior in `platform/ios/Fixture/LinkAssociation.swift`. Expose an opt-in fixture route in `ProbeApp.swift` with stable accessibility identifiers. Preserve the existing counter and text-entry tests. Add any required targets in `project.yml` and regenerate the project.
2. [ ] Create `platform/ios/UITests/LinkAssociationTests.swift` with `LinkAssociationTests: XCTestCase`. Reset the fixture state for each case, use bounded XCTest expectations, and attach only sanitized observations. Skip unavailable capabilities with an explicit reason. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Parse a reviewed local association file and signed fixture entitlements. Evaluate supported paths, exclusions, relevant ordering and app identifier. Mark unfamiliar rules unsupported. No domain changes.
4. [ ] Instrument the fixture to record the sanitized inbound route. Open one included and one excluded link from an external user-facing source with an actual tap. Keep direct app launches distinct.
5. [ ] Compare predicted handling, actual destination and in-app route on a provisioned test destination. Preserve browser choice and system association uncertainty as separate diagnoses.
6. [ ] Check the observed state on a destination supporting the real input path. Record OS, build and route. A mock, build-only pass or simulator skip leaves the platform requirement open. Remove only this test’s fixture data.

## Verification

- [ ] **Acceptance** · One deliberately excluded path stays in the browser. An included link reaches the intended screen.
- [ ] **Failure case** · A direct deep link or address-bar navigation cannot satisfy universal link acceptance. An excluded URL opening private content must fail.
- [ ] **[Project independence](../README.md#project-independence)** · Parse two synthetic app and domain combinations with different route rules. A live test must use its separately configured signed fixture.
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
  -only-testing:FixtureUITests/LinkAssociationTests
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Apple · Universal links](https://developer.apple.com/documentation/Technotes/tn3155-debugging-universal-links) — Association and troubleshooting.
