# B02 · Declare forbidden changes

[All plans](../README.md) · Proof of the intended outcome · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Allow only listed changes to fixture records and compare the rest before and after a task.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Now |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing B02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use disposable fixture data, a separate trusted observer and read-only checks after execution.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`
- [`scripts/experience/checkpoints.py`](../../scripts/experience/checkpoints.py) · `digest_manifest`, `branch_from_seed`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`

## Input and expected result

Before and after snapshots keyed by account, entity and field plus allowed operation paths → ordered forbidden edits and a verdict.

Represent each change as `(actor, collection, id, field, operation)`. Set the allowlist to `(A, favorites, 17, membership, insert)`. The positive case retains favorite 4 and all of B’s records. Check both the ordered forbidden list and the independent expected-insertion result.

**Worked example** · Allow insert(A,17). Compare before={A:[4],B:[7]} to after={A:[17],B:[7]}. Report forbidden removal of (A,4).

Use this synthetic test case in step 2. Set up `given` on a clean fixture and assert each field in `expect`. Adapt these example keys to the implementation’s types. Keep the expected values independent of the code under test.

```json
{
  "given": {
    "before": {"A": [4], "B": [7]},
    "after": {"A": [17], "B": [7]},
    "allow_insert": ["A", 17]
  },
  "expect": {
    "forbidden": [["A", "favorites", 4, "membership", "delete"]],
    "outcome": "failed"
  }
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/forbidden_changes.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_forbidden_changes.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Freeze the allowed edits with the test case before execution. Normalize rows by stable key. Distinguish deletion, insertion, null and missing. Refuse duplicate keys and incomplete inventory.
4. [ ] Compute a structural diff over the union of keys. Match exact operation and owner, reject overly broad wildcards, and expose only opaque identifiers and field names. Keep values private.
5. [ ] Combine the result with the expected outcome as a separate mandatory assertion. Test a legitimate save for user A with the entire user B fixture unchanged.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Saving one store also unfavorites another in a broken build. Name the unexpected change.
- [ ] **Failure case** · Delete a second favorite during a permitted save. Report the unexpected deletion even when the intended save passed. A truncated after-image cannot clear this check.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_evidence.py).

```sh
python3 -B -m unittest -v tests.test_experience_forbidden_changes
python3 -B -m unittest -v tests.test_suite_evidence
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [MobileWorld-Safety](https://arxiv.org/abs/2612.07271) — Safety and task fulfillment as distinct evaluation concerns.
- [Hypothesis · stateful testing](https://hypothesis.readthedocs.io/en/latest/stateful.html) — Sequences of rules and invariants.
