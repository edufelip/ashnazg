# A04 · Prepare an offline installation kit

[All plans](../README.md) · Installation and adoption · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Export a manifest of redistributable inputs and user-supplied gaps for disconnected CI.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing A04.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start with the released binary, pinned source and two empty developer homes. Keep downloads explicit.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/runtime_inventory.py`](../../scripts/runtime_inventory.py) · `build_inventory`
- [`scripts/runtime_sources.py`](../../scripts/runtime_sources.py) · `validate_inventory_binding`, `build_source_sidecar`
- [`scripts/package_release.py`](../../scripts/package_release.py) · `package_release`

## Input and expected result

Local package catalog, selected platform and redistribution allowlist → portable manifest, files and explicit omissions.

**Worked example** · Kit contains agent.apk plus notices and a user-supplied runtime. Verify two bundled entries and one explicit external prerequisite.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "bundled": ["agent.apk", "notices"],
    "operator_provided": ["runtime"],
    "valid_notice_and_digests": true
  },
  "expect": {"verified_entries": 2, "external": ["runtime"]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/offline_kit.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_offline_kit.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Enumerate the selected runtime closure and required license notices from package metadata. Classify each input as redistributable, operator-supplied or unknown. Unknown files stay outside the archive.
4. [ ] Stage regular files privately, record sizes and digests, then package in deterministic path order. Reject links, traversal, collisions and a missing notice. Feed verification into the existing installer input checks.
5. [ ] Use a temporary home with outbound networking disabled. Install only a known permitted sample and check that the binary can display help. Show missing operator inputs before installation.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · On a network-denied runner install a permitted kit, then reject one modified component.
- [ ] **Failure case** · Alter one packaged byte and remove another required file. Verification must reject both and leave the previous installation untouched.
- [ ] **[Project independence](../README.md#project-independence)** · Build the kit in an empty home from a supplied catalog. Include only the declared dependencies and notices, with no consumer app artifacts.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_runtime_inventory.py).

```sh
python3 -B -m unittest -v tests.test_offline_kit
python3 -B -m unittest -v tests.test_runtime_inventory
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [GitHub · workflow artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts) — Build provenance and artifact attestations.
