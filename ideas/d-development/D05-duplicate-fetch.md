# D05 · Detect duplicate requests after navigation

[All plans](../README.md) · React Native and daily development · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Attribute repeated fetches to a screen focus event, separating intentional refreshes from duplicate effects.

| Tracking | Value |
| --- | --- |
| Status | Implemented |
| Priority | Later |
| Effort | S · 1–3 days |
| Version added | v0.4.0 |
| Date added | 2026-12-24 |
| Evidence | [tests/test_experience_duplicate_fetch.py](../../tests/test_experience_duplicate_fetch.py) |

**Required when implementing D05.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use opt-in debug builds with source maps and disposable services. Keep instrumentation out of production builds.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_simulated_services.py`](../../scripts/android_simulated_services.py) · `service_receipt`, `validate_service_requests`
- [`scripts/experience/http_replay.py`](../../scripts/experience/http_replay.py) · `ReplayTransport`, `derive_seed`
- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`
- [`fixtures/reactnative/index.js`](../../fixtures/reactnative/index.js)

## Input and expected result

Focus generation, route template, fixture payload signature, request ID and retry reason → duplicate counts per navigation.

**Worked example** · Focus 7 emits two page-1 requests and a page-2 request. Count one duplicate and one distinct pagination event.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"focus": 7, "pages": [1, 1, 2], "same_query": true},
  "expect": {"duplicate_count": 1, "unique_pages": [1, 2]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/duplicate_fetch.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_duplicate_fetch.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Tag fixture network events with a navigation ID and focus sequence. Compute keys from method, normalized endpoint and fixture parameters. Redact query values and credentials before recording.
4. [x] Group distinct requests within the same focus. Separate retry, prefetch, pagination, pull-to-refresh and subsequent focus events by explicit metadata. Count each logical request once.
5. [x] Show a comparison of one Home focus versus two visits. Introduce a duplicate React effect and verify only its repeated call is highlighted.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · One Home visit emits two identical calls in the faulty build and exactly one in the control.
- [x] **Failure case** · Two page cursors or an intentional refresh must remain separate. A missing focus ID must produce unclassified traffic.
- [x] **[Project independence](../README.md#project-independence)** · Change endpoint names, focus IDs and pagination keys. Use declared request identity to classify duplicates.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_simulated_services.py).

```sh
python3 -B -m unittest -v tests.test_experience_duplicate_fetch
python3 -B -m unittest -v tests.test_android_simulated_services
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- 2026-12-24 · Implemented offline duplicate fetch evaluator in `scripts/experience/duplicate_fetch.py` with pure `evaluate(request)` and symlink/size-safe `load_request` / `write_report_atomic`, added comparison fixture `examples/development/duplicate-fetch.json`, and added unit test suite `tests/test_experience_duplicate_fetch.py` (fail-then-pass TDD: initial `ImportError` before implementation, then 12/12 passing). Verified with `timeout 60s python3 -B -m unittest -v tests.test_experience_duplicate_fetch` (12 tests, OK) and `timeout 60s python3 -B -m unittest -v tests.test_android_simulated_services` (3 tests, OK). Live device/network execution is untested (`live_execution: "not_performed"`). Status set to `In review`, version `Unreleased`.

## References

- [OpenTelemetry · propagation](https://opentelemetry.io/docs/concepts/context-propagation/) — Correlation across processes.
- [React Native DevTools](https://reactnative.dev/docs/0.83/react-native-devtools) — Performance timeline and network coverage limitations.
