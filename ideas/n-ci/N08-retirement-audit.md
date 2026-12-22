# N08 · Check retirement readiness across live branches

[All plans](../README.md) · CI portability and economics · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

List branch-specific dependencies, fallback paths and the last qualifying Android run before removing a CI device.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing N08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Keep both consumers’ existing triggers. Start from read-only result imports and compare against full suites before changing gates.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_impact.py`](../../scripts/suite_impact.py) · `select`, `audit`
- [`scripts/qualification_modes.py`](../../scripts/qualification_modes.py) · `validate_attempt`, `QualificationLedger`
- [`.github/workflows/quality.yml`](../../.github/workflows/quality.yml)

## Input and expected result

Explicit active ref list, pinned workflow trees, verification run IDs and current device ownership evidence → per-device keep or eligible-for-review verdict.

**Worked example** · Develop uses Ashnazg. Main still invokes an AVD on manual dispatch. Report keep with that exact branch and workflow.

Use this synthetic test case in step 2. Set up `given` on a clean fixture and assert each field in `expect`. Adapt these example keys to the implementation’s types. Keep the expected values independent of the code under test.

```json
{
  "given": {
    "develop": "ashnazg",
    "main": "manual_avd",
    "location": "android.yml",
    "job": "manual_android"
  },
  "expect": {
    "decision": "keep",
    "blocking_ref": "main",
    "blocking_workflow": "android.yml",
    "blocking_job": "manual_android"
  }
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/retirement_audit.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_retirement_audit.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Read supplied Git trees without switching branches. Traverse local reusable workflows and referenced scripts. Classify real emulator launches, manual fallback paths and documentation separately. Mark unresolved references unknown.
4. [ ] Require a successful full Meer Android Detox run and protected MyChampions Android Maestro run on the appropriate migrated refs for their respective assets. Require a complete relevant ref inventory, inactivity and a documented rollback path.
5. [ ] Build a test matrix with develop migrated and main still using an AVD. Print blocking file, ref, job and missing evidence. A clean result is advisory only. Do not delete devices or change triggers.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Detect a protected workflow that still names an AVD even after develop has passed an Ashnazg smoke.
- [ ] **Failure case** · A green smoke run with a protected main reference must keep the shared SDK and affected AVD. An unobservable self-hosted runner must also block retirement.
- [ ] Exercise a green and a broken consumer fixture. Record any disagreement with the existing result before proposing changes to required checks.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_impact.py).

```sh
python3 -B -m unittest -v tests.test_experience_retirement_audit
python3 -B -m unittest -v tests.test_suite_impact
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [GitHub · workflow artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts) — Build provenance and artifact attestations.
- [ReDroid](https://github.com/remote-android/redroid-doc) — Linux Android containers and GPU options.
