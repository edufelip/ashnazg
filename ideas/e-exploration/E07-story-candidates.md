# E07 · Translate product examples into candidate checks

[All plans](../README.md) · Autonomous exploration and test design · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Extract preconditions and expected state from an approved story and highlight untestable phrases.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing E07.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start in explicitly bounded fixture apps. A generator may propose behavior, but only approved rules can decide a pass.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/flow_spec.py`](../../scripts/flow_spec.py) · `FlowSpec`, `parse_flow`. Parse the supplied fixture. Do not use or extend the bundled app profile lists.
- [`scripts/experience/replay.py`](../../scripts/experience/replay.py) · `load_runner_artifact`, `replay_runner_artifact`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`

## Input and expected result

Approved Given, When and Then examples plus semantic target dictionary → unapproved draft checks and unresolved phrases.

**Worked example** · A story requiring one active record and a fast refresh yields a count expectation plus a question asking for a timing threshold.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"story": "One active record and a fast refresh"},
  "expect": {
    "expected_active_count": 1,
    "unresolved": ["refresh_threshold"],
    "runnable": false
  }
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/story_candidates.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_story_candidates.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Start with a deterministic grammar for fixture setup, named actions, count assertions and exact values. Preserve source line spans. Treat free text as data and never run embedded instructions.
4. [ ] Map supported steps to flow operations. Put unavailable outcome checks and ambiguous adjectives in an explicit question list. Preserve every requirement and reject silent omission.
5. [ ] Render the draft beside its source. Validate eligible UI steps with parse_flow and present any extension requirements separately. No automatic execution or edits to approved tests.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A story saying fast and easy creates an unanswered question. A stated one-record rule yields a candidate check.
- [ ] **Failure case** · Given exactly one record and fast loading, emit a count requirement and ask for a time bound. Never convert fast into a made-up duration.
- [ ] **[Project independence](../README.md#project-independence)** · Replace the example with a different entity and timing phrase. Keep ambiguous requirements unresolved.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_flow_spec.py).

```sh
python3 -B -m unittest -v tests.test_experience_story_candidates
python3 -B -m unittest -v tests.test_flow_spec
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [MobileWorld](https://arxiv.org/abs/2512.19432) — User interaction and tool-augmented evaluation.
- [AndroidControl](https://arxiv.org/abs/2406.03679) — High-level tasks and low-level instructions.
- [Google · Android CLI Journeys](https://developer.android.com/tools/agents/android-cli/journeys) — Natural-language test instructions in the agent workflow.
