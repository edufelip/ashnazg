# D07 · Freeze feature flag decisions per session

[All plans](../README.md) · React Native and daily development · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Record only fixture flag values and source revisions, then compare the same build with one flag flipped.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing D07.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use opt-in debug builds with source maps and disposable services. Keep instrumentation out of production builds.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/scenarios.py`](../../scripts/experience/scenarios.py) · `Scenario`, `run_parallel`
- [`scripts/experience/http_replay.py`](../../scripts/experience/http_replay.py) · `ReplayTransport`, `derive_seed`
- [`scripts/experience/checkpoints.py`](../../scripts/experience/checkpoints.py) · `digest_manifest`, `branch_from_seed`

## Input and expected result

Session ID, opaque persona, provider revision and typed approved flags → immutable local resolution snapshot.

**Worked example** · A sees new_checkout=true and B sees false on flag revision 3. Reversing launch order must not reverse values.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "revision": 3,
    "new_checkout": {"A": true, "B": false},
    "launch_order": ["B", "A"]
  },
  "expect": {"observed": {"A": true, "B": false}}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/flag_fixture.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_flag_fixture.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Resolve flags through a fixture-only provider seeded with a namespace per lease. Copy evaluated values once, retain allowed keys and types, and hash canonical sorted data.
4. [ ] Pass the frozen values with the fixture context into every branch. Reject unknown mandatory flags and undeclared changes. Keep defaults distinguishable from explicit values.
5. [ ] Start two parallel checkout scenarios with opposite values, verify each banner and diff the single controlled flag. Assert caches clear on teardown.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Two parallel users receive their own checkout experience. No flag leaks between them.
- [ ] **Failure case** · A global mutable fallback that leaks A’s flag to B must fail. Provider drift mid-run should invalidate the comparison.
- [ ] **[Project independence](../README.md#project-independence)** · Rename flags and roles and reverse startup order. The observed values must stay bound to the input identities.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_scenarios.py).

```sh
python3 -B -m unittest -v tests.test_experience_flag_fixture
python3 -B -m unittest -v tests.test_experience_scenarios
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [OpenFeature · OFREP](https://openfeature.dev/docs/reference/other-technologies/ofrep/) — Provider-neutral flag evaluation.
- [Expo Simulators](https://docs.expo.dev/eas/simulators/how-to/capture-evidence/) — Session activity, logs, recordings and request inspection.
