# F05 · Grade repeated reliability

[All plans](../README.md) · Agent capabilities and evaluation · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Report the fraction of seeded tasks passing every planned repetition next to first-attempt success and worst cases.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-23 |
| Evidence | [tests/test_experience_reliability.py](../../tests/test_experience_reliability.py) |

**Required when implementing F05.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Give the agent a scoped session and keep permissions, completion checks and budgets in a separate controller.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`
- [`scripts/suite_plan.py`](../../scripts/suite_plan.py) · `freeze`, `expand`
- [`scripts/qualification_modes.py`](../../scripts/qualification_modes.py) · `validate_attempt`, `QualificationLedger`

## Input and expected result

Frozen task and seed roster, planned replicas and first-attempt outcomes → all-pass fraction, first-pass rate and missing trials.

**Worked example** · Case A passes 5/5. Case B passes 4/5 first tries, then retries successfully. Expect 90% first-pass and 50% all-pass.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"first_passes": {"A": 5, "B": 4}, "trials_each": 5, "successful_retries": 1},
  "expect": {"first_pass_rate": 0.9, "all_pass_rate": 0.5}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/reliability.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_reliability.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Enumerate intended trials from the manifest before reading results. Treat intentional repetitions and retries as different dimensions. Deduplicate using complete case, replica and attempt identity.
4. [x] Compute first-attempt successes over all planned trials, then group by task and require every planned trial to pass for all-pass. Publish failures, missing observations and recovered retries separately.
5. [x] Use two cases repeated five times with one first failure and a later passing retry. Expect 9 of 10 first passes and 1 of 2 fully reliable tasks.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · One failure in five prevents that case from counting as fully reliable. Missing runs stay visible.
- [x] **Failure case** · Remove a trial or add conflicting duplicates. Never shrink the planned denominator or mark the affected task reliable.
- [x] **[Project independence](../README.md#project-independence)** · Rename tasks and vary repetition counts. Derive denominators from the manifest for each run.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_evidence.py).

```sh
python3 -B -m unittest -v tests.test_experience_reliability
python3 -B -m unittest -v tests.test_suite_evidence
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-23** · Implemented pure in-memory `evaluate(request)` in `scripts/experience/reliability.py`, worked-example fixture `examples/agents/repeated-reliability.json`, and offline `unittest` suite `tests/test_experience_reliability.py`. Verified with `timeout 60s python3 -B -m unittest -v tests.test_experience_reliability tests.test_suite_evidence` (10 tests passed, exit code 0). Live multi-replica agent runs remain untested; `live_execution` is reported as `"not_performed"`.

## References

- [τ-bench](https://arxiv.org/abs/2406.12045) — Reliability over repeated attempts.
- [AndroidWorld](https://arxiv.org/abs/2405.14573) — Parameterized tasks and programmatic rewards.
