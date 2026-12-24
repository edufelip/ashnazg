# J01 · Verify that results follow the map viewport

[All plans](../README.md) · Native features and real devices · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

After native map movement, compare visible result IDs with fixture coordinates and viewport bounds. Verify that selecting one opens the right details.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-23 |
| Evidence | [tests/test_map_results.py](../../tests/test_map_results.py) |

**Required when implementing J01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use a small set of dedicated phones for claims that need hardware. Mark every simulated input and account tier.

This extends [I71](../../docs/superpowers/plans/2026-12-21-ashnazg/ios.md#i71). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/map_evidence.py`](../../scripts/map_evidence.py) · `crop`, `changed_ratio`
- [`scripts/android_mapbox_probe.py`](../../scripts/android_mapbox_probe.py) · `parse_events`, `correlate_crashes`
- [`tests/test_map_evidence.py`](../../tests/test_map_evidence.py) · synthetic image inputs

## Input and expected result

Two controlled geographic regions, fixture point coordinates, expected viewport and selected ID → map, list and navigation verdicts.

**Worked example** · The original viewport contains [11,12], the panned viewport [21,22]. A list still showing [11,12] must fail.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"before": [11, 12], "after": [21, 22], "displayed": [11, 12]},
  "expect": {"outcome": "failed", "missing": [21, 22], "stale": [11, 12]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/map_results.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_map_results.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Define an adapter for pan, optional refresh, viewport bounds, result IDs and selected detail ID. Give it a seeded dataset with two interior points per region and a shared boundary case. Declare edge inclusion rules. Reuse `crop` and `changed_ratio` for image diagnostics only. The existing `classify_map` assumes a particular view and label.
4. [x] After the pan, let the fixture refresh automatically or activate its configured control. Record the observed viewport and completed query generation. Compute expected IDs from the dataset, reconcile pagination and compare the full returned list. Tap one fixture result and inspect detail identity.
5. [x] Verify initial and new regions on an Ashnazg map fixture. Keep SDK-specific evidence in its adapter. Emit separate results for movement, tile evidence, list refresh and detail selection. A simulated geometry test stays labeled offline.
6. [x] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [x] **Acceptance** · A moving map with an unchanged list fails even when the refresh action completes.
- [x] **Failure case** · Return the old list with the correct new count after a successful pan. The list check must fail even if every button and tile assertion passes.
- [x] **[Project independence](../README.md#project-independence)** · Test both a button-driven map and an auto-refreshing map with different native identifiers. Use the same result comparison and require no fixed label.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_map_evidence.py).

```sh
python3 -B -m unittest -v tests.test_map_results
python3 -B -m unittest -v tests.test_map_evidence
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-23** · Implemented offline verifier in [`scripts/map_results.py`](../../scripts/map_results.py) with `MapResultsAdapter`, `InMemoryMapResultsAdapter`, `expected_ids_for_viewport`, `run(request, adapter, *, live=False)`, and symlink/ancestor-safe CLI `main`. Added synthetic fixtures [`examples/native/map-results-stale.json`](../../examples/native/map-results-stale.json) and [`examples/native/map-results-pass.json`](../../examples/native/map-results-pass.json), plus TDD unit suite [`tests/test_map_results.py`](../../tests/test_map_results.py). Confirmed initial red failure on missing `scripts.map_results`, then green run via `timeout 60s python3 -B -m unittest -v tests.test_map_results tests.test_map_evidence`. Live hardware/emulator map SDK runs remain untested.

## References

- [Android · extended controls](https://developer.android.com/studio/run/emulator-extended-controls) — Location and camera reference behaviors.
- [Android · UI Automator](https://developer.android.com/training/testing/other-components/ui-automator) — Window handling and bounded UI queries.
