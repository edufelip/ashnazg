# N04 · Select tests by reachable features

[All plans](../README.md) · CI portability and economics · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Combine screen-to-component observations with changed code and conservative fallback for shared modules.

| Tracking | Value |
| --- | --- |
| Status | Implemented |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | v0.4.0 |
| Date added | 2026-12-24 |
| Evidence | [tests/test_experience_feature_selection.py](../../tests/test_experience_feature_selection.py) |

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

1. [x] Create `scripts/experience/feature_selection.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_feature_selection.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Index component imports from approved build metadata, then map reachable components through observed screens to test IDs. Normalize both names of renamed files and traverse shared dependencies with cycle protection.
4. [x] Feed proposed coverage into suite_impact.select. Include transitive case prerequisites and mandatory smoke cases. Expand to the full relevant set for unknown or stale mapping. Begin in shadow mode only.
5. [x] Use audit and shadow against retained full results. Report included, excluded, missed failing cases and rationale. Keep current required CI unchanged until evidence supports adoption.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · Withhold one changed module from the graph. Unknown impact expands coverage and a shadow full run detects selection misses.
- [x] **Failure case** · Withhold one affected component and simulate a missed regression. The report must demand full coverage and identify the mapping gap.
- [x] Exercise a green and a broken consumer fixture. Record any disagreement with the existing result before proposing changes to required checks.
- [x] **[Project independence](../README.md#project-independence)** · Move modules and rename tests in a second fixture graph. Use its build metadata and mandatory cases to select coverage.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_impact.py).

```sh
python3 -B -m unittest -v tests.test_experience_feature_selection
python3 -B -m unittest -v tests.test_suite_impact
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- 2026-12-24 · Implemented `scripts/experience/feature_selection.py` (`evaluate`, `load_request`, `write_report_atomic`) reusing `scripts.suite_impact.select` and `scripts.suite_impact.audit` in shadow mode only (`ci_required_checks_changed: false`, `live_execution: "not_performed"`). Added `examples/ci/feature-selection.json` and `tests/test_experience_feature_selection.py`. Confirmed TDD RED (`ImportError: cannot import name 'feature_selection' from 'scripts.experience'`) before implementing. Verified GREEN with `timeout 60s python3 -B -m unittest -v tests.test_experience_feature_selection` (16 passed) and `timeout 60s python3 -B -m unittest -v tests.test_suite_impact` (2 passed). Not exercised: live CI runner wiring (shadow-only offline evaluator) and CLI integration (`scripts/experience/__main__.py` intentionally untouched in this scope).
- 2026-12-24 · Pre-PR review found gaps, each confirmed with a failing test before the fix: a withheld dependent component or an affected screen without cases still narrowed with `low` uncertainty, an unverifiable graph revision was trusted, empty or partial `retained_full_results` passed the audit, and a failure outside a deliberate full run (shared module, empty change, `suite_impact` policy path) was reported as a selection miss. An independent read-only review then found more, fixed the same way: holes elsewhere in the graph (missing import record, screen without components, case without a screen) were invisible from the changed module, a change reaching a shared module through imports still narrowed, a request without a graph could narrow, project names such as `reset_password_screen` were rejected as credentials, build files outside the graph raised a false miss, and large graphs took quadratic time. A second independent check found a neighbouring case, now fixed: a prerequisite without a screen could be excluded. Known limit: free-text names such as "Reset password screen" are still rejected by the shared credential check. Added the `feature-selection` subcommand. `python3 -B -m unittest tests.test_experience_feature_selection` passed (33 tests). Still untested: a graph exported from a real build.
- 2026-12-24 · The review of PR #67 found that a case was excluded although the change reached one of its prerequisites, and that an included prerequisite without a screen hid a gap. Both now have failing-then-passing tests. A comparison with an independent model over 60,000 random graphs found 1,015 wrong exclusions before the fix and none after. Documented that `suite_impact` always runs `src/` and similar folders in full, so the audit cannot test the graph for such projects. `python3 -B -m unittest tests.test_experience_feature_selection` passed (38 tests).

## References

- [Chromatic · TurboSnap](https://www.chromatic.com/docs/turbosnap/) — Change and dependency based visual selection.
