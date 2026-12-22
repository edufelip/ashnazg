# C02 · Calibrate clocks across app and host

[All plans](../README.md) · Debugging and reproduction · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Estimate drift and uncertainty with repeated timestamp exchanges and avoid claiming order for overlapping ranges.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing C02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Extend the existing journal and verifier. Correlation needs run IDs, clock bounds and consent for richer traces.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/phase_benchmark.py`](../../scripts/phase_benchmark.py) · `benchmark_phases`
- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`
- [`scripts/agent_session_report.py`](../../scripts/agent_session_report.py) · `trial_metrics`, `report`

## Input and expected result

Host send and receive times plus guest monotonic samples → offset ranges, uncertainty and partially ordered events.

**Worked example** · Host sends at 100 ms and receives at 110 ms. Guest sample 80 ms yields a host-minus-guest offset of 20–30 ms.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"send_ms": 100, "guest_ms": 80, "receive_ms": 110},
  "expect": {"min_offset_ms": 20, "max_offset_ms": 30}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/clock_bounds.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_clock_bounds.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Use repeated bracketed samples. Convert all durations to integer nanoseconds. Bound each offset by host send minus guest sample and host receive minus guest sample. Partition at boot ID changes.
4. [ ] Intersect valid intervals within a short calibration window. Detect drift between windows. Apply only to covered samples and label disjoint estimates uncalibrated. Order events only when intervals cannot overlap.
5. [ ] Render intervals beside event times and retain original clock IDs. Test an exact clock, asymmetric transport delay, drifting clock and reboot.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Introduce clock skew. A pair of indistinguishable events displays an uncertain order.
- [ ] **Failure case** · Two events 1 ms apart with overlapping 5 ms uncertainty must be marked unordered even when the display sorts them by midpoint.
- [ ] **[Project independence](../README.md#project-independence)** · Change the source names and clock origins. Relative ordering and uncertainty must follow the samples.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_phase_benchmark.py).

```sh
python3 -B -m unittest -v tests.test_experience_clock_bounds
python3 -B -m unittest -v tests.test_phase_benchmark
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [OpenTelemetry · propagation](https://opentelemetry.io/docs/concepts/context-propagation/) — Correlation across processes.
- [Perfetto · FrameTimeline](https://perfetto.dev/docs/data-sources/frametimeline) — Expected and actual frame timing.
