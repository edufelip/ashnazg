# Real mobile agent devicepack

`devicepack` is the device adapter companion to the local semantic
`workflow benchmark`. It contains 100 stable tasks: 50 Android tasks and 50
iOS tasks. Every task has an explicit platform/app identity, reset contract,
action sequence, independent effect check, privacy policy and deadline.

The runner owns the checks. An agent's `done` message is never treated as
proof. Before every trial the adapter resets the app, records a reset digest,
and verifies the target identity. Each permitted action goes through the
platform adapter and is followed by a fresh observation. A task passes only if
the actual action sequence, target identity, observed effect, privacy policy,
cleanup and deadline all pass.

## Evidence boundary

The synthetic adapter is only a protocol and scorer test. Its receipt says
`execution_kind: "synthetic_fixture"`, `fixture_results: true`, and
`device_evidence: false`; its score is `qualification: "synthetic_only"` and
`device_proof: false`. It must not be used to report mobile-agent performance.

The Android fixture smoke path is also deliberately not device proof. It uses
the real Android emulator, ADB, `DeviceHarness`, and MCP host, but the app is
the owned `dev.ashnazg.fixture`; its receipt keeps `fixture_results: true` and
`device_evidence: false`. A non-fixture Android app is reported as
`real_android` only when its package, emulator serial and boot identity are
verified by ADB. iOS uses a booted Simulator UDID, `xcrun simctl`, and an
explicit JSONL bridge command; it is simulator evidence, not physical iPhone
evidence.

## Owned Android CI smoke task

The owned CI invocation is run while the disposable emulator supervisor owns
`ANDROID_SERIAL` (after APK build and before the supervisor stops the guest):

```sh
GIT_TERMINAL_PROMPT=0 python3 -B -m scripts.workflows devicepack run \
  --execute --config examples/workflows/devicepack-android-ci.json
```

The config sets `adapter=android`,
`android.counter.increment-once`, `app_id=dev.ashnazg.fixture`, the existing
agent/fixture APK paths, and the owned `devicepack_agent.py` protocol fixture.
It writes `artifacts/devicepack/android-fixture.json`. The supervisor overrides the output path and serial, then checks the score. A passing run establishes one counter task on that emulator.

For a manually selected disposable emulator, use the same command after
building the existing APKs, with an explicit serial and binary in a private
config. `--execute` is mandatory. Physical Android serials and guessed devices
are rejected.

## Prepare the target

Use only owned, disposable installations. The Android adapter clears the selected package. The iOS adapter uninstalls and reinstalls the selected bundle. Both changes delete local data. Review the agent command and app before passing `--execute` on the command line. A configuration file cannot enable execution.

The catalog defines 50 tasks per platform. Run `devicepack list` to inspect the exact actions, identifiers and expected labels. Use one app per invocation. The Android counter uses the native fixture. The two Android framework tasks target the repository's Compose counter and React Native input. Install the corresponding APK and select `android.framework.increment` or `android.framework.unicode` with the matching app ID. These remain fixture trials.

Other tasks require an instrumented test app. Replace the generic catalog package with the app ID on the command line. Android receives the task ID in a `devicepackTask` intent extra. iOS receives the launch argument `-devicepackTask`. Seed the correct screen and use the [journey definitions](../scripts/workflows/journeys.py) to expose the required controls, such as `devicepack.search.query`, and one visible `devicepack.search.status` outcome. Use Android test tags or iOS accessibility identifiers. Use isolated demo accounts for authentication tasks. Keep all fixtures free of private data. A workflow definition does not establish that an arbitrary app implements those controls.

## Real Android app run

Supply the reviewed app APK when it is not already installed. The agent command
is a separate explicit process and receives only the public task, sanitized
observations and replies:

```sh
python3 -B -m scripts.workflows devicepack run --execute --adapter android \
  --serial "$ANDROID_SERIAL" --binary "$PWD/target/release/ashnazg" \
  --agent-apk agent-android/agent/build/outputs/apk/debug/agent-debug.apk \
  --fixture-apk agent-android/fixture/build/outputs/apk/debug/fixture-debug.apk \
  --app-id com.example.reviewed --app-apk /private/reviewed.apk \
  --agent-cmd python3 /private/reviewed-devicepack-agent.py \
  --tasks android.navigation.open-search --output /private/devicepack.json
```

Use a fresh private output path. Receipts retain digests, safe identifiers,
action records, timing, usage and effect proofs; screenshots, credentials and
secret-shaped values are not retained.

## iOS Simulator adapter

The iOS path requires both a booted UDID and an explicit bridge command. The
bridge speaks the same bounded JSONL request/response shape for `observe` and
`act`; `xcrun simctl` independently verifies the Simulator and app bundle
before every reset.

```sh
python3 -B -m scripts.workflows devicepack run --execute --adapter ios \
  --udid "$SIMULATOR_UDID" --app-id com.example.reviewed \
  --app-path /private/reviewed.app \
  --bridge-cmd /private/reviewed-simulator-bridge \
  --agent-cmd python3 /private/reviewed-devicepack-agent.py \
  --tasks ios.navigation.open-search --output /private/ios-devicepack.json
```

Supply an executable that accepts `--udid` and `--bundle-id`, reads one JSON object per line and returns a JSON object per request. An observe response must include visible nodes with identifier and text or value
and an `identity` object containing the observed `bundle_id` and simulator `udid`.
Missing or mismatched identity invalidates the observation. An act request contains the reviewed action under `action`. The bridge must check the active bundle and session before dispatch. The bridge is not inferred from a fixture or a model command. A missing bridge,
non-booted UDID, wrong bundle ID, changed target identity, stale action, or
unverified effect blocks the trial.

## Task listing and scoring

```sh
python3 -B -m scripts.workflows devicepack list
python3 -B -m scripts.workflows devicepack score /private/devicepack.json
```

The external agent protocol is intentionally small. The runner sends one
`task` message, the agent sends `call` messages for `observe` or `act`, and the
runner returns a reply containing a fresh sanitized observation. The final
`finish` claim is evaluated only after independent checks. Calls outside the
task action scope, wrong platform/app evidence, false completion, cleanup failures and deadline overruns prevent verified completion.

Agent usage messages can include integer input_tokens, output_tokens and optional cost_microusd alongside the model. These are agent-reported. Missing cost remains unknown. Retries count consecutive attempts of the same tool following an error. A runner-owned final read checks the exact expected value on a unique node after a completion claim. This establishes the specified UI result only. Use the [goal verifier](workflow-goal.md) for persistence and API checks.
