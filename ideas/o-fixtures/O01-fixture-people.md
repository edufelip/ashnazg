# O01 · Version fixture people and relationships

[All plans](../README.md) · Portable test data and team workflows · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Define synthetic roles, ownership, pending invites and a seed so setup can be rebuilt across apps and platforms.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing O01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Keep fixture construction, local reports and retention under project control. Use synthetic data by default.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/scenarios.py`](../../scripts/experience/scenarios.py) · `Scenario`, `run_parallel`
- [`scripts/experience/checkpoints.py`](../../scripts/experience/checkpoints.py) · `digest_manifest`, `branch_from_seed`
- [`scripts/android_simulated_services.py`](../../scripts/android_simulated_services.py) · `service_receipt`, `validate_service_requests`

## Input and expected result

Seed, schema version and fixture namespace → deterministic synthetic actors, role relationships and revisioned records.

**Worked example** · Seed 17 defines T, A, B and plan P. Only A is assigned. Two runs with that seed must recreate the same relationship graph.

Use this synthetic test case in step 2. Set up `given` on a clean fixture and assert each field in `expect`. Adapt these example keys to the implementation’s types. Keep the expected values independent of the code under test.

```json
{
  "given": {
    "seed": 17,
    "trainer": "T",
    "students": ["A", "B"],
    "assigned": ["A", "P"],
    "namespace": "sandbox"
  },
  "expect": {"visible": {"A": ["P"], "B": []}}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/fixture_people.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_fixture_people.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Create a small fixture builder for one professional, two students, a pending invite and a private plan. Generate opaque IDs from namespace and seed. Validate that every referenced actor exists.
4. [ ] Export immutable JSON plus a separate expected relationship matrix derived from the scenario definition. Hydrate the same records into each platform’s mock service with separate writable roots.
5. [ ] Compare restored snapshots across Android and iOS fixture adapters by logical ID. Keep device-specific labels out of the comparison. Test reset and parallel namespaces. Show only synthetic examples.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Recreate a professional, two students and a private plan. Both platforms see the same allowed relationships.
- [ ] **Failure case** · A plan visible to the second student or a missing referenced actor must fail setup. Reusing the seed under another workspace must not reuse storage.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_scenarios.py).

```sh
python3 -B -m unittest -v tests.test_experience_fixture_people
python3 -B -m unittest -v tests.test_experience_scenarios
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [AndroidWorld](https://arxiv.org/abs/2405.14573) — Parameterized tasks and programmatic rewards.
- [WireMock · stateful behavior](https://wiremock.org/docs/stateful-behaviour/) — Scenario states and transitions.
