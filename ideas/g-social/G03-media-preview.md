# G03 · Preview campaign assets locally

[All plans](../README.md) · Persistent apps and social workflows · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Show crop, subtitle and cover overlays against configurable format guides before any handoff.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Next |
| Effort | S · 1–3 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing G03.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Default to offline previews and synthetic accounts. Treat actual provider eligibility, account consent and each external write as separate decisions.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/divergence.py`](../../scripts/experience/divergence.py) · `build_report`, `render_html`
- [`scripts/map_evidence.py`](../../scripts/map_evidence.py) · `crop`, `changed_ratio`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`

## Input and expected result

Local media dimensions, rotation, normalized crop anchors, safe-area rectangles and manual caption bounds → annotated local preview and overlaps.

**Worked example** · At 1080 by 1920 reserve the bottom 200 pixels. A caption ending at y=1800 overlaps by 80 pixels.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"height_px": 1920, "reserved_bottom_px": 200, "caption_end_px": 1800},
  "expect": {"overlap_px": 80, "needs_review": true}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/media_preview.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_media_preview.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Start with one user-supplied still frame. Normalize orientation, calculate scale-to-cover and scale-to-fit separately and project the source rectangles into each target frame. Version the guide dimensions.
4. [ ] Render SVG overlays for visible crop, reserved controls, logo and caption bounds. Escape labels. Flag a clipped source or intersecting region with coordinates. Avoid uploading or editing the source.
5. [ ] Build a synthetic 1080 by 1920 frame with a handle at the edge and a subtitle crossing the lower safe area. Verify crop warnings and a clean centered control in a network-disabled browser.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A clipped handle and a subtitle under a control region are flagged on a synthetic vertical video with no upload.
- [ ] **Failure case** · An unknown platform guide or absent caption bounds must say unassessed. A rotated frame cannot reuse unrotated coordinates.
- [ ] Verify that the test created no real draft, message, upload or post. Keep account credentials out of fixtures and evidence.
- [ ] **[Project independence](../README.md#project-independence)** · Use two supplied sets of image bounds and safe areas. The same renderer must detect overlaps in both.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_divergence.py).

```sh
python3 -B -m unittest -v tests.test_experience_media_preview
python3 -B -m unittest -v tests.test_experience_divergence
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Android · sharing](https://developer.android.com/develop/ui/compose/sharing/send) — Sharesheet and URI grants.
- [TikTok · posting API](https://developers.tiktok.com/docs/en/content-posting-api-overview) — Direct posting versus creator-finished drafts.
