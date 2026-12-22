# E08 · Search for navigation dead ends

[All plans](../README.md) · Autonomous exploration and test design · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Discover reachable screens from which ordinary Back or Cancel cannot return to a safe starting point.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Lab |
| Effort | L · 3–6 weeks |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing E08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start in explicitly bounded fixture apps. A generator may propose behavior, but only approved rules can decide a pass.

**Related inputs** · [E01 · Explore untested state transitions](E01-frontier.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/screen_graph.py`](../../scripts/experience/screen_graph.py) · `Graph`, `unexplored`
- [`scripts/experience/minimize.py`](../../scripts/experience/minimize.py) · `failure_contract`, `minimize_case`
- [`scripts/experience/scenarios.py`](../../scripts/experience/scenarios.py) · `Scenario`, `run_parallel`

## Input and expected result

Observed navigation graph, safe states, exempt terminal states and tested exits → dead-end candidates plus shortest entry paths.

**Worked example** · Home → A → B → A with both exit controls exhausted yields one candidate loop. B → Home clears it.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"path": ["Home", "A", "B", "A"], "exits_exhausted": true, "terminal": []},
  "expect": {"candidate_loops": [["A", "B", "A"]]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/escape_routes.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_escape_routes.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Retain only confirmed edges and stable screen fingerprints. Build reverse reachability from approved home and terminal states. Group unmarked vertices into strongly connected components.
4. [ ] Check Back, Cancel and allowed close actions for each component. Unexplored exits leave the finding tentative. Reconstruct a shortest path from a known start and require fresh reproduction.
5. [ ] Use Home leading to dialogs A and B that reopen each other, plus an intentional completion screen. Report the dialog loop and a bounded exit probe.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Detect a loop between two modals. Exclude intentionally terminal completion screens.
- [ ] **Failure case** · An untried Cancel edge means unknown. Adding one verified exit to Home clears the finding without hiding other loops.
- [ ] Record a go or stop decision with measured limits and missing evidence. Keep the experiment opt-in. A stop decision belongs under `Deferred` with its rationale.
- [ ] **[Project independence](../README.md#project-independence)** · Change graph node names and terminal markers. The same loop should be flagged only where exits are required.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_screen_graph.py).

```sh
python3 -B -m unittest -v tests.test_experience_escape_routes
python3 -B -m unittest -v tests.test_experience_screen_graph
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [DroidBot](https://github.com/honeynet/droidbot) — Exploration and transition graphs.
- [Firebase · Robo test](https://firebase.google.com/docs/test-lab/android/robo-ux-test) — Directed exploration and recorded paths.
