# Ashnazg

**Your agent tapped Save. What actually changed?**

Ashnazg gives AI agents and CI a way to inspect and control Android apps through
the Model Context Protocol (MCP). With a trusted observer, you can also check
what persisted and whether the app changed anything it should have left alone.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/media/save-check.png">
  <img src="docs/media/save-check.gif" alt="Android test app. Account A saves a note and reads it back after restart. The database check fails because the same action deleted account B’s note.">
</picture>

[Illustrated replay of an Android emulator run](https://github.com/edufelip/ashnazg/actions/runs/52004386684)
· [Still image](docs/media/save-check.png) · [Reproduce the deliberate deletion](docs/experience.md#check-outcomes-on-a-live-android-app)

## Try a dropped write with Python

With Git and Python 3.10 or newer, run this smaller example without a device or SDK.

```sh
git clone https://github.com/edufelip/ashnazg.git
cd ashnazg
python3 -B -m scripts.experience save-demo --all --sqlite --text
```

The simulated UI says “Saved” and the simulated service returns HTTP 200 every
time. Ashnazg reopens a local SQLite database to check the result.

| Scenario | Runner | Outcome |
| --- | --- | --- |
| The row was saved | Passed | Passed |
| The write was dropped | Passed | Failed — expected one matching row, found zero |
| The independent reader was unavailable | Passed | Inconclusive — missing evidence |

**Exit code 1 is expected** for this combined demo. Run just the healthy case
with `--mode persist` in place of `--all`. [How the offline demo works](docs/experience.md#run-the-three-mode-offline-save-demo)

## Choose a setup

| Goal | Start here |
| --- | --- |
| Run an Android VM on Apple Silicon without a host Android SDK | [v0.3.1 macOS setup and checksum](https://github.com/edufelip/ashnazg/blob/v0.3.1/docs/releases.md#native-macos-arm64-setup). This experimental download is ad-hoc signed and lacks Developer ID signing and notarization. |
| Control an existing Android device or emulator on Linux or macOS | [v0.3.1 downloads and checksums](docs/releases.md#install-a-published-release) and [external device setup](docs/releases.md#external-android-setup). Use a matching host and agent. |
| Try the latest workflows or bring your own observer | [Build from source](#build-from-source). The examples and new workflows below use this checkout. |

GitHub labels the older **v0.1.0** stable release “Latest”. The packaged
**v0.3.1** prerelease includes the five core tools. The **v0.4.0** work in
this checkout is a release candidate. [Release details](docs/releases.md)

## Five things to try

1. **Drive an app.** Read the UI tree, tap a test ID, type text and inspect the
   next screen. The [Android MCP tools](docs/api.md) also provide screenshots,
   filtered logs and APK installation.
2. **Verify a goal.** Compare the screen, reopened data and API writes with
   [a goal defined before the agent acts](docs/workflow-goal.md). Your app must
   supply independent storage and API evidence for this optional check.
3. **Reproduce a failure.** See what happens when a reply is lost, Android
   kills the background process, or a trip to Help resets a search filter in
   the [Android notes fixture](docs/experience.md#check-outcomes-on-a-live-android-app).
4. **Split a suite across emulators.** Schedule [eight example journeys](docs/parallel-testing.md)
   on dedicated test devices and verify the results offline.
5. **Investigate a regression.** [Review a changed selector](docs/workflow-controls.md)
   or [search for the first failing revision](docs/workflow-regression.md)
   with your own build and check commands.

## Build from source

Install the [pinned Rust toolchain](rust-toolchain.toml) via rustup. The
workflows also need Python 3.10+. Building Android APKs requires Java 17,
Android SDK platform 35 and platform-tools. [Framework fixtures](fixtures/README.md)
also use the Node version in [.nvmrc](.nvmrc) and npm.

```sh
cargo build --release --locked
./target/release/ashnazg workflow --help
```

For external Android, use a dedicated test device. Follow the [agent setup](agent-android/README.md)
to install the APKs, forward the loopback port and start instrumentation.
Only one automation tool can own Android UiAutomation at a time. Keep port
7777 local and the session token private.

Configure your MCP client to run `./target/release/ashnazg mcp` using an
absolute path, the selected `ANDROID_SERIAL` and the same ephemeral
`ASHNAZG_TOKEN` as instrumentation. The standard tools are `ui_snapshot`,
`ui_act`, `ui_screenshot`, `app_logs` and `app_install`. Compose apps must
enable `testTagsAsResourceId` to expose test tags as resource IDs.

## What has been tested?

[Validation results](docs/validation.md) cover specific Android fixtures,
including Compose and React Native. The [100-task Android and iOS catalog](docs/workflow-devicepack.md)
defines evaluation cases. Each device result requires its own execution evidence.

The [macOS iOS Simulator probe](platform/ios/README.md) and [Linux iOS research](research/x86sim/README.md)
are separate experiments. Supply your own authorized Apple runtime and app.
The Android VM does not include them.

[All guides](docs/guide.md) · [Source workflows](docs/workflows.md) ·
[Contributing](CONTRIBUTING.md) · [Report a security issue](SECURITY.md) · [MIT license](LICENSE)
