# M08 · Add a separately isolated runner for external builds

[All plans](../README.md) · Runtime architecture · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Reserve privileged shared-kernel runners for trusted apps only. Consider a dedicated disposable execution boundary if external builds become a requirement.

| Tracking | Value |
| --- | --- |
| Status | Proposed |
| Priority | Later |
| Effort | L · 3–6 weeks |
| Version added | — |
| Date added | — |
| Evidence | — |

**Required when implementing M08.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Require the same app, assertions and side effects on a reference backend. Gate experiments on licensing and trusted inputs.

**Related inputs** · [M01 · Qualify a backend per claim](M01-claim-registry.md)

Reuse these interfaces where present. If one is missing, use a labeled fixture for the unit test and leave the integration check open.

Read these existing files in order. Paths below are relative to the repository root.

- [`src/android.rs`](../../src/android.rs) · `ExecutionGate::authorize`, `Registry::route`
- [`src/route.rs`](../../src/route.rs) · `RunArgs`, `run`
- [`src/session.rs`](../../src/session.rs) · `LeaseAuthority`, `begin_operation`, `assert_current`

## Input and expected result

Artifact trust classification, approved isolation profile and operator policy → deny, trusted route or isolated route request.

**Worked example** · Input trust unknown and only privileged ReDroid available means denied with zero starts and zero files transferred.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {"trust": "unknown", "available": ["privileged_redroid"]},
  "expect": {"decision": "deny", "starts": 0, "transferred_files": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [ ] Put the typed decision and result in `src/isolated_external.rs`. Expose the module from `src/lib.rs`. Keep CLI parsing and transport-specific I/O in the existing callers.
2. [ ] Add `rust-tests/isolated_external.rs` and register `[[test]]` with `name = "isolated_external"` and `path = "rust-tests/isolated_external.rs"` in `Cargo.toml`. Start with the worked example and a separate rejection test using local fakes. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [ ] Model unknown and third-party inputs separately from authenticated project builds. Refuse untrusted work before host execution or privileged shared-kernel startup. Default to denied when trust cannot be established.
4. [ ] Define an optional reviewed disposable-worker interface with separate kernel, empty credentials, no host mounts and restricted egress. Implement a recording fake first. Keep the external route unavailable without reviewed infrastructure.
5. [ ] Exercise the admission and launch boundaries with synthetic descriptors and inert packages. Prove no credentials or local project data are inherited. Require an independent isolation assessment before real external jobs.
6. [ ] Check the public entry point as well as the library decision. For an unavailable or denied path, verify that the backend call count is zero.

## Verification

- [ ] **Acceptance** · An untrusted package submitted to a privileged host produces zero guest launches and an actionable refusal.
- [ ] **Failure case** · An unavailable isolated worker must never fall back to ReDroid or a host-native process. Zero local launcher calls are expected.
- [ ] **[Project independence](../README.md#project-independence)** · Change artifact names and package IDs while holding trust evidence constant. A familiar label must confer no execution privilege.
- [ ] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after registering the integration target. The existing contract suite checks compatibility.

```sh
cargo fmt --check
cargo test --locked --test isolated_external
cargo test --locked --test contract
```

## Progress log

Append dated entries here as work proceeds. Include the next unfinished step or the evidence that closes it.

## References

- [ReDroid](https://github.com/remote-android/redroid-doc) — Linux Android containers and GPU options.
- [AOSP · Cuttlefish](https://source.android.com/docs/devices/cuttlefish) — Local and remote virtual Android devices.
- [Docker · runtime privilege](https://docs.docker.com/reference/cli/docker/container/run/) — Security boundary for privileged containers.
