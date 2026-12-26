# Releases

## Available versions

- **Stable `v0.1.0`** provides host ZIPs and APKs for an explicitly configured
  external Android device. See the [stable release page](https://github.com/edufelip/ashnazg/releases/tag/v0.1.0).
- **[Public prerelease `v0.3.1`](https://github.com/edufelip/ashnazg/releases/tag/v0.3.1)** provides the Apple Silicon native VM
  path and the Linux x86_64 external-device path. Its public cold-acquisition
  and network-denied warm-restart evidence is in the [release evidence](https://github.com/edufelip/ashnazg/blob/main/docs/evidence/public-runtime-0.3.1/README.md).
- **Source candidate `0.4.0`** exists in the current checkout, but has no tag,
  GitHub release, or downloadable asset. Do not use a `v0.4.0` download URL.

## Install a published release

Choose one host below. Start in a new, empty directory. **Stop on any error.**
Verify the archive checksum before extraction. On macOS, read
[the signing details](#macos-trust-and-signing) before opening either executable.

### Apple Silicon macOS native path

```sh
(
  set -e
  curl -fLO https://github.com/edufelip/ashnazg/releases/download/v0.3.1/ashnazg-v0.3.1-macos-aarch64.zip
  curl -fLO https://github.com/edufelip/ashnazg/releases/download/v0.3.1/SHA256SUMS
  awk '$2 == "ashnazg-v0.3.1-macos-aarch64.zip" {print}' SHA256SUMS | shasum -a 256 -c -
  mkdir ashnazg-v0.3.1
  unzip ashnazg-v0.3.1-macos-aarch64.zip -d ashnazg-v0.3.1
)
```

Set the absolute path of the extracted executable in your MCP client.

```json
{
  "mcpServers": {
    "ashnazg": {
      "command": "/absolute/path/ashnazg-v0.3.1/bin/ashnazg",
      "args": ["mcp"]
    }
  }
}
```

Leave `ASHNAZG_TOKEN` absent to select the owned VM. First use downloads the
matching runtime and pinned Android image. Later sessions reuse the verified
cache and persistent disk. Host ADB, aapt, and Android SDK setup are not
required. MCP initialization can finish before the VM is ready, so a tool
response that reports startup in progress can be retried.

### Linux x86_64 external-device path

```sh
(
  set -e
  curl -fLO https://github.com/edufelip/ashnazg/releases/download/v0.3.1/ashnazg-v0.3.1-linux-x86_64.zip
  curl -fLO https://github.com/edufelip/ashnazg/releases/download/v0.3.1/SHA256SUMS
  awk '$2 == "ashnazg-v0.3.1-linux-x86_64.zip" {print}' SHA256SUMS | sha256sum -c -
  mkdir ashnazg-v0.3.1
  unzip ashnazg-v0.3.1-linux-x86_64.zip -d ashnazg-v0.3.1
  ./ashnazg-v0.3.1/bin/ashnazg --help
)
```

For the stable external-device path, use the matching `v0.1.0` ZIP from the
[stable release page](https://github.com/edufelip/ashnazg/releases/tag/v0.1.0).
The archive layout and Android setup below are the same. The stable package
does not include the native runtime catalog or helper.

### External Android setup

Run these commands **inside the extracted directory** (for example,
`cd ashnazg-v0.3.1`). Use an Android 14/API 34 or newer test device with
ADB and Python 3 on the host. A previous
release or development build can use a different debug certificate. Android
may reject an update in place, so use a fresh test device or remove only the
old Ashnazg test packages before reinstalling.

1. Verify the extracted archive with `sha256sum -c SHA256SUMS` on Linux or
   `shasum -a 256 -c SHA256SUMS` on macOS.
2. Run `bin/ashnazg --help` on the matching host.
3. Select one Android 14 or later device with `ANDROID_SERIAL`, then install
   the fixture and agent APKs.

```sh
export ANDROID_SERIAL=emulator-5554  # Replace with your device from adb devices.
adb -s "$ANDROID_SERIAL" install -r android/fixture-instrumentation.apk &&
adb -s "$ANDROID_SERIAL" install -r android/agent-instrumentation.apk
```

4. Release your own competing UiAutomation sessions. If another user owns
   the device, choose another device. In the same shell, start the agent
   with a fresh token and an exclusive forward.

```sh
export ASHNAZG_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
adb -s "$ANDROID_SERIAL" forward --no-rebind tcp:7777 tcp:7777 &&
adb -s "$ANDROID_SERIAL" shell am instrument -w -e token "$ASHNAZG_TOKEN" \
  dev.ashnazg.agent/dev.ashnazg.agent.AgentInstrumentation
```

The instrumentation command stays running. Configure the MCP client to launch
the absolute extracted `bin/ashnazg mcp` path with the same `ASHNAZG_TOKEN` and
`ANDROID_SERIAL` values. Stdio carries MCP messages, not an interactive
prompt. Keep ADB forwards and tokens private. When finished, stop
instrumentation and remove only the forward you successfully created.

```sh
adb -s "$ANDROID_SERIAL" forward --remove tcp:7777
```

For HTTP transport and tool limitations, see the [API guide](https://github.com/edufelip/ashnazg/blob/main/docs/api.md).
Package provenance is recorded in `manifest.json`. Use its `source_sha` to
inspect the exact source revision.

### macOS trust and signing

The [signature inspection](https://github.com/edufelip/ashnazg/blob/main/docs/evidence/public-runtime-0.3.1/package-verification.json)
shows ad-hoc signatures on **both** v0.3.1 executables. The helper also carries
the `com.apple.security.virtualization` entitlement. Neither executable has a
Developer ID signature or notarization. The checksum detects a changed
download but cannot authenticate the publisher. If Gatekeeper blocks the
software, follow your organization's policy. Leave system protections enabled.

### Linux hosts

Use the x86_64 Linux host ZIP with an external device. The Linux ARM64 guest
archive runs inside the Apple Silicon VM. The ReDroid pool and iOS-on-Linux
experiments have separate prerequisites in the source tree.

## v0.4.0 source candidate

Build from [the checkout](https://github.com/edufelip/ashnazg/blob/main/README.md#build-from-source)
to try [isolated sessions](https://github.com/edufelip/ashnazg/blob/main/docs/sessions.md),
[parallel suites](https://github.com/edufelip/ashnazg/blob/main/docs/parallel-testing.md)
and [action scopes](https://github.com/edufelip/ashnazg/blob/main/docs/api.md#session-action-scopes).
The candidate embeds `workflow` and its Python modules in the host executable.
Install Python 3.10+ to run it. Example inputs and app adapters can require
a checkout or separate files. The published v0.3.1 package predates this command.

Use a matching host and agent. A command listed as `released` by
`ashnazg capabilities` may still need a local runtime or device.

## Maintainer candidate checklist

### Prepare, qualify, publish

The workflow uses `.github/release-notes.md.in` for both the packaged
`README-SETUP.md` and the release body. Keep that file pinned to the
candidate. Update this public guide, its download test, the landing page
and the root README only after verifying the published assets.

1. Merge the reviewed packaging change and require the exact main commit's
   `Quality` workflow to pass. It checks that
   `runtime/microvm/sources.lock.json` describes
   `runtime/microvm/packages.lock.json`. The [guest package guide](https://github.com/edufelip/ashnazg/blob/main/docs/guest-packages.md#collect-the-package-sources)
   explains how to collect sources when that lock is stale. Run
   `ashnazg capabilities --json` and confirm that no packaged command remains
   `source_only`.
2. Dispatch `Release` on main with `operation=prepare`. This builds and verifies
   one matching set and retains `release-prepared-v0.4.0-<source-sha>` for 30
   days. Preparation cannot publish.
3. Download the candidate, verify `SHA256SUMS`, and run
   `scripts/runtime_release.py verify`. Run CLI/VM acceptance against those
   unchanged bytes. Retain
   `docs/evidence/runtime-release-0.4.0/receipt.json` with the source SHA,
   prepare run ID, candidate hash, and passed EOF, idle SIGTERM, and
   in-flight SIGTERM modes.
4. Create `v0.4.0` at the candidate's exact source commit. A tag push does not
   rebuild or publish.
5. Dispatch `Release` on main with `operation=publish`, the successful
   `prepared_run_id`, and `acceptance_commit`. The workflow checks the
   source, main, Quality, tag, and acceptance-to-candidate bindings before it
   republishes the accepted bytes as an experimental prerelease.
6. Verify the public catalog and assets. Run production cold acquisition in a
   fresh owned home and warm offline reuse separately. Publication,
   CLI/VM acceptance, and clean-machine behavior each need their own receipt.

### Before distributing a Developer ID build

The current workflow produces ad-hoc builds. To change that, integrate
[Apple’s notarization process](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution)
into preparation **before** freezing artifacts for acceptance.

1. On a protected Mac runner, sign the host and helper using a Developer ID
   Application identity, hardened runtime and secure timestamps. Preserve
   the helper's virtualization entitlement. Verify both signatures,
   entitlements and Team IDs.
2. Submit the signed distribution archive using `xcrun notarytool`. Require
   acceptance and retain the submission ID and log privately. A ZIP cannot
   carry a stapled ticket. Check Gatekeeper behavior on a clean Mac.
3. Generate the catalog, manifests and checksums from the final signed
   artifacts. Requalify the exact bytes, including the standalone helper.
   Never modify an accepted candidate in place.
