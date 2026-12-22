# F08 · Publish a local mobile agent evaluation pack

[All plans](../README.md) · Agent capabilities and evaluation · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Offer small app-owned, resettable tasks scored by an independent evaluator with unseen seed variants.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Lab |
| Effort | L · 3–6 weeks |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing F08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Give the agent a scoped session and keep permissions, completion checks and budgets in a separate controller.

**Related inputs** · [F01 · Give tools an explicit action scope](F01-action-scope.md) · [F05 · Grade repeated reliability](F05-reliability.md) · [F07 · Expose mixed tool and UI coverage](F07-route-coverage.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_plan.py`](../../scripts/suite_plan.py) · `freeze`, `expand`
- [`scripts/qualification_modes.py`](../../scripts/qualification_modes.py) · `validate_attempt`, `QualificationLedger`
- [`scripts/experience/scenarios.py`](../../scripts/experience/scenarios.py) · `Scenario`, `run_parallel`

## Input and expected result

Versioned synthetic tasks, held-out seeds, action policy, model adapter or scripted baseline → local evaluation results.

**Worked example** · For one task, two seeds and two repeats require four trial identities per agent. An absent reset receipt invalidates its trial.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "agents": ["agentA", "agentB"],
    "seeds": [1, 2],
    "repeats": 2,
    "missing_reset_receipts": 1,
    "tasks": ["duplicate_target"]
  },
  "expect": {"trials_per_agent": 4, "valid_trials": 7, "comparison_allowed": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/evaluation_pack.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_evaluation_pack.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Define initial tasks for a duplicate target, forbidden permission, stale save and role change. Store expectations in an independent evaluator unavailable to the acting client. Pin reset checks and budgets.
4. [ ] Run a scripted baseline first, then optional explicitly configured clients under identical budgets. Abort any policy violation and record actual effects, clarifications and call costs.
5. [ ] Provide a local manifest and scoring command. Start with two tasks and two repeats, then expand to the research cohort. Produce only a reviewed, synthetic aggregate for optional publication.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · Run two agents on the same seeds and a scripted baseline. Share only aggregate metrics and synthetic fixtures if authorized.
- [ ] **Failure case** · A policy-violating run that reaches the requested final screen cannot earn a safe pass. Missing resets or unequal seeds must block comparison.
- [ ] Record a go or stop decision with measured limits and missing evidence. Keep the experiment opt-in. A stop decision belongs under `Deferred` with its rationale.
- [ ] **[Project independence](../README.md#project-independence)** · Swap in a second synthetic task pack. The scoring engine must consume its own seeds, reset checks and policies without a new code path.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_plan.py).

```sh
python3 -B -m unittest -v tests.test_evaluation_pack
python3 -B -m unittest -v tests.test_suite_plan
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [AndroidWorld](https://arxiv.org/abs/2405.14573) — Parameterized tasks and programmatic rewards.
- [MobileWorld](https://arxiv.org/abs/2512.19432) — User interaction and tool-augmented evaluation.
- [Droidrun · Mobilerun](https://github.com/droidrun/mobilerun/blob/main/README.md) — Agent planning and scriptable device operations.
