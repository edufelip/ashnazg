# H02 · Reverse response order

[All plans](../README.md) · Resilience and app lifecycle · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Finish the newer search first, then deliver the older result to find stale data that overwrites current intent.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-23 |
| Evidence | [`scripts/search_order.py`](../../scripts/search_order.py) · [`tests/test_search_order.py`](../../tests/test_search_order.py) · [`examples/resilience/search-order.json`](../../examples/resilience/search-order.json) |

**Required when implementing H02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use controlled test services, local fixtures and approved debug hooks. Do not inject faults into live provider traffic.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/http_replay.py`](../../scripts/experience/http_replay.py) · `ReplayTransport`, `derive_seed`
- [`scripts/android_simulated_services.py`](../../scripts/android_simulated_services.py) · `service_receipt`, `validate_service_requests`
- [`tests/fixtures/experience/support.py`](../../tests/fixtures/experience/support.py) · `FakeGuest`, `FakeClock`

## Input and expected result

Two queries with generation IDs, ordered result IDs and optional viewport bounds → selected generation and a verdict per declared display surface.

**Worked example** · Search A returns [1,2], B returns [7,8]. Complete B and then A. The UI must keep [7,8].

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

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

1. [x] Create `scripts/search_order.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_search_order.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Use a test service with two controlled response barriers. Issue searches in order A then B. Wait for both request receipts, release B first and confirm the new selection.
4. [x] Release A last and wait through a bounded render interval. Read the current selection and result IDs through a fixture adapter. Check the viewport independently only if the scenario declares a map. Keep canceled requests distinguishable from responses actually delivered.
5. [x] Repeat with normal order and a faulty client that applies every reply. Use two equal-size result lists to rule out count-only checking. Preserve ordering evidence.
6. [x] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [x] **Acceptance** · Run a list-only fixture and a second fixture with a linked map. Every declared surface must still show the latest query after both responses finish.
- [x] **Failure case** · If A overwrites any declared result for B, fail. If A was canceled before delivery, report cancellation coverage separately from stale-response handling.
- [x] **[Project independence](../README.md#project-independence)** · Use both an ordinary results list and a list with a map. The list-only case must need no map SDK or map selectors.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_simulated_services.py).

```sh
python3 -B -m unittest -v tests.test_search_order
python3 -B -m unittest -v tests.test_android_simulated_services
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- 2026-12-23 · Implemented `scripts/search_order.py`, fixture `examples/resilience/search-order.json`, and `tests/test_search_order.py`. Verified offline with `RecordingSearchAdapter` (`live_execution: "not_performed"`): reverse-order worked example (`[7, 8]`, `stale_ignored: ["A"]`), list-only vs linked-map independent surface checks, faulty client catching reverse-order overwrite while passing normal order, separate cancellation vs stale-delivery coverage, `order_mismatch` detection, `finally:` cleanup with sentinel preservation on adapter failure, and synthetic string-ID catalog independence. Live service/device execution remains untested in this offline harness.

## References

- [WireMock · stateful behavior](https://wiremock.org/docs/stateful-behaviour/) — Scenario states and transitions.
- [Hypothesis · stateful testing](https://hypothesis.readthedocs.io/en/latest/stateful.html) — Sequences of rules and invariants.
