# F01 · Give tools an explicit action scope

[All plans](../README.md) · Agent capabilities and evaluation · [Research](../RESEARCH.md) · [Sources](../SOURCES.md)

Offer read-only, disposable fixture and attended profiles with an allowed app list and per-operation rules.

| Tracking | Value |
| --- | --- |
| Status | In review |
| Priority | Now |
| Effort | S · 1–3 days |
| Version added | Unreleased |
| Date added | 2026-12-22 |
| Evidence | [Policy and dispatch](../../rust-tests/action_scope.rs) · [CLI and MCP](../../rust-tests/action_scope_transport.rs) · [Android](../../agent-android/agent/src/test/java/dev/ashnazg/agent/ActionScopeTest.java) |

**Required when implementing F01.** In the same change, update this file with the Ashnazg version that first includes the feature and the date it was added (`YYYY-MM-DD`). Link the test or commit under Evidence. If the version is still unknown, use `Unreleased`, the actual date and `In review`, then replace `Unreleased` with the assigned version. Mark `Implemented` only after verification and version assignment. Run `python3 -B ideas/progress.py` from the repository root.

## Start here

Give the agent a scoped session and keep permissions, completion checks and budgets in a separate controller.

Read these existing files in order. Paths below are relative to the repository root.

- [`src/mcp.rs`](../../src/mcp.rs) · `AshnazgServer`, `ui_act`, `app_install`
- [`src/session.rs`](../../src/session.rs) · `LeaseAuthority`, `begin_operation`, `assert_current`
- [`src/android.rs`](../../src/android.rs) · `ExecutionGate::authorize`, `Registry::route`
- [`docs/api.md`](../../docs/api.md)

## Input and expected result

Owner-issued profile, lease generation, approved package IDs and typed tool operation → allow or deny with a safe reason.

Use a policy check that accepts an owner-bound session snapshot and a validated operation. Acquire the existing operation guard before the final scope check. In the fake transport keep separate read and mutation counters. Rebind the lease between validation and dispatch to exercise the race.

**Worked example** · In read-only mode allow a permitted snapshot. Deny a tap, text entry, deep link and install. Guest mutation count must be zero.

Use only Ashnazg-owned fixtures in step 2. Keep project-specific values in configuration or adapters. Set up `given` and assert each field in `expect` independently of the code under test.

```json
{
  "given": {
    "scope": "read_only",
    "operations": ["snapshot", "tap", "type", "deep_link", "install"],
    "authorized_app": true
  },
  "expect": {"allowed": ["snapshot"], "denials": 4, "mutation_calls": 0}
}
```

## Implementation steps

The new paths and interfaces below are proposed. If the same functionality has since landed, extend it in place.

1. [x] Put the typed decision and result in `src/action_scope.rs`. Expose the module from `src/lib.rs`. Keep CLI parsing and transport-specific I/O in the existing callers.
2. [x] Add `rust-tests/action_scope.rs` and register `[[test]]` with `name = "action_scope"` and `path = "rust-tests/action_scope.rs"` in `Cargo.toml`. Start with the worked example and a separate rejection test using local fakes. Run the focused test and confirm it fails on the missing behavior before filling in the implementation.
3. [x] Add read-only, fixture and attended policy types. Bind scope at session creation, independent of model arguments. Treat install, deep link, text and any input as writes. Unknown operations default to denied in scoped sessions.
4. [x] Enforce after parameter validation and at dispatch across `ui_act`, `app_install`, platform branches and any direct action entry sharing that lease. Refuse unsupported transports. Verify current foreground identity on the acting side before input.
5. [x] Use a recording fake that counts guest calls. Test read-only snapshots, blocked cross-app actions and generation changes between check and dispatch. Log operation category and reason only. Preserve ordinary legacy clients outside explicit scopes.
6. [x] Check the public entry point as well as the library decision. For an unavailable or denied path, verify that the backend call count is zero.

## Verification

- [x] **Acceptance** · Read-only calls to tap, type, install or open another app are refused before dispatch. Audit only the operation name and decision.
- [x] **Failure case** · Try a stale session and a deep link to an unlisted package. Both must cause zero mutations even if an alternative tool path or HTTP transport is used.
- [x] **[Project independence](../README.md#project-independence)** · Use two disjoint allowed package sets in separate leases. The same operation on the same package must follow each lease’s scope, with no built-in exceptions.
- [x] Record the exact command, fixture or build, actual result and any untested path below. Only claim coverage for the environment exercised.

Run from the repository root after registering the integration target. The existing contract suite checks compatibility.

```sh
cargo fmt --check
cargo test --locked --test action_scope
cargo test --locked --test contract
```

## Progress log

### 2026-12-22 · Scoped external Android sessions

[Usage, grants and limitations](../../docs/api.md#session-action-scopes). The first focused Rust build failed on the missing policy module. A separate Linux regression reproduced a tap after the supervisor exited but before its PID was reaped. The fixed check refused that tap.

~~~sh
cargo fmt --check
cargo test --locked --test action_scope --test action_scope_transport --test contract --test session --test session_cli
python3 scripts/ci_gradle.py --workdir agent-android -- test lint assembleDebug
python3 -B -m unittest tests.test_integration
~~~

On Linux, 64 focused Rust tests passed with recording loopback guests, real CLI processes, stdio and authenticated HTTP. The read-only case observed one snapshot, four denied writes and zero mutations. Rebinding after the foreground probe caused zero mutations. Rebinding in flight discarded the stale success and reported an unknown outcome without retrying. Two leases on one transport enforced different package lists. The scoped lifecycle handshake succeeded while the unlisted app snapshot was refused. The Android JVM checks, lint and debug APK build passed, as did five Python integration-harness tests.

The [device check](../../scripts/integration.py) uses the owned Android counter fixture. Local tests did not exercise a device or a live account. Hosted Android and macOS results belong to the PR. The separate [E01 Android adapter](../../docs/experience.md#explore-a-live-android-fixture) uses a single-package fixture lease. Replace `Unreleased` when a release is assigned.

## References

- [MobileWorld-Safety](https://arxiv.org/abs/2612.07271) — Safety and task fulfillment as distinct evaluation concerns.
- [Allow to Achieve](https://arxiv.org/abs/2608.04755) — Unnecessary permission grants during mobile tasks.
