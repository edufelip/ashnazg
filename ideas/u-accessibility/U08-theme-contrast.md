# U08 · Test meaning across themes

[All plans](../README.md) · Accessibility and visual quality · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Pair foreground and background samples with semantic roles and native findings for dark, light and high-contrast modes.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Lab |
| Effort | L · 3–6 weeks |
| Version added | Unreleased |
| Date added | 2026-12-26 |
| Evidence | [Visual workflow tests](../../tests/test_workflow_visual.py) |

**Required when implementing U08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Pair semantic assertions with native audit tools and named reference images. Human assistive-technology review remains necessary.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_profiles.py`](../../scripts/android_profiles.py) · `observe`, `verify_retained`
- [`scripts/map_evidence.py`](../../scripts/map_evidence.py) · `crop`, `changed_ratio`
- [`scripts/experience/matrix.py`](../../scripts/experience/matrix.py) · `expand_profiles`

## Input and expected result

Role, intended state, composited foreground and background samples and selected audit thresholds → review findings per theme.

**Worked example** · An opaque black glyph on white has ratio 21. The same gray on the same gray gives 1.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"foreground": "#000000", "background": "#ffffff", "opacity": 1},
  "expect": {"contrast_ratio": 21}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/theme_contrast.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_theme_contrast.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Build a fixture palette with light, dark and high-contrast variants. Identify text interior and background regions with known geometry. Flag images or gradients whose effective background is uncertain.
4. [ ] Composite alpha, convert sRGB channels to linear light, compute relative luminance and compare the ratio to the applicable documented criterion for that role. Record the rule version.
5. [ ] Use black on white as a 21-to-1 control and identical colors as a 1-to-1 failure. Match sample positions to native audit results. Test a deliberately muted primary action.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A disabled-looking primary action in dark mode produces a reviewable contrast finding with its actual background.
- [ ] **Failure case** · Never infer a pass from a design token when the rendered background differs. Missing samples and unverified criteria require manual review.
- [ ] Record a go or stop decision with measured limits and missing evidence. Keep the experiment opt-in. A stop decision belongs under `Deferred` with its rationale.
- [x] **[Project independence](../README.md#project-independence)** · Supply a different palette and semantic role map. Compute contrast from actual foreground and background samples.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_profiles.py).

```sh
python3 -B -m unittest -v tests.test_experience_theme_contrast
python3 -B -m unittest -v tests.test_android_profiles
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

2026-12-26 · [Offline visual workflow](../../docs/workflow-visual.md) · `python3 -B -m unittest tests.test_workflow_visual` passed. Rendered black and white measured 21, equal gray measured 1, and a second palette measured 3.36 for an icon and text under separate criteria. A muted action failed in dark mode. Continue with opt-in review of opaque samples only. Native audit matching and device validation remain open.

## References

- [Apple · accessibility audits](https://developer.apple.com/documentation/accessibility/performing-accessibility-audits-for-your-app) — Auditing screens in UI tests.
- [Android · testing different screens](https://developer.android.com/training/testing/different-screens) — Screen and window configurations.
