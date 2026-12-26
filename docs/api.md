# v0.1 MCP API

Start `./target/release/ashnazg mcp` after starting the Android agent and forwarding its port. The host requires `ASHNAZG_TOKEN`. HTTP uses `/mcp` at the explicitly configured loopback address and additionally requires `ASHNAZG_HTTP_TOKEN` as a Bearer credential. Protocol negotiation is handled by the official Rust MCP SDK.

## Opt-in goal verification

An external Android stdio server with an attached lease can expose
`verify_goal` by starting with `--goal-dir DIR`. See the [host contract,
observer files and result semantics](workflow-goal.md). This option is
exclusive with HTTP, iOS providers and UI extensions.

## Session action scopes

A supervisor can restrict external Android MCP over stdio or authenticated
loopback HTTP. Use a matching host and Android agent from this checkout.
The supervisor starts a [session](sessions.md#lease-attached-mcp), chooses
the packages and grants, and keeps the proof and agent token private.
Give the tool client only the attached MCP connection.

For example, with the agent running and the disposable fixture already in
the foreground, run these commands from the worktree. The example uses
`jq` to read the returned lease and grants only snapshots and taps.

~~~sh
run_dir=$(mktemp -d)
ashnazg session start --worktree "$(pwd -P)" --owner-id fixture-runner \
  --backend adb --mode fresh --client-kind mcp --owner-pid "$$" \
  --action-scope fixture --allow-package dev.ashnazg.fixture \
  --allow-operation tap --proof-out "$run_dir/proof" > "$run_dir/lease.json"

ashnazg mcp --lease-session-id "$(jq -r .session_id "$run_dir/lease.json")" \
  --lease-generation "$(jq -r .generation "$run_dir/lease.json")" \
  --lease-owner-id fixture-runner --lease-proof-file "$run_dir/proof"
~~~

The supervisor still owns expiry, drain and disposal. To serve HTTP, set
`ASHNAZG_HTTP_TOKEN` and add `--http 127.0.0.1:8123` to the MCP command.

| `--action-scope` | Package and session requirements | Optional `--allow-operation` values |
| --- | --- | --- |
| `read-only` | 1–32 exact Android package IDs | None |
| `fixture` | 1–32 exact IDs, `--mode fresh`, supervisor-provided disposable target | `tap`, `long-press`, `type`, `clear` |
| `attended` | One exact ID, live supervisor bound by `--owner-pid` and process start time | `tap`, `long-press` |

Repeat each package or operation flag once per value. Every profile permits
a fresh `ui_snapshot` of an approved foreground app. No profile grants
writes by default. Tool arguments cannot add permissions. The attended check
establishes process liveness only. It cannot prove a person approved a tap.
Fresh mode does not reset an external device. A tap can trigger consequential
in-app behavior or navigation, so use a trusted target and a separate
controller for approvals and action budgets.

The host checks the lease, any pinned bundle ID and the Android agent's
foreground observation. It checks again after waiting for the connection.
The guest recaptures the active accessibility tree and checks the target's
package and window immediately before a node action. Use a semantic `testId`
or `text` selector. A scoped tap invokes the node's accessibility click
action with no coordinate fallback. An app change can prevent the post-action
snapshot even if the action was already accepted. Check `dispatch.outcome`
before deciding how to recover. Never automatically replay an uncertain write.

Scoped calls reject numeric handles, snapshot deltas, traces, `expect`,
screenshots, logs, waits, scrolling, Back, deep links and APK installation.
A missing foreground capability or unsupported backend also fails closed.
The Rust `AttachedGuest` interface uses the same rules. Its empty lifecycle
`ping` can check agent compatibility without reading the foreground app. Enable
`RUST_LOG=ashnazg::action_scope=info` to audit operation names and policy
decisions. An early denial reports `action_scope_denied` with a bounded reason.

The scope applies to this lease. Keep raw RPC credentials, ADB, shell access
and the supervisor's private state outside the tool client's reach. Unleased
commands and sessions created without an explicit scope retain their existing
behavior. The [live Android explorer](experience.md#explore-a-live-android-fixture)
uses this same policy through a supervisor-only CLI with a single tap grant.
It adds no MCP tool. The offline explorer remains separate.

## Snapshots and targets

`ui_snapshot` accepts `{ "includeInvisible": false }`. Optional Android controls are `trace`, `sinceSnapshotId`, and `maxBytes` (`32768..7500000`). On a screen that holds nodes from an accessibility node provider (Jetpack Compose, WebView, Flutter or a custom one), every snapshot, including the ones in action replies, reads the current nodes from the app, because such a provider may not report its changes. On a screen of plain Android views, which includes React Native, it uses the platform's accessibility cache, which Android updates when a view changes. A trace returns bounded monotonic guest phases only. A `maxBytes` response reserves space for its complete JSON envelope, reports the final UTF-8 response size in `budget.usedBytes`, and includes a valid prefix plus a recovery instruction. `sinceSnapshotId` requests a semantic delta only when both snapshots are complete, from the same visibility mode, and have unique stable keys; otherwise the response includes `diff.mode: "full"` and callers must replace their local state with the full snapshot. Changed delta entries carry complete before/after node state so clients can recover enabled, focused, selected and role changes. It returns `snapshotId`, `nodes`, and `truncated` by default. Nodes carry IDs, roles, text, rectangles, enabled/focused/clickable/checkable/checked/selected/scrollable/password state, and available test IDs, hints and descriptions. Password values are omitted.

To reconstruct semantic changes, request a full base with `maxBytes`. Each returned node includes a stable `key` when `maxBytes` or `sinceSnapshotId` is supplied. Index the base by that key and retain `role`, `text`, `enabled`, `focused` and `selected`. Verify the base ID, delete removed keys, check each changed entry against its `before` value and apply its `after` value, then insert additions. Fetch another full base after any mismatch. Numeric handles and geometry always require a current snapshot. Never apply a delta to a truncated base.

A target contains exactly one of:

```json
{"testId":"com.example.app:id/submit"}
{"testId":"compose-button"}
{"text":"Continue"}
{"id":3,"snapshotId":42}
```

Qualified resource IDs preserve their package. Unqualified native ID aliases must be unique. Text matching is exact and ambiguous matches fail. Numeric IDs require the current snapshot, including the ID from a screenshot's mark metadata. Take a new snapshot after external UI changes; stale/recycled nodes are rejected when detected.

## Actions

`ui_act` accepts these argument shapes:

```json
{"action":"tap","target":{"testId":"submit"}}
{"action":"long_press","target":{"text":"Hold"}}
{"action":"type","target":{"testId":"input"},"text":"Hello 你好"}
{"action":"clear","target":{"testId":"input"}}
{"action":"scroll_to","target":{"text":"Destination"},"direction":"down"}
{"action":"back"}
{"action":"deep_link","text":"example://route"}
```

`type` appends through accessibility text actions; it does not synthesize individual keyboard key events. Clear a nonempty password field before typing, because its existing value may be masked. Scroll direction defaults to down and search stops after twelve swipes.

The result contains `{ "snapshot": ..., "settled": true }`. Before tapping or long-pressing a target, a new or changed window must expose nonempty target and window bounds for 500 ms; an unchanged ready window uses 120 ms. The geometry check is bounded to two seconds and requires an active or focused target window. A tap or long press touches the middle of the target. If the list around it or another window, such as the navigation bar, hides that point, it touches the middle of the largest part that is left. Scroll-to never falls back to arbitrary display coordinates when no stable scrollable target exists. Settling after input uses bounded state/navigation checks and a 120 ms accessibility quiet window that starts once the action is dispatched and restarts at each accessibility event. On screens that send no accessibility events, such as Jetpack Compose, that window is only a fixed 120 ms delay. These are observed stability checks; they do not establish that network requests, future animations or every asynchronous task have finished. A false `settled` value or transport error may follow an action that already executed: inspect the state before taking another action. The host never automatically replays mutations. It keeps one connection to the agent between calls. If that connection has closed (the agent closes it after two idle minutes) or has unexpected bytes waiting, the host opens a new one before it writes any part of the request, so that is the first send, not a replay.

If an Activity relaunch invalidates a node during pointer preparation, a semantic `testId` or `text` selector may be reacquired once within that same two-second budget. The fresh match must be unique, enabled, and retain the original package and semantic identity. Numeric ID/snapshot targets remain bound to their original snapshot. Input is dispatched once after preparation succeeds.

`expect.visible` is an additive bounded postcondition (`timeoutMs` defaults to 2,000 and is capped at 5,000). It returns `postcondition.matched` and a final semantic snapshot; a timeout is an observed false condition, never a permission to replay the action. Every mutating response includes `dispatch.outcome` (`not_attempted`, `accepted`, `rejected`, or `unknown`). A no-op action that did not dispatch is `not_attempted`; a partial pointer sequence or lost response is `unknown` and must not be retried.

Targets may use one explicit same-window ancestry scope: `scope.row`, `scope.dialog`, or `scope.ancestor`, each containing one semantic `testId` or exact `text` anchor. Numeric and nested scope anchors are rejected. Scoped waits and postconditions resolve the target against the requested ancestry on every sample and fail closed on ambiguity; an enabled flag does not make a visible node disappear. Unscoped selectors retain their existing behavior.

Back and deep links use a five-second navigation budget. A changed foreground window, semantic screen state, or removal of a prior application/input-method window must become stable for 500 ms in an active or focused root window. Window events wake these checks; an event alone does not establish completion. Navigation is dispatched once, and an unproven outcome returns `settled: false`.

## Screenshots and logs

`ui_screenshot` accepts `{ "format": "webp", "somOverlay": true }`; PNG is also supported. PNG is lossless: the Android agent writes opaque sRGB captures with its own fast encoder and gives every other bitmap, or a file that would not fit the 8 MiB response, to Android's encoder. WebP is the default and much smaller. `trace` is opt-in. Android additionally accepts `{ "crop": { "target": { "testId": "submit" }, "paddingPx": 24 } }`; the target is admitted against stable geometry before one capture, and the response must carry a monotonic `frameId` and clamped `cropRect`. MCP returns image content plus JSON metadata (`snapshotId`, marks, width, height, MIME type). Numbered marks refer to that screenshot's snapshot ID. The implementation uses public bitmap capture/encoding, including copies. iOS rejects Android crop and trace extensions.

For host-side timing, `scripts.phase_benchmark.benchmark_phases(mcp, fixture, *, iterations=10, initial_count=0)` accepts a running `scripts.benchmark.McpProcess` and the known native fixture (a `NativeFixture` or equivalent mapping). It opts into `trace` for one snapshot, one settled tap, and one screenshot per sample, measuring each call with `time.monotonic_ns()`. The returned receipt is bounded to 32 samples and 32 phases, contains per-operation and aggregate host/guest distributions, fixture identity, counts, and short failure reasons, and never contains semantic nodes, image bytes, tokens, or guest error payloads. Pass `initial_count=1` when an earlier accepted tap has already advanced the fixture. An unknown or incomplete mutation stops the series; it is never retried.

The opt-in `ui_wait` extension evaluates `visible`, `disappeared`, `focused`, or `value` against semantic snapshots. Its event listener is only a wake-up; every wake and timeout performs a semantic sample, including one final sample at the deadline. Some toolkits, such as Jetpack Compose, send no accessibility events to the agent, so on a screen with provider nodes `ui_wait` and `expect` also sample again after 100 ms without an event, or after the time the last sample took if that is longer. A numeric target is bound to its snapshot and is not sampled again on a timer: wait on a `testId` or `text` instead. It is disabled in default MCP discovery and enabled only with `--ui-extensions`.

`app_logs` accepts `{ "tagFilter": "MyTag", "sinceMs": 0 }`. Tags match literally; time is Unix epoch milliseconds. It returns a bounded 2,000-line ring and `truncated` status. A failed log source returns an unavailable error, rather than pretending there were no logs. The guest token is redacted from buffered lines.

## Installation

`app_install` accepts `{ "path": "/absolute/path/app.apk", "launch": true }`; launch defaults to false. An optional `package` supplies the launch package explicitly. Otherwise `aapt` discovers it; use `ASHNAZG_AAPT` or the Android SDK environment to select the tool.

`ANDROID_SERIAL` must select the installation device. Launch requires exactly one validated launcher activity; ambiguous or missing launchers fail explicitly. Install/launch is setup work via adb, separate from the persistent UI RPC path. An install result confirms that operation, not that a temporary system update overlay has disappeared; observe the UI before interacting.

`device_boot`, VM/container lifecycle, iOS and standalone legacy SSE are not advertised by this release. See [the wire contract](protocol-v0.1.md) and [the stack decision](adr-001-performance-stack.md).

## Binary capabilities

Run `ashnazg capabilities --json` to inspect every compiled command, its
maturity (`released`, `source_only`, or `experimental`), host compatibility,
and qualification status before selecting any backend, socket, or download.
`ashnazg --help` reuses the same formatter.

`released` means that the command ships in the release package. It is not a
qualification result. `source_only` commands are not part of the release: they
need a source checkout or are missing from this binary. `experimental` commands
are opt-in and can need files outside the package.

- Availability is derived from the actual compiled command inventory and host
  platform (`os`/`arch`), never from the Cargo package version alone.
- Pass `--query <command>` to check one command path; unavailable commands
  return `available: false` and `suggested_commands: []` with zero backend
  calls.
- Pass `--manifest <path>` with `--receipts <path>` to bind a package
  `manifest.json` (checked against this binary's stamped `runtime_source_sha`)
  and join a local schema-1 qualifying receipt file against that manifest
  digest and the exact host platform. Receipts files cannot set the binary's
  release tag or manifest digest; receipts from another OS, architecture,
  source SHA, or manifest never qualify the binary; absent manifests and
  unstamped source builds stay `unknown`.
