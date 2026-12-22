# H02 · Reverse response order

[All plans](../README.md) · Resilience and app lifecycle · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Finish the newer search first, then deliver the older result to find stale data that overwrites current intent.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing H02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use controlled test services, local fixtures and approved debug hooks. Do not inject faults into live provider traffic.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/http_replay.py`](../../scripts/experience/http_replay.py) · `ReplayTransport`, `derive_seed`
- [`scripts/android_simulated_services.py`](../../scripts/android_simulated_services.py) · `service_receipt`, `validate_service_requests`
- [`scripts/meer_dev_journey.py`](../../scripts/meer_dev_journey.py) · `MeerRun`

## Input and expected result

Search A and B with request generation, expected region and store IDs → selected generation, list and map results.

**Worked example** · Search A returns [1,2], B returns [7,8]. Complete B and then A. The UI must keep [7,8].

Use this synthetic test case in step 2. Set up `given` on a clean fixture and assert each field in `expect`. Adapt these example keys to the implementation’s types. Keep the expected values independent of the code under test.

```json
{
  "given": {
    "search_order": ["A", "B"],
    "results": {"A": [1, 2], "B": [7, 8]},
    "completion_order": ["B", "A"]
  },
  "expect": {"visible": [7, 8], "stale_ignored": ["A"]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/search_order.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_search_order.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Use a test service with two controlled response barriers. Issue searches in order A then B. Wait for both request receipts, release B first and confirm the new selection.
4. [ ] Release A last and wait through a bounded render interval. Read current selection, result IDs and viewport independently. Keep canceled requests distinguishable from responses actually delivered.
5. [ ] Repeat with normal order and a faulty client that applies every reply. Use two equal-size store lists to rule out count-only checking. Preserve ordering evidence.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · Type two GuiaBrechó cities. The list and map still show the last city after both responses finish.
- [ ] **Failure case** · If A overwrites either B’s list or viewport, fail. If A was canceled before delivery, report cancellation coverage separately from stale-response handling.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_simulated_services.py).

```sh
python3 -B -m unittest -v tests.test_search_order
python3 -B -m unittest -v tests.test_android_simulated_services
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [WireMock · stateful behavior](https://wiremock.org/docs/stateful-behaviour/) — Scenario states and transitions.
- [Hypothesis · stateful testing](https://hypothesis.readthedocs.io/en/latest/stateful.html) — Sequences of rules and invariants.
