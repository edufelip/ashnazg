# E02 · Insert an unrelated action

[All plans](../README.md) · Autonomous exploration and test design · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Repeat a task after opening and closing an independent panel. Its business result should be unchanged.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing E02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start in explicitly bounded fixture apps. A generator may propose behavior, but only approved rules can decide a pass.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/scenarios.py`](../../scripts/experience/scenarios.py) · `Scenario`, `run_parallel`
- [`scripts/experience/replay.py`](../../scripts/experience/replay.py) · `load_runner_artifact`, `replay_runner_artifact`
- [`scripts/experience/checkpoints.py`](../../scripts/experience/checkpoints.py) · `digest_manifest`, `branch_from_seed`

## Input and expected result

Frozen flow, deterministic dataset, supplied read-only detour and approved comparison fields → changed invariant or agreement.

**Worked example** · Base query coat returns [2,7]. Help and Back return [1,8] for the same seed. Equal lengths do not satisfy the invariant.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "query": "coat",
    "before": [2, 7],
    "detour": ["Help", "Back"],
    "after": [1, 8]
  },
  "expect": {"invariant": "same_entities", "outcome": "failed"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/detour_invariant.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_detour_invariant.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Fork two equivalent fixture seeds. Read the insertion point, detour steps and comparison fields from a scenario. In the sample, insert the detour after filter selection. Check that Help is safe and read-only in this fixture, and preserve the original action IDs.
4. [ ] Run the original sequence once and a second with open Help and Back inserted. Compare draft text, applied filters and result IDs only after both return to the same logical state.
5. [ ] Save seed, inserted actions and first differing field. Repeat against a debug test app before classifying the candidate as an app defect.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · In the synthetic search fixture a help detour must preserve the draft search and filters. A deliberate reset is detected.
- [ ] **Failure case** · Deliberately clear one filter on Back. Require a mismatch even when the result count is unchanged. A changed dataset makes the pair incomparable.
- [ ] **[Project independence](../README.md#project-independence)** · Replace the search and Help example with an editor and a read-only preview. Detect a changed draft using only the supplied invariant and steps.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_scenarios.py).

```sh
python3 -B -m unittest -v tests.test_experience_detour_invariant
python3 -B -m unittest -v tests.test_experience_scenarios
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Genie · non-crashing Android bugs](https://arxiv.org/abs/2008.03585) — Independent event insertions and metamorphic testing.
