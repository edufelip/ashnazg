# U03 · Record reading and focus journeys

[All plans](../README.md) · Accessibility and visual quality · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Compare actual observed focus order against the intended task and identify focus escaping a modal.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing U03.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Pair semantic assertions with native audit tools and named reference images. Human assistive-technology review remains necessary.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_profiles.py`](../../scripts/android_profiles.py) · `observe`, `verify_retained`
- [`scripts/experience/screen_graph.py`](../../scripts/experience/screen_graph.py) · `Graph`, `unexplored`
- [`scripts/experience/ios_observation.py`](../../scripts/experience/ios_observation.py) · `produce_ios_observation`

## Input and expected result

Ordered accessibility focus events, modal boundaries and expected reachable controls → first skipped target, escape or cycle.

**Worked example** · Modal order should be A,B,C,A. A,B,A,B is a trap and A,Home leaks focus outside the modal.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"modal_order": ["A", "B", "C"], "observed": ["A", "B", "A", "B"]},
  "expect": {"trap": true, "unreached": ["C"]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/focus_path.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_focus_path.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Create a fixture screen with a three-control modal and underlying page. Define a semantic expected sequence and an explicit modal wrap rule. Capture real focus events on each supported platform.
4. [ ] Track focus separately for keyboard and assistive technology. Detect revisits that exclude a required control, invisible targets and focus escaping before dismiss. Stop at a bounded step count.
5. [ ] Run healthy, trapped and background-escape cases. Record what input source generated the events and request manual screen-reader confirmation when events are not exposed.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A seeded focus trap or jump behind a dialog fails. Mark missing screen-reader evidence separately.
- [ ] **Failure case** · A visually correct screen with a trapped focus sequence must fail. Synthetic traversal cannot be reported as VoiceOver or TalkBack evidence.
- [ ] **[Project independence](../README.md#project-independence)** · Run with a different focus order and modal contents. Respect the supplied traversal order and boundaries.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_profiles.py).

```sh
python3 -B -m unittest -v tests.test_focus_path
python3 -B -m unittest -v tests.test_android_profiles
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Apple · accessibility audits](https://developer.apple.com/documentation/accessibility/performing-accessibility-audits-for-your-app) — Auditing screens in UI tests.
- [Android · accessibility checking](https://developer.android.com/training/testing/espresso/accessibility-checking) — Automated accessibility checks for Android views.
