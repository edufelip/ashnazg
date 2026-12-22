# Ashnazg wave verification · 21 December 2026

[All 80 acceptance checks](audit.md) · [Implementation plan](../../superpowers/plans/2026-12-21-ashnazg.md) · [Reproduction guide](../../parallel-testing.md)

The release decision is **limited to dedicated Android fixture testing**. Two API 35 x86_64 emulators ran the same checkout concurrently. The [register](audit.md) identifies open work in every wave. Automatic backend selection, platform parity and throughput improvements have no qualification from these results.

The audit covers **80 items in seven waves**. The [per-item register](audit.md)
records 24 live observations, 23 bounded checks, 25 partial results, five
blocked items and three deliberate deferrals. Read the scope of each row
before relying on a result. The [checks after the review fixes](review-fixes.json)
cover one and two guests on the CLI built from this source. The
[launch checks](launch-quality.json) and [two-guest repeat](two-guest-repeat.json)
ran on the CLI before those fixes. The AVD startup matrix ran only on the CLI
before that one. The [earlier set](isolation-quality.json)
used one CLI, agent and fixture for its framework run, isolation probes and
two-worker suites. The [first release build](final-android.json)
has a separate eight-case run, 33 RPC checks, 21 MCP checks and seven images.

## What remains in each wave

| Wave | Evidence in hand | Remaining acceptance work |
|---|---|---|
| 0 | APK inspection, request validation, evidence rejection and paired host and guest timings | Verify hosted adapters on their supported systems. |
| 1 | Delayed input rejection, dropped replies, guest marker isolation, socket isolation and signed ABI comparison | Exercise guest recovery, full reset persistence and disjoint private Binderfs instances. Calibrate admission. |
| 2 | Concurrent owners, separate Metro builds and mocks, worker progress during cold startup and service process accounting | Measure matched workloads, warm pools and iOS status on real targets. |
| 3 | Android framework ladder through Expo and Meer, cold and snapshot starts, crash recording and replay checks | Complete hosted runtime comparisons, live session continuity and guest recovery. |
| 4 | Failure localization, fresh replays, compatibility checks and isolated iOS startup attempts | Demonstrate real pool erase, reacquisition, recovery and signed app cache reuse. |
| 5 | Simulated handoff, profile matrix, viewer traffic samples, comparison and recovered selection miss | Verify interactive use, native map movement, service-backed scenarios, viewer traffic savings and matched fleet costs. |
| 6 | Screen graph, failure minimization and retained platform comparison checks | Compare matching observations from both platforms and revisit runtime ownership only for a measured recurring gap. |

## Device evidence

### Current build: checks after the review fixes

Code review changed lease teardown, pool ownership, installs and several report verdicts, so the CLI was rebuilt. The [one-guest and two-guest checks](review-fixes.json) were repeated on it from fresh boots. Each passed on its first attempt with the same agent and fixture.

- One guest passed framework integration with 38 RPC and 21 MCP checks, five held or ordinary launches over 12 sessions, the lifecycle and link probe, and three viewer sessions. The stale, released and disconnected launches again sent no input.
- Two guests passed 13 isolation operations, the paired Metro builds, a split of 8 cases and a repeat of 16 cases. All 24 reservations were released.
- An independent check matched the held launches, both suites, the isolation run and the Metro bundles to their pins.
- The ReDroid pool fixes were checked with a scripted supervisor and the built CLI against containers that do not exist. **No live ReDroid guest was started.** The AVD startup matrix and the Android unit tests were not repeated.

### Build before the review fixes: launch, lifecycle and viewer

One disposable API 35 guest ran every check below on the same CLI from a fresh boot.

