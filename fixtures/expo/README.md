# Standalone Expo fixture

This Expo app tests the Android framework without Metro, remote services
or production data. Its package is `com.ashnazg.fixture.expo`. The runner
requires a single `bundle-sentinel` containing `ashnazg.expo.v1` before
tapping `engine-button`. The expected label advances from `Expo count: 0`
to `Expo count: 1`. The input supports the shared Unicode checks.

The npm lockfile pins Expo and its bare template to 54.0.38, React Native
to 0.81.5, React to 19.1.0 and `babel-preset-expo` to 54.0.12.

## Build offline

Use Node 24.15.0, Java 17, Android SDK platform 36, NDK 27.1.12297006
and populated npm and Gradle caches. Start from the checkout root.
The resulting APK runs on the API 35 x86_64 test guest.

```sh
set -eu
repo="$PWD"
export EXPO_OFFLINE=1 EXPO_NO_TELEMETRY=1 CI=1 NODE_ENV=production
cd "$repo/fixtures/expo"
npm ci --offline --include=dev --ignore-scripts --no-audit --no-fund
template_dir=$(mktemp -d)
trap 'rm -rf "$template_dir"' EXIT
npm pack --offline --pack-destination "$template_dir" \
  ./node_modules/expo-template-bare-minimum >/dev/null
template_tgz=$(find "$template_dir" -maxdepth 1 -name '*.tgz' -type f -print -quit)
test -n "$template_tgz"
node_modules/.bin/expo prebuild --platform android --no-install --template "$template_tgz"
(cd android && ./gradlew :app:assembleRelease --offline --no-daemon --max-workers=2 \
  -PreactNativeArchitectures=x86_64)
mkdir -p "$repo/artifacts/fixtures"
cp android/app/build/outputs/apk/release/app-release.apk "$repo/artifacts/fixtures/expo.apk"
cd "$repo"
sha256sum artifacts/fixtures/expo.apk
```

The generated native project and dependencies are ignored. The template
signs its release variant with a local debug keystore for testing.
Prepare a missing npm cache separately with an online
`npm ci --include=dev --ignore-scripts` before repeating the offline sequence.

## Run on a disposable test guest

Use the [Android fixture ladder](../../docs/android-fixture-ladder.md) to
prepare the agent and other fixtures. Set `ANDROID_SERIAL`, `ASHNAZG_BIN`,
`APPROVED_SHA256` and a fresh private `OUT` directory.

```sh
python3 -B scripts/integration.py --framework-fixtures \
  --bundle-fixture expo "$APPROVED_SHA256" \
  --artifacts "$OUT/recordings" --output "$OUT/framework.json"
```
