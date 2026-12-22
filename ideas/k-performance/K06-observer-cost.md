# K06 · Measure observer overhead

[All plans](../README.md) · Performance and resource use · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Run matched tasks with capture off, on failure and always on. Count distinct emitted frames and host cost.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing K06.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Define a repeated task, device class, starting state and timing boundary before comparing results.

This extends [I61](../../docs/superpowers/plans/2026-12-21-ashnazg/evidence.md#i61). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

**Related inputs** · [K01 · Measure time to verified work](K01-verified-time.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_viewer_probe.py`](../../scripts/android_viewer_probe.py) · `balanced_orders`, `aggregate_runs`
- [`scripts/experience/viewer_pacing.py`](../../scripts/experience/viewer_pacing.py) · `FramePacer`
- [`scripts/fleet_accounting.py`](../../scripts/fleet_accounting.py) · `process_identity`, `observe`

## Input and expected result

One frozen workload under no capture, failure-only and continuous capture → measured overhead and actual frame traffic.

**Worked example** · Both 5 Hz and 30 Hz requests yield 27 unique frames in identical windows. Report no distinct realized frame load.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "requested_hz": [5, 30],
    "unique_frames": [27, 27],
    "window_seconds": [10, 10]
  },
  "expect": {"realized_hz": [2.7, 2.7], "distinct_load": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/observer_cost.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_observer_cost.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Reuse balanced_orders to interleave modes with the same build and seed. Keep correctness assertions independent of the capture path. Record emitted, distinct, delivered and dropped frame counts plus bytes.
4. [ ] Measure host CPU, memory and verified completion time over identical boundaries. Include a seeded failure in each arm so failure-only capture actually runs. Keep observer work in accounting.
5. [ ] Run a test transport producing the same distinct frames at two requested rates and a second with genuinely different delivery. Document the measured contrast before comparing resource use.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · If two frame-rate settings deliver the same workload, the comparison explicitly says it cannot rank them.
- [ ] **Failure case** · Equal realized workloads cannot establish savings from a nominal frame cap. An arm missing mandatory evidence is ineligible.
- [ ] Save raw samples, units, denominators, exclusions and host conditions. Report missing measurements explicitly. A synthetic sample checks arithmetic only.
- [ ] **[Project independence](../README.md#project-independence)** · Run the fixture with different display sizes and delivered frame rates. Check actual observer load for each run.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_viewer_probe.py).

```sh
python3 -B -m unittest -v tests.test_observer_cost
python3 -B -m unittest -v tests.test_android_viewer_probe
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Perfetto · FrameTimeline](https://perfetto.dev/docs/data-sources/frametimeline) — Expected and actual frame timing.
- [Genymobile · scrcpy](https://github.com/genymobile/scrcpy) — Local Android mirroring and control.