- [Held launches](held-launch.json) covered five scenarios and 12 distinct sessions. `continue` read a newer observation, then tapped once on the original lease. A stale generation and a disconnected caller ended inconclusive. An explicit release ended canceled. None of those three dispatched input. The ordinary eight-case launch passed. An independent verifier matched every receipt, release and removed forward.
- [Lifecycle and OS link](lifecycle.json) observed a cold start, a Home and foreground cycle in the same process, one `ACTION_VIEW` intent resolved by Android and one back navigation. Each phase matched its callbacks, semantic state and an independent pixel marker. No native crash was observed. That is not a compatibility pass. The probe had two defects: it read a tail of 1,000 lines from the whole device log, about 11 seconds, and it expected an activity format that API 35 does not print.
- [Viewer pacing](viewer-paced.json) completed three sessions and 54 taps with 27 pixel confirmations. The guest delivered 28 captures at 5 Hz and 27 at 30 Hz, so the two rates were effectively the same load. **This trial does not show a traffic saving.** Median action times were 520, 504 and 501 ms for idle, 5 Hz and 30 Hz. Every paced window ended with one late capture. The aggregator used to reject such runs. It now counts that capture separately from shown frames.
- [Framework integration](launch-quality.json) passed 38 RPC and 21 MCP checks with eight decoded images. Three earlier attempts on freshly booted guests failed. A system log recorded during the third showed the cause, and the saved state of the first two is consistent with it. SystemUI applied wallpaper colors after `sys.boot_completed`, and Android destroyed and recreated the running app, which reset its counter. Startup now waits for 20 seconds without a configuration change when a guest has been up for less than two minutes. In the passing run the same late change arrived and the app was not recreated.
- A numeric screenshot mark is never reacquired by the agent. The runner may take a new capture only after the exact refusal raised before input, and only if the control has not changed.

### Build before the review fixes: two guests

Two disposable API 35 guests, started from fresh boots, ran these [four checks](two-guest-repeat.json) in one session. Each passed on its first attempt with the CLI, agent and fixture used by the launch checks above.

- Guest isolation passed 13 operations with different leases, boots and agent tokens. Each guest refused the other's clear and then cleared its own markers.
- The paired Metro builds launched with 4.99 seconds of overlap and kept their own bundle, synthetic user and screen. Wrong-branch, stale and unavailable bundles caused no user requests. Both installs and mappings were removed.
- The split passed 8 of 8 in 45.60 seconds and the repeat passed 16 of 16 in 87.70 seconds. Both used two overlapping workers, and all 24 reservations were released.
- An independent check matched every assignment, release, bundle and retained image. No reservation was left held, queued or quarantined.
- The fixture APK changed since the previous build, so the workload digest differs. **These times are not a speed comparison with the earlier runs.**

### Previous release build on Android

