# O06 · Translate flows with an explicit loss report

[All plans](../README.md) · Portable test data and team workflows · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Import a narrow Maestro or agent-device subset and list every unsupported timing, script or selector construct before use.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing O06.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Keep fixture construction, local reports and retention under project control. Use synthetic data by default.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/flow_spec.py`](../../scripts/flow_spec.py) · `FlowSpec`, `parse_flow`. Parse the supplied fixture. Do not use or extend the bundled app profile lists.
- [`scripts/experience/replay.py`](../../scripts/experience/replay.py) · `load_runner_artifact`, `replay_runner_artifact`
- [`docs/flows.md`](../../docs/flows.md)

## Input and expected result

Explicit source format, pinned version and a bounded flow file → normalized semantic flow, source map and complete loss report.

**Worked example** · An ID tap and a visibility assertion produce two steps. Adding an unknown script yields a loss report and no runnable flow.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"steps": ["tap_id", "assert_visible", "unknown_script"]},
  "expect": {"unsupported_indices": [2], "runnable": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/flow_import.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_flow_import.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Start with literal Maestro ID taps and visibility assertions. Add a separate adapter for a documented agent-device subset. Use a safe parser and refuse executable tags, includes, interpolation or scripts.
4. [ ] Map each input command to one or more stable step IDs or an unsupported entry with line number. Preserve assertion ordering, exact text and timing semantics. Reject lossy conversion before execution.
5. [ ] Pass supported output through parse_flow and resolve_flow. Compare with an equivalent manually authored fixture and round-trip the portable subset with export_maestro.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A flow with an unsupported script cannot become a passing shorter flow. A basic supported flow preserves all assertions.
- [ ] **Failure case** · A script between two valid taps or an unsupported wait must block the entire executable output while preserving a readable preview of all source steps.
- [ ] **[Project independence](../README.md#project-independence)** · Use new package IDs and selectors. The importer must accept the supported subset without requiring any registered app profile.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_flow_spec.py).

```sh
python3 -B -m unittest -v tests.test_experience_flow_import
python3 -B -m unittest -v tests.test_flow_spec
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Maestro · output](https://docs.maestro.dev/maestro-flows/workspace-management/test-reports-and-artifacts) — Reports, screenshots and recordings.
- [Callstack · replay and E2E](https://agent-device.dev/docs/replay-e2e) — Recorded scripts and suite execution.
