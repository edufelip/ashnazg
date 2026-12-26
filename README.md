# Ashnazg

**Android automation and outcome verification for AI agents and CI.**

Ashnazg connects a Rust [Model Context Protocol (MCP) server](docs/api.md)
to a persistent Android UiAutomation agent. Inspect the screen, interact with
an app and verify the result against stored data and API logs.

[Quickstart](#quickstart) · [Installation](#installation) · [Workflows](#workflows) · [Documentation](docs/guide.md)

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/media/save-check.png">
  <img src="docs/media/save-check.gif" alt="Account A saves a note and reads it back after restart. The database check fails because the same action deleted account B’s note.">
</picture>

The Android demo illustrates a deliberate bug. One user’s note saves correctly
and survives a restart, but the same action deletes another user’s note.
Ashnazg catches the deletion by comparing database records.

[Reproduce on Android](docs/experience.md#check-outcomes-on-a-live-android-app) · [CI run behind the illustration](https://github.com/edufelip/ashnazg/actions/runs/52004386684) · [Still image](docs/media/save-check.png)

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

## Workflows

The following guides use the current source checkout.

| Guide | What you can do |
| --- | --- |
| [App control](docs/api.md#snapshots-and-targets) | Select elements, enter text, capture screenshots and inspect logs. |
| [Goal verification](docs/workflow-goal.md) | Compare the screen, persisted records and API writes. |
| [Recovery testing](docs/experience.md#check-outcomes-on-a-live-android-app) | Check what survives a lost reply, process death or a navigation detour. |
| [Parallel testing](docs/parallel-testing.md) | Distribute eight example journeys across dedicated emulators. |
| [Regression analysis](docs/workflow-regression.md) | Find the first failing revision or [review a selector change](docs/workflow-controls.md). |

For your own app, the optional `verify_goal` tool requires a trusted observer
to read persisted state and supply a complete log of API writes for the test.
Define the expected changes before the agent acts.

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

The [macOS iOS Simulator probe](platform/ios/README.md) and
[Linux iOS research](research/x86sim/README.md) are separate experiments
that require an authorized Apple runtime and app.

---

[Contributor guide](CONTRIBUTING.md) · [Security policy](SECURITY.md) · [MIT license](LICENSE)
