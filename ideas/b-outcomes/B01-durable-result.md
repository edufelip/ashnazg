# B01 · Require a durable result

[All plans](../README.md) · Proof of the intended outcome · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Pair a visible success with an independent read of the changed fixture record after reopening the app.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Now |
| Effort | M · 4–10 days |
| Version added | v0.4.0 |
| Date added | 2026-12-22 |
| Evidence | [Tests](../../tests/test_experience_durable_result.py) · [Live check](../../scripts/android_notes.py) · [MCP goal](../../docs/workflow-goal.md) · [Transport](../../rust-tests/action_scope_transport.rs) |

**Required when implementing B01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use disposable fixture data, a separate trusted observer and read-only checks after execution.

This extends [I57](../../docs/superpowers/plans/2026-12-21-ashnazg/evidence.md#i57), [I38](../../docs/superpowers/plans/2026-12-21-ashnazg/android.md#i38). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`
- [`scripts/android_simulated_services.py`](../../scripts/android_simulated_services.py) · `service_receipt`, `validate_service_requests`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`

## Input and expected result

Case identity, opaque actor and resource keys, expected revision and count, UI assertion and independent post-reopen observation → separate runner and persistence verdicts.

Freeze `actor`, `resource_key`, `expected_revision` and `expected_count` before dispatch. The observer returns the bound keys, source identity, observed revision and count or an explicit unavailable result. Verify that the observer is independent of the UI cache. Keep storage and query details in the adapter. An independent revision watermark distinguishes a fresh empty read from stale data.

**Worked example** · Actor A saves record 17. A fresh read of (A,17) at revision 2 returns one row for pass, zero for fail, no response for inconclusive.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "actor": "A",
    "resource_key": 17,
    "expected_revision": 2,
    "expected_count": 1,
    "mode": "discard",
    "ui": "saved",
    "http": 200,
    "observer_revision": 2
  },
  "expect": {"runner": "passed", "matching_rows": 0, "outcome": "failed"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/durable_result.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_durable_result.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] In the test adapter create a temporary SQLite file with `records(actor TEXT, id INTEGER, revision INTEGER, PRIMARY KEY(actor, id))` and a separate revision watermark. Have the writer return success in both commit and discard modes. Advance the watermark when the fixture finishes processing, even on a discarded write. Close the writer and reopen with `mode=ro`. Pin the record key, account and operation revision.
4. [x] Compare the observed revision and count to the frozen expectation. Return failed for a contradictory fresh read and inconclusive for a missing, stale or same-cache observation. Never repeat the app action.
5. [x] Attach the result to a separate outcome document keyed by suite assignment. Keep the original suite receipt immutable.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.
7. [x] Demonstrate the check after reopening an Ashnazg fixture build before claiming live coverage.

## Verification

- [x] **Acceptance** · Make a mock return 200 and drop the write. The verifier must catch the dropped write despite the success toast.
- [x] **Failure case** · A Saved label, HTTP 200 and zero matching rows must fail. A row for user B must not satisfy user A. A missing reader must remain inconclusive.
- [x] **[Project independence](../README.md#project-independence)** · Compare the SQLite fixture with a fake service log using a string key. Change only the observer and case inputs. Both must distinguish committed, discarded and unobserved writes.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_evidence.py).

```sh
python3 -B -m unittest -v tests.test_experience_durable_result
python3 -B -m unittest -v tests.test_suite_evidence
```

## Progress log

### 2026-12-22 · Offline fixtures · Unreleased

```sh
python3 -B -m unittest -v tests.test_experience_durable_result tests.test_suite_evidence
```

The [outcome check](../../docs/experience.md#check-a-save-after-reopening) froze the
suite assignment before dispatch. With the same Saved label and simulated
HTTP 200, the reopened SQLite reader found one matching row after commit
and zero after discard. A row for B did not satisfy A. The string-key
service log gave the same decisions. Missing, cached and stale reads
remained inconclusive. The suite still verified after writing a separate
failed outcome. No live fixture app was reopened.

### 2026-12-24 · Live fixture · Unreleased

```sh
python3 -B -m scripts.android_notes --live --check durable_result
```

On an Android 15 (API 35) emulator the notes fixture saved a note, was
stopped, and was opened again. The host read a copy of its database after the
stop. The healthy save passed. With `discard-write` the screen still said
"Saved" and showed the text, and the reopened app showed none, so the check
failed. With `collateral-delete` the note persisted and the deletion of B's
note 17 was named. Without an observation the result was inconclusive.
Physical devices and other apps were not tested.

### 2026-12-24 · Review corrections · Unreleased

The live check above did not prove what it claimed. It counted any row for note
17 without comparing the text, and it read the reopened screen without judging
it, so an app that saved other text or lost the note on restart would have
passed. Now the stored text must match. The app is opened in a new process first,
that screen must show the text too, and only then is the database copied.

[Tests](../../tests/test_android_notes.py) run the real check against an
in-memory app that saves other text, forgets the note on restart or shows
nothing after it. All three fail. The live run was repeated on the same emulator
and gave the expected result in all four cases.

A second review found no false pass. On a slow phone the copy of the database might
never have settled, so one device command now reads it twice. The report also lists
the checks that did not run (`not_run`) and what adb said when a command failed. The
live run was repeated after that, with the same result.

A later review found that a phone that cannot run `pidof` looked like one where the app
had ended. The device must now say that it found no process. All five live checks were
run again on the emulator and gave the expected results.

### 2026-12-24 · Hosted evidence · Unreleased

The live run passed in hosted CI on the Android emulator and on ReDroid, both API 35.
The [saved reports](../../docs/evidence/live-outcomes-167db47/README.md) are from commit `167db47`.

## References

- [AndroidWorld](https://arxiv.org/abs/2405.14573) — Parameterized tasks and programmatic rewards.
- [WireMock · stateful behavior](https://wiremock.org/docs/stateful-behaviour/) — Scenario states and transitions.
