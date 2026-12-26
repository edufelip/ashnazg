# Native and WebView journeys

Use `ashnazg workflow hybrid` for one round trip in an app you own. The same plan works against a recorded fixture or an explicitly paired debug app. Start with the checkout's Python entry point.

```sh
p=examples/workflows
python3 -B -m scripts.workflows hybrid "$p/hybrid-help.json" --fixture "$p/hybrid-help-fixture.json"
python3 -B -m scripts.workflows hybrid "$p/hybrid-checkout.json" --fixture "$p/hybrid-checkout-fixture.json"
```

The first replay opens Help from Settings, views the returns policy and goes Back once. The second follows a simulated OAuth-style redirect through a fixture account, chooses pickup in a checkout form and returns to the cart without ordering. Both report `mode=fixture`. They make no device or network calls. Neither establishes provider login, payment, persistence or real device behavior.

## Plan and receipt

Review the plan before pairing. It names the debug package, one WebView context, an action budget up to 32 including Back, and ordered steps. Every step declares the expected marker **before** its action. The initial native tap opens the WebView. Embedded steps can tap a named control or choose a predefined option. Use distinct markers for consecutive screens. The final web step must go Back and the last observation must match the original native route with one stack entry.

Each web step pins an HTTPS origin, including any nondefault port. The optional `redirects` array lists the exact ordered **intermediate origins** permitted on entry to this step, up to eight. Omission allows none. DNS names are compared case-insensitively and port 443 is normalized. URLs with paths, credentials, query strings, fragments or wildcards are rejected. The driver must attest to a committed top-level frame, the same embedded context, a depth of two (native and web), and every redirect. A title cannot establish trust.

The host accepts only the named control advertised once by the trusted driver. Offline traces include a single allowed control for each recorded transition. Plans have no free text, JavaScript, arbitrary URLs, credentials, network endpoints or command lines. Use public test identifiers for markers, contexts, package names and fixture origins. Receipts include those values, a session digest, attempted action counts and the verified observations. They omit raw driver responses, page text, authentication material and unexpected destinations. `--output NEW_PATH` also creates a private JSON file. Keep its directory private.

Exit 0 means the expected return was observed, 1 means the journey failed or evidence was unavailable, and 2 means invalid inputs or an I/O problem. Missing observations never pass. A lost action reply may mean the action happened. Inspect the app before starting another run. Failure closes the host connection without retrying input or pressing Back on an untrusted screen.

## Android debug example

The [standalone app](../examples/workflows/hybrid-android/HybridActivity.java) has no Internet permission. It serves one static test page from its WebView client. It only permits opening Help, tapping the returns button and invoking the activity's Back handler. It checks the foreground activity, current view, committed URL and top-level DOM marker. The test observes the app's own Back behavior. System gesture routing and third-party browser windows are outside its scope.

Build offline from the repository root with JDK 17, zip, `ANDROID_HOME`, SDK platform 35 and Build Tools 35.0.0. The build creates a disposable signing key and prints the verified APK path. Use a fresh, dedicated API 34+ emulator with a working WebView provider. Only use a serial you control. Do not install the fixture on a shared or personal device.

```sh
set -eu
umask 077
p=examples/workflows
apk=$(sh "$p/hybrid-android/build.sh")
adb -s "${SERIAL:?set SERIAL to your dedicated emulator}" install "$apk"
adb -s "$SERIAL" shell am start -W -n dev.ashnazg.hybrid/.HybridActivity
```

After Settings is visible, pair once from the same shell. The proof is read from the debug app's private directory. Keep it out of source control, terminals and receipts. The following subshell removes only its own forward and temporary proof.

```sh
(
  set -eu
  umask 077
  private=$(mktemp -d)
  private=$(cd "$private" && pwd -P)
  port=
  cleanup() {
    if [ -n "$port" ]; then adb -s "$SERIAL" forward --remove "tcp:$port" || true; fi
    rm -f "$private/proof.json"
    rmdir "$private"
  }
  trap cleanup EXIT
  adb -s "$SERIAL" exec-out run-as dev.ashnazg.hybrid cat files/hybrid.json > "$private/proof.json"
  port=$(adb -s "$SERIAL" forward tcp:0 localabstract:dev.ashnazg.hybrid.debug)
  python3 -B -m scripts.workflows hybrid "$p/hybrid-help.json" --live \
    --port "$port" --proof-file "$private/proof.json"
)
```

The activity generates a fresh session ID and 256-bit key on creation and accepts one connection. Recreate the activity and retrieve a fresh proof for another run. Discard the disposable emulator and build directory when done. The workflow never starts or resets a device, creates a forward or acquires a pool lease. Pairing authenticates the debug instance. The caller remains responsible for exclusive ownership of the guest.

## Implementing another trusted debug bridge

Use `run(plan, adapter)` in [hybrid.py](../scripts/workflows/hybrid.py) for injected offline tests. The adapter supplies `exchange(command)` and `close()`. The CLI's live adapter is restricted to an explicitly supplied loopback port and an owner-only proof file containing `app`, `session_id` and a lowercase hex `key`. The client sends a random 64-character hex challenge, then receives a signed observation. Each subsequent command consumes exactly one observation. Frames are a lowercase hex HMAC-SHA256 followed by UTF-8 JSON and a newline. Sign the direction byte (`S` for observation or `C` for command), previous hex signature (initially the challenge) and exact JSON bytes. Use a new key per connection. Keep frames below 16 KiB. Authentication provides integrity only. Never put secrets in the frames.

Match the observation fields in the [checkout trace](../examples/workflows/hybrid-checkout-fixture.json). A command carries `op`, an `expected` observation, and, except for Back, a `target` and `navigation` array of allowed intermediate origins followed by the required destination. Recheck the current view and document at dispatch. Independently restrict test IDs to safe, reversible actions in the debug build. Enforce the navigation sequence **before** following each hop and reject popups, external intents and unexpected frames. Return a fresh observation after the UI settles. If the platform cannot establish these facts, stop. Host-side checks alone cannot prevent a navigation the app already allowed. Never expose the bridge to page JavaScript or ship it in production.
