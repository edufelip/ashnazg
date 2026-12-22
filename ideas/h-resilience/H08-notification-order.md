# H08 · Exercise notification ordering

[All plans](../README.md) · Resilience and app lifecycle · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Deliver synthetic foreground, background, duplicate and expired notifications through a test adapter.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing H08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use controlled test services, local fixtures and approved debug hooks. Do not inject faults into live provider traffic.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_lifecycle_probe.py`](../../scripts/android_lifecycle_probe.py) · `lifecycle_events`, `semantic_state`
- [`scripts/experience/scenarios.py`](../../scripts/experience/scenarios.py) · `Scenario`, `run_parallel`
- [`scripts/session_status.py`](../../scripts/session_status.py) · `normalize_status`

## Input and expected result

Synthetic invite events with unique ID, revision, expiry and app lifecycle phase → delivered, handled and ignored observations.

**Worked example** · Deliver invite revision 1, revoke at revision 2 and redeliver revision 1. No private view should open.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"events": [["invite", 1], ["revoke", 2], ["tap_redelivered_invite", 1]]},
  "expect": {"current_revision": 2, "private_views_opened": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/notification_order.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_notification_order.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Create a fixture notification adapter that distinguishes app-level injection from OS delivery. Schedule invite, revocation and a delayed duplicate with monotonic event numbers.
4. [ ] Test foreground, background and test relaunch. Observe current authorization and resulting route before and after each event. Compare consumed event IDs with expected valid revisions.
5. [ ] Publish a table per phase. Count native delivery only when a real OS observation accompanies the test. Remove only notifications issued by this fixture.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A late invitation cannot reopen a revoked plan. Label device delivery separately from injected routing.
- [ ] **Failure case** · An expired or revoked invite arriving last must not reopen the plan. Two deliveries of a valid ID may cause at most one navigation.
- [ ] **[Project independence](../README.md#project-independence)** · Use another event type and an alternative revision field mapping. The stale delivery must still be rejected.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_lifecycle_probe.py).

```sh
python3 -B -m unittest -v tests.test_notification_order
python3 -B -m unittest -v tests.test_android_lifecycle_probe
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Android · UI Automator](https://developer.android.com/training/testing/other-components/ui-automator) — Window handling and bounded UI queries.
- [Hypothesis · stateful testing](https://hypothesis.readthedocs.io/en/latest/stateful.html) — Sequences of rules and invariants.
