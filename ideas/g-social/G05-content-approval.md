# G05 · Bind approval to the exact proposed content

[All plans](../README.md) · Persistent apps and social workflows · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Show the permitted provider action, account, media digest, copy, audience and disclosure in a single-use approval view.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing G05.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Default to offline previews and synthetic accounts. Treat actual provider eligibility, account consent and each external write as separate decisions.

This extends [I50](../../docs/superpowers/plans/2026-12-21-ashnazg/experience.md#i50). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

**Related inputs** · [G01 · Show a provider capability matrix](G01-provider-matrix.md) · [G02 · Isolate workspaces by provider account](G02-account-binding.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/handoff.py`](../../scripts/experience/handoff.py) · `request_handoff`, `resume_once`
- [`scripts/experience/contracts.py`](../../scripts/experience/contracts.py) · `validate_record`, `write_json_atomic`
- [`scripts/experience/checkpoints.py`](../../scripts/experience/checkpoints.py) · `digest_manifest`, `branch_from_seed`

## Input and expected result

Account binding, eligible operation, ordered media digests, exact copy, audience, disclosures and expiry → single-use review decision.

**Worked example** · Approve [m1,m2] for account A with audience private. A change to public requires a different approval.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "approved": {"alias": "A", "media": ["m1", "m2"], "audience": "private"},
    "new_audience": "public"
  },
  "expect": {"approval_valid": false, "sink_calls": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/experience/content_approval.py` with `evaluate(request)`. Parse inputs at the boundary and return the result to the caller. Keep filesystem access in a separate loader or writer so the decision can be tested in memory.
2. [ ] In `tests/test_experience_content_approval.py` add a `unittest.TestCase`. Turn the worked example into a test of `evaluate`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Construct a deterministic payload that preserves exact copy and media order. Show every meaningful field to the operator and calculate its digest locally. Exclude credentials and private paths.
4. [ ] Bind a one-time acknowledgment to the payload digest, workspace and session generation. Under the existing handoff lock recheck eligibility, identity, expiry and the current digest before consumption.
5. [ ] Use an inert fake action sink. Verify one authorized payload reaches it once. Keep publishing and account writes outside this feature. Retain only decision and digest metadata.
6. [ ] Run the fixture twice from fresh temporary directories. Assert identical decisions and unchanged input bytes. Fail the test if the evaluator opens a network connection or starts a device.

## Verification

- [ ] **Acceptance** · Changing any field invalidates approval. A disallowed action is never offered.
- [ ] **Failure case** · Modify a character, reorder media, change audience or consume twice. Each invalid attempt must cause zero additional sink calls.
- [ ] Verify that the test created no real draft, message, upload or post. Keep account credentials out of fixtures and evidence.
- [ ] **[Project independence](../README.md#project-independence)** · Switch only the workspace and provider identity. An existing approval must stop working even when the content is identical.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_handoff.py).

```sh
python3 -B -m unittest -v tests.test_experience_content_approval
python3 -B -m unittest -v tests.test_experience_handoff
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [TikTok · content sharing guidelines](https://developers.tiktok.com/docs/en/content-sharing-guidelines) — Direct Post audience and creator control requirements.
- [Meta · Instagram API collection](https://www.postman.com/meta/instagram/documentation/6yqw8pt/instagram-api) — Professional accounts, publishing, media and access modes.
