# K04 · Compare compilation states

[All plans](../README.md) · Performance and resource use · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Measure matched release-like builds under clean and profile-guided compilation, recording compilation work separately.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing K04.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Define a repeated task, device class, starting state and timing boundary before comparing results.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/agent_session_benchmark.py`](../../scripts/agent_session_benchmark.py) · `exercise_fixture`, `probe`
- [`scripts/qualification_modes.py`](../../scripts/qualification_modes.py) · `validate_attempt`, `QualificationLedger`
- [`scripts/android_bundle_check.py`](../../scripts/android_bundle_check.py) · `select_expected_members`, `check_bundle`

## Input and expected result

Pinned release-like fixture, compilation mode, baseline profile digest and boot state → paired startup and preparation measurements.

**Worked example** · A cold uncompiled sample and a warm profiled sample have two changing dimensions. Exclude the pair.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"control": ["cold", "uncompiled"], "candidate": ["warm", "profiled"]},
  "expect": {"eligible_pair": false, "mismatches": ["warmth", "compilation"]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/compile_states.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_compile_states.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Create two explicit benchmark profiles for clean and profile-guided execution. Verify artifact identity, effective compilation state and device class before each run. Reject debug or mixed-config comparisons.
4. [ ] Record profile preparation separately. Alternate matched runs, use the same data reset, and collect time to initial and full display plus one confirmed useful interaction.
5. [ ] Export raw pairs, failed attempts and observed compile state. Validate the parser with a paired synthetic trace before running a supported device benchmark.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A debug binary or mixed compile modes invalidate the comparison before a speed claim.
- [ ] **Failure case** · A missing profile or failed compilation must not be labeled profile-guided. Different builds with unknown differences invalidate the speed comparison.
- [ ] Save raw samples, units, denominators, exclusions and host conditions. Report missing measurements explicitly. A synthetic sample checks arithmetic only.
- [ ] **[Project independence](../README.md#project-independence)** · Use another fixture package and build ID. Qualify pairs from the supplied compile and launch states.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_agent_session_benchmark.py).

```sh
python3 -B -m unittest -v tests.test_compile_states
python3 -B -m unittest -v tests.test_agent_session_benchmark
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Android · Macrobenchmark](https://developer.android.com/topic/performance/benchmarking/macrobenchmark-metrics) — Initial and full display metrics.
- [Expo · update compatibility](https://docs.expo.dev/eas-update/runtime-versions/) — Native runtime and update matching.
