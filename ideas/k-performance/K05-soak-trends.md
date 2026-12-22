# K05 · Detect soak-test deterioration

[All plans](../README.md) · Performance and resource use · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Repeat useful tasks over time and compare steady-state tail latency, file handles and retained memory.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing K05.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Define a repeated task, device class, starting state and timing boundary before comparing results.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/fleet_accounting.py`](../../scripts/fleet_accounting.py) · `process_identity`, `observe`
- [`scripts/fleet_benchmark.py`](../../scripts/fleet_benchmark.py) · `metrics`, `aggregate`
- [`scripts/agent_session_report.py`](../../scripts/agent_session_report.py) · `trial_metrics`, `report`

## Input and expected result

Ordered cycles, process identity, settled latency samples, file descriptor counts and retained bytes → warm-up and steady-state trends.

**Worked example** · Descriptor counts 20,21,22,23 after warm-up indicate one extra handle per cycle. A process restart breaks that series.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"same_process": true, "post_warmup_fds": [20, 21, 22, 23]},
  "expect": {"delta_per_cycle": 1, "growth_detected": true}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/soak_trends.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_soak_trends.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Repeat the same fixture journey with explicit warm-up and observation windows. Sample process start token, elapsed time, open handles and private memory after a fixed settle condition.
4. [ ] Split the series at restarts. Report raw points, window medians and tail latency only with adequate samples. Estimate growth per completed cycle and label gaps.
5. [ ] Run healthy plateau, increasing handles and gradual latency decay controls. Set an explicit duration and resource stop budget. End only the owned test workload.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A seeded growth trend is separated from the first-run cache increase and tied to the responsible process.
- [ ] **Failure case** · A single cache allocation during warm-up cannot trigger a steady leak claim. Label missing cycles explicitly and exclude them from numeric calculations.
- [ ] Save raw samples, units, denominators, exclusions and host conditions. Report missing measurements explicitly. A synthetic sample checks arithmetic only.
- [ ] **[Project independence](../README.md#project-independence)** · Change process names and warm-up duration. Detect growth only from comparable samples of the same process lifetime.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_fleet_accounting.py).

```sh
python3 -B -m unittest -v tests.test_soak_trends
python3 -B -m unittest -v tests.test_fleet_accounting
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Perfetto · FrameTimeline](https://perfetto.dev/docs/data-sources/frametimeline) — Expected and actual frame timing.
- [Callstack · debugging](https://agent-device.dev/docs/debugging-profiling) — Profiling and React Native runtime inspection.
