# K01 · Measure time to verified work

[All plans](../README.md) · Performance and resource use · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Break the first successful user goal into queue, setup, boot, first frame, interaction, independent check and cleanup.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | S · 1–3 days |
| Version added | Unreleased |
| Date added | 2026-12-23 |
| Evidence | [`scripts/experience/verified_time.py`](../../scripts/experience/verified_time.py) · [`tests/test_experience_verified_time.py`](../../tests/test_experience_verified_time.py) · [`examples/performance/verified-time.json`](../../examples/performance/verified-time.json) |

**Required when implementing K01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Define a repeated task, device class, starting state and timing boundary before comparing results.

This extends [I60](../../docs/superpowers/plans/2026-12-21-ashnazg/evidence.md#i60). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/agent_session_report.py`](../../scripts/agent_session_report.py) · `trial_metrics`, `report`
- [`scripts/fleet_accounting.py`](../../scripts/fleet_accounting.py) · `process_identity`, `observe`
- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`

## Input and expected result

Monotonic phase intervals, planned case and seed identities, first attempt verdicts and host IDs → latency breakdown and verified work per occupied hour.

**Worked example** · Intervals [0,60] and [30,90] seconds on one host total 90 occupied seconds, versus 120 on separate hosts.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"intervals_seconds": [["host1", 0, 60], ["host1", 30, 90]]},
  "expect": {"occupied_host_seconds": 90}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/verified_time.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_verified_time.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Identify enqueue, admission, provisioning, build, first frame, action, independent verification, cleanup and refill events. Report queue latency separately. Refuse mixed clocks without a calibration record.
4. [x] Union overlapping host occupancy intervals per host before summing. Count distinct planned first-attempt successes only. Include failed and retried occupancy and expose incomplete intervals.
5. [x] Use two overlapping 60-second slots offset by 30 seconds on one host. Two verified tasks over 90 occupied seconds yield 80 per hour. Compare with separate hosts and one failed attempt.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · A faster launch with a slower final result is reported as a regression in end-to-end time.
- [x] **Failure case** · An earlier first frame with slower verification must not register as an end-to-end improvement. An unobserved teardown is missing time, never zero.
- [x] Save raw samples, units, denominators, exclusions and host conditions. Report missing measurements explicitly. A synthetic sample checks arithmetic only.
- [x] **[Project independence](../README.md#project-independence)** · Change workload IDs and host aliases. Recompute interval unions within each host using only observed times.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_agent_session_report.py).

```sh
python3 -B -m unittest -v tests.test_experience_verified_time
python3 -B -m unittest -v tests.test_agent_session_report
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- 2026-12-23 · Implemented `scripts/experience/verified_time.py`, CLI subcommand `python3 -B -m scripts.experience verified-time`, fixture `examples/performance/verified-time.json`, and `tests/test_experience_verified_time.py`. Verified offline arithmetic and contract checks (`live_execution: "not_performed"`, `synthetic_arithmetic_only: true`): same-host vs separate-host interval unions (`90s` / `80/hr` vs `120s` / `60/hr`), failed first attempt + retry exclusion (`40/hr`), faster-launch/slower-verification end-to-end regression, unobserved cleanup / open occupancy reporting, mixed-clock calibration guard, project independence (`parcel-sync-bench`), and determinism across `PYTHONHASHSEED=1` vs `2`. Live host timing collection remains outside this offline evaluator.

## References

- [Android · Macrobenchmark](https://developer.android.com/topic/performance/benchmarking/macrobenchmark-metrics) — Initial and full display metrics.
- [Playwright · trace viewer](https://playwright.dev/docs/trace-viewer) — Action timeline with UI state and network context.
