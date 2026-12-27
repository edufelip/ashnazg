# Verify an Android goal through MCP

Use this with an external Android guest and an attached session. The supervisor chooses an outcome before the agent acts. A fresh UI read, an independently reopened store and the API write ledger must all agree. A visible “Saved” message alone cannot pass.

1. Create a private directory for this trial. Keep it and its parents outside the acting agent's writable space. Run the observer and MCP server under a separate trusted account if the agent has shell access. The observer must collect actual evidence. The server cannot detect a dishonest observer or defend against a writer with the same permissions.
2. Start a session as in [the session guide](sessions.md). Prepare [goal.json](../examples/workflows/goal/goal.json) with the exact session ID and generation, a new unique run ID, an opaque actor, an unambiguous package-qualified resource ID and exact visible text. Set the full ordered inventories before and after the action and the ordered list of permitted effects. Include unchanged records to detect collateral writes. Use stable keys, revision numbers and opaque values such as digests.
3. Start the server with the usual external guest address and token. The contract is read once at startup.

```sh
ashnazg mcp --goal-dir "$TRIAL" \
  --lease-session-id "$SESSION_ID" --lease-generation "$GENERATION" \
  --lease-owner-id "$OWNER" --lease-proof-file "$PROOF"
```

4. After the action, quiesce writes. Have a trusted observer reopen the persisted data and publish [store.json](../examples/workflows/goal/store.json). Separately publish [api.json](../examples/workflows/goal/api.json) from a complete, per-trial API audit log. Record every write in the monitored scope, including retries and unexpected operations. Keep the same actor, session, generation and run IDs on both documents. Set each observed_ms to the actual observation time in Unix milliseconds. The checked-in files have expired timestamps. Never refresh them as a substitute for reading real state.
5. Call MCP tool `verify_goal` with `{"run_id":"trial-42"}` for the example run. The caller cannot supply the expectations or paths. `passed` requires all three checks to match. `failed` includes individual ui, persisted and effects booleans. Treat `inconclusive` or an MCP error as unverified. Recollect evidence before retrying a read. Never retry a write to resolve an unknown result.

The observer should finish both files by atomic rename before verification and leave them stable throughout the snapshot. Regular files only, at most 1 MiB each. Both observations must be at most 30 seconds old and cannot be in the future. The server reads each one on both sides of the snapshot. Missing, ambiguous or truncated evidence cannot pass. An attached action scope still applies. The server does not inspect unmonitored storage or remote services, and the default MCP tool set is unchanged.
