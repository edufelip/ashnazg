# Native MCP CLI bootstrap

The CLI selects the external Android backend whenever `ASHNAZG_TOKEN` is present. Empty or non-Unicode token values fail external configuration validation; they do not select another backend. The existing agent address, ADB, serial and HTTP bearer settings retain their external behavior. The `rpc`, `install` and `up` commands keep their existing responsibilities.

Without `ASHNAZG_TOKEN`, MCP selects the native backend on macOS with Apple Silicon. Other platforms report that an external token or a supported native platform is required. The native MCP path uses guest-side APK installation and does not invoke host ADB or aapt. The standalone `install` command remains the external ADB command.

## Startup and readiness

MCP transport initialization and `tools/list` do not wait for artifact acquisition or VM startup. One shared initializer acquires a catalog-bound runtime, launches the helper and authenticates readiness. All five tools use that shared state. A tool can wait up to thirty seconds for readiness; a timeout reports that startup is still in progress and can be retried. Cancelling that request does not cancel initialization. Failed initialization remains a failed state for that server lifetime, with details on stderr and a fixed error at the MCP boundary.

Native acquisition uses the fixed runtime `0.4.0` contract and the host binary's validated build-source stamp (prior [public v0.3.1 release](https://github.com/edufelip/ashnazg/releases/tag/v0.3.1) matches source `509a74a329529f764f8fef955f45c04eed3e02cc`). Use its matching released host or build that exact tag with its source stamp; another source tree needs its own matching catalog. An unstamped development build can still serve the external backend. A missing matching catalog or asset is an initialization failure. Cargo package and runtime contract both use `0.4.0`; installation is described in [releases](releases.md).

Default cache and state paths derive from the current user's existing home directory:

- `Library/Caches/ashnazg/runtime` holds verified artifacts.
- `Library/Application Support/ashnazg/native-mcp/<source-sha>` holds source-scoped persistent VM state.

Acquisition has a fifteen-minute deadline. Helper startup has a separate five-minute deadline beginning after acquisition. On first start the guest downloads the Android image (about 700 MB). Fresh download progress gives the host another five minutes from that report, up to a hard limit of thirty minutes from startup. A frozen VM, a cached image or repeated status messages cannot renew the deadline. The guest limits the download to twenty minutes in total and two minutes without progress. Android then has up to ten minutes, subject to the remaining host deadline. Check `serial.log` in the state directory if startup fails. Existing private-path, cache, credential and boot-asset checks still apply. The native relays use loopback ports 15555, 7777 and 17778; an occupied port fails rather than adopting another session. `up --assets`, `up --vm-helper` and `ASHNAZG_MICROVM_ASSETS` do not override the catalog-bound native MCP input set.

## Transports and shutdown

Native stdio uses the [owned stdio bridge](stdio-bridge.md). Protocol bytes go to stdout and diagnostics go to stderr. Pipes, local stream sockets and terminal descriptors are supported; regular files and unsupported descriptors are rejected before initialization. Terminal line discipline remains active, with no prompt. Cancellation can stop the isolated bridge even when terminal input waits for Enter or output is stopped by flow control. There is no Tokio blocking-stdin fallback on this native path.

Native HTTP requires its independent `ASHNAZG_HTTP_TOKEN` and a loopback listener. Bearer validation and binding happen before initialization. The HTTP token is not the guest credential and must not be printed in diagnostics.

EOF, transport failure, SIGINT or SIGTERM cancels the server lifecycle. The owner awaits in-progress initialization cleanup, closes native install admission, drains tracked work and joins helper shutdown. The CLI also joins bridge and signal-task cleanup. Persistent state and verified cache entries are retained; incomplete acquisition staging follows the existing owned-cache cleanup rules.

## Evidence boundary

Host fixtures cover descriptor isolation and cancellation, source stamping, catalog-to-launch identity, shared readiness and CLI protocol behavior. Separate [packaged CLI/VM acceptance](evidence/runtime-release-0.3.1/README.md) passed all three shutdown modes. The subsequent [public-release acceptance](evidence/public-runtime-0.3.1/README.md) verified all ten anonymous asset bodies, automatic acquisition into an empty HOME, and a warm restart with outbound IP denied for the CLI subtree. These observations do not establish a startup distribution, performance savings, every macOS configuration, or whole-guest network isolation. The helper is ad-hoc signed rather than Developer ID signed/notarized.

## Release qualification

