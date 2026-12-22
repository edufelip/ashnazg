# J05 · Replay a geographic route

[All plans](../README.md) · Native features and real devices · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Drive a fixture through a sequence of locations, coarse accuracy and lost signal to check nearby results.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing J05.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use a small set of dedicated phones for claims that need hardware. Mark every simulated input and account tier.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/map_evidence.py`](../../scripts/map_evidence.py) · `crop`, `changed_ratio`
- [`scripts/android_simulated_services.py`](../../scripts/android_simulated_services.py) · `service_receipt`, `validate_service_requests`
- [`scripts/experience/scenarios.py`](../../scripts/experience/scenarios.py) · `Scenario`, `run_parallel`

## Input and expected result

Synthetic time-ordered locations, accuracy, permission state and stale points → expected nearby IDs over time.

**Worked example** · Positions arrive with timestamps 1,3,2. Keep the state at 3 and explicitly mark position 2 stale.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"timestamps": [1, 3, 2]},
  "expect": {"active_timestamp": 3, "stale": [2]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/route_replay.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_route_replay.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Define a small route across two synthetic regions with timestamps and uncertainty radii. Inject through a fixture-only location provider. Record the actual delivered sample identity and active permission level.
4. [ ] Calculate expected region membership independently. Mark boundary cases uncertain, reject out-of-order samples and switch to coarse assertions when accuracy decreases. Avoid retaining personal coordinates.
5. [ ] Test exact, coarse, no-signal and recovered phases. Verify current nearby results after each transition. Restore the original test provider and permission state.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A stale sample cannot move the user backwards or retain exact-location precision after a downgrade.
- [ ] **Failure case** · Deliver an older precise location after a downgrade. The client must not return to the old region or reveal retained precision.
- [ ] **[Project independence](../README.md#project-independence)** · Change coordinates, region boundaries and permission timing. The same fixture provider must work without a fixed city or service.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_map_evidence.py).

```sh
python3 -B -m unittest -v tests.test_route_replay
python3 -B -m unittest -v tests.test_map_evidence
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Android · extended controls](https://developer.android.com/studio/run/emulator-extended-controls) — Location and camera reference behaviors.
- [WireMock · stateful behavior](https://wiremock.org/docs/stateful-behaviour/) — Scenario states and transitions.
