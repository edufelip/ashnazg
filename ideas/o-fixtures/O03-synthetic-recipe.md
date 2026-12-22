# O03 · Recreate a bug from a minimal data recipe

[All plans](../README.md) · Portable test data and team workflows · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Turn an authorized situation into a synthetic fixture preserving relevant relationships and counts without raw personal records.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing O03.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Keep fixture construction, local reports and retention under project control. Use synthetic data by default.

**Related inputs** · [O01 · Version fixture people and relationships](O01-fixture-people.md) · [C08 · Show who can see each artifact](../c-debugging/C08-export-preview.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/checkpoints.py`](../../scripts/experience/checkpoints.py) · `digest_manifest`, `branch_from_seed`
- [`scripts/experience/minimize.py`](../../scripts/experience/minimize.py) · `failure_contract`, `minimize_case`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`

## Input and expected result

Approved relationships, counts, relative dates and triggering action sequence → synthetic fixture recipe and privacy check.

**Worked example** · Five original names become five synthetic aliases with the same role counts. A unique input sentinel must never appear in output.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "people": 5,
    "roles": {"reader": 4, "writer": 1},
    "marker": "PRIVATE_SAMPLE_17"
  },
  "expect": {
    "unique_aliases": 5,
    "roles": {"reader": 4, "writer": 1},
    "marker_count": 0
  }
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/synthetic_recipe.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_synthetic_recipe.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Define a structural input form that accepts counts, enums, relative order and opaque references. Exclude free text and original identifiers up front. Generate new identities and values deterministically.
4. [ ] Use the fixture builder to reconstruct minimal state. Reduce optional relationships only while preserving referential integrity and the same independently verified failure signature.
5. [ ] Reproduce a missing-record case in a clean fixture and scan the serialized recipe, report and filenames for synthetic source canaries. Retain only permitted abstractions.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Reproduce a missing record with invented identities. Export contains no account identifiers from the original report.
- [ ] **Failure case** · If reproducing the failure requires a real credential or identifying record, mark it unavailable. A different failure must not qualify the reduction.
- [ ] **[Project independence](../README.md#project-independence)** · Supply a different relationship graph and role vocabulary. Preserve the declared counts without copying identifying fields.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_checkpoints.py).

```sh
python3 -B -m unittest -v tests.test_experience_synthetic_recipe
python3 -B -m unittest -v tests.test_experience_checkpoints
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [WireMock · stateful behavior](https://wiremock.org/docs/stateful-behaviour/) — Scenario states and transitions.
- [Sentry · replay privacy](https://docs.sentry.io/platforms/android/session-replay/privacy/) — Masking limitations on custom-drawn content.
