# O08 · Run a reproducible community challenge

[All plans](../README.md) · Portable test data and team workflows · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Publish a small, licensed, synthetic two-app task pack with a scoring rubric for correct effects, time and intervention.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Lab |
| Effort | L · 3–6 weeks |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing O08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Keep fixture construction, local reports and retention under project control. Use synthetic data by default.

**Related inputs** · [F08 · Publish a local mobile agent evaluation pack](../f-agents/F08-evaluation-pack.md) · [O01 · Version fixture people and relationships](O01-fixture-people.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_plan.py`](../../scripts/suite_plan.py) · `freeze`, `expand`
- [`scripts/qualification_modes.py`](../../scripts/qualification_modes.py) · `validate_attempt`, `QualificationLedger`
- [`scripts/runtime_inventory.py`](../../scripts/runtime_inventory.py) · `build_inventory`

## Input and expected result

Licensed synthetic fixtures, scoring version, approved assets and hardware description → offline challenge kit and local aggregate report.

**Worked example** · Two fixture apps and two seeds produce the same named test set on another host. A different device class prevents ranking.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "apps": ["A", "B"],
    "seeds": [1, 2],
    "cases_per_pair": 1,
    "matched_device_class": false
  },
  "expect": {"cases": 4, "ranking_allowed": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/community_pack.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_community_pack.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Use two redistributable fixtures with an inter-app handoff. Provide pinned setup, seed generation, a reference script, a reset probe and an explicit license inventory. Exclude private consumer assets.
4. [ ] Score correct effects, forbidden operations, attempts, occupied time and human intervention independently. Label hardware class and trial validity. Require matched controls for any comparison.
5. [ ] Rebuild the kit twice and run in an isolated network-disabled environment. Verify an independent operator can reproduce reference results. Keep publishing and telemetry opt-in and outside the build.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · An outside runner can generate comparable local results offline. Cross-host rankings remain disabled until controls match.
- [ ] **Failure case** · An unknown asset license, missing reset or mixed device class must block release of a comparable score. No hard-coded external service may be required.
- [ ] Record a go or stop decision with measured limits and missing evidence. Keep the experiment opt-in. A stop decision belongs under `Deferred` with its rationale.
- [ ] **[Project independence](../README.md#project-independence)** · Use another pair of redistributable fixtures. Reproduce task selection from the supplied manifest with no private projects installed.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_plan.py).

```sh
python3 -B -m unittest -v tests.test_community_pack
python3 -B -m unittest -v tests.test_suite_plan
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [MobileWorld](https://arxiv.org/abs/2512.19432) — User interaction and tool-augmented evaluation.
- [τ-bench](https://arxiv.org/abs/2406.12045) — Reliability over repeated attempts.
