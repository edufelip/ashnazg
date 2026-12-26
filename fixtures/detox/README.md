# Detox report fixture

These files add [Detox](https://wix.github.io/Detox/) to a throwaway copy of the
[React Native fixture](../reactnative), so that Detox, Jest and jest-junit write
real JUnit reports. The checked-in fixture keeps its own dependencies.

One test passes, one always fails, and one fails first and passes on its retry.
The saved reports are in [`examples/external/real`](../../examples/external/real),
with versions, commands and removed values in
[`provenance.json`](../../examples/external/provenance.json).

Ran on 2026-12-24 with Detox 20.51.4, Jest 29.7.0, jest-junit 17.0.0, React
Native 0.81.5 and an API 35 x86_64 emulator. iOS was not tried.

Set `COPY` to a new directory outside the repository and `DETOX_SERIAL` to the
emulator. Run from the repository root with Node, a JDK and the Android SDK set up.

```sh
export DETOX_SERIAL=emulator-5590 DETOX_DISABLE_TELEMETRY=1
git ls-files fixtures | tar cf - -T - | tar xf - -C "$COPY"
cp -r fixtures/detox "$COPY/detox-files"
cd "$COPY"
patch -p1 < detox-files/native.patch
app=fixtures/reactnative
mkdir -p $app/e2e $app/src/debug/res/xml $app/src/androidTest/java/com/ashnazg/fixture/reactnative
cp detox-files/detoxrc.js $app/.detoxrc.js
cp detox-files/jest.config.js detox-files/*.test.js $app/e2e/
cp detox-files/debug-AndroidManifest.xml $app/src/debug/AndroidManifest.xml
cp detox-files/network_security_config.xml $app/src/debug/res/xml/
cp detox-files/DetoxTest.java $app/src/androidTest/java/com/ashnazg/fixture/reactnative/
(cd $app && npm ci && npm install --save-dev --save-exact detox@20.51.4 jest@29.7.0 jest-junit@17.0.0)
(cd fixtures && ./gradlew --no-daemon -PreactNativeArchitectures=x86_64 \
  :reactnative:assembleDebug :reactnative:assembleDebugAndroidTest)
cd $app
RETRY_MARKER="$COPY/marker" JUNIT_DIR="$COPY/reports" JEST_JUNIT_UNIQUE_OUTPUT_NAME=true \
  npx --no-install detox test -c attached --cleanup --retries 1
```

The last command exits 1, because one test fails on purpose. Use a new
`RETRY_MARKER` path for every run.

`JEST_JUNIT_UNIQUE_OUTPUT_NAME=true` matters. Detox starts Jest again for a
retry, and jest-junit then replaces its first report by default, so the first
failure is lost. With the variable set, each execution leaves its own file. List
them in `report_paths`, oldest `timestamp` first. Set `executions` to how many times
Detox started Jest, which is 2 here. If a retry crashes, it leaves no file, and the
import can only show that if you did not count the files.
