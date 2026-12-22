# L02 · Open mobile results in VS Code

[All plans](../README.md) · CLI, desktop, browser and IDE · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Use the Testing API to navigate from a case to evidence and source, with explicit local reruns.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | M · 4–10 days |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing L02.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Use a shared read model with no device authority. Add live input through the session owner only after review.

**Related inputs** · [L01 · Explain a run in the terminal](L01-explain-run.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`scripts/experience/divergence.py`](../../scripts/experience/divergence.py) · `build_report`, `render_html`
- [`scripts/suite_junit.py`](../../scripts/suite_junit.py) · `project`
- [`scripts/suite_evidence.py`](../../scripts/suite_evidence.py) · `verify`, `classify`, `belongs`

## Input and expected result

Selected workspace, verified local result and test identity → VS Code test tree, failure location and offline report command.

**Worked example** · Worktrees A and B both have case login. Selecting A must not display B’s screenshot or schedule B’s rerun.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"cases": [["A", "login"], ["B", "login"]], "selected": ["A", "login"]},
  "expect": {"visible_workspace": "A", "reruns": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Create a private TypeScript package under `tools/vscode-results/`. Use `tools/vscode-results/src/index.ts` for the entry point. Add TypeScript and Node types to development dependencies and check in the npm lockfile. Compile `src` and `test` with strict types, `rootDir` set to `.` and `outDir` to `dist`.
2. [ ] Use `node:test` and `node:assert/strict` in `tools/vscode-results/test/vscode_results.test.ts`. Add an injected transport stub for the worked example and record every request. Set the test script to `tsc && node --test dist/test/vscode_results.test.js`. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Create a minimal extension using the VS Code Testing API. Index case IDs by workspace, manifest and replica. Map failed and incomplete statuses distinctly. Resolve source paths only inside a trusted workspace.
4. [ ] Read the shared explanation result. Link each test to its step and local report. Permit reruns only via an explicit action on a validated profile. Never execute text obtained from an artifact.
5. [ ] Open two fixture workspaces with identical case names. Confirm Test Explorer shows isolated results and offline navigation causes no process start. Exercise cancellation of an owned run.
6. [ ] Rebuild from the lockfile and run against stubs with no credentials. Assert emitted data and the number of calls on success, rejection and cancellation.

## Verification

- [ ] **Acceptance** · Select a failed case in Test Explorer and open its report offline without opening another device.
- [ ] **Failure case** · An untrusted workspace or escaping source path must disable launch and navigation. A stale completion cannot update a newer run.
- [ ] **[Project independence](../README.md#project-independence)** · Move the same case to an unrelated project root. Resolve navigation only against that workspace’s report and trust rules.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run after creating the package, scripts and lockfile. Use a Node version supported by the chosen host.

```sh
cd tools/vscode-results
npm ci
npm test
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [VS Code · Testing API](https://code.visualstudio.com/api/extension-guides/testing) — Test discovery and results in the editor.
- [Playwright · trace viewer](https://playwright.dev/docs/trace-viewer) — Action timeline with UI state and network context.
