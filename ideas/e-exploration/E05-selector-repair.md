# E05 · Propose selector repairs for review

[All plans](../README.md) · Autonomous exploration and test design · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Suggest a new stable target after a redesign, then test it on both an old working build and the new UI.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing E05.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start in explicitly bounded fixture apps. A generator may propose behavior, but only approved rules can decide a pass.

This extends [I54](../../docs/superpowers/plans/2026-12-21-ashnazg/experience.md#i54). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/replay.py`](../../scripts/experience/replay.py) · `load_runner_artifact`, `replay_runner_artifact`
- [`scripts/experience/divergence.py`](../../scripts/experience/divergence.py) · `build_report`, `render_html`
- [`scripts/flow_spec.py`](../../scripts/flow_spec.py) · `FlowSpec`, `parse_flow`. Parse the supplied fixture. Do not use or extend the bundled app profile lists.

## Input and expected result

Last passing tree, failing tree, target ancestry and unchanged assertion list → review-only selector patch and confidence reasons.

**Worked example** · Old saveButton became confirmSave. A second matching candidate in the same scope prevents an automatic decision.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "original": "saveButton",
    "scope": "editor",
    "candidates": ["confirmSave", "confirmSave2"],
    "equally_plausible": true
  },
  "expect": {"auto_applied": false, "candidate_count": 2}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/selector_repair.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_selector_repair.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Filter candidates by role, visibility, allowed scope and stable parent. Rank exact semantic identities before translated text. Reject ambiguous ties. Do not act on coordinates or mutable values.
4. [ ] Apply the candidate to a temporary flow in memory, keep assertion identities unchanged and compare the old working build and redesigned build against the same expected outcome.
5. [ ] Show old selector, proposed selector, alternatives and both run results. Return a patch for review only. Keep the original failure and test file byte-identical.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Two plausible Save buttons require a decision. The approved test remains unchanged until accepted.
- [ ] **Failure case** · Two Save buttons with the same ancestor produce an ambiguity. A proposal dropping a failed assertion must be discarded.
- [ ] **[Project independence](../README.md#project-independence)** · Rename all controls and move them under new parent IDs. The same ambiguity threshold must apply.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_replay.py).

```sh
python3 -B -m unittest -v tests.test_experience_selector_repair
python3 -B -m unittest -v tests.test_experience_replay
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Revyl · test authoring](https://docs.revyl.com/tests) — AI conversion of an exploratory session to steps.
- [ReuseDroid](https://arxiv.org/abs/2504.02357) — Test transfer with active feedback.
