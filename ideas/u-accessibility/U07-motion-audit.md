# U07 · Check reduced motion and transient glitches

[All plans](../README.md) · Accessibility and visual quality · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Compare transition frame sequences under two motion settings and mark flashes or stale screens during navigation.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-26 |
| Evidence | [Visual workflow tests](../../tests/test_workflow_visual.py) |

**Required when implementing U07.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Pair semantic assertions with native audit tools and named reference images. Human assistive-technology review remains necessary.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/viewer_pacing.py`](../../scripts/experience/viewer_pacing.py) · `FramePacer`
- [`scripts/android_viewer_probe.py`](../../scripts/android_viewer_probe.py) · `balanced_orders`, `aggregate_runs`
- [`scripts/android_profiles.py`](../../scripts/android_profiles.py) · `observe`, `verify_retained`

## Input and expected result

Motion setting, capture cadence, transition interval and synthetic frame markers → transient violations and observation coverage.

**Worked example** · Frames [new,new,old,new] contain a leak at index 2 even when the first and final frames match.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"frames": ["new", "new", "old", "new"], "required": "new"},
  "expect": {"leak_indices": [2], "outcome": "failed"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/motion_audit.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_motion_audit.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Create default-motion and reduced-motion test profiles. Verify the setting actually took effect and record the original value. Start frame collection before a controlled navigation.
4. [ ] Compare expected transition state and forbidden content markers frame by frame. Record sample gaps and duplicate frames separately. Avoid assuming equal frame counts between profiles.
5. [ ] Inject a one-frame stale profile marker in both deterministic and instrumented runs. Report first offending frame and observed duration. Restore the owned setting in cleanup.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A one-frame previous profile leak appears in retained test frames even though both endpoints agree.
- [ ] **Failure case** · Matching final screenshots cannot clear a captured flash. Unsampled intervals cannot be described as leak-free.
- [x] **[Project independence](../README.md#project-independence)** · Replace the fixture’s marker and expected sequence. Detect a one-frame leak without matching app-specific pixels.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_viewer_pacing.py).

```sh
python3 -B -m unittest -v tests.test_motion_audit
python3 -B -m unittest -v tests.test_experience_viewer_pacing
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

2026-12-26 · [Offline visual workflow](../../docs/workflow-visual.md) · `python3 -B -m unittest tests.test_workflow_visual` passed. The sampled PNG audit found a one-frame return to stale content at index 2 between matching endpoints and caught a disappearing checkout summary while the keyboard moved. Matched normal and reduced transitions support unequal sample counts. Device setting verification and instrumented capture remain open.

## References

- [Android · testing different screens](https://developer.android.com/training/testing/different-screens) — Screen and window configurations.
- [Perfetto · FrameTimeline](https://perfetto.dev/docs/data-sources/frametimeline) — Expected and actual frame timing.
