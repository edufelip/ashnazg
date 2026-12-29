# Ashnazg

*One emulator to rule them all.*

Ashnazg runs parallel Android tests in CI and lets AI agents control your app
through the [Model Context Protocol (MCP)](docs/api.md). When the screen says
“Saved,” Ashnazg can verify the result against database records and API logs.

[Quickstart](#quickstart) · [Linux CI](#lightweight-android-testing-in-ci) · [Workflows](#workflows) · [Installation](#installation) · [Documentation](docs/guide.md)

## Lightweight Android testing in CI

**Four Android devices on one Linux host.** Each ran a test in its own
ReDroid container. All four passed, with 73 seconds of concurrent execution.

In a separate cold-start benchmark, Ashnazg on ReDroid used **72% less idle
memory per device** and delivered the first usable screen **about a minute
sooner** than Ashnazg on the Android Emulator.

| Per device | ReDroid | Android Emulator |
| --- | ---: | ---: |
| Idle memory after setup | **1.78 GiB** | 6.45 GiB |
| Cold start to first usable screen | **25.3 s** | 86.0 s |

These medians come from two paired runs on one Linux host. The memory
figures cover each Android runtime. Your build and other CI steps use
additional memory.

<details>
<summary>Benchmark setup and individual results</summary>

Both runtimes used the same build of [Ashnazg at `ec2170db`](https://github.com/edufelip/ashnazg/commit/ec2170db6155134d935a3627e6b2d015f89eeef3)
on a shared Linux x86_64 host with a Core i5-12600K and 31.1 GiB of RAM.
Each guest had a two-CPU quota and an 8 GiB memory limit. Both ran Android 15
at 720 × 1280 with software rendering. ReDroid ran in Docker and the Android
Emulator used KVM.

| Cold run | ReDroid idle | Emulator idle | ReDroid startup | Emulator startup |
| --- | ---: | ---: | ---: | ---: |
| 1 · ReDroid first | 1.59 GiB | 6.33 GiB | 18.31 s | 75.63 s |
| 2 · Emulator first | 1.96 GiB | 6.58 GiB | 32.35 s | 96.39 s |

We timed each cold start from launch through the first verified MCP snapshot
of a native counter app. Each run used fresh device data and included APK
installation. Quick Boot was off.
Idle memory includes cache and kernel memory charged to each guest's Linux
cgroup during the first three seconds after setup.

The separate concurrency test used isolated guest data and ports. The four
guests completed 801 verified steps across their full runs, including work
outside the 73 seconds of overlap.

[Run the paired benchmark](docs/agent-session-benchmark.md)

</details>

To try ReDroid on a Linux runner, you'll need Docker and a kernel with
Android Binder support. See the [setup guide](docs/container-backend.md#requirements)
and [GitHub Actions workflow](.github/workflows/redroid.yml).

## Workflows

These guides use the current source checkout.

1. **[Run tests in parallel](docs/parallel-testing.md)** — Check runner capacity,
   then split a fixture suite across dedicated Android emulators or repeat each test.
2. **[Verify what actually changed](docs/workflow-goal.md)** — Compare the UI,
   persisted records and API writes to catch missing saves or unintended changes.
3. **[Give AI agents control of an app](docs/api.md#snapshots-and-targets)** —
   Inspect the screen, tap elements, enter text, take screenshots and read logs.
4. **[Test recovery](docs/experience.md#check-outcomes-on-a-live-android-app)** —
   Check whether data survives when a reply is lost, the app restarts or a user navigates away.
5. **[Trace a regression](docs/workflow-regression.md)** — Find the first revision
   that fails a repeatable check or [investigate a changed selector](docs/workflow-controls.md).

### When “Saved” hides a bug

One user's note saves correctly and survives a restart. The same action
silently deletes another user's note. In this Android demo, Ashnazg catches
the deletion by comparing database records before and after the save.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/media/save-check.png">
  <img src="docs/media/save-check.gif" alt="Account A saves a note and reads it back after restart. The database check fails because the same action deleted account B’s note.">
</picture>

[Reproduce on Android](docs/experience.md#check-outcomes-on-a-live-android-app) · [CI run behind the illustration](https://github.com/edufelip/ashnazg/actions/runs/52004386684) · [Still image](docs/media/save-check.png)

For your own app, the optional `verify_goal` tool requires a trusted observer
to read persisted state and supply a complete log of API writes for the test.
Define the expected changes before the agent acts.

## Quickstart

Try a simpler failure locally with Git and Python 3.10 or newer. The demo runs
without a device, Android SDK or third-party Python packages.

```sh
git clone https://github.com/edufelip/ashnazg.git
cd ashnazg
python3 -B -m scripts.experience save-demo --all --sqlite --text
```

In all three cases, the simulated app displays “Saved” and the simulated API
returns HTTP 200. The runner reports success each time. Ashnazg checks
the result independently by reopening a local SQLite database.

| Outcome | What the check found |
| --- | --- |
| **Passed** | The saved row was present after reopening the database. |
| **Failed** | The write was dropped. The database contained no matching row. |
| **Inconclusive** | The database reader was unavailable. |

The combined demo **exits with code 1 by design**. Replace `--all` with
`--mode persist` to run only the passing case.
[Offline demo reference](docs/experience.md#run-the-three-mode-offline-save-demo)

## Installation

Choose the [v0.3.1 prerelease](https://github.com/edufelip/ashnazg/releases/tag/v0.3.1)
for the packaged Android tools. GitHub marks the older v0.1.0 release as stable.
The v0.4.0 candidate is available [from source](#build-from-source).

- **Apple Silicon Mac** — [Start a managed Android VM](docs/releases.md#apple-silicon-macos-native-path)
  without installing the Android SDK. The experimental binaries are ad-hoc
  signed and lack Developer ID signatures and notarization.
  [Review the signing details](docs/releases.md#macos-trust-and-signing).
- **Linux x86_64 or Apple Silicon Mac** — [Verify the host download](docs/releases.md#install-a-published-release)
  and [connect your own device or emulator](docs/releases.md#external-android-setup)
  running Android 14 or later. Use the host and agent from the same release.

## Build from source

From the repository root, use the [pinned Rust toolchain](rust-toolchain.toml)
and Python 3.10 or newer for workflows.

```sh
cargo build --release --locked
./target/release/ashnazg workflow --help
```

Building the [Android agent](agent-android/README.md) requires Java 17, Android
SDK platform 35 and platform-tools. The [framework test apps](fixtures/README.md)
also use [Node.js](.nvmrc) and npm.

### Connect an MCP client

Ashnazg connects a Rust MCP server to a persistent Android UiAutomation agent.

On a dedicated Android device, follow the [agent setup](agent-android/README.md)
to install the APKs, forward the loopback port and start instrumentation.
Only one tool can own UiAutomation at a time. Keep port 7777 local and the
session token private.

Configure your client to launch the absolute path to `target/release/ashnazg`
with the argument `mcp`. Pass the selected `ANDROID_SERIAL` and the same
ephemeral `ASHNAZG_TOKEN` used for instrumentation.

The five standard tools are `ui_snapshot`, `ui_act`, `ui_screenshot`, `app_logs`
and `app_install`. To expose Compose test tags as resource IDs, enable
`testTagsAsResourceId` in your app.

## Validation and platform support

[Android validation](docs/validation.md) includes native, Jetpack Compose and
React Native test apps. The [100-task Android and iOS catalog](docs/workflow-devicepack.md)
defines evaluation scenarios. Each device run requires its own evidence.

The [iOS Simulator probe](platform/ios/README.md) requires macOS, Xcode and an installed simulator runtime.

---

[Contributor guide](CONTRIBUTING.md) · [Security policy](SECURITY.md) · [MIT license](LICENSE)
