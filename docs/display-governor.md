# Experimental display probe and activity policy

This is a bounded experiment for learning whether the platform SurfaceFlinger
display policy can serve as a governor control point. The probe remains a
buildable, read-only-by-default experiment, not a product feature or
performance result. A bounded guest activity policy now exists, but it is
disabled unless a caller explicitly enables it after a capability audit. No
live governor trial is claimed by this document.

The probe is a one-shot Java `app_process` program. It caches reflection handles
once, outside any rendering or frame loop. The pinned Android API evidence is
from source base commit
`cc8bb19595c661f5cf42f330457000e643c67d1b`: `SurfaceControl` exposes
`getDynamicDisplayInfo(long)`, active and supported display mode data, and
`setDesiredDisplayModeSpecs` / `getDesiredDisplayModeSpecs`. The companion
`com.android.server.display.DisplayControl` exposes physical display IDs and
tokens through its `android_servers` JNI registration. This is a hidden,
version-sensitive platform API and is not a production contract.

## Lease policy core

The service's pure Java `LeasePolicy` implements a bounded 16-lease state
machine with a 30-second renewable TTL and a two-second quiet grace. Its tests
use an injected monotonic clock, including wraparound, expiry, overlap, renewal
ordering and concurrency. `ActivityGovernor` in the display service and the
Android agent expose the same bounded action lifecycle around that policy:
canonical lowercase UUID action IDs, one active-config request per burst,
matching settle/failure release, and idle config only after the quiet grace.
The agent constructor is default-off; a caller must pass an explicit feature
flag and a display adapter. An unauthenticated, malformed, foreign or expired
token is ignored.

## Offline activity policy

The host-side `scripts/display_governor.py` module mirrors the bounded policy for
offline checks. Its injected display sink must return an explicit
`acknowledged: true` readback with the requested `selected_config`; a missing,
malformed or mismatched acknowledgement disables the instance and never
synthesizes a selected mode. `scripts/display_governor_acceptance.py` accepts
already-collected pool/HWC JSON and reports `incomplete` when an acknowledgement,
before-mode observation, pool-ready marker or snapshot-neutrality observation is
absent or malformed. Neither script launches ADB, Docker or SurfaceFlinger.

## Guest integration boundary

The policy classes are deliberately independent of Android and shell APIs. The
remaining integration gates are real gaps, not implied by the offline tests:

- `UiController` can receive an injected governor. Accepted dispatches acquire
  a guest-generated ID, repeated scroll inputs renew it, and settlement or
  failure releases it. Reads, rejected actions and no-ops do not acquire it.
  The default controller has no adapter. A service integrating one must also
  drive the monotonic expiry and quiet-period tick when no input arrives.
- The owned HWC adapter must provide config `0`/`1` requests and a selected-config
  acknowledgement plus request sequence. Without that readback the governor
  remains unavailable and the guest must not enter a ready governor pool.
- The live acceptance runner needs a lease-owned, immutable guest profile and
  retained before/during/after HWC receipts. No device, Docker, Binderfs or
  network run was performed for this policy implementation.

The one-shot `runtime/display-governor/probe` remains read-only and is not used
as the activity governor adapter.

## Build

The script uses only an already installed JDK and Android SDK platform 35 with
build-tools 35.0.0. It does not download or install tooling.

```sh
scripts/build_display_probe.sh --output /tmp/display-probe.jar
```

The script also writes `/tmp/display-probe.provenance.txt` beside the jar. It
records the pinned API source hashes, compiled probe source hash, SDK `android.jar`
hash, D8 version and hash, Java compiler version, and output jar hash.

## CLI behavior

Default invocation is read-only inspection:

```sh
adb shell 'CLASSPATH=/data/local/tmp/display-probe.jar app_process /system/bin com.ashnazg.displayprobe.DisplayProbe --inspect'
```

The app_process must be able to read `SYSTEMSERVERCLASSPATH` and use
`ClassLoaderFactory`. The bridge follows scrcpy's `DisplayControl` wrapper:
load the system-server classpath, resolve
`com.android.server.display.DisplayControl`, then invoke
`Runtime.loadLibrary0(..., "android_servers")` for its native registration.
The probe fails closed with an initialization error if those steps fail; it
does not switch to shell tools, transaction 1035, or another API.

The optional qualification mode requires all of the following before it makes a
mode request:

- Explicit `--disposable-guest` acknowledgement and process UID 0 or 1000.
- Exactly one physical display, obtained through `DisplayControl`.
- Cached framework API shape checks for the pinned hidden methods, classes,
  constructors, and fields.
- Exactly one 720x1280 mode at 1 Hz and one at 60 Hz, with distinct mode IDs.
- A timeout between 100 and 5000 ms (default 2000 ms) for each absolute wait.

On a qualifying guest, run it like this:

