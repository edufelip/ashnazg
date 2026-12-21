# Android framework fixture ladder

The ladder makes compatibility failures local and explicit. Its ordered rows
are Native, Compose, React Native, Hermes, Expo and the unmodified Meer DEV
APK. Each real APK is inspected before a backend is called: the report includes
the package, byte count, manifest digest, APK SHA-256 and ZIP entry count. A
known framework package mismatch blocks at the `input` stage. Missing optional
Hermes/Expo/Meer artifacts remain visible as blocked rows; an explicitly passed
Meer path that does not exist is rejected before the run starts.

The deterministic journey is:

```text
mock_login -> search -> home
```

Mock login is a documented local/mock service action, not production
authentication. The stages are `views`, `input`, `screenshot`, `bundle`,
`service` and `journey`. The first failed stage is retained as `first_failure`
and every later stage is `blocked`; failed mutations are not replayed.

## Current fixture inputs

| Row | Input | Expected package / evidence |
|---|---|---|
| Native | `agent-android/fixture/build/outputs/apk/debug/fixture-debug.apk` | `dev.ashnazg.fixture`; semantic counter and pixel marker |
| Compose | `fixtures/compose/build/outputs/apk/debug/compose-debug.apk` | `com.ashnazg.fixture.compose`; Compose tag, input, counter |
| React Native | `fixtures/reactnative/build/outputs/apk/debug/reactnative-debug.apk` | `com.ashnazg.fixture.reactnative`; testID, Hermes/Metro bundle, counter |
| Hermes | `artifacts/fixtures/hermes.apk` | `com.ashnazg.fixture.hermes` with a live JS engine marker |
| Expo | `artifacts/fixtures/expo.apk` | additional pinned input when available; bundled-JS sentinel |
| Meer DEV | run-plan supplied absolute APK | package, APK digest and unchanged source-checkout digest |

The Compose and React Native outputs are built under
`fixtures/{compose,reactnative}/build/outputs/apk/debug`. The [Hermes fixture](../fixtures/hermes/README.md)
uses the same lockfile with a separate entry point and application ID.
The [Expo row](../fixtures/expo/README.md) requires an independent build.
A successful Meer development client launch does not qualify that fixture.

## Existing project runners

`android_ladder.py` only constructs these commands; it never guesses a device
or dispatches one without an approved backend:

* `integration` — `scripts/integration.py`, with `--framework-fixtures` for
  Compose/React Native. This is the normal semantic/UI acceptance runner.
* `benchmark` — `scripts/agent_session_benchmark.py pair`, requiring the
  release/debug host binary, agent APK, fixture APK, private output directory
  and an explicit pair count. It measures matched sessions and is not a
  compatibility verdict by itself.
* `suite` — the existing `ashnazg test <suite> --workers N --split|--repeat
  --plan` command, requiring a frozen suite manifest before any serial is
  selected. Execution mode additionally requires explicit unique emulator
  serials; assertion IDs and cleanup receipts are preserved through
  `suite_evidence.py`.

Use `ProjectRunnerOptions` and `project_runner_command` to inspect argv before
launch. The command builder does not run a process. A backend invocation must
add its own owner/session gate and keep the private receipt directory outside
source control.

## Paired evidence bridge

`pair_evidence(reference, candidate)` is the handoff between a fast/alternative
arm and the existing reference runner. It requires equal workload ID, APK
SHA-256, package and host ID, plus `status: passed` on both rows. Missing or
changed identity returns `status: blocked`; a synthetic `FakeBackend` result is
explicitly labelled `mode: synthetic` and cannot be promoted to live support.

The ladder's machine receipt is written to `ladder.json` only when an output
directory is supplied. A real Meer row compares source content before and after
the journey; if the checkout changes, that row is blocked and the mutation
diagnostic is retained. No fixture result is projected onto the full Meer
product.

Focused offline verification:

```sh
python3 -B -m unittest discover -s tests -p 'test_android_fixture_ladder.py' -v
```

## Meer DEV through Expo on Android

This optional acceptance run needs an empty, disposable API 35 x86_64
emulator, built agent and native fixture APKs, a trusted Meer mobile checkout
with its dependencies installed, Node 24, Python 3.10+ and Linux bubblewrap.
Use a staged checkout and keep the test output outside it. The DEV app must
be absent on the emulator. The runner preserves an existing installation
and fails if the selected emulator, boot identity or installed APK changes.

Review the staged input and save its source digest in the run plan before
testing. Generate it with the same content guard the ladder uses.

```sh
python3 -B -c 'from pathlib import Path
import sys
from scripts.android_ladder import _source_digest
print(_source_digest(Path(sys.argv[1])))' "$STAGED_MOBILE"
```

Use the reviewed source digest and the approved signed APK digest for the
actual run. The [signed output check](android-abi-estimate.md) describes
the distinction between the universal and single-ABI files.

```sh
umask 077
run=$(mktemp -d)
python3 -B -m scripts.meer_dev_journey \
  --app-root "$STAGED_MOBILE" --source-sha256 "$APPROVED_SOURCE_SHA256" \
  --apk "$SIGNED_APK" --sha256 "$APPROVED_APK_SHA256" \
  --serial "$TEST_EMULATOR" --output "$run/journey"
```

The real Metro and mock-server processes run in a private network namespace.
Two loopback listeners relay only those services to the emulator. Generated
caches are private and source is mounted read-only. Use a disposable emulator
without accounts. The network namespace covers the host services only.

A passing receipt requires the approved source before and after the test,
the installed APK digest, a fresh Expo manifest and bundle response, unique
controls in the focused app, one successful local mock sign-in, Search and
a verified return to Home. On the English API 35 profile the runner can
decline a notification request once, after the mock response, if the
system permission controller owns the focused window and the exact
DEV app question and a unique decline button are present. It never grants
a permission. Other dialogs stop the journey. Actions with uncertain
outcomes stop the journey.
Only an installation owned by this attempt and still matching its digest can
be removed. Keep the service log, frames and lease sidecar private.
`receipt.json` records the last confirmed stage even on failure. Run the
next attempt in a new directory.

This uses Android's ADB installer and a development client. It does not
qualify a native installer, standalone Expo fixture, real sign-in provider,
map service or production server.