- [Split and repeat](isolation-quality.json) ran with two overlapping workers. All eight split assignments and all 16 assignments of the fresh repeat passed. A previous repeat ended at 15 passes when its supervisor exited. The verifier returned incomplete for the missing Unicode case. An independent check matched the dead holder, guest boot, package hashes and exact forward. It verified cleanup and reconciled the retained reservation. A second repeat stopped after six passes while two requests were waiting. One grant arrived after its supervisor had exited. A separate check verified the identity of the guest, the absence of any assignment for that lease, the stopped packages and the empty endpoint and credential sets before reconciliation. Both interrupted attempts used the previous CLI. The rebuilt scheduler checks that the reply pipe has a reader before granting a slot. It discards dead waiters while retaining admitted reservations until disposal is verified. The new run used a different ID and the same workload digest. The verifier matched each assignment to the frozen workload, recording, session and teardown. Every owned forward was removed and all 24 reservations were released.
- [Framework integration](isolation-quality.json) passed 38 RPC checks and 21 MCP checks. All eight images decoded, including a WebP and a cropped PNG. Both standalone Hermes and Expo matched their expected installed APK digest and live JS sentinel. The runner exercised a single increment, Unicode entry and clearing. An earlier attempt saw an empty accessibility snapshot just after the Native tap. The runner now waits for the postcondition on the original dispatch and independently reads back the result. It never repeats the tap.
- [Guest isolation](guest-isolation.json) passed 13 operations with different leases, boots and agent tokens. Both apps retained private files, preferences, synthetic account, mock token and clipboard markers across an activity restart. Each rejected a clear from the other guest and then cleared its own markers. These are application markers on disposable headless guests. Android AccountManager and production sign-in remain outside this check.
- [Concurrent Metro builds](metro-pair.json) used the same Android package and two isolated JavaScript sources, build caches, synthetic users and reverse mappings. Wrong-branch, stale and unavailable bundles produced zero unexpected user requests. A previous launch encountered a temporary missing accessibility window. Only the read is retried. The independent verifier checked the two served bundles, before-and-after observations and four retained PNGs. Both services stopped and both installs and mappings were removed.
- An earlier two-guest startup lost its accessibility window between the initial counter observation and its screenshot. Both reservations were released. For this exact correlated error, the new build checks the lease and counter again before requesting another frame. It bounds retries for observation only. A mismatched reply or a failed input is never retried.
- Eleven service samples over two idle seconds counted the supervisor and its managed services once per process. This covers shared process accounting only. It excludes emulator memory, startup peaks and unrelated work. See the [private verification procedure](../../guest-isolation.md).
- [One hundred counter taps](startup-overlap.json) passed across a separate 24.946-second cold boot. Counts 26 through 45 were observed within the startup interval after excluding the admission queue and a second on either side. This measured ongoing work in one active case. It supplies no throughput or latency guarantee.

### Worker counts on the same workload

All four [split plans](worker-matrix.json) selected the same eight
case and replica pairs, APK digests, backend, reset mode and profile.
Both executed runs used the same release CLI. The independent verifier
checked every assignment and its teardown.

| Workers | Verified | First result | Queue through cleanup |
|---:|---|---:|---:|
| 1 | 8 of 8 | 11.11 s | 74.58 s |
| 2 | 8 of 8 | 8.29 s | 53.96 s |
| 4 | Unrun | — | — |
| 8 | Unrun | — | — |

At most two dedicated application guests were available. Before the
single-worker boot, measured headroom above the protected floor was
12,946,976,768 bytes. Four full scope ceilings total 18 GiB and eight
total 36 GiB. The four-guest startup experiment below staggered smaller
guests and exercised package readiness only. It provides no four-worker
application throughput result.

One earlier startup ended before any assignment when memory pressure
returned. Its guest shut down cleanly. The next run waited for admission
after boot. A separate monotonic clock measured 225.71 seconds from
emulator launch through shutdown. Boot took 34.43 seconds. Another
115.34 seconds elapsed before the first request, including the admission
wait. After shutdown it took 62.12 more seconds to confirm that the ports
were reusable. The table excludes these intervals. Host samples include
concurrent work. The two timings are individual observations and cannot
establish a speedup or a cost per worker.

### Read-only Android startup

The [latest cold boot](startup-capacity.json) rechecked headroom under the
boot permit. The launcher observed 14,238,363,648 bytes above the protected
floor and required 4,831,838,208 bytes. The guest reached package readiness
in 28.68 seconds. The verifier confirmed its release, port cleanup and
removal of the private copy. The two file inventories used different locale
sort orders. Sorting both by the same rule preserved every filename and
digest. This separate trial used a previously exercised fixture profile
and is excluded from the clean-template matrix below.

All ten guests passed the [four startup trials](avd-trials.json). The
[offline verifier](../../../scripts/avd_summary.py) checked each app-independent
boot, package manager, live console identity, process RSS, cgroup samples,
stop and release. The complete file list and SHA-256 of every file in the
clean template were identical after each run.

| Startup | Guests | Launch to package readiness per guest | Full trial |
|---|---:|---|---:|
| Cold | 1 | 20.81 s | 44.53 s |
| Cold | 4 | 20.09, 23.83, 19.11, 18.60 s | 191.24 s |
| Quick Boot | 1 | 15.13 s | 38.94 s |
| Quick Boot | 4 | 11.82, 10.83, 7.77, 9.41 s | 141.37 s |

