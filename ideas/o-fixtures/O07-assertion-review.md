# O07 · Version the expected behavior independently

[All plans](../README.md) · Portable test data and team workflows · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Require separate review of assertion and baseline edits when the app changes in the same patch.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing O07.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Keep fixture construction, local reports and retention under project control. Use synthetic data by default.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_plan.py`](../../scripts/suite_plan.py) · `freeze`, `expand`
- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`
- [`scripts/experience/divergence.py`](../../scripts/experience/divergence.py) · `build_report`, `render_html`

## Input and expected result

Base and candidate frozen expectations, visual masks and changed app paths → separately reviewable behavioral diff.

**Worked example** · A changed app that returns two records replaces an expected count of three with a visibility check. Flag both changed assertions.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"before": "count=3", "after": "visible", "actual_count": 2},
  "expect": {"removed": ["count=3"], "added": ["visible"], "needs_review": true}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/assertion_review.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_assertion_review.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Compare steps by stable ID and normalized meaning. Detect removals, reordered prerequisites, changed target, relaxed count or timeout, skipped cases and new mask coverage. Retain ambiguous changes for review.
4. [ ] Show app changes separately from expectation changes. Bind any review decision to the exact old and new hashes. Keep output advisory until a project explicitly chooses gate behavior.
5. [ ] Use an example where an app returns fewer records while the test drops the count assertion. The reviewer should see both changes and the previous failing example.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A change that hides a failing record count by loosening an assertion is flagged for review.
- [ ] **Failure case** · A renamed case or reordered array must not hide a removed assertion. Editing the candidate after approval invalidates that review.
- [ ] **[Project independence](../README.md#project-independence)** · Change the asserted field and bound. Identify the exact weakening from the two test definitions.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_plan.py).

```sh
python3 -B -m unittest -v tests.test_experience_assertion_review
python3 -B -m unittest -v tests.test_suite_plan
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [GitHub · workflow artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts) — Build provenance and artifact attestations.
- [Chromatic · TurboSnap](https://www.chromatic.com/docs/turbosnap/) — Change and dependency based visual selection.
