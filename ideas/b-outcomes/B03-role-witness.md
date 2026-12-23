# B03 · Verify visibility across isolated sessions

[All plans](../README.md) · Proof of the intended outcome · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Have one actor grant access to a resource. Verify the intended recipient can see it, an unrelated actor cannot, and revocation takes effect.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-23 |
| Evidence | [Tests](../../tests/test_role_witness.py) |

**Required when implementing B03.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use disposable fixture data, a separate trusted observer and read-only checks after execution.

**Related inputs** · [B01 · Require a durable result](B01-durable-result.md) · [B02 · Declare forbidden changes](B02-forbidden-changes.md) · [O01 · Version fixture people and relationships](../o-fixtures/O01-fixture-people.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_runner.py`](../../scripts/suite_runner.py) · `run_suite`
- [`scripts/experience/scenarios.py`](../../scripts/experience/scenarios.py) · `Scenario`, `run_parallel`
- [`scripts/session_isolation.py`](../../scripts/session_isolation.py) · `workload`, `generate`

## Input and expected result

Writer ID, resource key, revision, and an expected visibility map per phase → one observed result for each actor and phase. The caller supplies the actors, their permissions and the expected outcomes.

**Worked example** · W shares record R at revision 2 with A. A sees R, B sees nothing. After revocation neither can see R.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "writer": "W",
    "resource_key": "R",
    "revision": 2,
    "readers": ["A", "B"],
    "grant_to": ["A"],
    "revoke_from": ["A"]
  },
  "expect": {"granted": {"A": ["R"], "B": []}, "revoked": {"A": [], "B": []}}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/role_witness.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_role_witness.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Allocate isolated fixture profiles and clients backed by the same seeded service namespace. Create one session per declared actor. Confirm identity before each operation. Bring all readers to revision 1 and record their initial visibility.
4. [x] Have the writer grant access once. Wait for the target revision with a timeout. Refresh each reader independently and compare the observed IDs and multiplicities with the supplied expectations. Revoke at the next revision and repeat for every reader.
5. [x] Return independent UI, fixture-read and cleanup outcomes per role. Run sequentially on isolated sessions if capacity is limited and label that mode. Keep a separate concurrency trial.
6. [x] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [x] **Acceptance** · The intended reader sees the new revision once. An unrelated reader sees nothing. A fresh independent read confirms revocation.
- [x] **Failure case** · Give B access in the broken fixture. The privacy assertion must fail even if A is correct. Disconnecting B leaves the negative assertion unproved.
- [x] **[Project independence](../README.md#project-independence)** · Change the role names and use two allowed readers plus one denied reader. The same verifier must catch a leak to the control and reject an absent observation as proof of denial.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_runner.py).

```sh
python3 -B -m unittest -v tests.test_role_witness
python3 -B -m unittest -v tests.test_suite_runner
```

## Progress log

### 2026-12-23 · Offline fixtures · Unreleased

```sh
python3 -B -m unittest -v tests.test_role_witness tests.test_suite_runner
```

Implemented `scripts/role_witness.py` with `run(request, adapter)` requiring
`offline_only=True` unless `live=True` is explicitly set. Verified isolated
per-actor session allocation, pre-operation identity confirmation, exact
multiplicity checks across initial/granted/revoked phases, sequential and
concurrent isolated modes, privacy failure on leaks to B, inconclusive verdict
on disconnected B or revision timeout, and `finally:` cleanup preserving an
unrelated sentinel after an injected adapter failure. Verified with custom
roles (`owner`, `editor1`, `editor2`, `outsider`). No live devices were run.

## References

- [MobileWorld](https://arxiv.org/abs/2512.19432) — User interaction and tool-augmented evaluation.
- [WireMock · stateful behavior](https://wiremock.org/docs/stateful-behaviour/) — Scenario states and transitions.
