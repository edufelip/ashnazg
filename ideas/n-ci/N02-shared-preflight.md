# N02 · Share runner bootstrap across repos

[All plans](../README.md) · CI portability and economics · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Move common Ashnazg prerequisites and version checks into a versioned contract, leaving app-owned secrets and triggers in the consumer.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Next |
| Effort | S · 1–3 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing N02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Keep both consumers’ existing triggers. Start from read-only result imports and compare against full suites before changing gates.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/linux_binder.py`](../../scripts/linux_binder.py) · `validate_pool_fixture`, `ensure_nodes`
- [`scripts/redroid.py`](../../scripts/redroid.py) · `validate_host`, `audit_capabilities`
- [`scripts/redroid_action.sh`](../../scripts/redroid_action.sh)
- [`scripts/suite_launch.py`](../../scripts/suite_launch.py) · `LaunchWorker`

## Input and expected result

Platform and pinned supervisor requirements plus local runner facts → versioned ready, blocked or unknown checks.

**Worked example** · With binder support absent and the build stub present, both example consumers must fail before the stub is invoked.

Use this synthetic test case in step 2. Set up `given` on a clean fixture and assert each field in `expect`. Adapt these example keys to the implementation’s types. Keep the expected values independent of the code under test.

```json
{
  "given": {"consumers": ["Meer", "MyChampions"], "binder": false},
  "expect": {"blocked": ["Meer", "MyChampions"], "build_calls": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/shared_preflight.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_shared_preflight.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Extract common capability checks from the two consumer patterns into an Ashnazg-owned read-only helper. Include architecture, compiler, Binderfs, Docker availability, private ports and supported supervisor revision. Never print environment values.
4. [ ] Provide an explicit dry-run operation with structured reason codes and stable exit status. Check prerequisites before any build. Put repo-specific secret use and trigger guards outside the common contract.
5. [ ] Create two sanitized consumer example configurations under examples. Test missing Binderfs and a port conflict before the build stub can run. Keep consumer workflow edits separate from this repository change.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · Both repos consume the same dry-run check. A missing binder prerequisite fails before an expensive build.
- [ ] **Failure case** · A missing requirement must block that launch without installing tools, changing host settings or stopping another job. Both existing trigger scopes must remain identical.
- [ ] Exercise a green and a broken consumer fixture. Record any disagreement with the existing result before proposing changes to required checks.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_linux_binder.py).

```sh
python3 -B -m unittest -v tests.test_shared_preflight
python3 -B -m unittest -v tests.test_linux_binder
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Callstack · agent-device](https://github.com/callstack/agent-device) — Multi-platform commands, typed client, remote sessions and replay.
- [GitHub · workflow artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts) — Build provenance and artifact attestations.
