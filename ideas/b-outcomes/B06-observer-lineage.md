# B06 · Declare independent evidence sources

[All plans](../README.md) · Proof of the intended outcome · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Mark evidence with its producer and underlying data origin, so copies of one source cannot corroborate each other.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-23 |
| Evidence | [Tests](../../tests/test_experience_observer_lineage.py) |

**Required when implementing B06.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use disposable fixture data, a separate trusted observer and read-only checks after execution.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`
- [`scripts/experience/flight_recorder.py`](../../scripts/experience/flight_recorder.py) · `FlightRecorder`, `redact`
- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`

## Input and expected result

Observation IDs with producer, origin, revision and parent IDs → independent witness groups and unresolved provenance.

**Worked example** · Witnesses label and debugLog both reference cache7. They count as one root. A fresh storeReader adds a second.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"roots": {"label": "cache7", "debugLog": "cache7", "storeReader": "store"}},
  "expect": {"independent_roots": 2}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/observer_lineage.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_observer_lineage.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Create a test-author-owned registry of source families, including UI cache, service ledger and persisted database. Resolve producer references against approved IDs so the evaluator decides independence.
4. [x] Build a directed lineage graph. Reject cycles and unknown parents. Collapse shared ancestors, including logs and labels derived from one cache. Count distinct approved roots for the requested assertion.
5. [x] Include the grouped witness IDs and missing required origin in the verdict explanation. Ensure transport differences alone do not imply independence.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · A label and a log emitted from the same UI state count once. A fresh service read counts separately.
- [x] **Failure case** · Give a toast and a console log different IDs but one cache parent. Require a fresh database witness before declaring persistence.
- [x] **[Project independence](../README.md#project-independence)** · Replace all producer IDs and use a different dependency graph. Count independent roots using declared relationships.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_contracts.py).

```sh
python3 -B -m unittest -v tests.test_experience_observer_lineage
python3 -B -m unittest -v tests.test_experience_contracts
```

## Progress log

### 2026-12-23 · Offline fixtures · Unreleased

```sh
python3 -B -m unittest -v tests.test_experience_observer_lineage tests.test_experience_contracts
python3 -B -m scripts.experience observer-lineage examples/outcomes/observer-lineage-shared-cache.json
```

Implemented `scripts/experience/observer_lineage.py` and wired
`python3 -B -m scripts.experience observer-lineage`. Verified cycle and unknown-parent
rejection, unapproved producer quarantine (`unresolved_provenance`), shared-ancestor
collapsing across different transports (e.g., `toast` + `debug_log` on `cache7` count
as 1 root and fail when `persisted_db` is required), and custom multi-hop producer
graphs (`badge_probe`, `trace_tap`, `wal_scanner`). Offline fixtures only.

## References

- [AndroidWorld](https://arxiv.org/abs/2405.14573) — Parameterized tasks and programmatic rewards.
- [OpenTelemetry · traces](https://opentelemetry.io/docs/concepts/signals/traces/) — Spans, events and links.
