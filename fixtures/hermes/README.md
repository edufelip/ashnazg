# Standalone Hermes fixture

`make hermes-fixture` uses the React Native fixture's npm lock, Java host and
native toolchain. The optional Gradle module builds its own APK, application
ID, Metro entry point and bytecode. It writes `artifacts/fixtures/hermes.apk`
and prints its SHA-256. Review and retain the digest with the build record
before running the device check.

On an idle disposable Android emulator with the agent, Compose and React
Native APKs already built, run this command from the repository root.

```sh
umask 077
out=$(mktemp -d)
ANDROID_SERIAL="$TEST_EMULATOR" ASHNAZG_BIN="$PWD/target/release/ashnazg" \
  python3 -B scripts/integration.py --framework-fixtures \
  --bundle-fixture hermes "$APPROVED_SHA256" \
  --artifacts "$out/recordings" --output "$out/framework.json"
```

The runner checks the APK digest, package, single JS entry point and Hermes
library for each advertised ABI before using the emulator. It verifies the
installed APK and requires the unique JS marker `ashnazg.hermes.v1` at
counter values zero and one. The app emits this marker only on Hermes.
The same run exercises Unicode input, clearing and a screenshot. See the
[recorded result](../../docs/evidence/2026-12-21-waves/hermes.json).
