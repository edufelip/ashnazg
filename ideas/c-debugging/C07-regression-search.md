# C07 · Locate the first failing commit

[All plans](../README.md) · Debugging and reproduction · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Automate bisection over approved, already built artifacts with unchanged fixture and verification rules.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-26 |
| Evidence | [tests/test_workflow_regression.py](../../tests/test_workflow_regression.py) |

**Required when implementing C07.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Extend the existing journal and verifier. Correlation needs run IDs, clock bounds and consent for richer traces.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/compare_journeys.py`](../../scripts/compare_journeys.py) · `compare`, `decide`
- [`scripts/qualification_modes.py`](../../scripts/qualification_modes.py) · `validate_attempt`, `QualificationLedger`
- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`

## Input and expected result

Ordered prebuilt artifact IDs, verified good and bad endpoints and fixed fixture digest → last good, first bad or unresolved interval.

**Worked example** · Revisions 1–4 pass and 5–8 fail on save.count. Report 4 as last good and 5 as first bad.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "revisions": [1, 2, 3, 4, 5, 6, 7, 8],
    "fails_on": [5, 6, 7, 8],
    "predicate": "save.count"
  },
  "expect": {"last_good": 4, "first_bad": 5}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/workflows/regression.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_workflow_regression.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Validate ancestry and artifact provenance, record all build IDs and require identical device capability, assertion and seed. Probe both ends. Stop if the stated bracket is invalid.
4. [x] Pick an untested midpoint. Narrow only on a verified success or the same target failure. Keep missing or inconclusive points and probe neighbors within budget. Flag observed non-monotonicity.
5. [x] Run eight synthetic revisions with the defect starting at revision five. Reconfirm adjacent endpoints and report the assumption of monotonic behavior and all gaps.
6. [x] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [x] **Acceptance** · Bisect eight builds with one known regression. Inconclusive evidence never selects a culprit.
- [x] **Failure case** · Missing revision four must leave an interval. A timeout at revision three cannot be used as the first bad revision.
- [x] **[Project independence](../README.md#project-independence)** · Repeat the search on a temporary history with unrelated revision and assertion IDs. Read the predicate from the test definition.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_compare_journeys.py).

```sh
python3 -B -m unittest -v tests.test_workflow_regression
python3 -B -m unittest -v tests.test_compare_journeys
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-26 · Offline workflow adapter · Unreleased / In review** · Implemented [`scripts/workflows/regression.py`](../../scripts/workflows/regression.py), the review-gated workflow CLI, disposable local-clone adapter, bounded nine-build search, repeated checks, provenance/fixture checks, redacted output, process-group teardown, and [`tests/test_workflow_regression.py`](../../tests/test_workflow_regression.py). Verified with `python3 -B -m unittest -v tests.test_workflow_regression` (8 tests passed, including a temporary Git repository). Live project builds, devices, remote jobs, and network access were not exercised.

## References

- [Chromatic · TurboSnap](https://www.chromatic.com/docs/turbosnap/) — Change and dependency based visual selection.
- [GitHub · workflow artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts) — Build provenance and artifact attestations.
