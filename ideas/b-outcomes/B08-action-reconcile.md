# B08 · Reconcile an uncertain action

[All plans](../README.md) · Proof of the intended outcome · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Use an existing operation ID to ask an authorized observer what happened without repeating the action.

| Tracking | Value |
| --- | --- |
| Status | Implemented |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | v0.4.0 |
| Date added | 2026-12-24 |
| Evidence | [tests/test_experience_action_reconcile.py](../../tests/test_experience_action_reconcile.py) |

**Required when implementing B08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use disposable fixture data, a separate trusted observer and read-only checks after execution.

This extends [I44](../../docs/superpowers/plans/2026-12-21-ashnazg/controls.md#i44). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

**Related inputs** · [B04 · Count effects after a lost reply](B04-effect-count.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/android_control_probe.py`](../../scripts/android_control_probe.py) · `check_current`, `drop_response`
- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`
- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`

## Input and expected result

Unknown dispatch, existing operation ID and authorized read-only lookup → original uncertainty plus reconciled effect status.

**Worked example** · Lose the acknowledgment for op9, then observe one commit. Preserve dispatch=unknown, effect=once and mutationCalls=1.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"operation": "op9", "ack": "lost", "confirmed_commits": 1},
  "expect": {"dispatch": "unknown", "effect": "once", "mutation_calls": 1}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/action_reconcile.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_action_reconcile.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Persist the operation key before attempting the action. Accept reconciliation only when actor, app, case and operation match a trusted observer. Expose no write method on the observer interface.
4. [x] Perform a bounded lookup, reuse the effect-count classifier and append a new linked observation. Keep the original dispatch status immutable. Never convert a timeout alone into a failed write.
5. [x] Test a fake client that rejects any second mutation. Display confirmed once, duplicate, absent and unresolved outcomes with observation time and expiry.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · A lost reply and unavailable observer leave the outcome unknown. Recovering the observer resolves it with zero new taps.
- [x] **Failure case** · An unrelated successful operation or stale ledger cannot resolve this action. An unavailable observer must leave the dispatch uncertain with zero additional taps.
- [x] **[Project independence](../README.md#project-independence)** · Change operation keys and the event adapter. Reconcile the second case using only its receipts, with no extra dispatch.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_control_probe.py).

```sh
python3 -B -m unittest -v tests.test_experience_action_reconcile
python3 -B -m unittest -v tests.test_android_control_probe
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-24** — Implemented B08 pure in-memory action reconciliation in `scripts/experience/action_reconcile.py` (reusing `scripts.experience.effect_count.evaluate`, read-only `ReadOnlyObserver` protocol with only `lookup_operation`, safe `load_request`/`write_report_atomic`, strict schema and secret/token-prefix validation, immutable dispatch preservation, and linked observations), added `examples/outcomes/action-reconcile.json`, and verified fail-then-pass TDD via `tests/test_experience_action_reconcile.py`.
  - Commands verified:
    - `timeout 60s python3 -B -m unittest -v tests.test_experience_action_reconcile` (12 tests, OK)
    - `timeout 60s python3 -B -m unittest -v tests.test_android_control_probe` (4 tests, OK)
  - Untested path: live device/network observer execution (`live_execution: "not_performed"`).

## References

- [Temporal · activities](https://docs.temporal.io/activity-definition) — Retry semantics and idempotent side effects.
- [OpenTelemetry · propagation](https://opentelemetry.io/docs/concepts/context-propagation/) — Correlation across processes.
