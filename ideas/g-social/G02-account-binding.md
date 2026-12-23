# G02 · Isolate workspaces by provider account

[All plans](../README.md) · Persistent apps and social workflows · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Bind each attended workspace to an immutable expected provider account ID and distinct local profile. Never infer identity from the avatar.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Next |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-23 |
| Evidence | [tests/test_account_binding.py](../../tests/test_account_binding.py) |

**Required when implementing G02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Default to offline previews and synthetic accounts. Treat actual provider eligibility, account consent and each external write as separate decisions.

**Related inputs** · [F01 · Give tools an explicit action scope](../f-agents/F01-action-scope.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/session_data.py`](../../scripts/session_data.py) · `SessionData`
- [`scripts/session_isolation.py`](../../scripts/session_isolation.py) · `workload`, `generate`
- [`scripts/experience/handoff.py`](../../scripts/experience/handoff.py) · `request_handoff`, `resume_once`

## Input and expected result

Expected provider account ID, workspace, owner and authenticated identity observation → bound, mismatched or locked session.

**Worked example** · Bind workspace north to alias A and south to B. Feed B as the current identity in A’s workspace. Expect locked before compose.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"workspace": "north", "expected_alias": "A", "observed_alias": "B"},
  "expect": {"locked": true, "compose_opened": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Create `scripts/account_binding.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [x] In `tests/test_account_binding.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Give each configured workspace a separate private storage root, session namespace and operator-supplied credential reference. Persist only opaque local aliases in reports. Never copy a signed-in profile into a pool.
4. [x] Read account identity from an approved provider integration or a controlled double before composition and again before a sensitive action. A display name, avatar or cached screen is insufficient.
5. [x] Create two synthetic accounts on an in-memory provider with the same display name. Swap identity responses and confirm both handles lock. Rebind only after fresh owner confirmation.
6. [x] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [x] **Acceptance** · Swap two fixture profiles with matching display names. Block the wrong account before composing anything.
- [x] **Failure case** · A missing identity or profile directory alias must halt input. A previous confirmation cannot unlock a different account.
- [x] Verify that the test created no real draft, message, upload or post. Keep account credentials out of fixtures and evidence.
- [x] **[Project independence](../README.md#project-independence)** · Add a third workspace and change every provider alias. Lock only mismatched workspaces. Never rely on a fixed pair of accounts.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_session_data.py).

```sh
python3 -B -m unittest -v tests.test_account_binding
python3 -B -m unittest -v tests.test_session_data
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-23** · Implemented offline account binding in [`scripts/account_binding.py`](../../scripts/account_binding.py) with `AccountBindingAdapter`, `InMemoryAccountBindingAdapter`, two-phase identity checks (`pre_compose` and `pre_sensitive_action`), strict `schema: 1` validation, secret/token-prefix rejection, cross-workspace storage/namespace isolation, fresh unique owner rebind confirmation, sentinel-safe `finally:` cleanup, and bounded symlink/ancestor-safe CLI loading. Added worked example [`examples/social/account-binding.json`](../../examples/social/account-binding.json) and TDD test suite [`tests/test_account_binding.py`](../../tests/test_account_binding.py). Verified offline with `python3 -B -m unittest -v tests.test_account_binding tests.test_session_data`. Live provider session binding remains untested.

## References

- [Meta · Instagram API collection](https://www.postman.com/meta/instagram/documentation/6yqw8pt/instagram-api) — Professional accounts, publishing, media and access modes.
- [MCP · security guidance](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices) — Audience checks and consent boundaries.
