# B01 · Require a durable result

[All plans](../README.md) · Proof of the intended outcome · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Pair a visible success with an independent read of the changed fixture record after reopening the app.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Now |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing B01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use disposable fixture data, a separate trusted observer and read-only checks after execution.

This extends [I57](../../docs/superpowers/plans/2026-12-21-ashnazg/evidence.md#i57), [I38](../../docs/superpowers/plans/2026-12-21-ashnazg/android.md#i38). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`
- [`scripts/android_simulated_services.py`](../../scripts/android_simulated_services.py) · `service_receipt`, `validate_service_requests`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`

## Input and expected result

Case identity, expected actor A, shop 17, desired count 1, UI assertion and independent post-reopen observation → separate runner and persistence verdicts.

Create `saved(actor TEXT, shop INTEGER, revision INTEGER, PRIMARY KEY(actor, shop))` in a temporary file. Freeze `actor=A`, `shop=17`, `revision=2` before dispatch. Close the writer and reopen with `mode=ro`. Read the observer’s revision watermark independently so a fresh empty result can be distinguished from stale data.

**Worked example** · User A saves shop 17. A fresh read of (A,17) at revision 2 returns one row for pass, zero for fail, no response for inconclusive.

Use this synthetic test case in step 2. Set up `given` on a clean fixture and assert each field in `expect`. Adapt these example keys to the implementation’s types. Keep the expected values independent of the code under test.

```json
{
  "given": {
    "actor": "A",
    "shop": 17,
    "revision": 2,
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

1. [ ] Create `scripts/experience/durable_result.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_durable_result.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Build a tiny temporary SQLite fixture. Have the writer return success in both commit and discard modes. Read from a new read-only connection after closing the writer. Pin the record key, account and operation revision.
4. [ ] Compare the observed revision and count to the frozen expectation. Return failed for a contradictory fresh read and inconclusive for a missing, stale or same-cache observation. Never repeat the app action.
5. [ ] Attach the result to a separate outcome document keyed by suite assignment. Keep the original suite receipt immutable. Demonstrate the check after a genuine app reopen on an approved test build before claiming live coverage.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Make a mock return 200 and drop the write. The verifier must catch the dropped write despite the success toast.
- [ ] **Failure case** · A Saved label, HTTP 200 and zero matching rows must fail. A row for user B must not satisfy user A. A missing reader must remain inconclusive.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_suite_evidence.py).

```sh
python3 -B -m unittest -v tests.test_experience_durable_result
python3 -B -m unittest -v tests.test_suite_evidence
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [AndroidWorld](https://arxiv.org/abs/2405.14573) — Parameterized tasks and programmatic rewards.
- [WireMock · stateful behavior](https://wiremock.org/docs/stateful-behaviour/) — Scenario states and transitions.
