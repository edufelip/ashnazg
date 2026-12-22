# K02 · Explain a slow tap

[All plans](../README.md) · Performance and resource use · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Link a delayed interaction to sampled UI, JS, rendering and service activity with uncertainty, without guessing the slow component.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing K02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Define a repeated task, device class, starting state and timing boundary before comparing results.

**Related inputs** · [C02 · Calibrate clocks across app and host](../c-debugging/C02-clock-bounds.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/phase_benchmark.py`](../../scripts/phase_benchmark.py) · `benchmark_phases`
- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`
- [`scripts/agent_session_report.py`](../../scripts/agent_session_report.py) · `trial_metrics`, `report`

## Input and expected result

Step ID, input, JS, service and frame spans with clock ranges → contributing intervals, gaps and confidence.

**Worked example** · Give the handler 200 ms of extra work, then move the same 200 ms to the service. The longest contributing span should move too.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "base_ms": {"handler": 10, "service": 10},
    "injected_ms": {"handler": 0, "service": 200}
  },
  "expect": {"largest_span": "service", "service_ms": 210}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/tap_latency.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_tap_latency.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Assign one correlation ID through a fixture tap, JS handler, local request and presented frame. Export only timing and typed span names. Normalize clocks before comparing timestamps.
4. [ ] Compute the critical sequence from explicit parent links and interval bounds. Separate overlapping work, unobserved waits and unattributed time. Never sum nested spans as sequential delays.
5. [ ] Inject 200 ms into the handler and then into the local service in separate runs. Confirm the added span moves to the right layer and display uncertainty.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Inject JS delay and service delay separately. Attribute each where evidence exists and mark missing spans unknown.
- [ ] **Failure case** · A missing service span cannot prove the service was fast. Overlapping ambiguous spans must remain unranked.
- [ ] Save raw samples, units, denominators, exclusions and host conditions. Report missing measurements explicitly. A synthetic sample checks arithmetic only.
- [ ] **[Project independence](../README.md#project-independence)** · Change the operation name and trace labels. Use declared span links and clock bounds for attribution.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_phase_benchmark.py).

```sh
python3 -B -m unittest -v tests.test_experience_tap_latency
python3 -B -m unittest -v tests.test_phase_benchmark
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Perfetto · FrameTimeline](https://perfetto.dev/docs/data-sources/frametimeline) — Expected and actual frame timing.
- [OpenTelemetry · propagation](https://opentelemetry.io/docs/concepts/context-propagation/) — Correlation across processes.