```sh
adb shell 'CLASSPATH=/data/local/tmp/display-probe.jar app_process /system/bin com.ashnazg.displayprobe.DisplayProbe --qualify-modes --disposable-guest --timeout-ms 2000'
```

For each target, it requests matching physical **and** render ranges (`1..1`,
then `60..60`) through the real `setDesiredDisplayModeSpecs` API. It considers a
request observed only after `getDynamicDisplayInfo` reports the expected
`activeDisplayModeId` before the absolute deadline. The setter's boolean return
is included as metadata and does not prove a switch. The probe captures the
original desired specs and attempts to restore them in `finally`; it reports
restore readback success separately using `getDesiredDisplayModeSpecs` equality.
The guest must still be destroyed after qualification, including when restore
readback fails.

Each output line is capped, the total output is capped at 8 KiB, the physical
display list at 16 entries, and each supported mode list at 64 entries. No
display selector, arbitrary rate/range, shell-command option, or fallback API
exists.

## Evidence and limits

Host tests cover CLI gates and bounds, mode-table validation, and absolute
deadline behavior. A local build proves javac/D8 compilation only. It does not
prove hidden API access, `android_servers` JNI initialization, permissions,
mode switching, or restoration on the target guest. The owned Linux run on
`1401fcd` printed valid display data, then exited with SIGSEGV. Its [crash
receipt](evidence/display-probe-exit-1401fcd/receipt.json) identifies the command
as `--inspect`, with `String16::~String16` called by `__cxa_finalize` and `exit`.
No qualification-stage marker was emitted: this failure happened before the
mode qualification command started. The exact invalid native object and any
class-loader involvement remain unknown.

The one-shot entrypoint now flushes output and explicitly calls
`System.exit(status)` after the operation and its restoration block complete,
including successful inspection. AOSP Android 15's `AndroidRuntime::exit` uses
`_exit` in ordinary non-coverage builds, whereas returning from the Java main
reaches `DestroyJavaVM` and native process teardown. This follows scrcpy's
explicit process-exit pattern. The host regression keeps a non-daemon thread
alive and checks that a completed invocation exits with status zero; errors
retain status two. That test does not reproduce Android's native destructor
fault. The subsequent owned-guest run below establishes clean inspection exit
and the tested mode-switch/restoration path.

This experiment is outside the existing HWC path and does not modify it. There
is no frame hot loop, CPU governor call, scheduler tuning, power claim, latency
claim, or performance claim. The policy code is only a bounded, default-off
control seam; it does not prove physical mode changes, lower CPU use, or a
production agent/HWC integration.

## Qualified framework-control path

[Quality run 43775444045](https://github.com/edufelip/ashnazg/actions/runs/43775444045)
passed on clean source `71b76dc9e68d9dbc0d2f820e31044d2934dac197`. The
[retained evidence receipt](evidence/display-policy-71b76dc/receipt.json) identifies
the API-digest-verified artifact and immutable image used by three separate
owned guests. The [inspection output](evidence/display-policy-71b76dc/policy-inspect.txt)
completed cleanly. In a fresh guest without the static qualifier's debug override,
the [framework probe](evidence/display-policy-71b76dc/policy-qualification.txt)
observed active mode 0 after requesting 1 Hz and active mode 1 after requesting
60 Hz. It then restored the original desired specs and verified equality by
readback. That restoration check does not separately assert the physical active
mode after restoration.

All three guest commands exited zero with successful owned cleanup. Normal
fixture integration in another fresh guest passed 28 RPC and 10 MCP checks;
the ten-path benchmark recorded 100 successful samples and zero errors.
The probe is still experimental: this evidence does not establish authenticated
leases, agent lifecycle hooks, sustained 1 Hz callbacks, lower normalized CPU,
or service recovery. Those remain the production governor's acceptance work.

## Source references

- [Pinned `SurfaceControl.java`](https://android.googlesource.com/platform/frameworks/base/+/cc8bb19595c661f5cf42f330457000e643c67d1b/core/java/android/view/SurfaceControl.java)
- [Pinned `DisplayControl.java`](https://android.googlesource.com/platform/frameworks/base/+/cc8bb19595c661f5cf42f330457000e643c67d1b/services/core/java/com/android/server/display/DisplayControl.java)
- [scrcpy `DisplayControl` reflection and JNI-loading wrapper](https://github.com/Genymobile/scrcpy/blob/master/server/src/main/java/com/genymobile/scrcpy/wrappers/DisplayControl.java)

- [AOSP Android 15 VM return and explicit-exit paths](https://android.googlesource.com/platform/frameworks/base/+/android-15.0.0_r6/core/jni/AndroidRuntime.cpp)
- [scrcpy one-shot entrypoint exit](https://github.com/Genymobile/scrcpy/blob/master/server/src/main/java/com/genymobile/scrcpy/Server.java)
