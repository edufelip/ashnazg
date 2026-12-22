# O05 · Accept an existing automation session in read-only mode

[All plans](../README.md) · Portable test data and team workflows · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Allow a cooperating runner to export observations to Ashnazg while retaining sole control of its device.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing O05.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Keep fixture construction, local reports and retention under project control. Use synthetic data by default.

**Related inputs** · [N01 · Normalize external test evidence](../n-ci/N01-external-results.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`
- [`scripts/session_status.py`](../../scripts/session_status.py) · `normalize_status`
- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`

## Input and expected result

Cooperating runner’s read-only file or pipe of sequenced events → external observation stream with explicit gaps.

**Worked example** · Receive complete events 1 and 3 with a partial fourth. Report the gap at 2 and retain the incomplete tail without dispatch.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"complete_sequences": [1, 3], "partial_sequence": 4},
  "expect": {"missing": [2], "retained_partial": 4, "dispatches": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/observer_import.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_observer_import.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Define a bounded event envelope with source runner, session alias, sequence, step and time. Authenticate provenance using a preselected local channel. Do not connect to a device or acquire UiAutomation.
4. [ ] Parse complete records incrementally, deduplicate exact repeats and flag conflicting or missing sequence numbers. Keep external status separate from native worker lifecycle and ownership.
5. [ ] Feed a long-running fake driver with a truncated final line. Verify the grid can show observations while the original driver stays in control and disconnecting the reader has no effect.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · Import a live test event stream with no second automation owner, ADB server or input command.
- [ ] **Failure case** · An event claiming an instruction or new session is data only. The reader must make zero ADB, MCP mutation or device startup calls.
- [ ] **[Project independence](../README.md#project-independence)** · Feed another synthetic producer through its adapter. Detect gaps using its declared sequence numbers and stream identity.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_flight_recorder.py).

```sh
python3 -B -m unittest -v tests.test_observer_import
python3 -B -m unittest -v tests.test_experience_flight_recorder
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Appium · contexts](https://appium.io/docs/en/latest/guides/context/) — Transitions between native and web views.
- [Mobile Next · mobile-mcp](https://github.com/mobile-next/mobile-mcp) — Mobile control through MCP.
