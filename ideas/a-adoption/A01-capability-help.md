# A01 · Show what this binary can do

[All plans](../README.md) · Installation and adoption · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Give every command a version-aware help entry showing released, source-only or experimental status and the last qualifying run.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Now |
| Effort | S · 1–3 days |
| Version added | Unreleased |
| Date added | 2026-12-22 |
| Evidence | [Tests](../../rust-tests/capability_help.rs) |

**Required when implementing A01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Start with the released binary, pinned source and two empty developer homes. Keep downloads explicit.

This extends [I27](../../docs/superpowers/plans/2026-12-21-ashnazg/android.md#i27). Read the [earlier audit](../../docs/evidence/2026-12-21-waves/audit.md) before changing existing behavior.

Read these existing files in order. Paths below are relative to the repository root.

- [`src/main.rs`](../../src/main.rs) · `Cli`, `CommandLine`
- [`src/build_identity.rs`](../../src/build_identity.rs) · `runtime_source_sha`
- [`src/android.rs`](../../src/android.rs) · `ExecutionGate::authorize`, `Registry::route`
- [`docs/releases.md`](../../docs/releases.md)

## Input and expected result

Binary identity, host platform, CLI command inventory and qualifying receipt references → command rows with availability, maturity, evidence and reason.

Use `clap::CommandFactory` on `Cli` in the binary. Pass plain command paths into the library so it does not depend on the private CLI enum. Test a row with `path`, `compiled`, `release`, `host`, `maturity`, `evidence_ref` and `reason`. For the same command, remove the host match and assert only qualification changes.

**Worked example** · Use a synthetic v0.3.1 help capture that lists `mcp` and omits `test`. Expect `mcp` to be present and `test` to be unavailable for this input.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"release": "v0.3.1", "commands": ["mcp"], "query": "test"},
  "expect": {"available": false, "suggested_commands": []}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Put the typed decision and result in `src/capability_help.rs`. Expose the module from `src/lib.rs`. Keep CLI parsing and transport-specific I/O in the existing callers.
2. [x] Add `rust-tests/capability_help.rs` and register `[[test]]` with `name = "capability_help"` and `path = "rust-tests/capability_help.rs"` in `Cargo.toml`. Start with the worked example and a separate rejection test using local fakes. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Walk the Clap command tree from `CommandLine`. Join stable command paths to metadata. Keep compiled availability, release tag and successful host qualification as separate fields. Never infer availability from the Cargo version alone.
4. [x] Add a read-only `capabilities --json` path before backend selection and reuse its formatter in long help. Join `runtime_source_sha` only with matching manifest and host. Leave absent evidence unknown.
5. [x] Exercise a pinned v0.3.1 help transcript and the new source binary with empty homes. Compare the emitted inventory to actual `--help` output. No sockets, downloads or guest startup.
6. [x] Check the public entry point as well as the library decision. For an unavailable or denied path, verify that the backend call count is zero.

## Verification

- [x] **Acceptance** · On one host compare a documented v0.3.1 command with a source-only feature. Unavailable commands must never be suggested as runnable.
- [x] **Failure case** · A source-only test command absent from the release transcript must never appear runnable there. A receipt from another OS cannot qualify it.
- [x] **[Project independence](../README.md#project-independence)** · Run capability discovery from an empty directory and from two unrelated fixture roots. For the same binary, host and receipts the command inventory must agree.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after registering the integration target. The existing contract suite checks compatibility.

```sh
cargo fmt --check
cargo test --locked --test capability_help
cargo test --locked --test contract
```

## Progress log

### 2026-12-22 · Source binary and pinned transcript · Unreleased

```sh
cargo fmt --check
cargo clippy --all-targets --locked -- -D warnings
cargo test --locked --test capability_help
cargo test --locked --test contract
```

Implemented `src/capability_help.rs` and wired `ashnazg capabilities [--json] [--query CMD] [--manifest PATH] [--receipts PATH]`
before Tokio runtime or backend selection, reusing `format_long_help` in `ashnazg --help`.
Verified compiled availability, release identity, host support, and host/source-SHA/manifest-bound
qualification as separate fields; confirmed removing host match changes only qualification;
verified a pinned v0.3.1 help transcript marks `test` unavailable with `suggested_commands: []`
and zero backend calls; confirmed identical `capabilities --json` output matching `--help` across
an empty directory and two unrelated fixture roots with clean empty `HOME` directories.
No packaged release binary or macOS host was exercised locally.

## References

- [Callstack · agent-device](https://github.com/callstack/agent-device) — Multi-platform commands, typed client, remote sessions and replay.
- [GitHub · workflow artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts) — Build provenance and artifact attestations.
