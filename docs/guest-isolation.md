# Android guest and branch isolation

The two runners use the Ashnazg capacity ledger and two distinct, disposable,
headless API 35 x86_64 Android emulators. Use clean test profiles with no
accounts or desktop clipboard synchronization. Both workers install test
packages and reset their own fixture. The clipboard check uses disposable
synthetic values. A shared development emulator or phone is unsuitable.

## Prepare the test inputs

Use the Android SDK and Node versions from [the fixture build](../fixtures/README.md).
Run from the project root in Bash. An existing private state directory should
be reused across the probes so that the offline checker can read both receipts.

```bash
set -eu
umask 077
export ASHNAZG_STATE_ROOT="$(mktemp -d)"
out="$(mktemp -d)"
cargo build --release --locked --bin ashnazg
(cd agent-android && ./gradlew :agent:assembleDebug :fixture:assembleDebug)
(cd fixtures/reactnative && npm ci)
(cd fixtures && ./gradlew :reactnative:assembleMetro :reactnative:lintMetro)
common=(--binary target/release/ashnazg --serials "$FIRST_TEST_EMULATOR" "$SECOND_TEST_EMULATOR"
        --agent agent-android/agent/build/outputs/apk/debug/agent-debug.apk
        --fixture agent-android/fixture/build/outputs/apk/debug/fixture-debug.apk)
apk=fixtures/reactnative/build/outputs/apk/metro/reactnative-metro.apk
sha256sum "$apk"
```

Set `APPROVED_METRO_FIXTURE_SHA256` to the reviewed local build hash.
Each output directory must be new. Keep the state and private outputs together
until verification is complete.

```bash
python3 -B -m scripts.guest_isolation "${common[@]}" \
  --headless-without-clipboard-sync --output "$out/markers"
python3 -B -m scripts.metro_pair "${common[@]}" --apk "$apk" \
  --sha256 "$APPROVED_METRO_FIXTURE_SHA256" --output "$out/metro"
python3 -B -m scripts.isolation_report --state "$ASHNAZG_STATE_ROOT" \
  --markers "$out/markers" --metro "$out/metro"
```

## What the probes establish

The Native fixture uses five independent channels. A file, preferences,
synthetic account, mock token and clipboard marker must all match the same
epoch. The sibling initially sees empty state. Both guests reject a clear
using the other epoch and retain their original markers across an app
restart. Each clears its own data. The fixture presents status words only.
The account and token are synthetic application data. This does not qualify
Android AccountManager, a hardware keystore or a production identity provider.

The Metro build variant has a separate package. Each lease has independent
source, build cache, mock identity, endpoint mappings and evidence. Both
projects use the same pinned React Native dependencies. Each service builds
a different JS entry point, serves immutable bytes from loopback and returns
one session-specific synthetic user. The two guests can use identical local
ports because they have separate reverse tables. Existing reverse entries
are refused. Cleanup checks the target before removal.

The launcher reads a one-time digest from its private files, rejects
redirects and limits the download to 16 MiB. Only a verified JS file can
start React Native. A missing server, a sibling's valid bundle or a changed
expected asset hash must never reach the mock user. The positive launches
must overlap. Both banner and login are checked before and after each
screenshot, then checked again after the other guest is running.

The offline verifier rechecks the staged sources, APKs, served bundles,
identities, marker sequence, process totals and four PNGs. Receipts are
unsigned local evidence. The private directories contain synthetic
identifiers, mappings and images. Share only the redacted projections.
The service memory window is two seconds at rest. It excludes the whole
guest and cannot establish throughput or a per-worker memory budget.
