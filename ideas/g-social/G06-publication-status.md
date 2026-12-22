# G06 · Separate uploaded, processed and visible

[All plans](../README.md) · Persistent apps and social workflows · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Reconcile authorized provider receipts and visibility separately. Never resubmit an ambiguous upload based on a timeout.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing G06.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Default to offline previews and synthetic accounts. Treat actual provider eligibility, account consent and each external write as separate decisions.

**Related inputs** · [G01 · Show a provider capability matrix](G01-provider-matrix.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/http_replay.py`](../../scripts/experience/http_replay.py) · `ReplayTransport`, `derive_seed`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`
- [`scripts/experience/handoff.py`](../../scripts/experience/handoff.py) · `request_handoff`, `resume_once`

## Input and expected result

Approved provider receipt, remote item ID, account, processing and visibility observations → independent status fields and next safe action.

**Worked example** · A remote item may be processed and private simultaneously. Display both facts and zero additional uploads.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"processing": "complete", "visibility": "private"},
  "expect": {"processed": true, "public": false, "new_uploads": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/publication_status.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_publication_status.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Define a table mapping known provider states to received, processing, ready, failed and unknown. Model visibility separately. Keep unsupported and private states explicit.
4. [ ] Reconcile only through approved read-only status sources keyed by provider, account and item. Cap requests and elapsed time. Stop on ambiguous IDs, revoked scope or missing read permission.
5. [ ] Use recorded synthetic sequences for accepted then private, processing then public, failed and lost response. Show the last observed state and timestamp without scheduling a second upload.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Simulate a private processed item and an unknown outcome. Neither counts as public or triggers a second write.
- [ ] **Failure case** · A private processed item never becomes public merely because processing succeeded. A timed-out upload yields no retry or new external write.
- [ ] Verify that the test created no real draft, message, upload or post. Keep account credentials out of fixtures and evidence.
- [ ] **[Project independence](../README.md#project-independence)** · Feed a second provider’s synthetic status vocabulary through its adapter. Keep processing and visibility separate.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_contracts.py).

```sh
python3 -B -m unittest -v tests.test_experience_publication_status
python3 -B -m unittest -v tests.test_experience_contracts
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Meta · Instagram API collection](https://www.postman.com/meta/instagram/documentation/6yqw8pt/instagram-api) — Professional accounts, publishing, media and access modes.
- [Google · YouTube videos.insert](https://developers.google.com/youtube/data/reference/rest/v3/videos/insert) — Upload and visibility constraints.
- [Temporal · activities](https://docs.temporal.io/activity-definition) — Retry semantics and idempotent side effects.
