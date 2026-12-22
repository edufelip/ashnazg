# E01 · Explore untested state transitions

[All plans](../README.md) · Autonomous exploration and test design · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Spend a fixed action budget on transitions missing from the observed graph, weighted by changed screens.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing E01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start in explicitly bounded fixture apps. A generator may propose behavior, but only approved rules can decide a pass.

This extends [I77](../../docs/superpowers/plans/2026-12-21-ashnazg/experience.md#i77). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

**Related inputs** · [F01 · Give tools an explicit action scope](../f-agents/F01-action-scope.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/screen_graph.py`](../../scripts/experience/screen_graph.py) · `Graph`, `unexplored`
- [`scripts/flow_spec.py`](../../scripts/flow_spec.py) · `FlowSpec`, `parse_flow`. Parse the supplied fixture. Do not use or extend the bundled app profile lists.
- [`scripts/suite_impact.py`](../../scripts/suite_impact.py) · `select`, `audit`

## Input and expected result

Observed screen fingerprint, changed screen set, approved semantic actions and action budget → ranked next move and residual frontier.

**Worked example** · Home links to Search, then Filters, then Empty. Budget three forward moves. Record the reachable path and residual actions.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "edges": [["Home", "Search"], ["Search", "Filters"], ["Filters", "Empty"]],
    "budget": 3
  },
  "expect": {"path": ["Home", "Search", "Filters", "Empty"], "moves": 3}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/frontier.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_frontier.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Use Graph.observe and Graph.unexplored. Keep a separate visited key including fingerprint so a different state of the same screen can reveal new actions. Exclude operations outside the session policy.
4. [ ] Prioritize changed-screen actions, then rarely visited destinations, then lexicographic test ID. Reserve budget for Back. Reobserve immediately before dispatch. Record a transition only after an observed result.
5. [ ] Use a six-state fixture with one empty-results screen behind a filter. Compare covered transitions with a fixed walk at equal action budgets and list unreachable states separately.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · In a fixture with a hidden empty state, find that state within the budget and report every unexplored edge.
- [ ] **Failure case** · Give the explorer a two-screen cycle and a disabled destructive control. It must spend no more than the budget and never dispatch the control.
- [ ] **[Project independence](../README.md#project-independence)** · Explore two synthetic graphs with unrelated screen names. Reachability must follow observed transitions and the supplied action policy.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_screen_graph.py).

```sh
python3 -B -m unittest -v tests.test_frontier
python3 -B -m unittest -v tests.test_experience_screen_graph
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [DroidBot](https://github.com/honeynet/droidbot) — Exploration and transition graphs.
- [Momentic · Mo](https://momentic.ai/docs/mo/index) — Mobile app exploration from a brief.
