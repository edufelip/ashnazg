# P05 · Audit interruptions during media playback

[All plans](../README.md) · iOS beyond the foreground app · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Pause a synthetic video clip on an interruption and compare behavior on return with the user’s previous choice.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing P05.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use fixture apps on a permitted Apple toolchain. Limit findings to the tested fixture and platform.

Read these existing files in order. Paths below are relative to the repository root.

- [`platform/ios/Fixture/ProbeApp.swift`](../../platform/ios/Fixture/ProbeApp.swift) · `ProbeApp`, `ProbeView`
- [`platform/ios/UITests/SimulatorProbeTests.swift`](../../platform/ios/UITests/SimulatorProbeTests.swift) · `SimulatorProbeTests`
- [`platform/ios/project.yml`](../../platform/ios/project.yml) · `Fixture`, `FixtureUITests`
- [`platform/ios/README.md`](../../platform/ios/README.md)

## Input and expected result

Fixture player ID, prior user intent and AVAudioSession interruption events → state transitions and active playback count.

**Worked example** · Playback starts, interruption begins, user pauses, interruption ends with resume allowed. The expected final state is paused.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"events": ["play", "interrupt", "user_pause", "resume_permitted"]},
  "expect": {"state": "paused", "playing_streams": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Put the fixture behavior in `platform/ios/Fixture/AudioResume.swift`. Expose an opt-in fixture route in `ProbeApp.swift` with stable accessibility identifiers. Preserve the existing counter and text-entry tests. Add any required targets in `project.yml` and regenerate the project.
2. [ ] Create `platform/ios/UITests/AudioResumeTests.swift` with `AudioResumeTests: XCTestCase`. Reset the fixture state for each case, use bounded XCTest expectations, and attach only sanitized observations. Skip unavailable capabilities with an explicit reason. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Add an owned short local silent sample and a player state machine for playing, manually paused, interrupted and stopped. Record user intent independently from current AVPlayer rate.
4. [ ] Map interruption begin and end to decisions. Resume only if previously playing, still desired and permitted by the end event. Deduplicate repeated notifications and detach observers on teardown.
5. [ ] Exercise deterministic event sequences in a unit test, then a supported system interruption in an authorized test environment. Record actual playback state, no microphone or call content.
6. [ ] Check the observed state on a destination supporting the real input path. Record OS, build and route. A mock, build-only pass or simulator skip leaves the platform requirement open. Remove only this test’s fixture data.

## Verification

- [ ] **Acceptance** · Playback paused by the user stays paused after the interruption and a second audio stream never starts.
- [ ] **Failure case** · A user pause during the interruption wins over a resume hint. Duplicate end events must not create another player or audio stream.
- [ ] **[Project independence](../README.md#project-independence)** · Use another synthetic clip and interruption sequence. Derive the expected player state from the fixture’s prior user actions.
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
  -only-testing:FixtureUITests/AudioResumeTests
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Apple · Audio session interruptions](https://developer.apple.com/documentation/AVFAudio/handling-audio-interruptions) — Interruption and resumption behavior.
