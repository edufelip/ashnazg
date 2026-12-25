# U01 · Collect native accessibility findings

[All plans](../README.md) · Accessibility and visual quality · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Normalize Android and Apple audit issues by affected control, rule and app state without merging distinct platform rules.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-24 |
| Evidence | [Tests](../../tests/test_native_audit.py) |

**Required when implementing U01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Pair semantic assertions with native audit tools and named reference images. Human assistive-technology review remains necessary.

This extends [I56](../../docs/superpowers/plans/2026-12-21-ashnazg/experience.md#i56). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_profiles.py`](../../scripts/android_profiles.py) · `observe`, `verify_retained`
- [`scripts/experience/ios_observation.py`](../../scripts/experience/ios_observation.py) · `produce_ios_observation`
- [`scripts/experience/matrix.py`](../../scripts/experience/matrix.py) · `expand_profiles`

## Input and expected result

Android accessibility findings and Apple test audit issues tagged with screen, platform rule and target → per-platform findings.

**Worked example** · One unlabeled fixture button on two platforms gives two platform-tagged issues. Missing Apple output means one uncovered platform.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"unlabeled_android_buttons": 1, "apple_result": null},
  "expect": {"issues": 1, "uncovered": ["ios"]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/native_audit.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_native_audit.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Add small native audit adapters to controlled fixtures using Android accessibility checks and supported XCTest audits. Export only rule identifier, target alias, severity, source and screen key.
4. [x] Normalize records into a common envelope. Preserve platform rule IDs, scan scope and unavailable checks. Deduplicate only identical issue, target, platform and state combinations.
5. [x] Run a missing-label fixture and corrected build on each supported host. Keep automated results separate from a human assistive-technology review. Verify that one skipped platform is visible.
6. [x] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [x] **Acceptance** · Seed a missing label on each platform. Report one source-specific finding per build and mark an unavailable audit untested.
- [x] **Failure case** · The same missing label on both platforms remains two findings. A failed audit process cannot become an empty clean result.
- [x] **[Project independence](../README.md#project-independence)** · Audit a second fixture with different control labels and IDs. Retain the same native rule identifiers.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_profiles.py).

```sh
python3 -B -m unittest -v tests.test_native_audit
python3 -B -m unittest -v tests.test_android_profiles
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

### 2026-12-24 · Android audited on an emulator · Unreleased

Ran on an API 35 google_apis x86_64 emulator with Accessibility Test Framework
4.1.1, preset `VERSION_4_0_CHECKS`:

```sh
python3 scripts/ci_gradle.py --workdir agent-android -- --no-daemon \
  -Pandroid.useAndroidX=true :fixture:lint :fixture:assembleDebug :fixture:assembleDebugAndroidTest
apk=agent-android/fixture/build/outputs/apk
adb -s emulator-5590 install -r $apk/debug/fixture-debug.apk
adb -s emulator-5590 install -r $apk/androidTest/debug/fixture-debug-androidTest.apk
python3 -B -m scripts.native_audit examples/accessibility/native-audit-live.json --serial emulator-5590 \
  --component dev.ashnazg.fixture.test/androidx.test.runner.AndroidJUnitRunner \
  --test-class dev.ashnazg.fixture.AccessibilityAuditTest
```

- It exited 1 with two findings, as expected: `SpeakableTextPresentCheck` on
  `audit_notes_save` and on `audit_queue_retry`, both with severity `error`. Both
  corrected screens were clean. The iOS row said `untested`.
- The second screen has other labels and IDs and kept the same rule identifier.
- The saved [`am instrument` output](../../examples/accessibility/native-audit-android.txt)
  is real. Nothing had to be removed from it.
- Mutation check: with the missing-label variant given a label, both
  missing-label tests failed with "the seeded missing label was not found", and
  the command reported `audit_process_failed` instead of a clean result.
- `ClickableSpanCheck`, `TextContrastCheck`, `ImageContrastCheck` and
  `EditableContentDescCheck` ran on no element. They are listed under
  `not_run_rules`, so "clean" does not cover contrast. `RedundantDescriptionCheck`
  did not run on the missing-label screens.
- The audit libraries are only in the test APK. The fixture APK has no audit,
  AndroidX or Guava classes. `test lint assembleDebug` passes without the flag.

### 2026-12-24 · iOS audited on a simulator in hosted CI · Unreleased

[Hosted CI](https://github.com/edufelip/ashnazg/actions/runs/51676381362) ran
[`AccessibilityAuditTests.swift`](../../platform/ios/UITests/AccessibilityAuditTests.swift)
at commit `9e428ce` with Xcode 26.6 on an iPhone 17 simulator with iOS 26.5. All four
tests passed. The audit reported `sufficientElementDescription` on `audit-notes-save`
and on `audit-queue-retry`, and nothing on the corrected screens. This closes steps 3
and 5 and the acceptance check.

- The saved [output](../../examples/accessibility/native-audit-ios.txt) is complete.
  Nothing had to be removed from it.
- `python3 -B -m scripts.native_audit examples/accessibility/native-audit.json` now
  exits 1 with four findings, two per platform, and no uncovered platform.
- Apple reports no severity, so it stays `not_reported`.
- Apple does not say which elements a rule looked at. A rule counts as run because it
  was requested and the audit finished, unlike the Android checks in `not_run_rules`.

The workflow exports the attached results with:

```sh
xcrun xcresulttool export attachments --path Probe.xcresult --output-path attachments
jq -r '.[].attachments[] | select(.suggestedHumanReadableName | startswith("accessibility-audit-"))
  | .exportedFileName' attachments/manifest.json |
  while read -r name; do cat "attachments/$name"; done > native-audit-ios.txt
```

### 2026-12-24 · Review corrections · Unreleased

- A rule can skip a whole screen without naming an element. `ClickableSpanCheck`
  does so on current Android versions, and was wrongly listed as evaluated. The
  Android recording was made again and lists it under `not_run_rules`. The two
  findings are the same.
- `cleanup` said `verified` as soon as the stop command returned. It now checks
  that neither the test nor the audited app is still running.
- A recording with Windows line endings gives the same result.
- A second review found that a missing `pidof` also counted as "nothing is running".
  The device must now say that it found no process, and the integration step fails
  without that.
- A rule that names no element and still reports a finding counts as evaluated. The
  audit used to be unreadable as a whole then. Neither fixture screen triggers this,
  so only the build and the unchanged result of a new live run cover it.
- A control named `password` can have an alias.
- A recording said `cleanup: verified` although no device was asked. It says
  `not_needed` now.
- In two of eight hosted runs an iOS audit stopped with `Audit failed to complete in time`,
  once on each screen. The test failed and no result was saved for that screen, as it
  should be. Apple stops an audit after about 15 seconds, and a finished one took 2 to 10
  seconds on these shared Macs. Waiting for the simulator to start did not prevent the
  second failure. The test now repeats an audit that ended with exactly this error, up to
  three attempts, and drops what the unfinished one reported. The test log names every
  attempt that did not finish and how many issues were dropped. The saved report does not
  mention them. If none finishes, the test still fails.

No person has reviewed either fixture with a screen reader, and the report always
says so. No physical device was used.

### 2026-12-24 · Hosted evidence · Unreleased

The Android audit passed its checks in hosted CI on the emulator (API 35). It found the
missing label on both faulty screens and none on the corrected one. The
[saved report](../../docs/evidence/live-outcomes-167db47/README.md) is from commit `167db47`.

## References

- [Android · accessibility checking](https://developer.android.com/training/testing/espresso/accessibility-checking) — Automated accessibility checks for Android views.
- [Apple · accessibility audits](https://developer.apple.com/documentation/accessibility/performing-accessibility-audits-for-your-app) — Auditing screens in UI tests.
