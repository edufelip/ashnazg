# J01 · Verify the store list follows the map

[All plans](../README.md) · Native features and real devices · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

After native map movement, compare the visible stores with a fixture region and viewport bounds. Verify that selecting one opens the right details.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing J01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use a small set of dedicated phones for claims that need hardware. Mark every simulated input and account tier.

This extends [I71](../../docs/superpowers/plans/2026-12-21-ashnazg/ios.md#i71). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/map_evidence.py`](../../scripts/map_evidence.py) · `crop`, `changed_ratio`
- [`scripts/android_mapbox_probe.py`](../../scripts/android_mapbox_probe.py) · `parse_events`, `correlate_crashes`
- [`scripts/meer_dev_journey.py`](../../scripts/meer_dev_journey.py) · `MeerRun`

## Input and expected result

Two controlled geographic regions, fixture shop coordinates, expected viewport and selected ID → map, list and navigation verdicts.

**Worked example** · The original viewport contains [11,12], the panned viewport [21,22]. A list still showing [11,12] must fail.

Use this synthetic test case in step 2. Set up `given` on a clean fixture and assert each field in `expect`. Adapt these example keys to the implementation’s types. Keep the expected values independent of the code under test.

```json
{
  "given": {"before": [11, 12], "after": [21, 22], "displayed": [11, 12]},
  "expect": {"outcome": "failed", "missing": [21, 22], "stale": [11, 12]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/map_results.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_map_results.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Reuse classify_map and its existing evidence requirements. Supply a seeded store dataset with one interior point per region plus a shared boundary case. Declare edge inclusion rules.
4. [ ] After the native pan and Search Here, record actual viewport and completed query generation. Compute expected IDs from the dataset, reconcile pagination and compare the full returned list. Tap one fixture result and inspect detail identity.
5. [ ] Verify initial and new regions on a known test build. Emit separate results for movement, tile evidence, list refresh and detail selection. A simulated geometry test stays labeled offline.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A moving map with an unchanged list fails even when Search Here appears and disappears correctly.
- [ ] **Failure case** · Return the old list with the correct new count after a successful pan. The list check must fail even if every button and tile assertion passes.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_map_evidence.py).

```sh
python3 -B -m unittest -v tests.test_map_results
python3 -B -m unittest -v tests.test_map_evidence
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Android · extended controls](https://developer.android.com/studio/run/emulator-extended-controls) — Location and camera reference behaviors.
- [Android · UI Automator](https://developer.android.com/training/testing/other-components/ui-automator) — Window handling and bounded UI queries.
