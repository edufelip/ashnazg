# U06 · Make visual masks accountable

[All plans](../README.md) · Accessibility and visual quality · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Version each dynamic region with an owner, rationale and expiration. Show exactly which pixels were excluded.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing U06.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Pair semantic assertions with native audit tools and named reference images. Human assistive-technology review remains necessary.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/divergence.py`](../../scripts/experience/divergence.py) · `build_report`, `render_html`
- [`scripts/map_evidence.py`](../../scripts/map_evidence.py) · `crop`, `changed_ratio`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`

## Input and expected result

Reviewed mask rectangles with owner, scope, reason, expiry and protected semantic regions → applied and rejected areas.

**Worked example** · A timestamp mask covering a protected price rectangle by one pixel is invalid. Two identical valid masks count the region once.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"mask": "timestamp", "protected": "price", "intersection_pixels": 1},
  "expect": {"valid": false, "reason": "protected_overlap"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/visual_masks.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_visual_masks.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Parse normalized masks with a reference image digest and viewport. Require finite bounds, a known owner and an expiry. Exclude masks that intersect protected controls or exceed a configured area budget.
4. [ ] Union overlapping pixels before computing coverage. Render an outline and the unmasked diff alongside the masked result. Bind every exception to the intended branch baseline.
5. [ ] Compare a changing timestamp and a deliberately altered total. Confirm the timestamp can be excluded while a financial or identity field remains checked.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A mask covering the purchase total is rejected and an expired exemption cannot silently retain a pass.
- [ ] **Failure case** · A mask covering the purchase total or an expired mask must never make an image comparison pass. A viewport change requires revalidation.
- [ ] **[Project independence](../README.md#project-independence)** · Rename all regions and load another mask set. Protect only the declared regions and reject overlapping masks.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_divergence.py).

```sh
python3 -B -m unittest -v tests.test_experience_visual_masks
python3 -B -m unittest -v tests.test_experience_divergence
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Chromatic · baselines](https://www.chromatic.com/docs/branching-and-baselines/) — Branch-aware visual review.
- [Playwright · trace viewer](https://playwright.dev/docs/trace-viewer) — Action timeline with UI state and network context.
