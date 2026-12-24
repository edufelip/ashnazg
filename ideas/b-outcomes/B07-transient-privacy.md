# B07 · Check transient privacy violations

[All plans](../README.md) · Proof of the intended outcome · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Check invariants throughout a journey, including between screens and at completion.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | v0.4.0 |
| Date added | 2026-12-24 |
| Evidence | [tests/test_experience_transient_privacy.py](../../tests/test_experience_transient_privacy.py) |

**Required when implementing B07.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use disposable fixture data, a separate trusted observer and read-only checks after execution.

**Related inputs** · [B02 · Declare forbidden changes](B02-forbidden-changes.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`
- [`scripts/experience/viewer_pacing.py`](../../scripts/experience/viewer_pacing.py) · `FramePacer`
- [`scripts/android_profiles.py`](../../scripts/android_profiles.py) · `observe`, `verify_retained`

## Input and expected result

Timestamped account transitions and sampled synthetic content markers → violation intervals plus uncovered gaps.

**Worked example** · Observe A at frame 1, switch at frame 2, stale A at frame 3 and B at frame 4. Flag frame 3.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"frames": ["A", "switch_to_B", "A", "B"], "first_frame": 1},
  "expect": {"violations": [3], "outcome": "failed"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/transient_privacy.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_transient_privacy.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Seed user-specific opaque marker IDs and a declared switch boundary. Collect only frame identity, visible marker IDs and timestamps from the controlled test renderer. Keep raw personal screens out.
4. [x] Scan every observed frame between logout and settled next profile. Fail on forbidden prior-owner content, retain the first offending frame ID and report dropped sampling intervals.
5. [ ] Exercise a synthetic sequence and a debug-build capture with an injected one-frame leak. State the sample rate and coverage so an unsampled transition cannot establish continuous safety.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · Switch synthetic accounts. One observed frame with the previous name fails even if the final profile is correct.
- [x] **Failure case** · The final screen belongs to B but an intermediate frame exposes A. Require failure. A missing middle segment must produce an explicit observation gap.
- [x] **[Project independence](../README.md#project-independence)** · Switch between unrelated synthetic aliases with different marker names. No app label may be needed to identify the leak.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_flight_recorder.py).

```sh
python3 -B -m unittest -v tests.test_experience_transient_privacy
python3 -B -m unittest -v tests.test_experience_flight_recorder
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-24** · Implemented offline transient privacy evaluator (`scripts/experience/transient_privacy.py`), worked-example fixture (`examples/outcomes/transient-privacy.json`), and unit suite (`tests/test_experience_transient_privacy.py`). Verified fail-then-pass TDD: initial run failed with `ImportError` before implementation; after implementation, `timeout 60s python3 -B -m unittest -v tests.test_experience_transient_privacy` passed (14 tests) and `timeout 60s python3 -B -m unittest -v tests.test_experience_flight_recorder` passed (14 tests). Covers compact worked example, timestamped synthetic and `debug_capture` sequences, observation gap detection with `inconclusive` verdict (`continuous_safety_proven: false`), sample rate and coverage reporting, project-independent opaque aliases/markers, secret/symlink/oversized input hardening, and determinism with no network or subprocess calls. Live device/renderer capture remains untested (`live_execution: "not_performed"`).

### 2026-12-24 · Release review · v0.4.0

Reopened step 5. The `debug_capture` test relabels a synthetic sequence. No debug build was recorded. Next: capture an injected one-frame leak from a debug build.

## References

- [Hypothesis · stateful testing](https://hypothesis.readthedocs.io/en/latest/stateful.html) — Sequences of rules and invariants.
- [WireMock · stateful behavior](https://wiremock.org/docs/stateful-behaviour/) — Scenario states and transitions.
