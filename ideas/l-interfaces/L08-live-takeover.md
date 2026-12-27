# L08 · Transfer a live session safely

[All plans](../README.md) · CLI, desktop, browser and IDE · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Offer a timed operator takeover with a visible freeze, reason and explicit return. Invalidate queued agent actions on transfer.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | Unreleased |
| Date added | 2026-12-26 |
| Evidence | [console tests](../../tests/test_workflow_console.py), [console guide](../../docs/workflow-console.md) |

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

1. [x] Put the typed takeover decision and result in the stdlib console controller. Keep CLI parsing, HTTP transport and operational I/O at the existing caller/adapter boundary.
2. [x] Add `tests/test_workflow_console.py` with the worked example, negative handoff tests and local fake adapters. The fixture suite does not claim real device qualification.
3. [x] Add an atomic controller transition under the lease lock. Freeze agent input, serialize the one in-flight operation, invalidate queued commands and expose the freeze to observers.
4. [x] Consume return only for the exact active human and epoch. Assign a new epoch, require explicit return and a fresh snapshot before re-enabling the agent.
5. [x] Use a barrier-controlled fake adapter to race an old tap with takeover and cover expiry, disconnect and stale return acknowledgements.
6. [x] Check the CLI and authenticated loopback entry points. Denied and stale paths return before the adapter backend call.

## Verification

- [x] **Acceptance** · Race a stale automated tap with a human takeover. Only the active owner and epoch can produce input.
- [x] **Failure case** · A late acknowledgement or expired human session remains fenced; a lost operation is removed and cannot be replayed.
- [ ] **[Project independence](../README.md#project-independence)** · Repeat the handoff with a second live project/session identity.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after registering the integration target. The existing contract suite checks compatibility.

```sh
python3 -B -m unittest -v tests.test_workflow_console
python3 -B -m unittest -v tests.test_workflow_cli
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

- **2026-12-26** · Added timed human ownership, epoch invalidation, explicit return, fresh-snapshot gating and loopback bearer/origin controls in the console workflow. Real-device takeover remains untested.

## References

- [Limrun · embedded devices](https://docs.limrun.com/platform/embed-simulator) — Reusable live device interface.
- [MCP · security guidance](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices) — Audience checks and consent boundaries.
