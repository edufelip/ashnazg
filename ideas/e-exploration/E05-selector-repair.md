# E05 · Propose selector repairs for review

[All plans](../README.md) · Autonomous exploration and test design · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Suggest a new stable target after a redesign, then test it on both an old working build and the new UI.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-26 |
| Evidence | [`controls.py`](../../scripts/workflows/controls.py), [`test_workflow_controls.py`](../../tests/test_workflow_controls.py) |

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

1. [x] Implement `scripts/workflows/controls.py::evaluate_repair`. Parse snapshots and requests at the boundary; keep the decision in memory and use an exclusive writer only for optional reports.
2. [x] Add `tests/test_workflow_controls.py` coverage for the worked drift, same-parent ambiguity, consequential operation, checkout scan and measured corpus. File-backed cases use fresh `TemporaryDirectory` instances.
3. [x] Filter candidates by role, visibility, allowed scope and stable ancestor. Rank semantic identity, nearby labels and visual context; reject ambiguous ties and never use coordinates as identity.
4. [x] Preserve the assertion list and original failure while proposing a new selector. The workflow does not mutate or execute either build.
5. [x] Return old selector, proposed selector, alternatives, confidence, margin and review decision. Interaction substitution requires an explicit low-risk opt-in.
6. [x] Run the offline corpus repeatedly from temporary inputs. The focused suite asserts deterministic decisions, unchanged source bytes and no device/network path.

## Verification

- [x] **Acceptance** · Two plausible Save buttons require a decision. The approved test remains unchanged until accepted.
- [x] **Failure case** · Two Save buttons with the same ancestor produce an ambiguity. A proposal dropping a failed assertion is discarded.
- [x] **[Project independence](../README.md#project-independence)** · The evaluator uses supplied snapshot semantics and applies the same ambiguity threshold after IDs and ancestors change.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_replay.py).

```sh
python3 -B -m unittest -v tests.test_workflow_controls
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-26** · Implemented the offline `repair` workflow in `scripts/workflows/controls.py` with semantic role, hierarchy, nearby-label and visual-context scoring. It auto-recovers only a unique high-confidence observational operation; ambiguous, stale or consequential cases remain review-only. Verified with `TMPDIR=/run/user/1000/ash-next10 timeout -k 10s 120s python3 -B -m unittest -v tests.test_workflow_controls` (14 tests passed). Live device execution and source-file mutation remain untested by design.

## References

- [Revyl · test authoring](https://docs.revyl.com/tests) — AI conversion of an exploratory session to steps.
- [ReuseDroid](https://arxiv.org/abs/2504.02357) — Test transfer with active feedback.
