# B04 · Count effects after a lost reply

[All plans](../README.md) · Proof of the intended outcome · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Observe committed fixture events when the UI loses a response. Distinguish none, one, duplicate and unknown.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | S · 1–3 days |
| Version added | Unreleased |
| Date added | 2026-12-23 |
| Evidence | [Tests](../../tests/test_experience_effect_count.py) |

**Required when implementing B04.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use disposable fixture data, a separate trusted observer and read-only checks after execution.

**Related inputs** · [B01 · Require a durable result](B01-durable-result.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/http_replay.py`](../../scripts/experience/http_replay.py) · `ReplayTransport`, `derive_seed`
- [`scripts/android_simulated_services.py`](../../scripts/android_simulated_services.py) · `service_receipt`, `validate_service_requests`
- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`

## Input and expected result

Operation key, accepted attempts, committed events and ledger completeness → zero, once, duplicate or unknown.

**Worked example** · Events commit1, commit1, commit2 for operation op9 yield two distinct effects even if only one database row remains.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"operation": "op9", "events": ["commit1", "commit1", "commit2"], "rows": 1},
  "expect": {"distinct_effects": 2, "outcome": "failed"}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/effect_count.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_effect_count.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Add an append-only synthetic service event log keyed by operation and unique commit ID. Record the commit before the response path. Distinguish replayed event delivery from a second real commit.
4. [x] Drop the response after a successful commit. Count distinct committed events for the exact actor and operation through an independent reader. Require a complete observation window before claiming zero.
5. [x] Run healthy, lost acknowledgment, duplicated commit and unavailable observer variants. Show count and final row side by side in the outcome report.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · Drop the first reply after commit. Two distinct commits fail despite one visible record.
- [x] **Failure case** · Two commits that upsert the same row must still fail. Duplicate delivery of the same commit event must count once.
- [x] **[Project independence](../README.md#project-independence)** · Replay a different event schema through a second adapter. Two deliveries of one commit still count once, and two distinct commits count twice.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_android_simulated_services.py).

```sh
python3 -B -m unittest -v tests.test_experience_effect_count
python3 -B -m unittest -v tests.test_android_simulated_services
```

## Progress log

### 2026-12-23 · Offline fixtures · Unreleased

```sh
python3 -B -m unittest -v tests.test_experience_effect_count tests.test_android_simulated_services
python3 -B -m scripts.experience effect-count examples/outcomes/effect-count-duplicate.json
```

Implemented `scripts/experience/effect_count.py` (`evaluate`, `normalize_events`,
`append_event`, `read_event_log`) and wired `python3 -B -m scripts.experience effect-count`.
Verified `["commit1", "commit1", "commit2"]` with `rows: 1` fails as `duplicate`
(`distinct_effects: 2`, `replayed_deliveries: 1`), while replayed single-commit
deliveries count once (`once`, `passed`). Verified incomplete windows and
unavailable observers remain `unknown`/`inconclusive`, and confirmed a second
custom ledger schema (`tx_uuid`/`command`/`principal`/`applied`) produces the
same classifications. Offline fixtures only; no live service was called.

## References

- [Temporal · activities](https://docs.temporal.io/activity-definition) — Retry semantics and idempotent side effects.
- [Shopify · Toxiproxy](https://github.com/shopify/toxiproxy) — Controlled network degradation.
