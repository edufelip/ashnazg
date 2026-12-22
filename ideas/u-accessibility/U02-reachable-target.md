# U02 · Check whether a target is actually reachable

[All plans](../README.md) · Accessibility and visual quality · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Intersect target bounds with the visible window and overlays, then verify an allowed interaction on a disposable app.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing U02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Pair semantic assertions with native audit tools and named reference images. Human assistive-technology review remains necessary.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_profiles.py`](../../scripts/android_profiles.py) · `observe`, `verify_retained`
- [`scripts/android_control_probe.py`](../../scripts/android_control_probe.py) · `check_current`, `drop_response`
- [`agent-android/agent/src/main/java/dev/ashnazg/agent/WindowGeometryStability.java`](../../agent-android/agent/src/main/java/dev/ashnazg/agent/WindowGeometryStability.java) · `WindowGeometryStability`

## Input and expected result

Target rectangle, current viewport, window z-order, insets and keyboard region in one coordinate system → unobstructed region and test result.

**Worked example** · Button y=700–750 and a keyboard occupying y=680–800 leave zero visible height. Hiding the keyboard restores 50 units.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"button_y": [700, 750], "keyboard_y": [680, 800], "full_width": true},
  "expect": {"visible_height": 0, "reachable": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/reachable_target.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_reachable_target.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Normalize rotation, scale and half-open bounds. Clip to the app window, subtract opaque overlays and IME bounds and compute any remaining usable region. Invalidate geometry on generation or frame change.
4. [ ] Distinguish visible, partly covered, fully covered and unknown. For a permitted test only, issue a fresh semantic action and verify an independent expected UI change. A rectangle alone cannot prove touchability.
5. [ ] Test a fixture button before and after showing the keyboard. Include split windows, rotation and a translucent overlay with unknown touch behavior. Keep advice separate from automatic input.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A button covered by the keyboard fails even when its node is enabled and visible in the tree.
- [ ] **Failure case** · A fully covered enabled node cannot pass. If the keyboard moves after sampling, discard the old point and request fresh geometry.
- [ ] **[Project independence](../README.md#project-independence)** · Use a second layout and keyboard size. Base the result on observed geometry and current window state.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_profiles.py).

```sh
python3 -B -m unittest -v tests.test_experience_reachable_target
python3 -B -m unittest -v tests.test_android_profiles
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Android · accessibility checking](https://developer.android.com/training/testing/espresso/accessibility-checking) — Automated accessibility checks for Android views.
- [Android · testing different screens](https://developer.android.com/training/testing/different-screens) — Screen and window configurations.
