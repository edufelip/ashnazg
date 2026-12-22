# L08 · Transfer a live session safely

[All plans](../README.md) · CLI, desktop, browser and IDE · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Offer a timed operator takeover with a visible freeze, reason and explicit return. Invalidate queued agent actions on transfer.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing L08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use a shared read model with no device authority. Add live input through the session owner only after review.

This extends [I50](../../docs/superpowers/plans/2026-12-21-ashnazg/experience.md#i50). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

**Related inputs** · [F01 · Give tools an explicit action scope](../f-agents/F01-action-scope.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`src/session.rs`](../../src/session.rs) · `LeaseAuthority`, `begin_operation`, `assert_current`
- [`src/mcp.rs`](../../src/mcp.rs) · `AshnazgServer`, `ui_act`, `app_install`
- [`scripts/experience/handoff.py`](../../scripts/experience/handoff.py) · `request_handoff`, `resume_once`

## Input and expected result

Session ID, current owner, lease generation and expiring handoff revision → frozen, human-owned, awaiting return or agent-owned state.

**Worked example** · Agent owns epoch 9. Human acquires 10. A tap queued in 9 and an acknowledgment from 9 must both be refused.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "previous_owner": "agent",
    "current_owner": "human",
    "current_epoch": 10,
    "tap_epoch": 9,
    "ack_epoch": 9
  },
  "expect": {"tap_accepted": false, "ack_accepted": false}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Put the typed decision and result in `src/live_takeover.rs`. Expose the module from `src/lib.rs`. Keep CLI parsing and transport-specific I/O in the existing callers.
2. [ ] Add `rust-tests/live_takeover.rs` and register `[[test]]` with `name = "live_takeover"` and `path = "rust-tests/live_takeover.rs"` in `Cargo.toml`. Start with the worked example and a separate rejection test using local fakes. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Add an atomic controller transition under the lease lock. Freeze new input, settle or record the one in-flight operation, invalidate queued commands and communicate the freeze to observers.
4. [ ] Consume the one-time handoff acknowledgment only for the exact owner and revision. Assign a new input generation to the operator. Require explicit return and a fresh snapshot before re-enabling the agent.
5. [ ] Use a barrier-controlled fake transport to race an old tap with takeover and disconnect the human mid-session. Verify event ordering, expiry and that no sibling lease changes.
6. [ ] Check the public entry point as well as the library decision. For an unavailable or denied path, verify that the backend call count is zero.

## Verification

- [ ] **Acceptance** · Race a stale automated tap with a human takeover. Only the active owner can produce input.
- [ ] **Failure case** · A late acknowledgment or expired human session must remain fenced. An operation whose result was lost during takeover cannot be replayed.
- [ ] **[Project independence](../README.md#project-independence)** · Replace all owner and session IDs and repeat the handoff. Reject stale inputs under either owner.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after registering the integration target. The existing contract suite checks compatibility.

```sh
cargo fmt --check
cargo test --locked --test live_takeover
cargo test --locked --test contract
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Limrun · embedded devices](https://docs.limrun.com/platform/embed-simulator) — Reusable live device interface.
- [MCP · security guidance](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices) — Audience checks and consent boundaries.
