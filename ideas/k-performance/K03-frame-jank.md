# K03 · Watch visible stutter per journey

[All plans](../README.md) · Performance and resource use · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Summarize late frames by screen and action alongside the whole-run average.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-26 |
| Evidence | [Visual workflow tests](../../tests/test_workflow_visual.py) |

**Required when implementing K03.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Define a repeated task, device class, starting state and timing boundary before comparing results.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_viewer_probe.py`](../../scripts/android_viewer_probe.py) · `balanced_orders`, `aggregate_runs`
- [`scripts/phase_benchmark.py`](../../scripts/phase_benchmark.py) · `benchmark_phases`
- [`scripts/agent_session_report.py`](../../scripts/agent_session_report.py) · `trial_metrics`, `report`

## Input and expected result

Approved Android frame trace, app layer, refresh deadlines and marked journey intervals → per-action late-frame counts and longest miss.

**Worked example** · Five late frames in a ten-frame scroll within 100 frames mean 50% locally and 5% overall.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "late": 5,
    "scroll_frames": 10,
    "total_frames": 100,
    "late_outside_scroll": 0
  },
  "expect": {"scroll_rate": 0.5, "overall_rate": 0.05}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/frame_jank.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_frame_jank.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Read a small sanitized Perfetto FrameTimeline export. Match actual and expected presentation by frame identity and target layer. Exclude the viewer and other applications.
4. [ ] Attribute each frame by a declared ownership timestamp to one action window. Compare to its own deadline, report dropped and unmatched frames separately and preserve denominators.
5. [ ] Use a 100-frame example with five late frames concentrated in one ten-frame scroll. Verify the local 5 of 10 and whole-run 5 of 100 summaries. Check on a supported test device.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A short list-scroll spike remains visible in a long test. Unsupported frame sources stay unmeasured.
- [ ] **Failure case** · A trace missing expected frames is unmeasured. Do not substitute screenshot capture cadence for display timing.
- [ ] Save raw samples, units, denominators, exclusions and host conditions. Report missing measurements explicitly. A synthetic sample checks arithmetic only.
- [x] **[Project independence](../README.md#project-independence)** · Use another fixture action with a different duration and frame budget. Report the measured action window.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_viewer_probe.py).

```sh
python3 -B -m unittest -v tests.test_frame_jank
python3 -B -m unittest -v tests.test_android_viewer_probe
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

2026-12-26 · [Offline visual workflow](../../docs/workflow-visual.md) · `python3 -B -m unittest tests.test_workflow_visual` passed. A synthetic app presentation trace measured 5/10 late in the scroll and 5/100 overall. A separate dismissal at 10 ms cadence missed one deadline by 3 ms. Capture-only clocks and missing deadlines withheld rates. Native FrameTimeline import, layer matching and hardware verification remain open.

## References

- [Perfetto · FrameTimeline](https://perfetto.dev/docs/data-sources/frametimeline) — Expected and actual frame timing.
- [Android · Macrobenchmark](https://developer.android.com/topic/performance/benchmarking/macrobenchmark-metrics) — Initial and full display metrics.