The full trial includes private copies, admission waits, staggered starts,
verification and cleanup. Every member of a four-guest group was live at
the final measurement. The host ran other work during the trials and
each configuration ran once. The numbers describe these runs only.

The API 35 Google APIs x86_64 image booted at 720 × 1280 with two cores,
SwiftShader and 2,560 MiB of RAM per guest. The SDK raised RAM from
the configured 1,536 MiB. The host enforced a 4,608 MiB limit per
scope. Three receipts captured the SDK image hash directly. The first
four-guest Quick Boot receipt recorded the configured directory without
a disk hash. The template and configuration hashes match across all four
receipts. A new directory lookup resolves `system.img` and the SDK's
`source.properties` for future trials.

An earlier 1080 × 2340 trial used a 4,096 MiB scope ceiling. Three
guests were killed for exceeding the limit before the group was ready.
The runner rejected the group. Independent checks established that
the owned processes, scopes, ports and temporary copies were gone.
[Targeted recovery](../../sessions.md#admission-reconciliation) reconciled
the three retained reservations individually. A separate identity test
confirmed that Android may remember a template name after a restore.
The console must identify the assigned staged copy, and the SDK log must
confirm a successful load of the inventoried snapshot.

See the [staging and admission protocol](../../android-avd-baseline.md)
for the commands and the release checks.

### Earlier Android observations

| Test | Observed result | Evidence |
|---|---|---|
| Split | The final run passed all eight distinct cases with two workers overlapping. Every assignment has a verified release. | [Run receipts](runs.json) |
| Repeat | Both replicas of each of the eight cases passed. Scheduling used a verified prior split as history. | [Run receipts](runs.json) |
| Two owners | 100 and 115 taps with different input markers. Both trials verified 217 frames apiece. The surviving worker produced 21 and 4 correct frames after the first teardown. | [61 seconds of overlap](isolation.json) and [88 seconds of overlap](isolation-repeat.json) |
| Pinned execution | The valid request passed eight cases. A nonexistent suite blocked during planning. A capacity timeout produced no assignment. | [Run receipts](runs.json) |
| Views, Compose and bundled React Native | 28 RPC checks and 21 MCP checks passed, including HTTP authentication, Unicode, screenshot crops, single dispatch, duplicate controls, scoped postconditions and waits. | [Check names and image hashes](framework.json) |
| Semantic reconstruction | Applying additions, removals and changes to the keyed base reproduced a fresh capture's semantic fields. A missing or truncated base forced full recovery. | [MCP checks](framework.json) |
| Long list | With a 32 KiB ceiling the guest reported 32,709 bytes, 113 nodes and truncation. At 256 KiB it reported 50,087 bytes and 173 nodes. Both found the counter. Only the complete capture contained the final row. | [Response budgets](snapshot-budgets.json) |
| APK inspection | The RN fixture passed bundle inspection. The 316,639,801-byte Meer development APK exceeds the 128 MiB native installer limit. The existing comparison installation was preserved. | [APK and bundle report](apk-preflight.json) |

The [signed x86_64 comparison](signed-abi.json) matched all 30 expected
library names, the original signer, package and version. Its 120,320,666
bytes fit the native installer ceiling. The [build record](../../android-abi-estimate.md)
describes the source and build retry. The [standalone Hermes result](hermes.json)
includes the installed digest, bundled bytecode and native engine member hashes,
two live JS marker observations and a frame digest. That run passed 33 RPC and
21 MCP checks. The [scheduler record](../../scheduler-acceptance.md) covers
interactive capacity, project contention and startup serialization.

The two owners used separate sessions, lease identities, workers and Android boot identities. A serial rehearsal passed both application cases but failed the overlap check. Earlier recordings without timestamps cannot prove that frames were observed after another worker exited. The retained isolation summaries come from recordings with monotonic observation times.

### Input and handoff

- [Lease rotation](generation.json) used two attached MCP clients with the same current numeric selector on the same boot. After recovery of a dead test supervisor, the old proof returned `stale_generation`. The new client tapped once and two independent pixel checks confirmed the counter. One outer reservation covered the device throughout.
- [Dispatch controls](android-controls.json) observed the moving button at three positions. Neither the moving target nor a recycled numeric ID dispatched input. A test relay then dropped one correlated reply after Android accepted a tap. The client reported `unknown`. The recorded request count, semantic count and pixel marker all confirmed exactly one tap.
- [Ten timed cycles](android-controls.json) measured a median host action of 410.386 ms. Median guest spans were 3 ms for lookup, 131 ms for stable geometry, 119 ms for dispatch, 120 ms for the postcondition and 20 ms for the resulting snapshot. The independent snapshot, screen capture and encoding have separate distributions. These medians are descriptive and cannot be added to calculate transport cost.
- [Worker handoff](handoff.json) used a simulated acknowledgment from a separate CLI process. The reserved fixture worker sent no input while waiting, checked a fresh observation, consumed one resume before the tap and refused a duplicate. The test covers a cooperating local worker. Human participation and control over other clients remain unverified.

### Failure diagnosis and replay

The [two-worker recordings](retained-comparison.json) identified the failed
assignment and predicate. A separate [paired comparison](branch-comparison.json)
used two expectation branches of the same Native fixture. Both observed one
increment. Only the branch expecting two failed at `fixture.increment#0`,
step `count-1`. The read-only grid matched the assigned owner, worker,
branch, failed step and frame. The 970 × 132 crops had zero differing pixels.

The first crop attempts stopped at the recorder's metadata restriction.
The probe now validates PNG checksums and removes known encoder metadata
without modifying the compressed image data. A later trial compared a pressed
button to a settled one despite matching semantic values. The probe now
requires two matching observations before retaining each crop. The comparison
also checks nested recording directories and attachment hashes.

[Fresh replay](fresh-replay.json) repeated all eight successful cases on
new leases. A controlled failure reproduced as seven passes and one failure.
The successful replay recorded 1,206 host samples and event times through
capacity release. Its verdict compares assertions. It does not establish
visual equivalence, per-worker memory cost or pool refill time.

The [profile sweep](android-profiles.json) passed all eight combinations of
English or Brazilian Portuguese, 1.0 or 1.25 font scale, and light or dark
theme at 1080 × 2340. A ninth case removed the Continue control. The assertion
failed and the previous button region had one uniform color. The first
attempt encountered a splash screen. Each retained image now has a capture
ID between matching semantic observations. These are app-local settings.

The [viewer trial](viewer.json) rotated the order of idle, 5 Hz and 30 Hz
requests across nine windows. All 18 taps and nine final pixel checks passed.
The 5 Hz setting transferred 1,557,698 bytes versus 1,863,570 at 30 Hz.
Median action times were 373.218, 377.025 and 381.581 ms respectively.
The pacer now skips missed ticks after an earlier catch-up burst timed out.
Six actions per setting are insufficient to establish latency equivalence.
Requested rates are upper bounds on attempts.

### Meer DEV

**Two consecutive journeys passed** on a fresh API 35 x86_64 emulator
with an isolated Expo development client. Each used the approved signed
APK, a new Metro service, a new local mock server and a synthetic account.
The [ordered attempts](meer-dev.json) retain the initial failures. These
tests used ADB, disabled the native map and did not exercise production
authentication or a live backend.

| Attempt | Observed outcome |
|---|---|
| 5 | Login reached the local server exactly once. Android's notification prompt obscured Home. |
| 6 | Six accepted actions. Four verified frames. One local sign-in and a clean release. |
| 7 | A fresh install with new services repeated the journey and again released cleanly. |

Both passing runs used an identical source digest before and after execution.
Visual review of the eight frames confirmed the empty login form, populated
Home feed, Search suggestions and restored Home feed on both runs. The signed
APK digest was checked again on the device before removal. The network
namespace isolated the host-side services. It did not isolate the entire
Android operating system.

### Earlier attempts

The first run found an existing comparison installation and left it intact.
The second failed during initial fixture setup on a new disposable emulator.
The third verified the signed x86_64 installation and received a fresh Expo
manifest and a 20,408,660-byte JS bundle from the private Metro service.
The login screen appeared with all three control IDs. The window guard timed
out before typing. A fourth run lost its snapshot observation while the
client was loading. Both installations were removed after matching their
on-device digests. The [reproduction steps](../../android-fixture-ladder.md#meer-dev-through-expo-on-android)
now require a source pin, wait for delivered JS before querying the UI and
check the focused app on display zero. The notification handler requires
the exact DEV app question in the system controller and can decline it
only once. No change was made to the original Meer source or installation.

## Negative controls and unresolved evidence

- Changing the expected counter after a single tap from one to two failed only `fixture.increment#0`. Both the two-worker request and single-worker rerun returned exit 1. The [shadow selection](shadow.json) deliberately omitted that failure, identified the missed case and required a full run. Its example path mapping is synthetic.
- The separate [coverage recovery](coverage-recovery.json) added the missed case to a new path map and mandatory smoke list. The next shadow audit of the same complete run selected both relevant cases and missed none. This remains advisory.
- The capacity deadline returned exit 2 without touching a fixture. The original coordinator classified this run as an infrastructure error. The revised verifier calls the same unassigned manifest incomplete. Both verdicts are retained. A later successful run has a separate ID.
- An earlier React Native run exposed an inset and selector issue. A scoped-button trial exposed Android's automatic capitalization. The fixture now preserves case. Control checks require the two identical labels before attempting a tap. One must remain after the scoped action.
- The [pinned Linux iOS preflight](x86sim-preflight.json) verified version and command spelling. Earlier [quiet-host checks](../../../research/x86sim/ROLLOUT.md) repeatedly held admission while CI workers were active. An [eventual admitted attempt](ios-pool-attempts.json) had zero active CI workers, one-minute load of 6.06 and 19,355,816 KiB available. The runtime first needed to write a LaunchAngels template. A private writable copy reached the next step, where Darling could not create a user namespace. The stock engine also failed its namespace preflight in the isolated environment. The host policy and shared pool were unchanged. No new allocation, erase, reacquisition, second member or signed-out iOS journey was verified. Historical runs retain their original scope.
- [Mock checkpoints](checkpoint.json) used two concurrent CLI processes with the same pinned Home screen and visible counter. The original stayed at zero when branches wrote one and two. A wrong generation produced no branch. The [reproduction steps](../../experience.md#branch-a-mock-checkpoint) concern synthetic data only.
- [Platform comparison](../../platform-comparison.md) requires matching case, flow and action identities and distinguishes behavior, semantics and pixels. An older iOS report without action receipts cannot establish a match.
- No private Binderfs launcher or qualified ReDroid image was available for a live reset, restore, quarantine or HWC trial. Display governance remains off by default. No qualifying Apple Silicon APKSim host or same-host comparison with the independent implementation was available. The [runtime ownership decision](../../research/owned-runtime-decision.md) keeps the proposed runtime deferred.

## How to interpret the files

The run summaries are unsigned projections from the local working tree. The source revision identifies the parent commit. Changes were present in the checkout during verification. Private manifests, screenshots, emulator identifiers, host samples and proof files stay out of this directory. An independent verifier needs the original private run directory and the run ID and manifest digest recorded by the coordinator. The JSON projections alone cannot recreate raw observations.

The suite reset application data on prebooted guests. Its elapsed time includes queuing through teardown and excludes provisioning, cold boot, future refill and builds. Concurrent host work changed available capacity during this evaluation. Use these results for functional correctness only. Earlier receipts lacking explicit lease-release counts show `null`. Subsequent runs include release evidence in addition to fixture cleanup.

## Verification and reproduction

From the checkout root, these checks require the repository toolchains. The ignored lifecycle tests additionally require a real systemd user manager, delegated cgroups and pidfd support. They start fixture processes in private units.

```sh
cargo build --locked --release
ASHNAZG_BIN="$PWD/target/release/ashnazg" make harness-unit PYTHON="python3 -B"
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
cargo test --locked --release --test cli_bootstrap -- --ignored --test-threads=1
cargo test --locked --release
make android-quality
make framework-fixtures
make hermes-fixture
python3 -B -m unittest discover -s research/x86sim -p 'test*.py'
git diff --check
```

- The [checks after the review fixes](review-fixes.json) passed all 1,066 Python tests with zero skips, 437 Rust tests in each of debug and release, and the five systemd checks. Formatting and Clippy with warnings denied also passed.
- The [build before the review fixes](launch-quality.json) passed all 1,034 Python tests with zero skips, 426 Rust tests in each of debug and release, and the five systemd checks. Formatting and Clippy with warnings denied also passed. The Android APKs are unchanged, so their 98 tests were not repeated.
- The [previous build checks](isolation-quality.json) passed all 984 Python tests, including nine admission process tests. A previous run skipped eight of those tests under memory pressure. The complete rerun had zero skips. All 98 Android debug unit tests passed, along with lint and debug assembly. Rust formatting and Clippy with warnings denied also passed.
- The [earlier build checks](quality.json) passed 910 Python tests without skips. Seven admission tests also passed independently against the release binary. Android passed 95 debug unit tests, lint and assembly. The Compose, React Native and standalone Hermes APKs built successfully.
- On that build the default Rust tests passed 421 checks in each of debug and release. The five opt-in systemd checks passed separately, including owner death during startup and cleanup of a detached helper. A separate stress check repeated four overlapping launches 75 times per build profile across creation masks `0000`, `0022` and `0077`. Each trial held 12 distinct live sockets and tested the surviving owners after one drain.
- The Linux iOS research suite ran 377 tests. Five historical checks initially skipped without the original logs. Both historical test classes passed on a separate run with those logs mounted read-only and `X86SIM_TRIAL_ROOT` set. The archived comparison audits also recomputed 40 timing and memory endpoints and eight boot identities, and checked the four archived agent-session runs.
- The pool boundary test requested zero ready members, verified an authenticated grant through the embedded Python worker and read the resulting idle state in Rust. This checks process arguments, state format and ownership without starting ReDroid.

### Live Android reproduction

Use an idle disposable test emulator. The integration runner installs or replaces the project fixtures and may clear their data. Use the [parallel testing guide](../../parallel-testing.md) for a split, a repeat, a pinned request and the two-owner workload. For the framework checks run the following after the agent and framework APK builds. Build the independent [Hermes](../../../fixtures/hermes/README.md) and [Expo](../../../fixtures/expo/README.md) APKs and supply their separately approved SHA-256 values for the full ladder.

```sh
umask 077
out=$(mktemp -d)
ASHNAZG_BIN="$PWD/target/release/ashnazg" ANDROID_SERIAL="$FIRST_TEST_EMULATOR" \
  python3 -B scripts/integration.py --framework-fixtures \
  --bundle-fixture hermes "$APPROVED_HERMES_SHA256" \
  --bundle-fixture expo "$APPROVED_EXPO_SHA256" \
  --artifacts "$out/recordings" --output "$out/framework.json"
```

The first concurrent trials used a local debug CLI. A release CLI separately
recomputed the verdicts of ten earlier suite runs. The latest release build
has new split and repeat runs with new pins. See [guest and branch isolation](../../guest-isolation.md)
and [Android startup](../../android-avd-baseline.md) for the separate
two-guest, overlap and snapshot procedures. Use only disposable test guests.
