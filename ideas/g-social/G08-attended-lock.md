# G08 · Lock attended persistent sessions on risk

[All plans](../README.md) · Persistent apps and social workflows · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Suspend input on account switches, expiry, reauthentication or operator absence. Keep secrets outside traces.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing G08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Default to offline previews and synthetic accounts. Treat actual provider eligibility, account consent and each external write as separate decisions.

This extends [I14](../../docs/superpowers/plans/2026-12-21-ashnazg/pool.md#i14). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

**Related inputs** · [G02 · Isolate workspaces by provider account](G02-account-binding.md) · [F01 · Give tools an explicit action scope](../f-agents/F01-action-scope.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/handoff.py`](../../scripts/experience/handoff.py) · `request_handoff`, `resume_once`
- [`scripts/session_status.py`](../../scripts/session_status.py) · `normalize_status`
- [`src/session.rs`](../../src/session.rs) · `LeaseAuthority`, `begin_operation`, `assert_current`

## Input and expected result

Owner presence, account identity, expiry and authentication challenge events → locked, awaiting owner or active state.

**Worked example** · Queue input at generation 4, trigger a challenge, then reconnect. Reject the queued operation after ownership resumes at generation 5.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "queued_generation": 4,
    "events": ["challenge", "reconnect"],
    "resumed_generation": 5
  },
  "expect": {"stale_rejected": true, "executed": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create `scripts/attended_lock.py` with `run(request, adapter)`. Inject a recording fake for the first tests. Keep operating-system calls behind the adapter and make real execution explicit. Importing the module must do no work.
2. [ ] In `tests/test_attended_lock.py` add a `unittest.TestCase`. Turn the worked example into a test of `run`, then add a separate test for the failure case below. Use a fresh `TemporaryDirectory` for each file-backed test. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Add a monotonic attendance deadline and a scoped input fence. Transition immediately to locked on expiry, identity drift, screen lock, challenge or evidence loss. Invalidate pending commands.
4. [ ] Stop previews and redact queued observations when locked. Keep secret entry and reauthentication under operator control. Reauthorize only with fresh ownership, account check and new observation.
5. [ ] Inject a challenge while an agent action and a spectator frame are queued. Verify neither is delivered. After owner return prove a new action can be issued once.
6. [ ] Inject an adapter failure after setup. Assert the returned reason and exact calls. Use a cleanup block for resources acquired by this run and verify an unrelated sentinel survives. Keep any live result separate from the fake run.

## Verification

- [ ] **Acceptance** · A simulated login challenge locks input, clears the shared view and resumes only after fresh owner confirmation.
- [ ] **Failure case** · An old acknowledgment or reconnecting transport alone cannot restore input. No OTP, password or raw challenge screen may appear in the trace.
- [ ] Verify that the test created no real draft, message, upload or post. Keep account credentials out of fixtures and evidence.
- [ ] **[Project independence](../README.md#project-independence)** · Move the test to a different profile and session generation. No queued operation may cross workspace boundaries.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after adding the new test. The second command checks the existing [regression suite](../../tests/test_experience_handoff.py).

```sh
python3 -B -m unittest -v tests.test_attended_lock
python3 -B -m unittest -v tests.test_experience_handoff
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [MCP · security guidance](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices) — Audience checks and consent boundaries.
- [MobileWorld-Safety](https://arxiv.org/abs/2612.07271) — Safety and task fulfillment as distinct evaluation concerns.
