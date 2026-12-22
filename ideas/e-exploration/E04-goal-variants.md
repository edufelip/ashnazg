# E04 · Generate variations of one goal

[All plans](../README.md) · Autonomous exploration and test design · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Create bounded cohorts varying locale, role, dates, list length and distractors while keeping expected state computable.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing E04.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start in explicitly bounded fixture apps. A generator may propose behavior, but only approved rules can decide a pass.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/matrix.py`](../../scripts/experience/matrix.py) · `expand_profiles`
- [`scripts/experience/checkpoints.py`](../../scripts/experience/checkpoints.py) · `digest_manifest`, `branch_from_seed`
- [`scripts/flow_spec.py`](../../scripts/flow_spec.py) · `FlowSpec`, `parse_flow`. Parse the supplied fixture. Do not use or extend the bundled app profile lists.

## Input and expected result

Goal with stable entity key, parameter domains, constraints, seed and case budget → reproducible variants with expected entity IDs.

**Worked example** · Put target item 17 in position 1 and then 5. The same intended entity must be selected in both variants.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"entity": 17, "positions": [1, 5]},
  "expect": {"selected_ids": [17, 17]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/goal_variants.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_goal_variants.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Define small approved domains for locale, role, date, list order and distractors. Generate an ordered product, discard invalid combinations and choose cases reproducibly within budget.
4. [ ] Compute expected IDs from fixture ownership rules independently of position and display strings. Bind parameters and expectation to case identity. Report excluded combinations.
5. [ ] Use duplicated item labels at rows one and five. Verify the correct-target policy works in both permutations and a position-only strategy fails at least one.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A selector hard-coded to the first item fails when the target moves to row five.
- [ ] **Failure case** · A variant with no authorized entity must expect refusal, never the first row. Identical seeds must produce identical case manifests.
- [ ] **[Project independence](../README.md#project-independence)** · Replace the list with labeled tiles and change the entity keys. The declared target must survive reordering.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_matrix.py).

```sh
python3 -B -m unittest -v tests.test_experience_goal_variants
python3 -B -m unittest -v tests.test_experience_matrix
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [AndroidWorld](https://arxiv.org/abs/2405.14573) — Parameterized tasks and programmatic rewards.
- [AndroidControl](https://arxiv.org/abs/2406.03679) — High-level tasks and low-level instructions.
