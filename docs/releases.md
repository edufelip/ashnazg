# Releases

## v0.4.0 experimental native runtime

The `v0.4.0` prerelease follows [v0.3.1](https://github.com/edufelip/ashnazg/releases/tag/v0.3.1), whose released macOS host passed [public cold acquisition and a network-denied warm restart](https://github.com/edufelip/ashnazg/blob/v0.4.0/docs/evidence/public-runtime-0.3.1/README.md). Version 0.3.2 was prepared in source but never tagged or published, so its fixes ship here. The candidate workflow builds the host package and native runtime from one exact main commit and publishes the accepted bytes unchanged.

### What is new in the packaged host

- **Isolated Android sessions.** [`session`](https://github.com/edufelip/ashnazg/blob/v0.4.0/docs/sessions.md) gives each owner a separate lease. [`capacity`](https://github.com/edufelip/ashnazg/blob/v0.4.0/docs/sessions.md) reports and reserves local slots. On macOS it always reports one.
- **Pinned test runs.** `run`, `test` and `verify` plan, execute and re-check [Android fixture suites](https://github.com/edufelip/ashnazg/blob/v0.4.0/docs/parallel-testing.md), including split and repeated runs.
- **MCP tools.** `ui_act` can wait for a visible result with `expect`. Each action response includes `dispatch.outcome`, which tells a client when it must not retry. Targets can be limited to one row, dialog or ancestor. Snapshots support deltas and a size limit, and Android screenshots can be cropped to a target. With an external device, `mcp --ui-extensions` adds `ui_wait`. See the [API guide](https://github.com/edufelip/ashnazg/blob/v0.4.0/docs/api.md).
- **Action scopes.** An external Android session can be [limited to approved packages and operations](https://github.com/edufelip/ashnazg/blob/v0.4.0/docs/api.md#session-action-scopes). `explore-step` makes one bounded observation or tap under such a lease.
- **Offline inspection.** [`apk-doctor`](https://github.com/edufelip/ashnazg/blob/v0.4.0/docs/android-apk-doctor.md) examines an APK without a device. [`capabilities`](https://github.com/edufelip/ashnazg/blob/v0.4.0/docs/api.md#binary-capabilities) lists what the binary contains, what this host supports and what has been qualified.
- **Fixes first prepared for 0.3.2.** SpringBoard Open-sheet handling for iOS `deep_link`, host ADB relay rebinding across rapid VM restarts, tolerance of zero-byte install probes in the guest session, and clearer JSON-RPC errors in native CLI acceptance.
- **Newer guest packages.** BusyBox, OpenSSL, SQLite, Expat, libffi, libseccomp, Linux-PAM, XZ and Zstandard were updated since v0.3.1.

### Requirements that changed

- On an external Android device, uninstall `dev.ashnazg.agent` and `dev.ashnazg.fixture` before installing the APKs from this package. Release builds do not share a signing key, so Android rejects an update in place. Action scopes need a host and agent from the same release.
- A Linux development session that keeps its data has the same problem. [Remove the old APKs](https://github.com/edufelip/ashnazg/blob/v0.4.0/docs/ubuntu-development.md#upgrade-a-retained-session) before its first start with this package.
- On Apple Silicon, each release uses its own VM. Apps and data from an earlier release are not carried over. The old VM's directory stays under `~/Library/Application Support/ashnazg/native-mcp/`.
- `run`, `test`, `verify` and `pool` need Python 3 on the host. Executing a suite also needs Pillow for its pixel checks.

### What needs a source checkout

Check out the `v0.4.0` tag for the features below. The release ZIPs do **not** contain the files they need.

- **Python tools.** [`scripts.experience`](https://github.com/edufelip/ashnazg/blob/v0.4.0/docs/experience.md) covers outcome checks, failure analysis, agent evaluation, CI planning and offline previews. Run `python3 -m scripts.experience --help` from the repository root. The same guide covers the checks that run as separate modules, such as `scripts.pin_audit`. The [ideas index](https://github.com/edufelip/ashnazg/blob/v0.4.0/ideas/README.md) lists the plans first included in this version.
- **Experimental iOS backends for Linux x86_64.** `linux-sim`, `x86sim` and `mcp --linux-ios-root` are compiled into the Linux host but run scripts from `research/`. Outside a checkout, point `ASHNAZG_LINUX_IOS_ROOT` or `ASHNAZG_X86SIM_HOME` at them. Apple's simulator runtime is not included.
- **Experimental ReDroid pool.** `pool` is opt-in on Linux. Operations that change the pool need a [Binderfs bootstrap](https://github.com/edufelip/ashnazg/blob/v0.4.0/docs/redroid-pool.md) compiled from `runtime/redroid/binder_bootstrap.c`.

### Known limits

- Session and suite results come from dedicated Android fixtures. The [wave audit](https://github.com/edufelip/ashnazg/blob/v0.4.0/docs/evidence/2026-12-21-waves/README.md) separates device results from offline checks and lists the open work. The ReDroid pool, hosted Android adapters and iOS pool have no live qualification.
- The `scripts.experience` checks were developed on synthetic inputs. The [ideas index](https://github.com/edufelip/ashnazg/blob/v0.4.0/ideas/README.md) keeps a plan `In review` while a step still needs a real app, browser, machine or person. The [durable result check](https://github.com/edufelip/ashnazg/blob/v0.4.0/ideas/b-outcomes/B01-durable-result.md) and the [detour check](https://github.com/edufelip/ashnazg/blob/v0.4.0/ideas/e-exploration/E02-detour-invariant.md) are two examples.
- `released` in `ashnazg capabilities` means that a command ships in the package. It is not a qualification result. The command checks the operating system and architecture, not whether Python or a backend's files are installed.

### Package contents

The candidate contains Linux x86_64 and macOS ARM64 host ZIPs, a Linux ARM64 guest archive, the ad-hoc signed macOS ARM64 `ashnazg-vm` helper, agent/fixture APKs, a source-and-notice sidecar, the schema-1 runtime catalog, `candidate.json`, and download `SHA256SUMS`. The macOS ZIP also includes `bin/ashnazg-vm` and the XcodeGen iOS Simulator fixture sources under `platform/ios/` so `bin/ashnazg mcp --ios-fixture` and `bin/ashnazg mcp --ios-app` work from an extracted release archive without setting `ASHNAZG_IOS_FIXTURE_SOURCE` (provided `xcodebuild`, `xcrun simctl`, and `xcodegen` are installed). Both ZIPs include original host-dependency notice texts in `THIRD-PARTY-NOTICES.tar.xz` alongside the project MIT license. Catalog artifacts and the host build stamp identify the same full source SHA; generated catalogs are release outputs rather than committed source inputs.

On Apple Silicon macOS, the released `bin/ashnazg mcp` selects its owned VM when `ASHNAZG_TOKEN` is absent. It downloads missing catalog-bound artifacts to a private cache, starts the helper, installs the agent through guest ADB, and serves MCP. Host Android SDK tools are not required for this path. An explicitly supplied `ASHNAZG_TOKEN` retains the external Android setup below. Linux packages continue to use an explicitly configured external Android device.

The helper carries the `com.apple.security.virtualization` entitlement and an ad-hoc signature. Host/helper binaries are not Developer ID signed or notarized; ordinary macOS security approval may be required. Debug-signed Android instrumentation and the experimental guest are development tools. SHA-256 verification supplies download integrity, not an independent publisher signature or intrinsic binary-to-source proof.

The source sidecar retains upstream package sources, pinned packaging recipes/support files, license/notice material, project sources and kernel configuration/source, with a manifest binding the installed-package inventory to the prepared guest. ReDroid is downloaded at first boot and its OCI image is excluded from the distributed guest/source assets. Declared package license values and retained source evidence do not constitute a legal-clearance claim.

### Native macOS ARM64 setup

Download and verify the host ZIP in a new directory:

```sh
curl -fLO https://github.com/edufelip/ashnazg/releases/download/v0.4.0/ashnazg-v0.4.0-macos-aarch64.zip
curl -fLO https://github.com/edufelip/ashnazg/releases/download/v0.4.0/SHA256SUMS
awk '$2 == "ashnazg-v0.4.0-macos-aarch64.zip" {print}' SHA256SUMS | shasum -a 256 -c -
mkdir ashnazg-v0.4.0
unzip ashnazg-v0.4.0-macos-aarch64.zip -d ashnazg-v0.4.0
```

Configure your MCP client with the extracted executable's absolute path:

```json
{
  "mcpServers": {
    "ashnazg": {
      "command": "/absolute/path/ashnazg-v0.4.0/bin/ashnazg",
      "args": ["mcp"]
    }
  }
}
```

Leave `ASHNAZG_TOKEN` absent to select the owned VM. First use downloads the matching runtime and pulls its pinned Android image; later sessions reuse the verified cache and persistent disk. Host ADB, aapt, and Android SDK setup are not required. MCP initialization completes before the VM is ready; a still-starting tool response can be retried. Stdio carries protocol messages, not an interactive prompt. Close an existing native session before starting another on the default ports. Ordinary macOS security approval may be required for the ad-hoc signed, non-notarized binaries.

### Prepare, qualify, publish

1. Merge the reviewed packaging change and require the exact main commit's `Quality` workflow to pass. Confirm that `package_inputs.package_lock_sha256` in `runtime/microvm/sources.lock.json` matches the SHA-256 of `runtime/microvm/packages.lock.json`. If it does not, collect the sources, recipes and notices for the new packages first, because the candidate job refuses a stale source lock. The repository has no collection script yet. [Guest packages](https://github.com/edufelip/ashnazg/blob/v0.4.0/docs/guest-packages.md#current-authenticated-snapshot) records the current state. Also run `ashnazg capabilities --json` and confirm that no packaged command is still `source_only`.
2. Dispatch `Release` on main with `operation=prepare`. This builds a single matching set, verifies it, and retains `release-prepared-v0.4.0-<source-sha>` for 30 days. Preparation cannot publish.
3. Download that candidate, verify `SHA256SUMS` and run `scripts/runtime_release.py verify`. Run the real CLI/VM acceptance against its unchanged bytes. Retain `docs/evidence/runtime-release-0.4.0/receipt.json` and supporting evidence on main, including source SHA, prepare run ID, candidate hash and passed EOF, idle SIGTERM and in-flight SIGTERM modes.
4. Create `v0.4.0` at the candidate's exact source commit. Tag pushes do not rebuild or publish.
5. Dispatch `Release` on main with `operation=publish`, the successful `prepared_run_id`, and `acceptance_commit`. The workflow checks the source/main/Quality/tag binding, verifies the retained acceptance-to-candidate hash and republishes those exact prepared bytes as an experimental prerelease. It refuses an existing release rather than replacing accepted assets.
6. Verify the public catalog/assets, then run production cold acquisition in a fresh owned home and warm offline reuse separately. Publication, CLI/VM acceptance and clean-machine behavior require their own receipts. Then update the version links and the unreleased-features note in `README.md`.


## v0.1.0 package contents

The v0.1.0 release workflow produces two deterministic ZIP archives, one built on the current Linux runner and one on the current macOS runner. Each archive's filename and `manifest.json` state the runner's actual OS and CPU architecture; the build does not cross-compile or claim support for other host architectures.

Each ZIP contains:

- `bin/ashnazg`: the Rust host executable built in release mode for the named platform.
- `android/agent-instrumentation.apk` and `android/fixture-instrumentation.apk`: the agent instrumentation package and its Android fixture app, built from this commit. These are not unrelated Compose or React Native sample APKs.
- `LICENSE` and `README-SETUP.md` with installation guidance.
- `manifest.json` with version, exact source commit, actual runner platform, file sizes, and per-file SHA-256 values.
- `SHA256SUMS` with SHA-256 values for the packaged payload and manifest.

The APKs use a generated Android debug signing key; they are not production releases. The host executables are not Developer ID signed or notarized. No publisher signing identity or cross-architecture compatibility is claimed. They require Android 14 (API 34) or later and are intended for the Ashnazg agent/test setup.

The historical 0.1.0 package does not carry a matching native runtime distribution. Use the 0.4.0 candidate/release process above for the native path.

## Installing

1. Download the ZIP matching the host operating system and architecture shown in its filename and manifest, then extract it.
2. Verify the checksums from the extracted directory with `sha256sum -c SHA256SUMS` on Linux or `shasum -a 256 -c SHA256SUMS` on macOS.
3. Run `bin/ashnazg --help` on the matching host.
4. Select one Android 14 or later device explicitly with `ANDROID_SERIAL`, then install the fixture and agent APKs. A previous release or development build may use a different debug certificate; Android rejects an incompatible update. Use a fresh test device or remove only the old Ashnazg test packages before reinstalling.

```sh
export ANDROID_SERIAL=emulator-5554  # Replace with your test device from adb devices.
adb -s "$ANDROID_SERIAL" install -r android/fixture-instrumentation.apk
adb -s "$ANDROID_SERIAL" install -r android/agent-instrumentation.apk
```

5. Stop other tools using the selected device's UiAutomation connection. In a dedicated terminal, generate a fresh token and forward the guest socket without replacing an existing forward. Python 3 is used only to generate the token in this example.

```sh
export ASHNAZG_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
adb -s "$ANDROID_SERIAL" forward --no-rebind tcp:7777 tcp:7777
adb -s "$ANDROID_SERIAL" shell am instrument -w -e token "$ASHNAZG_TOKEN" \
  dev.ashnazg.agent/dev.ashnazg.agent.AgentInstrumentation
```

The instrumentation command stays running. Configure your MCP client to launch the absolute extracted `bin/ashnazg mcp` path with the same `ASHNAZG_TOKEN` and `ANDROID_SERIAL` environment values. Stdio carries MCP protocol messages, so an interactive shell is not an MCP client. The host connects to loopback port 7777; keep ADB forwards and tokens private. When finished, stop the instrumentation terminal and remove the forward you created with `adb -s "$ANDROID_SERIAL" forward --remove tcp:7777`.

For HTTP transport, tool schemas and limitations, see the [source API guide](https://github.com/edufelip/ashnazg/blob/main/docs/api.md). Package provenance is recorded in `manifest.json`; use its `source_sha` to inspect the exact source revision. On macOS, locally built unsigned binaries may require the normal system security approval before launch.

## Historical v0.1.0 release

The earlier v0.1.0 release shipped only host ZIPs and APKs with external-device setup. It did not provide the matching native runtime catalog, helper or guest. The version 0.4.0 workflow replaces that publication path; existing v0.1.0 release assets remain unchanged.
