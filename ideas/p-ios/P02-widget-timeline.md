# P02 · Verify widget freshness after edits

[All plans](../README.md) · iOS beyond the foreground app · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Compare a rendered widget timeline with seeded application data and its declared refresh policy.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing P02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use fixture apps on a permitted Apple toolchain. Limit findings to the tested fixture and platform.

Read these existing files in order. Paths below are relative to the repository root.

- [`platform/ios/Fixture/ProbeApp.swift`](../../platform/ios/Fixture/ProbeApp.swift) · `ProbeApp`, `ProbeView`
- [`platform/ios/project.yml`](../../platform/ios/project.yml) · `Fixture`, `FixtureUITests`
- [`platform/ios/UITests/SimulatorProbeTests.swift`](../../platform/ios/UITests/SimulatorProbeTests.swift) · `SimulatorProbeTests`
- [`platform/ios/README.md`](../../platform/ios/README.md)

## Input and expected result

Seeded appointment, fixture clock, widget timeline entries and refresh policy → expected and observed widget freshness windows.

**Worked example** · Change the appointment at 10:00, require freshness by 10:15 and observe the old value at 10:16. Record a missed target.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "change_min": 600,
    "deadline_min": 615,
    "observation_min": 616,
    "observed": "old"
  },
  "expect": {"fresh": false, "minutes_overdue": 1}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Put the fixture behavior in `platform/ios/Fixture/WidgetTimeline.swift`. Expose an opt-in fixture route in `ProbeApp.swift` with stable accessibility identifiers. Preserve the existing counter and text-entry tests. Add any required targets in `project.yml` and regenerate the project.
2. [ ] Create `platform/ios/UITests/WidgetTimelineTests.swift` with `WidgetTimelineTests: XCTestCase`. Reset the fixture state for each case, use bounded XCTest expectations, and attach only sanitized observations. Skip unavailable capabilities with an explicit reason. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Add a WidgetKit test extension and a deterministic timeline provider for the fixture. Use only a test-owned shared container where provisioning permits. Separate proposed entry dates from observed rendering.
4. [ ] Change the appointment after the initial view. Record requested reload, next eligible update and actual visible revision. Bound the observation by an explicit product freshness target. Record OS scheduling delays.
5. [ ] Unit-test entry generation first. On a qualified destination observe actual widget content before and after the edit. Report scheduling delay and stale content separately.
6. [ ] Check the observed state on a destination supporting the real input path. Record OS, build and route. A mock, build-only pass or simulator skip leaves the platform requirement open. Remove only this test’s fixture data.

## Verification

- [ ] **Acceptance** · An old appointment still visible beyond the agreed refresh window produces a discrepancy with both timestamps.
- [ ] **Failure case** · A correct generated timeline cannot prove the rendered widget updated. Unknown app-group access must leave the system test unsupported.
- [ ] **[Project independence](../README.md#project-independence)** · Replace the timeline entries and freshness target. The verdict must follow the configured deadline.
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
  -only-testing:FixtureUITests/WidgetTimelineTests
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Apple · WidgetKit timelines](https://developer.apple.com/documentation/widgetkit/timeline) — Timeline entries and scheduling.
