# L03 · Put an evidence viewer inside chat

[All plans](../README.md) · CLI, desktop, browser and IDE · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Offer an MCP App for trusted clients with a plain-text fallback, selected frame, assertion and uncertainty.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing L03.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use a shared read model with no device authority. Add live input through the session owner only after review.

**Related inputs** · [L01 · Explain a run in the terminal](L01-explain-run.md) · [C08 · Show who can see each artifact](../c-debugging/C08-export-preview.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`src/mcp.rs`](../../src/mcp.rs) · `AshnazgServer`, `ui_act`, `app_install`
- [`scripts/experience/divergence.py`](../../scripts/experience/divergence.py) · `build_report`, `render_html`
- [`docs/api.md`](../../docs/api.md)

## Input and expected result

Sanitized explanation, permitted frame references and client capabilities → sandboxed read-only card or equivalent text.

**Worked example** · Text-only and interactive clients receive a failed save.count. Clicking the frame never changes the fixture counter.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "failed": "save.count",
    "clients": ["text", "interactive"],
    "clicked_frame": true
  },
  "expect": {"displayed_steps": ["save.count", "save.count"], "mutations": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create a private TypeScript package under `tools/chat-evidence/`. Use `tools/chat-evidence/src/index.ts` for the entry point. Add TypeScript and Node types to development dependencies and check in the npm lockfile. Compile `src` and `test` with strict types, `rootDir` set to `.` and `outDir` to `dist`.
2. [ ] Use `node:test` and `node:assert/strict` in `tools/chat-evidence/test/chat_evidence.test.ts`. Add an injected transport stub for the worked example and record every request. Set the test script to `tsc && node --test dist/test/chat_evidence.test.js`. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Advertise a new opt-in report resource without changing existing tool names. Negotiate host UI capability and keep the explanation JSON as the sole result source.
4. [ ] Render requirement, permitted frame and reason with escaped local assets. Restrict the bridge to reading a preselected report. Deny arbitrary paths, network fetches, session creation and device input.
5. [ ] Test a capable client stub and a text-only client against the same fixture. Both must show the same verdict and missing evidence. Confirm zero action calls across all UI controls.
6. [ ] Rebuild from the lockfile and run against stubs with no credentials. Assert emitted data and the number of calls on success, rejection and cancellation.

## Verification

- [ ] **Acceptance** · An unsupported host gets the same verdict. Viewing a card cannot acquire a live session.
- [ ] **Failure case** · A spoofed action request or unsafe attachment URI must be rejected. An unavailable frame must leave the text verdict usable.
- [ ] **[Project independence](../README.md#project-independence)** · Replace the case IDs and artifact names. Both clients must display the new explanation without project-specific UI logic.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run after creating the package, scripts and lockfile. Use a Node version supported by the chosen host.

```sh
cd tools/chat-evidence
npm ci
npm test
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [MCP Apps](https://modelcontextprotocol.io/extensions/apps/overview) — Host-rendered interactive tool interfaces.
- [MCP · security guidance](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices) — Audience checks and consent boundaries.
