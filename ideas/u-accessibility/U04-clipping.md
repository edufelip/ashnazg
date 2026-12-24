# U04 · Detect localization clipping

[All plans](../README.md) · Accessibility and visual quality · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Use expanded translations and large fonts with element bounds to locate text truncation around important actions.

| Tracking | Value |
| --- | --- |
| Status | Implemented |
| Priority | Later |
| Effort | S · 1–3 days |
| Version added | v0.4.0 |
| Date added | 2026-12-23 |
| Evidence | [tests/test_clipping.py](../../tests/test_clipping.py) |

**Required when implementing U04.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Pair semantic assertions with native audit tools and named reference images. Human assistive-technology review remains necessary.

This extends [I56](../../docs/superpowers/plans/2026-12-21-ashnazg/experience.md#i56). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/matrix.py`](../../scripts/experience/matrix.py) · `expand_profiles`
- [`scripts/android_profiles.py`](../../scripts/android_profiles.py) · `observe`, `verify_retained`
- [`scripts/map_evidence.py`](../../scripts/map_evidence.py) · `crop`, `changed_ratio`

## Input and expected result

Text layout bounds, visible parent bounds, allowed truncation flag, locale, scale and width → affected controls and clipped edges.

**Worked example** · A 180-unit action label in a 150-unit container with no approved truncation is a failing sample.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "label_width": 180,
    "available_width": 150,
    "allowed_truncation": false,
    "wrap": false
  },
  "expect": {"clipped": true, "overflow": 30}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/clipping.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_clipping.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Create long Portuguese and pseudo-expanded fixture strings. Preserve the expected full text in test data. Collect rendered line count, ellipsis flags and bounds separately from accessibility labels.
4. [x] Transform parent and child into the same units. Intersect visible text extent with clipping ancestors. Exempt only controls whose design explicitly allows truncation.
5. [x] Run normal and large text at narrow and wide widths. Record exact failing configuration, stable control ID and safe crop reference. Require a second render after layout settles.
6. [x] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [x] **Acceptance** · A long Portuguese label clips at one specific width. Report the locale, width and control.
- [x] **Failure case** · A full accessibility label over an ellipsized primary action still fails. A deliberately shortened secondary label with an approved exemption stays visible as exempt.
- [x] **[Project independence](../README.md#project-independence)** · Replace labels and locale. Detect truncation from the fixture’s layout and wrapping policy.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_matrix.py).

```sh
python3 -B -m unittest -v tests.test_clipping
python3 -B -m unittest -v tests.test_experience_matrix
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- 2026-12-23: Implemented `scripts/clipping.py` (`ClippingAdapter`, `InMemoryClippingAdapter`, `run(request, adapter, *, live=False)`, and standalone CLI `main(argv=None)` with symlink/ancestor/size-safe I/O and atomic `0o600` writes), worked fixture `examples/accessibility/clipping.json`, and fail-then-pass unit suite `tests/test_clipping.py`. Verified offline with `python3 -B -m unittest -v tests.test_clipping` (13/13 pass) and `python3 -B -m unittest -v tests.test_experience_matrix` (regression pass). Untested path: live device/renderer adapter execution (`live=True`) requires an external non-offline adapter and was not exercised in this offline run.

## References

- [Android · testing different screens](https://developer.android.com/training/testing/different-screens) — Screen and window configurations.
- [Apple · accessibility audits](https://developer.apple.com/documentation/accessibility/performing-accessibility-audits-for-your-app) — Auditing screens in UI tests.
