# A08 · Adapter conformance kit

[All plans](../README.md) · Installation and adoption · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Let a third party test an adapter without forking the session owner. Publish a capability report with unsupported operations.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing A08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start with the released binary, pinned source and two empty developer homes. Keep downloads explicit.

Read these existing files in order. Paths below are relative to the repository root.

- [`src/android.rs`](../../src/android.rs) · `ExecutionGate::authorize`, `Registry::route`
- [`src/session_contract.rs`](../../src/session_contract.rs) · `SessionStatus`, `normalize_status`
- [`scripts/android_compatibility.py`](../../scripts/android_compatibility.py) · `validate_row`, `validate_history`. Supply synthetic rows without relying on historical app records.

## Input and expected result

Adapter descriptor plus scripted lifecycle and observation fixtures → a capability-by-capability conformance report.

**Worked example** · Request capture at generation 8. Return a frame at generation 7. Capture fails and the mismatch names both generations.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"requested_generation": 8, "frame_generation": 7},
  "expect": {"accepted": false, "expected": 8, "observed": 7}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/adapter_conformance.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_adapter_conformance.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Define a narrow local adapter interface for acquisition, action, observation and disposal. Reuse the existing capability names and keep unsupported operations explicit. Run test doubles first.
4. [ ] Issue a current request, bump generation, offer a stale frame and disconnect before cleanup. Check call order, identity and idempotent teardown. Suppress only the affected capability on failure.
5. [ ] Provide one known-good fake and one deliberately stale adapter. Document the command and result schema so a third party can run the suite against its own trusted fixture backend.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A reference adapter passes and one that reports a stale screenshot loses its capture capability.
- [ ] **Failure case** · An adapter advertising capture but returning the previous generation must fail capture without invalidating a separately verified read-only capability.
- [ ] **[Project independence](../README.md#project-independence)** · Supply two independent fake adapters with different names. Identical capability observations must earn identical verdicts.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_compatibility.py).

```sh
python3 -B -m unittest -v tests.test_adapter_conformance
python3 -B -m unittest -v tests.test_android_compatibility
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [GitHub · workflow artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts) — Build provenance and artifact attestations.
- [Appium · contexts](https://appium.io/docs/en/latest/guides/context/) — Transitions between native and web views.