`scripts/native_cli_acceptance.py` verifies the immutable candidate directory before testing its packaged executable and fixture. It checks that their hashes belong to that source-bound candidate, freezes all five tool input contracts, installs/launches the fixture by inferred package, verifies an exact counter increment and decoded screenshot pixel change, and requires owned helper/bridge, credential and listener cleanup.

Run separate empty evidence directories for `--mode eof`, `--mode sigterm`, and `--mode sigterm-inflight`, reusing an explicitly owned private `--home` when testing a restart. In-flight qualification submits the pinned agent's 800 ms long press, observes the submitted call without a response for 200 ms, then signals the CLI and rejects a successful late response. This is a client-observed pending call; no server-entry timestamp is claimed.

```sh
python3 scripts/native_cli_acceptance.py --candidate-dir "$CANDIDATE" \
  --binary "$EXTRACTED_MAC_PACKAGE/bin/ashnazg" \
  --fixture-apk "$CANDIDATE/ashnazg-fixture-v0.4.0.apk" \
  --source-sha "$SOURCE_SHA" --home "$ACCEPTANCE_HOME" \
  --output-dir "$EVIDENCE_DIRECTORY" --mode eof
```

Prepublication qualification uses an explicitly staged verified cache as described in [runtime acquisition](runtime-acquisition.md). Public cold acquisition later requires a fresh home without staging. Fake-process tests qualify the driver only; actual VM and public acquisition receipts are separate evidence.

## Linux iOS Simulator backend (`linux-sim`)

`ashnazg linux-sim` drives the [Linux/iOS Simulator research backend](../research/ios-sim-linux/REPORT.md) from a Linux/x86_64 host. Every verb is argv-only; no shell string is ever built. The host gate is strict: any other OS or architecture is refused before any script runs.

The backend checkout is found at `research/ios-sim-linux` by default. Set `--root DIR` or `ASHNAZG_LINUX_IOS_ROOT` to point at another checkout; a missing `p2/run-sim.sh`, `p2/sim-ctl.sh` or `p2/live-display/ctl.py` is reported by name.

Each session runs as a transient systemd user service. The host needs a working systemd user manager, cgroup v2, `systemd-run` with `--expand-environment=no`, and Python 3 with pidfd support. The managed service is required for startup.

Ashnazg stores the service name, canonical backend root and readiness in `$XDG_STATE_HOME/ashnazg/linux-sim/session.json` (default `~/.local/state/ashnazg/linux-sim/session.json`). The adjacent `session.pid` is diagnostic. The next `start` recovers interrupted or drained sessions, preserves a ready running session, and refuses to proceed if a legacy PID is ambiguous or untracked simulator files remain. If cleanup cannot be proved, the command fails and retains the session state.

After a crash, the bundled backend’s ownership marker lets Ashnazg move leftover session files and the disposable device clone into private `.ashnazg-quarantine-*` directories alongside them. This requires a drained service and the exclusive Darling lock. Older backends without this marker require manual inspection of any leftover files.

Sessions labeled `ci-canary-*` are tied to the calling shell. Other SSH sessions are tied to the SSH session leader. Regular local sessions continue after `start` returns.

- `start [--app PATH] [--no-app] [--inspector] [--metal-guard] [--label L] [--port N] [--timeout S]` waits for simulator readiness and confirms a successful app launch when applicable. The timeout defaults to 900 seconds and the port to 8765. `--inspector` enables the UIKit accessibility bridge for `tree`, `tap-id` and `tap-text`. `--metal-guard` lets an app survive a host without Metal. The backend uses its probe app by default.
- `stop` stops the recorded service and clears the session state after verifying the service has stopped and its cgroup has drained.
- `status` prints the live session descriptor and framebuffer age.
- `install APP` and `reset APP` act on the warm session through `p2/sim-ctl.sh`, skipping the cold boot: `install` reinstalls and relaunches, `reset` also wipes the app's data container first.
- `screenshot PATH` writes a PNG of the current framebuffer.
- `tap X Y`, `swipe X1 Y1 X2 Y2 [--ms N]`, `tap-id ID`, `tap-text TEXT` and `type TEXT` inject input. Points are validated against the 402x874 point screen; swipes accept 1..=60000 ms; `type` accepts printable ASCII plus `\n` and `\t`.
- `tree` prints the guest's real UIKit accessibility tree as JSON.

Unit tests cover host gating, root discovery, label and coordinate validation, argv construction and session state handling. Run the isolated lifecycle tests with `cargo test --locked --test cli_bootstrap linux_sim -- --include-ignored`. They require a working systemd user manager and use disposable backends only.
