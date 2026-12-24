# A06 · Small public demo with a known bug

[All plans](../README.md) · Installation and adoption · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Ship a toy app whose UI says Saved without recording a change. Let a new user catch it immediately.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | S · 1–3 days |
| Version added | v0.4.0 |
| Date added | 2026-12-22 |
| Evidence | [Tests](../../tests/test_experience_save_demo.py) |

**Required when implementing A06.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start with the released binary, pinned source and two empty developer homes. Keep downloads explicit.

**Related inputs** · [B01 · Require a durable result](../b-outcomes/B01-durable-result.md) · [B02 · Declare forbidden changes](../b-outcomes/B02-forbidden-changes.md) · [L01 · Explain a run in the terminal](../l-interfaces/L01-explain-run.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_simulated_services.py`](../../scripts/android_simulated_services.py) · `service_receipt`, `validate_service_requests`
- [`scripts/experience/replay.py`](../../scripts/experience/replay.py) · `load_runner_artifact`, `replay_runner_artifact`
- [`scripts/experience/http_replay.py`](../../scripts/experience/http_replay.py) · `ReplayTransport`, `derive_seed`

## Input and expected result

Synthetic record 17, actor A and a switch for persist, discard or unavailable → three reviewable demonstration results.

**Worked example** · Three fixture modes persist, discard and unavailable must produce passed, failed and inconclusive respectively.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"modes": ["persist", "discard", "unavailable"]},
  "expect": {"outcomes": ["passed", "failed", "inconclusive"]}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/save_demo.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_save_demo.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Create an empty records collection and an unrelated actor’s record in a temporary fixture. Have the fake UI display Saved and return 200 in every mode. Commit only in persist mode. For unavailable mode, disable the independent observer.
4. [x] Close the writer and reopen the fixture with an independent reader. Call the outcome and forbidden-change checks. Feed their records to the terminal explanation. Mark the simulation explicitly.
5. [ ] Document one offline demo invocation per mode. Verify healthy, failed and inconclusive results in that order. Have a new operator repeat the example on a clean prepared checkout.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · A user unfamiliar with the repo can show both a true pass and a false success in ten minutes on a prepared host.
- [x] **Failure case** · When the fixture reader is disabled, neither a toast nor repeated HTTP successes may turn the outcome green.
- [x] **[Project independence](../README.md#project-independence)** · Repeat the demo with an unrelated record type and a string key. Both fixtures must show the same three verdicts.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_simulated_services.py).

```sh
python3 -B -m unittest -v tests.test_experience_save_demo
python3 -B -m unittest -v tests.test_android_simulated_services
```

## Progress log

### 2026-12-22 · Offline fixtures · Unreleased

```sh
python3 -B -m unittest -v tests.test_experience_save_demo tests.test_android_simulated_services
python3 -B -m scripts.experience save-demo --mode persist --sqlite --text
python3 -B -m scripts.experience save-demo --mode discard --sqlite --text
python3 -B -m scripts.experience save-demo --mode unavailable --sqlite --text
```

Implemented `scripts/experience/save_demo.py` (in-memory `evaluate` plus temporary
SQLite close-and-reopen-`mode=ro` adapter) and wired `python3 -B -m scripts.experience save-demo`.
Verified `persist` -> `passed` (exit 0), `discard` -> `failed` (`first_discrepancy: persistence.count`,
exit 1 despite `Saved` toast and simulated HTTP 200), and `unavailable` -> `inconclusive` (exit 1
even after 5 simulated HTTP 200 responses). Confirmed identical verdicts for an unrelated
`invoices` record type with string key `inv-2026-09` and zero network or subprocess calls.
Simulated offline only; an external new-operator walkthrough has not yet been recorded.

### 2026-12-24 · Release review · v0.4.0

Reopened step 5 and the acceptance check. Nobody new to the repository has repeated the demo. Next: record one timed walkthrough on a prepared host.

## References

- [Maestro · output](https://docs.maestro.dev/maestro-flows/workspace-management/test-reports-and-artifacts) — Reports, screenshots and recordings.
- [Callstack · agent-device](https://github.com/callstack/agent-device) — Multi-platform commands, typed client, remote sessions and replay.
