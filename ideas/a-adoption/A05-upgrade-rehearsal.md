# A05 · Rehearse an upgrade and rollback

[All plans](../README.md) · Installation and adoption · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Show session schema, guest and agent compatibility before applying a package update.

| Tracking | Value |
| --- | --- |
| Status | Implemented |
| Priority | Later |
| Effort | S · 1–3 days |
| Version added | v0.4.0 |
| Date added | 2026-12-24 |
| Evidence | [tests/test_upgrade_rehearsal.py](../../tests/test_upgrade_rehearsal.py) |

**Required when implementing A05.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start with the released binary, pinned source and two empty developer homes. Keep downloads explicit.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/runtime_catalog.py`](../../scripts/runtime_catalog.py) · `validate_catalog`, `build_catalog`
- [`scripts/runtime_release.py`](../../scripts/runtime_release.py) · `prepare_release`, `verify_release`
- [`scripts/session_data.py`](../../scripts/session_data.py) · `SessionData`

## Input and expected result

Installed and candidate manifests plus active lease inventory → compatibility decision, staged switch and recovery record.

**Worked example** · Start on host 1 and schema 1. Break migration to schema 2 after staging. Restart must report host 1 with schema 1.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"host": 1, "schema": 1, "target": 2, "fault": "after_staging"},
  "expect": {"active_host": 1, "active_schema": 1, "partial_activation": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/upgrade_rehearsal.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_upgrade_rehearsal.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Compare host, helper, protocol, guest catalog and session schema versions. Refuse active affected leases or unknown migration direction. Begin with separate versioned staging directories under a disposable root.
4. [x] Verify the candidate before atomically switching a local pointer. Preserve previous bytes and schema-specific state. Journal each phase and recover an interrupted switch using the last verified pointer.
5. [x] Inject a stop before validation, after validation and after the switch. On restart verify one consistent version with its own state, then exercise explicit rollback.
6. [x] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [x] **Acceptance** · Interrupt an upgrade and reopen the last good version without consuming newer state.
- [x] **Failure case** · A new schema file unreadable by the old binary must remain isolated. A missing previous manifest must disable rollback with a reason.
- [x] **[Project independence](../README.md#project-independence)** · Use different installation prefixes and temporary homes. The rollback must find the supplied previous version in each.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_runtime_catalog.py).

```sh
python3 -B -m unittest -v tests.test_upgrade_rehearsal
python3 -B -m unittest -v tests.test_runtime_catalog
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-24** · Implemented `scripts/upgrade_rehearsal.py`, `examples/adoption/upgrade-rehearsal.json`, and `tests/test_upgrade_rehearsal.py` with strict `schema: 1` validation, secret/token-prefix rejection, compatibility & lease/migration-direction gating, phased journaling, fault injection (`before_validation`, `after_staging`, `after_validation`, `after_switch`), explicit rollback with missing-previous-manifest protection, `InMemoryUpgradeRehearsalAdapter`, disposable-root `LocalDisposableRehearsalAdapter`, and symlink/size/atomic-safe CLI `main(argv=None)`.
  - Red step: `timeout 60s python3 -B -m unittest -v tests.test_upgrade_rehearsal` failed with `ImportError: cannot import name 'upgrade_rehearsal' from 'scripts'`.
  - Green step: `timeout 60s python3 -B -m unittest -v tests.test_upgrade_rehearsal` → `Ran 18 tests in 0.009s — OK`; `timeout 60s python3 -B -m unittest -v tests.test_runtime_catalog` → `Ran 14 tests in 0.007s — OK`.
  - Untested path: live execution against real host/guest binaries (`live_execution: "not_performed"`).

## References

- [GitHub · workflow artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts) — Build provenance and artifact attestations.
