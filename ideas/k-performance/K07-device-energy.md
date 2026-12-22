# K07 · Measure energy only on suitable hardware

[All plans](../README.md) · Performance and resource use · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Attach supported physical-device power samples to marked task intervals and report thermal state and idle control.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Lab |
| Effort | L · 3–6 weeks |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing K07.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Define a repeated task, device class, starting state and timing boundary before comparing results.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/fleet_benchmark.py`](../../scripts/fleet_benchmark.py) · `metrics`, `aggregate`
- [`scripts/qualification_modes.py`](../../scripts/qualification_modes.py) · `validate_attempt`, `QualificationLedger`
- [`scripts/phase_benchmark.py`](../../scripts/phase_benchmark.py) · `benchmark_phases`

## Input and expected result

Physical recorder capability, timestamped samples, units, temperature band and idle reference → joules per verified task with coverage.

**Worked example** · Three seconds at 2 W give 6 J. Against an idle baseline of 0.5 W, report 4.5 J adjusted.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"hardware_meter": true, "duration_s": 3, "mean_w": 2, "idle_w": 0.5},
  "expect": {"gross_j": 6, "adjusted_j": 4.5}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/device_energy.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_device_energy.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Detect a supported physical power source and declare whether it measures the full device or particular rails. Capture pre-run thermal and charging conditions and a matched idle interval.
4. [ ] Convert units explicitly. Integrate power over time or subtract cumulative energy endpoints, never both. Align task markers and reject counter resets or gaps above the declared limit.
5. [ ] Test constant 2 W over 3 seconds for 6 J. Show raw and idle-adjusted figures separately and stratify by thermal band. Verify actual hardware support before collecting live samples.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A VM run produces no battery estimate. A warmed-up phone is analyzed separately.
- [ ] **Failure case** · A VM, missing sensor or incomparable rail cannot yield battery-cost claims. A warmed phone cannot be pooled with a cool control.
- [ ] Save raw samples, units, denominators, exclusions and host conditions. Report missing measurements explicitly. A synthetic sample checks arithmetic only.
- [ ] Record a go or stop decision with measured limits and missing evidence. Keep the experiment opt-in. A stop decision belongs under `Deferred` with its rationale.
- [ ] **[Project independence](../README.md#project-independence)** · Change the workload label and meter adapter. Keep sample units and measured idle baselines explicit.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_fleet_benchmark.py).

```sh
python3 -B -m unittest -v tests.test_device_energy
python3 -B -m unittest -v tests.test_fleet_benchmark
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [DeviceFarmer](https://github.com/DeviceFarmer) — Self-hosted physical device labs.
- [Android · Macrobenchmark](https://developer.android.com/topic/performance/benchmarking/macrobenchmark-metrics) — Initial and full display metrics.
