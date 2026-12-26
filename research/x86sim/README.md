# iOS simulator trial on x86_64 Linux

The source-built Ashnazg CLI bundles a Python adapter for the pinned x86Sim engine. No runtime, app, download, credentials or device data belongs in this checkout. Use a host authorized for the runtime and app. Keep the evidence folder private. Device logs and screenshots may contain app data.

For signed-out profile tests, see [app profiles](APP_PROFILES.md).

See the [rollout results](ROLLOUT.md), [guest-flow qualification](GUEST_QUALIFICATION.md) and the earlier [launch results and matched workload comparison](QUALIFICATION.md) for measurements and limitations.

## Setup

Use a short, new path on a local filesystem with space for the runtime, translation cache and snapshots. The launcher needs Linux user namespaces, a systemd user manager, cgroup v2 and Vulkan. The engine uses its own HOME and XDG directories, one device, a 12 GiB device scope, no device swap and a 6 GiB host reserve. A graphics helper outside the scope can consume additional memory. The trial checks the reserve during commands. It cannot guarantee an instantaneous free-memory floor.

Run these commands from this directory with Python 3.11 or newer. The package comes from the authorized Xcode installation. Use the same build of the app for both architectures.

```sh
umask 077
export X86SIM_TRIAL_ROOT=/path/to/short/private-root
mkdir -m 700 "$X86SIM_TRIAL_ROOT"
app=/path/to/App.app
./engine prepare-engine
./engine ctl xip applesim /path/to/XcodeSystemResources.pkg
systemd-run --user --scope -p MemoryMax=12G -p MemorySwapMax=0 ./engine runtime fetch 24B8117
systemd-run --user --scope -p MemoryMax=12G -p MemorySwapMax=0 ./engine aot update
./engine check --json
python3 verify_app.py "$app"
python3 split_app.py "$app" "$X86SIM_TRIAL_ROOT/paired"
```

The wrapper verifies the v0.13.1 AppImage against its pinned SHA-256 before extraction. Use a fresh private root if the extracted files were modified. The split step copies each original Mach-O slice, without platform conversion. It requires a universal DEV simulator app with an embedded JS bundle and matching framework slices. Verify the source signature on the build Mac. The host checks establish architecture and platform only.

For the tested Meer DEV revision, use a disposable copy of its mobile checkout on the build Mac. Apply the scene adapter in that checkout from the root with `patch -p1 < apps/mobile/scripts/ci/meer-scene.patch` before building DevRelease for the simulator. The original build failed UIKit launch on iOS 27.2 and the manifest alone produced a black screen. Keep the app, provisioning files and build logs outside this repository. See [trial results](REPORT.md) for the tested versions and limitations.

For Mapbox, supply the project's public client configuration at bundle time. A pod download credential does not enable the map. The trial used a separate copy of the scene build, with an embedded Hermes export from the corresponding mobile sources. In a private copy of the mobile workspace with dependencies installed and `EXPO_PUBLIC_MAPBOX_TOKEN` already set, run the following after splitting the app. Here `App.app` stands for the tested Meer DEV bundle, `com.edufelip.meer.dev`. Use the actual filename throughout. The checkout, scene patch and build settings are specific to that app.

