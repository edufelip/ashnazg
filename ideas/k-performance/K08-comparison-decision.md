# K08 · Make performance decisions reproducible

[All plans](../README.md) · Performance and resource use · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Interleave matched variants and expose distribution, effect size and uncertainty for a declared practical threshold.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing K08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Define a repeated task, device class, starting state and timing boundary before comparing results.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/compare_journeys.py`](../../scripts/compare_journeys.py) · `compare`, `decide`
- [`scripts/qualification_modes.py`](../../scripts/qualification_modes.py) · `validate_attempt`, `QualificationLedger`
- [`scripts/agent_session_report.py`](../../scripts/agent_session_report.py) · `trial_metrics`, `report`

## Input and expected result

Matched case pairs, frozen practical threshold, minimum pair count, confidence level and seed → estimated effect, uncertainty and eligibility.

**Worked example** · Candidate 1200 ms versus control 1000 ms in every matched pair is a +200 ms regression if the required sample count is met.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "paired_ms": [[1000, 1200], [1000, 1200], [1000, 1200]],
    "fixture_min_pairs": 3,
    "tolerance_ms": 100,
    "seed": 17,
    "confidence": 0.95
  },
  "expect": {"delta_ms": 200, "direction": "slower"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/comparison_decision.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_comparison_decision.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Pin environment and workload keys and interleave A/B order. Reject mismatched or duplicated pairs. Keep failed and missing attempts in the eligibility report.
4. [ ] Compute paired duration differences with an explicit sign convention and a seeded paired bootstrap interval. Require the interval to clear the practical threshold before reporting an advantage.
5. [ ] Test a constant 200 ms slow-down against a 100 ms threshold, a small noisy sample and a true tie. Include the raw values and all comparison parameters in output.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A noisy small sample remains undecided. A controlled added delay is detected with the same analysis.
- [ ] **Failure case** · A faster arm with missing assertions or a failed first attempt cannot win by dropping inconvenient samples.
- [ ] Save raw samples, units, denominators, exclusions and host conditions. Report missing measurements explicitly. A synthetic sample checks arithmetic only.
- [ ] **[Project independence](../README.md#project-independence)** · Use two workload names with distinct practical thresholds. Apply the supplied thresholds only to matched pairs.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_compare_journeys.py).

```sh
python3 -B -m unittest -v tests.test_experience_comparison_decision
python3 -B -m unittest -v tests.test_compare_journeys
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [τ-bench](https://arxiv.org/abs/2406.12045) — Reliability over repeated attempts.
- [Android · Macrobenchmark](https://developer.android.com/topic/performance/benchmarking/macrobenchmark-metrics) — Initial and full display metrics.
