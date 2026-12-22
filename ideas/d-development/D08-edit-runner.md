# D08 · Start a targeted run from an edit

[All plans](../README.md) · React Native and daily development · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Trigger a developer-selected small journey after the build is ready and discard results from superseded edits.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing D08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use opt-in debug builds with source maps and disposable services. Keep instrumentation out of production builds.

**Related inputs** · [D01 · Classify an edit before retesting](D01-edit-plan.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/dev_session.py`](../../scripts/dev_session.py) · `validate_prerequisites`, `run_supervisor`
- [`scripts/suite_impact.py`](../../scripts/suite_impact.py) · `select`, `audit`
- [`scripts/metro_pair.py`](../../scripts/metro_pair.py) · `BranchService`, `paired_workers`

## Input and expected result

Saved revision sequence, build readiness marker and selected local case → result for the newest matching revision.

**Worked example** · Saves 5,6,7 arrive before the build for 5 finishes. A late success for 5 must leave revision 7 pending.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"saves": [5, 6, 7], "completed": [5]},
  "expect": {"current": 7, "status": "pending"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/edit_runner.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_edit_runner.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Watch only opted-in source roots, ignore build output and coalesce related writes. Capture a monotonic generation and the resolved edit plan at the end of each burst.
4. [ ] Queue a single run after the matching bundle marker arrives. Supersede queued generations. Allow owned in-flight cleanup to finish and mark stale output as historical.
5. [ ] Feed three saves during a delayed fixture build. Check event logs for one current annotation, a separate stale result and no orphaned watcher on exit.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · Save three times during a build. Only the newest completed revision can annotate the editor.
- [ ] **Failure case** · A late success for generation one must never clear a failure on generation three. An unrelated workspace save must not schedule a run.
- [ ] **[Project independence](../README.md#project-independence)** · Run with two different source roots and injected build commands. Late results must remain isolated per workspace.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_dev_session.py).

```sh
python3 -B -m unittest -v tests.test_edit_runner
python3 -B -m unittest -v tests.test_dev_session
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [React Native · Fast Refresh](https://reactnative.dev/docs/fast-refresh) — When an edit retains component state.
- [VS Code · Testing API](https://code.visualstudio.com/api/extension-guides/testing) — Test discovery and results in the editor.
