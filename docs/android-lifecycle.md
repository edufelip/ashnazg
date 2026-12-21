# Native Android lifecycle and local-link probe

`android_lifecycle_probe.py` exercises one explicitly disposable Native fixture
through the same `AndroidWorker` used by the Android suite. It is a bounded
journey, not a general Android compatibility test:

1. The worker performs its normal clean cold launch and the probe requires the
   exact `Ashnazg fixture`, `Count: 0`, `Frame count: 0` semantic state.
2. It sends Home once, requires `onPause` then `onStop`, and foregrounds the
   same activity once. `onRestart`, `onStart`, and `onResume` must be observed
   with the same fixture process ID.
3. It asks Android's package resolver to resolve the local-only
   `android.intent.action.VIEW` URI `ashnazg://fixture`, then sends that intent
   once without naming an activity. The resolver and `am start -W` output must
   both identify `dev.ashnazg.fixture/.MainActivity`; the resulting semantic
   tree must contain the app-owned `Deep link` route and the independent frame
   marker must still decode to zero.
4. It sends one MCP `back` action, requiring a settled accepted dispatch,
   `onPause`, an `onStop` marker, and `onRestart`/`onStart`/`onResume` in
   order. Android may deliver the stop callback before or after the resumed
   underlying activity, so the probe does not invent an ordering between those
   independent callbacks. The original home semantic state is still required.

Every mutation has one call site and is never retried after a transport,
dispatch, or settlement ambiguity. Lifecycle observations poll a bounded,
read-only ADB logcat dump that Android filters by the current fixture PID and
fixed `AshnazgFixture` tag; a missing or changed process identity fails closed.
Semantic and pixel reads may repeat for up to 12 seconds while a transition is
drawing. A decoded marker other than zero fails immediately.
Screenshots are decoded in memory; only their SHA-256, dimensions, snapshot
IDs, and the fixture-owned pixel-marker result are retained. No raw logs,
screenshots, credentials, URLs beyond the fixed local test URI, or guest paths
are written to the receipt.

Run it with a new private output directory and a named disposable emulator:

```sh
python3 -B scripts/android_lifecycle_probe.py \
  --disposable-serial emulator-#### \
  --binary target/release/ashnazg \
  --agent agent-android/agent/build/outputs/apk/debug/agent-debug.apk \
  --fixture agent-android/fixture/build/outputs/apk/debug/fixture-debug.apk \
  --output /private/output/android-lifecycle-<run>
```

The probe fingerprints its binary and APK inputs before acquiring the worker
and checks them again after teardown. A successful receipt reports `teardown:
clean`; otherwise the run is blocked. The crash buffer is read with `adb
logcat -b crash -d` and is never cleared. A package-scoped native crash is
retained and correlated to the nearest observed lifecycle markers without
assigning root cause. No matching crash is `unobserved`, not a clean or
compatibility pass; an unscoped crash makes the disposition `inconclusive`.

Host-only regression tests:

```sh
python3 -B -m unittest discover -s tests -p 'test_android_lifecycle_probe.py' -v
```

The fixture APK and host binary must already be built by the caller. This
source-only change does not run Gradle, ADB, an emulator, or any external URL
or service.
