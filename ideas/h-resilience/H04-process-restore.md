# H04 · Separate process death from cold start

[All plans](../README.md) · Resilience and app lifecycle · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Terminate a test process after backgrounding and verify restored screen, draft and navigation state.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing H04.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use controlled test services, local fixtures and approved debug hooks. Do not inject faults into live provider traffic.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_lifecycle_probe.py`](../../scripts/android_lifecycle_probe.py) · `lifecycle_events`, `semantic_state`
- [`scripts/session_status.py`](../../scripts/session_status.py) · `normalize_status`
- [`scripts/android_control_probe.py`](../../scripts/android_control_probe.py) · `check_current`, `drop_response`

## Input and expected result

Owned process identity, task ID, saved draft marker, previous route and replacement process identity → restoration evidence.

**Worked example** · Background draft D in process P. Restart in process Q. The same owner and draft should appear with submitCount=0.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"draft": "D", "owner": "A", "processes": ["P", "Q"]},
  "expect": {"restored": "D", "owner": "A", "submit_count": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/process_restore.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_process_restore.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Use a throwaway test app with an unsent draft. Background it, record the task and process start identity and have a test-owned lifecycle adapter simulate process loss without clearing app data.
4. [ ] Resume the existing task. Require a different process identity and stable data namespace. Compare route, owner, draft text marker and side-effect count with the saved expectations.
5. [ ] Run ordinary foregrounding as one control and a fresh empty launch as another. Explain which lifecycle actually occurred and retain only opaque draft markers.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · An unsent note survives restoration without duplicate submission or opening a different user’s record.
- [ ] **Failure case** · A surviving process cannot satisfy the process-death case. A restored screen showing a different account must fail.
- [ ] **[Project independence](../README.md#project-independence)** · Change the draft type, identity and lifecycle markers. Check restoration by the supplied ownership and content expectations.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_lifecycle_probe.py).

```sh
python3 -B -m unittest -v tests.test_process_restore
python3 -B -m unittest -v tests.test_android_lifecycle_probe
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Hypothesis · stateful testing](https://hypothesis.readthedocs.io/en/latest/stateful.html) — Sequences of rules and invariants.
- [Android · UI Automator](https://developer.android.com/training/testing/other-components/ui-automator) — Window handling and bounded UI queries.