**Network access.** Set `DEV_API_BASE_URL` to the approved Meer DEV endpoint for the app export. Neither that variable nor `EXPO_PUBLIC_API_BASE_URL` redirects the host readiness probes. The smoke and extended guest flows both use `ios-linux-sim-guest-smoke`. Before app launch, [wait_for_dev_api](trial.py#L210-L224) contacts the fixed GuiaBrechó DEV host at `/actuator/health` and `/mobile/config`. Inspect those destinations and obtain authorization for that service before running either flow. Skip both flows if you lack access.

```sh
: "${EXPO_PUBLIC_MAPBOX_TOKEN:?missing public client configuration}"
export EXPO_PUBLIC_ENV=dev EXPO_PUBLIC_API_ENV=dev
export DEV_API_BASE_URL="${DEV_API_BASE_URL:?set the authorized DEV API URL}"
export EXPO_PUBLIC_API_BASE_URL="$DEV_API_BASE_URL"
mkdir -m700 "$X86SIM_TRIAL_ROOT/mapapp"
node_modules/.bin/expo export --platform ios --max-workers 2 --clear --output-dir "$X86SIM_TRIAL_ROOT/map-export"
copy="$X86SIM_TRIAL_ROOT/mapapp/App.app"
cp -a "$X86SIM_TRIAL_ROOT/paired/arm64/App.app" "$copy"
cp "$X86SIM_TRIAL_ROOT"/map-export/_expo/static/js/ios/*.hbc "$copy/main.jsbundle"
"$X86SIM_TRIAL_ROOT/state/data/x86sim/app/0.13.1/bin/rcodesign" sign "$copy"
```

The export must use compatible Hermes bytecode and the same native resources. The tested revision uses bytecode version 96. This procedure does not build native libraries or replace assets. Run the next commands from this directory.

## Darling namespace preflight on Linux

The engine pins Darling to user namespace mode. Before a trial or session creates a device, `check` verifies that the runner can create private user and mount namespaces, then create a PID namespace and mount a private proc filesystem. Either failure stops startup with `Darling user namespace preflight failed`. Run the check as the runner account in its normal service context. A desktop shell may have a different AppArmor profile.

### Optional Ubuntu runner helper for x86Sim 0.13.1

Use this only on a runner whose AppArmor policy blocks the stock probes. The application profile targets one root-owned, statically linked program. It runs without setuid or file capabilities. The system unshare binary and the host's global policy stay unchanged.

Build from this directory as the intended runner account after preparing the AppImage. The binary embeds the account UID, canonical cache path and Darling build ID. Keep the build artifact private. For a fresh installation, review the helper and profile before installing them as an administrator.

```sh
stage=$(mktemp -d)
./build-userns.sh "$stage/unshare"
dest=/usr/local/libexec/ashnazg-x86sim
sudo install -d -o root -g root -m 0755 "$dest"
sudo install -o root -g "$(id -g)" -m 0750 "$stage/unshare" "$dest/unshare"
sudo install -o root -g root -m 0644 ashnazg-x86sim-userns /etc/apparmor.d/ashnazg-x86sim-userns
sudo apparmor_parser -a -T /etc/apparmor.d/ashnazg-x86sim-userns
./engine check --json
```

The engine selects the helper only for a matching account, root and build. Other installations use their usual PATH and must pass the same probes. The helper handles only the two probes and the per-build holder used by Darling. It ignores the supplied shell program and runs no external commands. The holder binds the prepared Darling tree over `/opt` in its private mount namespace, publishes its PID and waits for termination. The upstream launcher reuses the holder across trials. No device is created by either probe.

Repeat the compatibility check after upgrading Darling. To retire this helper, first drain the associated sessions, then unload its profile using `sudo apparmor_parser -R /etc/apparmor.d/ashnazg-x86sim-userns` and remove only the two files installed above.

## Install the CLI

After preparing the root, run these commands at the Ashnazg repository root with the pinned Rust toolchain. Install into a new directory. The installer refuses to overwrite a previous version. The default location is `$HOME/.local/opt/ashnazg-x86sim`. The root file is for the canary script. Set the environment variable or supply `--root` to the CLI itself.

```sh
cargo build --release --locked
research/x86sim/install-cli.sh
prefix=$HOME/.local/opt/ashnazg-x86sim
cli=$prefix/bin/ashnazg
(cd "$prefix" && sha256sum -c --quiet SHA256SUMS)
"$cli" x86sim check
"$cli" x86sim list
"$cli" x86sim trial --app "$X86SIM_TRIAL_ROOT/mapapp/App.app" --performance --count 3 --wait-for-host 1200
```

The performance mode times the initial boot, disk copy of a stopped empty device, boot of that copy, reboot of the original, installation, first launch and relaunch after a verified process exit. It never copies a signed-in app or shares devices across trials. The copy is deleted before the original is restarted. Both launches must reach interactive login with the same installation.

For a single interactive session, the root marker and private device nonce must agree. The trial runner refuses to share the root with an interactive session. Run `session stop` again after an interrupted stop. The command checks residual processes, paths, ports, cgroups and the device inventory before clearing the marker. Avoid sensitive input and keep the tree and PNG files private.

```sh
session() { "$cli" x86sim session "$@"; }
session start
trap 'session stop' EXIT
session install "$X86SIM_TRIAL_ROOT/mapapp/App.app"
session launch --target login-guest-cta
session status
session tree
session screenshot "$X86SIM_TRIAL_ROOT/login-$(date +%s).png"
session tap-id login-guest-cta
session stop
trap - EXIT
```

`session --help` lists coordinate gestures, hardware keys, text and URL actions. Gestures use framebuffer pixels. An OS confirmation may appear when opening a URL.

## Run

Choose one trial at a time. The guest commands below require authorization for the [fixed Meer DEV probes](trial.py#L210-L224) even if you change the app’s API settings.

```sh
app="$X86SIM_TRIAL_ROOT/mapapp/App.app"
python3 trial.py --app "$app" --warm
python3 trial.py --app "$app" --count 10
python3 trial.py --app "$app" --flow flows/ci-guest-smoke.json
python3 trial.py --app "$app" --flow flows/et634-key-by-key.json
python3 trial.py --app "$app" --map
python3 trial.py --app /path/to/KeyProbe.app
```

### Repeated guest check

The guest flow needs `curl` and permission to query the fixed GuiaBrechó DEV API described above. After installation the host probes the HTTPS health endpoint and the DEV configuration endpoint before starting the app. Each requires HTTP 200 in under two seconds with status UP or environment DEV respectively. Each probe can retry for up to 90 seconds. An unhealthy endpoint fails that trial before launch. Device creation, installation, launch and guest interactions are never retried by this check.

Capture begins after the probe. The app must complete its own unmocked HTTPS `GET /mobile/config` with HTTP 200 in under five seconds. Every captured configuration GET must meet that budget. A missing request, timeout in either log or nil Metal layer still fails the trial. The host warms DNS and the DEV service, so this exercise measures app startup against a ready backend.

For the 300-device qualification, prepare and enable the [DNS launcher](#dns-cache-for-the-guest-qualification) first. Run from this directory with a fresh private log and pin the executable and Hermes digests from the build being tested. The offline verifier reads the original log **and** the run directories it references. Retain failed attempts.

```sh
umask 077
app="$X86SIM_TRIAL_ROOT/mapapp/App.app"
log=$(mktemp "$X86SIM_TRIAL_ROOT/guest.XXXXXXXX")
python3 trial.py --app "$app" --flow flows/ci-guest-smoke.json \
  --count 300 --wait-for-host 7200 --quiet-host >"$log" 2>&1 &&
python3 qualify.py "$log" --count 300 --guest --require-dev-ready \
  --expect-meer-sha256 "${APP_SHA256:?set the expected app digest}" \
  --expect-hermes-sha256 "${HERMES_SHA256:?set the expected JS bundle digest}"
```

Use `--guest` alone to inspect older guest receipts that predate the probes. It checks any available readiness evidence and rejects partial proof. Use `--require-dev-ready` for new qualification runs.

### DNS cache for the guest qualification

The optional [resolver build](build-resolver.sh) uses an upstream Git repository containing x86Sim v0.13.1 at commit `46efe482e14ee0fe6d28aa325ed415954b0d06b6`. It checks the release AppRun digest, builds and tests a private CLI, and leaves the installed runtime and system resolver alone. Use an absolute path to the checkout, the pinned Rust toolchain, CMake and a C/C++ build toolchain. Run from the Ashnazg repository root after preparing the AppImage.

```sh
research/x86sim/build-resolver.sh "$X86SIM_TRIAL_ROOT/upstream"
(cd "$X86SIM_TRIAL_ROOT/resolver-v1" && sha256sum -c SHA256SUMS)
export ASHNAZG_X86SIM_DNS_CACHE=1
```

The [cache](guest_dns.rs) lives only in the device's mDNS service. It refreshes real A records for the DEV API and image host through the configured resolver. It respects the shortest TTL in the answer chain, caps it at 60 seconds, subtracts query time, and falls back to normal lookup when no fresh answer exists. No IP is hardcoded. Any cached answer still needs a guest query and a successful real app response. To return to the stock launcher, unset the variable between trials. The local build targets the CLI only. Use the original AppImage for the web hub.

### Extended guest and mock authentication

Use `--flow flows/ci-guest-extended.json` and `qualify.py LOG --count 1 --extended-guest` for the 55-step guest canary. The verifier checks the eight tab cycles, five distinct screenshots and DEV readiness. Where VoiceOver omits the Favorites or Profile wrapper, the receipt identifies a visible app-specific login control and two ordered localized texts. It never records a wrapper match for this alternative. The Profile scroll view still requires the exact ID or a verified ancestor path.

From the repository root use `ASHNAZG_BIN="$cli" bash research/x86sim/mock-auth.sh /path/to/mobile-checkout/apps/mobile` with the project's dependencies installed. This stages and signs a disposable DEV bundle and starts the project's local mock server. It requires a successful loopback configuration request before entering synthetic fixture text. The local server and staged app are removed on exit. No signup or email flow is used. Other SDKs in the app may still contact their services.

### Keychain control

Build KeyProbe with `KeyProbe/build.sh` on the Mac. Keep that original as the no-entitlement control. For the positive case sign a second copy using the bundled signing tool and the probe-only test identity.

```sh
signer="$X86SIM_TRIAL_ROOT/state/data/x86sim/app/0.13.1/bin/rcodesign"
mkdir "$X86SIM_TRIAL_ROOT/entitled"
"$signer" sign -e KeyProbe/entitlements.plist /path/to/KeyProbe.app "$X86SIM_TRIAL_ROOT/entitled/KeyProbe.app"
python3 trial.py --app "$X86SIM_TRIAL_ROOT/entitled/KeyProbe.app" --warm
```

The probe uses a random test value, a separate bundle ID and a hash in preferences. The trial requires a confirmed first write, a terminated process and matching read after relaunch. This checks process persistence in the probe's own access group. App sign-in and persistence across device reboot need separate tests.

### Run boundaries and evidence

Every invocation takes a nonblocking lock, requires an empty private device list and creates a uniquely named iPhone 17 Pro. A warm test stops the first boot and boots the same device again before installation. A counted test creates a fresh device for each attempt and stops at the first failure. With `--wait-for-host SECONDS`, the driver waits before allocating each trial for one-minute load below the available CPU count and at least 14 GiB available. Add `--quiet-host` to require load below 10, at least 16 GiB available and no other visible Actions worker. The check ignores idle listeners and the worker running this canary. Another job can start after admission, so the in-run memory guard stays active. This optional wait expires with an error. Every allocated trial still undergoes the engine admission checks. A successful install must be followed by LaunchServices registration, a foreground process and a visible app-specific accessibility element. A late registration after a CLI error still fails. App pre-translation is disabled to avoid a background queue spanning runs.

Evidence goes under `$X86SIM_TRIAL_ROOT/runs/ax*/`. Stage times in `result.json` are cumulative monotonic seconds from the start of that trial. Use differences for durations. `commands.jsonl` records per-command timing. `metrics.jsonl` samples cgroup memory, swap, CPU and readable process PSS. Graphics helper PSS is reported separately and can overlap the scope. Missing samples are unknown. Keep all failures when summarizing attempts. Exit 0 requires all automated checks to pass. Exit 2 can indicate inconclusive flow evidence or invalid arguments. Check the result file.

Search dispatches zero-padded decimal HID usages individually and waits for exact case-insensitive field equality before each next key. Single-digit CLI arguments type literal digits. For a populated Categories list, VoiceOver may expose only its cards. In that case the adapter verifies the exact list identifier on the inspector path of a visible app card.

The search flow checks the localized suggestion that is present, then requires both language variants to be absent from a full snapshot after Enter. The trial additionally verifies a single successful unmocked DEV store request with the exact case-insensitive query. The map test verifies the native view, swipes, taps Search Here and checks that the control disappears. It exits 2 pending visual review of the tiles, even after successful interaction.

DNS checks require both a launcher query with a positive answer and a real app HTTP 2xx for the same host. The resolver may use a local hosts file. Stream checks count HTTP 200s from the bundle's completed, error-free, unmocked requests. They check for timeouts in network and app logs and nil Metal layers in the app log. Missing resolver or Metal evidence makes those checks inconclusive. Inspect both map screenshots for actual map tiles, changes in landmarks and the Search Here control before accepting map rendering.

Stop and deletion are scoped to the created device. After an interrupted host process, inspect the run's name, `./engine device list --json`, the scope and current owner before using `./engine stop NAME` and `./engine device delete NAME --stop`. Do not remove a shared GPU helper or another run's state.

## Host checks

```sh
python3 -m unittest discover -s .
bash -n engine
sh -n KeyProbe/build.sh
```

These tests use synthetic Mach-O fixtures and recorded command shapes. The separate Ashnazg CLI tests cover readiness and cleanup. None substitute for a live install or a matched performance comparison.
