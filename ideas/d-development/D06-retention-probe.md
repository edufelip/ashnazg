# D06 · Find native and JS memory retention

[All plans](../README.md) · React Native and daily development · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Repeat one navigation cycle and align retained objects with native process growth after settling.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing D06.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use opt-in debug builds with source maps and disposable services. Keep instrumentation out of production builds.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/fleet_accounting.py`](../../scripts/fleet_accounting.py) · `process_identity`, `observe`
- [`scripts/agent_session_report.py`](../../scripts/agent_session_report.py) · `trial_metrics`, `report`
- [`scripts/android_lifecycle_probe.py`](../../scripts/android_lifecycle_probe.py) · `lifecycle_events`, `semantic_state`
- [`fixtures/reactnative/index.js`](../../fixtures/reactnative/index.js)

## Input and expected result

Navigation cycles with fixed idle interval, process start identity, JS retained-object counts and native memory → per-cycle deltas.

**Worked example** · After warm-up, subscription counts 2,3,4,5 indicate growth. Counts 2,5,5,5 after cache fill should be distinguished.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"post_warmup_counts": [2, 3, 4, 5], "process": "p1"},
  "expect": {"trend": "growth", "change_per_cycle": 1}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/retention_probe.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_retention_probe.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Instrument a debug fixture with a removable subscription leak and a bounded cache. Mark entry, exit and settle. Sample the same process and JS runtime after every cycle.
4. [ ] Exclude labeled warm-up from steady-state calculations. Separate JS counts, native memory and cache plateau. Flag process changes, unavailable GC evidence and missing samples. Split the series at every process restart.
5. [ ] Run balanced repeated cycles with leak enabled and disabled. Emit raw points and estimated growth per cycle. Require retained-reference evidence before calling a trend a leak.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A seeded leaked subscription grows across cycles. A one-time image cache is reported separately.
- [ ] **Failure case** · A single cache jump followed by flat samples is not growth. A PID reused by a fresh process breaks the series.
- [ ] **[Project independence](../README.md#project-independence)** · Use another fixture subscription type. With the same observation windows the growth verdict must agree.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_fleet_accounting.py).

```sh
python3 -B -m unittest -v tests.test_retention_probe
python3 -B -m unittest -v tests.test_fleet_accounting
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Callstack · debugging](https://agent-device.dev/docs/debugging-profiling) — Profiling and React Native runtime inspection.
- [Perfetto · FrameTimeline](https://perfetto.dev/docs/data-sources/frametimeline) — Expected and actual frame timing.
