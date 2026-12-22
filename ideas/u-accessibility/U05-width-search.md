# U05 · Find the first broken screen width

[All plans](../README.md) · Accessibility and visual quality · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Search for the narrowest failing window around a layout breakpoint, then verify adjacent widths.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing U05.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Pair semantic assertions with native audit tools and named reference images. Human assistive-technology review remains necessary.

**Related inputs** · [U04 · Detect localization clipping](U04-clipping.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/matrix.py`](../../scripts/experience/matrix.py) · `expand_profiles`
- [`scripts/android_profiles.py`](../../scripts/android_profiles.py) · `observe`, `verify_retained`
- [`scripts/experience/checkpoints.py`](../../scripts/experience/checkpoints.py) · `digest_manifest`, `branch_from_seed`

## Input and expected result

Width range, coarse stride, refinement budget, invariant and fixed density → failing bands with passing neighbors.

**Worked example** · At widths 409,410,430,431 the fixture must produce pass, fail, fail, pass.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "widths": [409, 410, 430, 431],
    "results": ["pass", "fail", "fail", "pass"],
    "interior_verified": true
  },
  "expect": {"first_failing_width": 410, "last_failing_width": 430}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/width_search.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_width_search.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Sample the full width grid including both endpoints. Freeze locale and orientation, wait for measured content width and discard samples where the requested configuration was not applied.
4. [ ] Refine each change of state independently. Do not assume a single monotonic breakpoint. Recheck boundaries from both directions and mark unsampled gaps or hysteresis.
5. [ ] Use a fixture that fails between 410 and 430 logical units inclusive. Start at 360 with a stride of 10 through 480. Verify 409, 410, 430 and 431 individually.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · On a seeded layout that breaks only in a middle band, report both edges and the observed samples.
- [ ] **Failure case** · A search testing only 360 and 480 would miss the defect. A depleted budget must report the unexplored intervals.
- [ ] **[Project independence](../README.md#project-independence)** · Change the failing interval in the fake layout. Discover new boundaries without altering the search.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_matrix.py).

```sh
python3 -B -m unittest -v tests.test_width_search
python3 -B -m unittest -v tests.test_experience_matrix
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Android · testing different screens](https://developer.android.com/training/testing/different-screens) — Screen and window configurations.
- [Chromatic · baselines](https://www.chromatic.com/docs/branching-and-baselines/) — Branch-aware visual review.
