# N04 · Select tests by reachable features

[All plans](../README.md) · CI portability and economics · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Combine screen-to-component observations with changed code and conservative fallback for shared modules.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing N04.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use synthetic workflow files and reports owned by Ashnazg. Read runner names, refs, required cases and triggers from the supplied inputs. Leave external repositories and CI settings untouched.

This extends [I64](../../docs/superpowers/plans/2026-12-21-ashnazg/evidence.md#i64). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_impact.py`](../../scripts/suite_impact.py) · `select`, `audit`
- [`scripts/experience/screen_graph.py`](../../scripts/experience/screen_graph.py) · `Graph`, `unexplored`
- [`scripts/suite_plan.py`](../../scripts/suite_plan.py) · `freeze`, `expand`

## Input and expected result

Changed files, revisioned component graph, observed screen-to-case edges and mandatory cases → suggested selection and uncertainty.

**Worked example** · An unknown shared component plus a changed login module must expand to all potentially affected cases, including prerequisites.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "changed": ["login", "unknown_shared"],
    "cases": ["login", "search", "setup"]
  },
  "expect": {"scope": "full", "included": ["login", "search", "setup"]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/feature_selection.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_feature_selection.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Index component imports from approved build metadata, then map reachable components through observed screens to test IDs. Normalize both names of renamed files and traverse shared dependencies with cycle protection.
4. [ ] Feed proposed coverage into suite_impact.select. Include transitive case prerequisites and mandatory smoke cases. Expand to the full relevant set for unknown or stale mapping. Begin in shadow mode only.
5. [ ] Use audit and shadow against retained full results. Report included, excluded, missed failing cases and rationale. Keep current required CI unchanged until evidence supports adoption.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Withhold one changed module from the graph. Unknown impact expands coverage and a shadow full run detects selection misses.
- [ ] **Failure case** · Withhold one affected component and simulate a missed regression. The report must demand full coverage and identify the mapping gap.
- [ ] Exercise a green and a broken consumer fixture. Record any disagreement with the existing result before proposing changes to required checks.
- [ ] **[Project independence](../README.md#project-independence)** · Move modules and rename tests in a second fixture graph. Use its build metadata and mandatory cases to select coverage.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_impact.py).

```sh
python3 -B -m unittest -v tests.test_experience_feature_selection
python3 -B -m unittest -v tests.test_suite_impact
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Chromatic · TurboSnap](https://www.chromatic.com/docs/turbosnap/) — Change and dependency based visual selection.
