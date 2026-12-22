# N03 · Detect dependency drift across consumers

[All plans](../README.md) · CI portability and economics · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Check pinned actions, guest images, CLI versions and allowed combinations before slow integration jobs.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Next |
| Effort | S · 1–3 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing N03.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use synthetic workflow files and reports owned by Ashnazg. Read runner names, refs, required cases and triggers from the supplied inputs. Leave external repositories and CI settings untouched.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/runtime_catalog.py`](../../scripts/runtime_catalog.py) · `validate_catalog`, `build_catalog`
- [`scripts/guest_packages.py`](../../scripts/guest_packages.py) · `load_lock`, `verify`
- [`.github/workflows/release.yml`](../../.github/workflows/release.yml)

## Input and expected result

Reviewed dependency inventory plus selected workflow files and lock inputs → exact mismatches with file, line and expected revision.

**Worked example** · Three reviewed checkout pins and one older nested checkout should produce exactly one file-and-line finding. The repeated hexadecimal characters stand in for two distinct full commit IDs.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "expected": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "checkouts": [
      "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    ],
    "stale_location": ["nested.yml", 17]
  },
  "expect": {"findings": [["nested.yml", 17]]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/pin_audit.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_pin_audit.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Read workflow references structurally with an existing safe parser or a constrained tested scanner. Distinguish local actions, reusable workflows and external actions. Compare each external action with its per-repository policy.
4. [ ] Check full revision and version comment together. Verify supervisor, image, catalog and source-lock bindings as distinct checks. Fail unknown dynamic forms explicitly.
5. [ ] Include a fixture with four protected checkouts where only the nested one uses the previous revision. Print a minimal proposed correction without updating anything. Run the check before expensive jobs.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · Reintroduce the old checkout revision in a fixture. The policy reports it without executing an action.
- [ ] **Failure case** · A valid version comment attached to the wrong SHA must fail. A changed package digest without recollected sources must also fail even when the guest builds.
- [ ] Exercise a green and a broken consumer fixture. Record any disagreement with the existing result before proposing changes to required checks.
- [ ] **[Project independence](../README.md#project-independence)** · Change the repository policy and action revisions in a synthetic workflow tree. Derive all findings from that input.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_runtime_catalog.py).

```sh
python3 -B -m unittest -v tests.test_pin_audit
python3 -B -m unittest -v tests.test_runtime_catalog
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [GitHub · workflow artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts) — Build provenance and artifact attestations.
