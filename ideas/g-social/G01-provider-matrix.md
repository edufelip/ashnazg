# G01 · Show a provider capability matrix

[All plans](../README.md) · Persistent apps and social workflows · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Explain whether preview, insights, publishing or a manual handoff is supported for the requested account type and integration.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | S · 1–3 days |
| Version added | Unreleased |
| Date added | 2026-12-23 |
| Evidence | [tests/test_experience_provider_matrix.py](../../tests/test_experience_provider_matrix.py) |

**Required when implementing G01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Default to offline previews and synthetic accounts. Treat actual provider eligibility, account consent and each external write as separate decisions.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`
- [`scripts/experience/handoff.py`](../../scripts/experience/handoff.py) · `request_handoff`, `resume_once`
- [`docs/sessions.md`](../../docs/sessions.md)

## Input and expected result

Provider, account class, intended use, requested operation, known scopes and dated policy snapshot → eligibility and missing conditions.

**Worked example** · For an internal-only uploader and TikTok Direct Post, expect unavailable. For a local crop preview expect available without credentials.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "profile": "internal_only",
    "operation": "tiktok_direct_post",
    "credentials": false,
    "policy_fixture": "internal_uploader_ineligible",
    "policy_current": true
  },
  "expect": {"available": false, "outbound_requests": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/experience/provider_matrix.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [x] In `tests/test_experience_provider_matrix.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Create a reviewed local rules table for preview, export, analytics and external actions. Include official URL, reviewed date, permitted audiences and eligibility requirements. Treat incomplete or expired rules as unknown.
4. [x] Evaluate provider restrictions before account permission and user approval. Return available locally, eligible for review, unavailable or unknown with specific reasons. Expose no remote write tool.
5. [x] Test Instagram professional and personal fixture accounts plus internal-only TikTok Direct Post. A user must be able to produce a local preview without any account connection.
6. [x] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [x] **Acceptance** · An internal-only TikTok Direct Post use case stays unavailable even with an operator confirmation.
- [x] **Failure case** · Grant every simulated scope and approval to an ineligible internal uploader. It must remain unavailable with a human export alternative.
- [x] Verify that the test created no real draft, message, upload or post. Keep account credentials out of fixtures and evidence.
- [x] **[Project independence](../README.md#project-independence)** · Load a synthetic provider with different scope and eligibility rules. Apply the same evaluation process without real accounts.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_contracts.py).

```sh
python3 -B -m unittest -v tests.test_experience_provider_matrix
python3 -B -m unittest -v tests.test_experience_contracts
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- 2026-12-23 · Implemented `scripts/experience/provider_matrix.py` (`evaluate`, `load_request`, `write_report_atomic`, `DEFAULT_RULES`), added `examples/social/provider-matrix.json`, and verified with `tests/test_experience_provider_matrix.py` and `tests/test_experience_contracts.py` (network and subprocess mocked to fail; repeatability checked across fresh temporary directories with unchanged input bytes). Untested: live provider API/OAuth eligibility checks and real account review flows remain not performed.

## References

- [Meta · Instagram API collection](https://www.postman.com/meta/instagram/documentation/6yqw8pt/instagram-api) — Professional accounts, publishing, media and access modes.
- [TikTok · content sharing guidelines](https://developers.tiktok.com/docs/en/content-sharing-guidelines) — Direct Post audience and creator control requirements.
- [TikTok · posting API](https://developers.tiktok.com/docs/en/content-posting-api-overview) — Direct posting versus creator-finished drafts.
