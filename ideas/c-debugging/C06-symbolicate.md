# C06 · Symbolicate stacks locally

[All plans](../README.md) · Debugging and reproduction · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Associate native build IDs, JS source maps and dSYMs with the exact build and show the trusted source line.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing C06.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Extend the existing journal and verifier. Correlation needs run IDs, clock bounds and consent for richer traces.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`
- [`scripts/android_mapbox_probe.py`](../../scripts/android_mapbox_probe.py) · `parse_events`, `correlate_crashes`
- [`scripts/android_bundle_check.py`](../../scripts/android_bundle_check.py) · `select_expected_members`, `check_bundle`

## Input and expected result

Opaque build identity, crash addresses and operator-selected local symbols → source locations and unmapped frames.

**Worked example** · Frame at offset 16 maps to Search.tsx line 42 only with map digest A. Supplying digest B must return unmapped.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"offset": 16, "required_map": "A", "provided_map": "B"},
  "expect": {"status": "unmapped", "location": null}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/symbolicate.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_symbolicate.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Separate Hermes, Android native and Apple records. Match the JS bundle digest, ELF build ID or image UUID before applying source maps, load addresses or slide values.
4. [ ] Call only a trusted local symbolizer with argument arrays and bounded output. Normalize source paths relative to the declared project. Keep addresses opaque when no matching tool exists.
5. [ ] Create one tiny known throw site and pinned map for each enabled format. Compare the mapped line with the source and show unresolved frames individually.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A matching Hermes map resolves a known exception. A map from a sibling build is refused.
- [ ] **Failure case** · Swap the map with an adjacent build that uses the same file names. Refuse to attach any apparently valid line from it.
- [ ] **[Project independence](../README.md#project-independence)** · Move a synthetic bundle and source map to another root. Resolve them by digest and relative path.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_flight_recorder.py).

```sh
python3 -B -m unittest -v tests.test_experience_symbolicate
python3 -B -m unittest -v tests.test_experience_flight_recorder
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Perfetto · FrameTimeline](https://perfetto.dev/docs/data-sources/frametimeline) — Expected and actual frame timing.
- [Callstack · debugging](https://agent-device.dev/docs/debugging-profiling) — Profiling and React Native runtime inspection.
