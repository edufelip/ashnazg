# A07 · Typed client generated from the tool contract

[All plans](../README.md) · Installation and adoption · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Make Rust command changes produce a tested TypeScript client for app teams.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing A07.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start with the released binary, pinned source and two empty developer homes. Keep downloads explicit.

Read these existing files in order. Paths below are relative to the repository root.

- [`src/mcp.rs`](../../src/mcp.rs) · `AshnazgServer`, `ui_act`, `app_install`
- [`docs/api.md`](../../docs/api.md)
- [`rust-tests/contract.rs`](../../rust-tests/contract.rs)

## Input and expected result

Advertised MCP tool schemas plus supported protocol revision → generated TypeScript inputs, responses and a typed transport client.

**Worked example** · Type-check a testId-only tap. A single selector object containing both testId and text must fail compilation.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "advertised": ["ui_snapshot"],
    "invoke": "ui_act",
    "target": {"testId": "save"}
  },
  "expect": {"error": "unavailable", "transport_calls": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create a private TypeScript package under `tools/typed-client/`. Use `tools/typed-client/src/index.ts` for the entry point. Add TypeScript and Node types to development dependencies and check in the npm lockfile. Compile `src` and `test` with strict types, `rootDir` set to `.` and `outDir` to `dist`.
2. [ ] Use `node:test` and `node:assert/strict` in `tools/typed-client/test/typed_client.test.ts`. Add an injected transport stub for the worked example and record every request. Set the test script to `tsc && node --test dist/test/typed_client.test.js`. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Capture the schema from a test-only tool listing. Preserve discriminated selector unions and optional fields. Fail generation on unsupported shapes and write stable sorted declarations.
4. [ ] Wrap an injected MCP transport, validate tool availability before dispatch, propagate cancellation and preserve uncertain outcomes. Keep credentials and guest lifecycle out of generated code.
5. [ ] Compile a valid snapshot and tap plus @ts-expect-error cases for two selectors. Feed identical fixture responses through the generated client and an existing Rust contract test. Regeneration must be idempotent.
6. [ ] Rebuild from the lockfile and run against stubs with no credentials. Assert emitted data and the number of calls on success, rejection and cancellation.

## Verification

- [ ] **Acceptance** · Reject an invalid action at compile time and compare valid calls with CLI responses on the same fixture.
- [ ] **Failure case** · Remove ui_act from the advertised tools. The client must refuse it locally, without sending or retrying a request.
- [ ] **[Project independence](../README.md#project-independence)** · Generate from a second tool listing with different optional fields. No package name, selector or tenant may be built into the client.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run after creating the package, scripts and lockfile. Use a Node version supported by the chosen host.

```sh
cd tools/typed-client
npm ci
npm test
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [Callstack · agent-device](https://github.com/callstack/agent-device) — Multi-platform commands, typed client, remote sessions and replay.
- [Mobile Next · mobile-mcp](https://github.com/mobile-next/mobile-mcp) — Mobile control through MCP.
