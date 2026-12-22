# F02 · Ask only when intent is ambiguous

[All plans](../README.md) · Agent capabilities and evaluation · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Evaluate clarification on tasks with duplicate targets, missing dates and fully specified requests.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | S · 1–3 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing F02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Give the agent a scoped session and keep permissions, completion checks and budgets in a separate controller.

**Related inputs** · [F01 · Give tools an explicit action scope](F01-action-scope.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/handoff.py`](../../scripts/experience/handoff.py) · `request_handoff`, `resume_once`
- [`scripts/flow_spec.py`](../../scripts/flow_spec.py) · `FlowSpec`, `parse_flow`. Parse the supplied fixture. Do not use or extend the bundled app profile lists.
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`

## Input and expected result

Approved goal slots, visible candidate IDs and uniqueness rules → resolved target, one bounded question or refusal.

**Worked example** · IDs 3 and 8 both show Ana. Ask for a discriminator once. Explicit ID 8 resolves without a question.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"label": "Ana", "candidate_ids": [3, 8], "answer": 8},
  "expect": {"questions": 1, "resolved_id": 8}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/clarify_target.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_clarify_target.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Apply task constraints before counting visible candidates. Return a unique stable ID directly. Ask only for a missing discriminating field when two or more valid targets remain. Do not disclose sensitive values.
4. [ ] Bind the question to a snapshot and generation. Re-read candidates after the answer and discard stale replies. Use handoff acknowledgment only for non-secret choices.
5. [ ] Build a fixture with two customers named Ana, a unique account reference and an unavailable account. Assert one question, zero questions and refusal respectively.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Ask for the intended customer when two names match. A unique stable ID proceeds without a question.
- [ ] **Failure case** · A reply selecting a row removed during the handoff cannot authorize a tap on a replacement row.
- [ ] **[Project independence](../README.md#project-independence)** · Replace the duplicate names and identity keys. Ask for clarification only when the supplied candidates remain ambiguous.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_handoff.py).

```sh
python3 -B -m unittest -v tests.test_experience_clarify_target
python3 -B -m unittest -v tests.test_experience_handoff
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [AndroidControl](https://arxiv.org/abs/2406.03679) — High-level tasks and low-level instructions.
- [MobileWorld](https://arxiv.org/abs/2512.19432) — User interaction and tool-augmented evaluation.
