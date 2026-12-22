# N07 · Track retries as engineering debt

[All plans](../README.md) · CI portability and economics · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Record unstable journeys, recovered outcomes, owners and expiry without lowering required coverage.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing N07.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use synthetic workflow files and reports owned by Ashnazg. Read runner names, refs, required cases and triggers from the supplied inputs. Leave external repositories and CI settings untouched.

**Related inputs** · [N01 · Normalize external test evidence](N01-external-results.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`
- [`scripts/qualification_modes.py`](../../scripts/qualification_modes.py) · `validate_attempt`, `QualificationLedger`
- [`scripts/suite_junit.py`](../../scripts/suite_junit.py) · `project`

## Input and expected result

Attempt history, case identity, owner alias, acknowledged exception and expiry → unstable-case history and unresolved debt.

**Worked example** · Test T fails attempt 1 and passes attempt 2. The next report shows one recovery and the original failure for a single test.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"test": "T", "attempts": ["failed", "passed"]},
  "expect": {"first_result": "failed", "recoveries": 1, "test_count": 1}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/retry_debt.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_retry_debt.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Read original first outcomes and subsequent attempts without replacing either. Distinguish planned replicas, infrastructure retries and recovered assertion failures. Deduplicate the same run imported twice.
4. [ ] Track issue age, owner and expiry by canonical case and build lineage. Highlight recurrence without treating missing runs as recovery. Do not modify skip policies or existing CI gates.
5. [ ] Produce a weekly view for a failed case that later passed, one that was never rerun and an expired exemption. Link each entry to its original observation.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A fail-then-pass remains visible next week. An expired exception cannot silently omit the case.
- [ ] **Failure case** · A successful retry must not erase the first failure. Reimporting the same retry cannot increase incidence or extend an exception.
- [ ] Exercise a green and a broken consumer fixture. Record any disagreement with the existing result before proposing changes to required checks.
- [ ] **[Project independence](../README.md#project-independence)** · Change case IDs and retry policy. Retain the actual initial status and retry count per planned identity.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_evidence.py).

```sh
python3 -B -m unittest -v tests.test_experience_retry_debt
python3 -B -m unittest -v tests.test_suite_evidence
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [τ-bench](https://arxiv.org/abs/2406.12045) — Reliability over repeated attempts.
- [Temporal · activities](https://docs.temporal.io/activity-definition) — Retry semantics and idempotent side effects.
