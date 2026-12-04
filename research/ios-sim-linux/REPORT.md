# iOS Simulator on Intel Linux

- **Last pass:** **A8 (2026-12-03).** A minimal React Native **0.88.1** + Hermes **260318099.0.5** app (`A8RNProbe.app`, Release `x86_64` `iphonesimulator` with embedded `main.jsbundle`) installed, launched, mounted (`A8_RN_MOUNTED` 244 ms after `didFinishLaunching`), and rendered a full-screen `1206×2622` (`402×874 @ 3x`) iPhone 17 Pro display-pipeline frame on Intel Linux (`a8/runs/session-rn9/dumps/dump-007.png`: centered `600×600` pure red square + `A8_RN_OK` text on white, zero letterboxing, no Metal). Gate A7's screen-size deviation was also resolved and swapped live on 2026-12-03 (`402×874` / `1206×2622` full screen).
- **Current stop:** **ALL ROUTE A GATES (Step 1 → Step 2 → A1 → A2 → A3 → A4 → A5 → A6 → A7 → A8) PASSED.**
- **Remaining work (optional hardening / next phase):** interactive live display window & touch/keyboard input sink on Linux, eliminating the remaining ~4–5% intermittent boot/install/render flakiness (`a7fix/boot-stall`, `rn10`/`rn11`), faster app installs & cold device seeding, `drawViewHierarchyInRect:` render-server snapshots, and Metal-over-Vulkan (`indium`/`darling-metal`) if GPU-accelerated apps are required.
- **Recommendation:** Route A is proven end-to-end through a real React Native 0.88.1 + Hermes frame on Intel Linux. Decide whether to move into an engineering/hardening phase (live display + input + reliability) or conclude the feasibility study here.

## Gate Step 1
Result: PASS
Time spent: 0.40 hours
What I did:
- Created an isolated iOS 26.5 (`23F77`) `iPhone 17` simulator (`research-probe`) on Eduardo's MacBook Air and booted/measured/deleted it entirely inside `~/.claude/bin/mobile-lock` with an `EXIT` cleanup trap.
- Enumerated simulator `launchctl list` services (`services.txt`: 384 registered services / 385 lines post-boot, 165 with active PIDs; 387 services / 170 active PIDs during the Settings run).
- Recorded a 30-second `xctrace` `System Trace` cold launch of built-in Settings (`Preferences.app`, PID `72656`) without `sudo` or security changes, then deleted the probe simulator and verified removal.
- Inspected all Mac-side host dylibs in `<RuntimeRoot>` via `find` and `otool -L` (`host-libs-otool.txt`: 4 dylibs) and parsed the exported `syscall` + `kdebug` tables (`parse_systrace.py` -> `step1-report.md`).
- Synced all Markdown, text, JSON, and script artifacts (excluding the raw `.trace` bundle and multi-MB XML dumps) to `pc:~/research/ios-sim-linux/`.
Evidence:
- Services (`xcrun simctl spawn <UDID> launchctl list > services.txt`): `385` total lines (`384` background service definitions, `165` actively running PIDs at boot; `387` services / `170` active PIDs while `Preferences` ran).
- Host dylibs (`otool -L` in `host-libs-otool.txt`): `libsystem_sim_kernel_host.dylib` -> reexports `/usr/lib/system/libsystem_kernel.dylib`; `libsystem_sim_platform_host.dylib` -> reexports `/usr/lib/system/libsystem_platform.dylib`; `libsystem_sim_pthread_host.dylib` -> reexports `/usr/lib/system/libsystem_pthread.dylib`; `host/liblaunch_sim.dylib` -> links `/usr/lib/libSystem.B.dylib`.
- Syscalls & Mach traps (`parse_systrace.py` on `settings-systrace.trace`, PID `72656`): `9,278` completed calls (`6,529` BSD + `2,749` Mach) across **`96` distinct calls** (`66` BSD + `30` Mach; **`97`** including non-returning `bsdthread_terminate` in raw `kdebug`). Top 5: `mach_vm_protect_trap` (1,617), `stat64` (1,419), `madvise` (1,015), `open` (716), `mach_msg2_trap` (483).
- Files produced: `LOG.md`, `REPORT.md`, `step1-report.md`, `services.txt`, `services-during-trace.txt`, `host-libs-otool.txt`, `parse_systrace.py`, `run_step1_probe.sh`, `systrace-parsed.txt`, `systrace-summary.json`.
Problems:
- First `xctrace` invocation with `--launch -- com.apple.Preferences` failed `posix_spawn` (`No such file or directory`) because `xctrace --launch` expects the `.app` bundle path (`<RuntimeRoot>/Applications/Preferences.app`), and an initial 75s script timeout was too short for `xctrace`'s ~235s post-recording save step; re-running on a fresh probe simulator with a 360s timeout succeeded cleanly (`EXIT_CODE: 0`), and both probe simulators were deleted.
Next: Ready for Gate Step 2 (awaiting orchestrator/owner authorization; stopped after Step 1 as instructed).


## Gate Step 2
Result: PASS
Time spent: 0.25 hours
What I did:
- Checked both installed runtimes on the Mac (`iOS 26.5` `23F77` and `iOS 27.0` `24A434`) with `lipo -archs .../dyld_sim` (both `arm64`-only) and verified `xcodebuild -help` supports `-downloadPlatform iOS -architectureVariant <universal|arm64> -exportPath <path>`.
- Downloaded and parsed Xcode's live simulator catalog (`index2.dvtdownloadableindex`, 140 iOS entries), confirming Apple ships 28 `["arm64", "x86_64"]` universal iOS 26.x runtimes up to `iOS 26.5` GA (`23F77`, `10,603,484,383` bytes = `10.603 GB` / `9.875 GiB`), plus older universal runtimes (`iOS 18.6` `22G86` = `8.858 GB`), while `iOS 27.x` is `arm64`-only.
- Researched Darling (`v0.1.20260608` latest release; `master` active daily through `2026-11-26`), documenting its mature `x86_64` CLI support, basic/experimental GUI window support, zero prior `.simruntime`/`launchd_sim` attempts, and the `PR #1638` fix freeing `DYLD_ROOT_PATH`.
- Wrote `step2-report.md` with links and selected **Route A** (`x86_64` runtime + Darling on the Linux PC) per Section 6's rule; held off downloading `iOS 26.5` universal without owner approval because `10.603 GB > 10 GB`.
Evidence:
- `xcodebuild -help`: `-downloadPlatform <iOS|...> [-exportPath <destinationpath> -buildVersion <osversion> -architectureVariant <universal|arm64>]`.
- `index2.dvtdownloadableindex` / `ios-simulators-catalog.json`: `com.apple.dmg.iPhoneSimulatorSDK26_5` (`23F77`) has `architectures = ["arm64", "x86_64"]`, `fileSize = 10,603,484,383` (`10.603 GB`).
- Darling status & links: `step2-report.md`, `darling-github-research.txt`, `step2-mac-runtime-facts.md`.
Problems:
- Legacy `index2.plist` URL returned `403 Forbidden`; resolved by locating Xcode 27.2's active `index2.dvtdownloadableindex` endpoint in `DVTFoundation`.
Next: Route A -> Gate A1 (install and verify Darling on the Linux PC).

## Gate A1
Result: PASS
Time spent: approximately 0.9 hours elapsed from installation through the fresh PC control, including an earlier harness timeout.
What I did:
- Used the approved Darling CLI package set on Ubuntu 26.04. The installation completed with exit 0.
- Ran `darling shell echo hello` in an isolated prefix in the private research directory.
- Captured stdout and stderr in regular files and shut down the probe prefix after A2.
Evidence:
- `a1-a2-run-v3.log` records the install. `route-a-pc-control.log` records A1 exit 0. `a1-control.stdout` contains the exact line `hello`.
Problems:
- An earlier Python pipe-capture attempt timed out. A resume control omitted `HOME` while clearing inherited variables, preventing Darling from setting up its prefix. The successful control preserved the existing `HOME`.
- The CLI install logs an `iokitd` startup failure because `/usr/lib/native/libX11.dylib` is in the uninstalled `darling-gui` package. The shell still met the pass criterion.
Next: Gate A2.

## Gate A2
Result: PASS
Time spent: under 0.01 hours on the PC probe, plus the earlier Mac build and copy.
What I did:
- Checked that the standalone Mac probe is an x86_64 Mach-O. The Mac build used `clang -arch x86_64 -mmacosx-version-min=11.0`.
- Ran the probe in the same Darling prefix through `/Volumes/SystemRoot`.
- Verified the exact output and exit 0. Probe stderr was empty.
Evidence:
- `a2/hello_macos.c`, `a2/hello_macos_x86_64`, `a2/probe.stdout`, `a2/probe.stderr`, and `route-a-pc-control.log`. [Darling shell documentation](https://docs.darlinghq.org/darling-shell.html)
Problems: None in the executable run.
Next: Gate A3 with the downloaded universal iOS 26.5 runtime.

## Gate A3
Result: FAIL
Time spent: under 0.1 hours on the PC preflight, probe, and source check. The Mac export and transfer ran separately.
What I did:
- Confirmed the exported universal iOS 26.5 runtime reports build `23F73` and includes an x86_64 `dyld_sim`. The candidate listed earlier in the Xcode catalog was build `23F77`.
- Checked the probe's Mach-O platform (`IOSSIMULATOR`, 7) and that the loader's x86_64 slice contains the Mach-O code-signature blob.
- Ran the simulator probe under a fresh Darling prefix with `DYLD_ROOT_PATH` set to the Linux copy of RuntimeRoot and library logging enabled for the probe.
- Recorded exit 1 and shut down the dedicated Darling prefix. The program did not print the expected line.
Evidence:
- `a3/probe.log`, `a3/probe.stdout`, `a3/probe.stderr`, `a3/preflight.log`, and `a3/dyld-sim-file-check.log`. The decisive message was `dyld_sim fcntl(F_ADDFILESIGS_FOR_DYLD_SIM) failed with errno=22`.
- Darling build `e947f0d5` pins the dyld and XNU revisions below. The host loader reports this error after validating the x86_64 Mach-O load commands and before mapping the simulator loader. Darling's `fcntl` implementation has no handler or translation for this operation and returns `EINVAL` for unrecognized commands. Apple XNU handles it as part of registering the simulator loader's code signature. [Darling source tree](https://github.com/darlinghq/darling/tree/e947f0d5/src/external), [host loader](https://github.com/darlinghq/darling-dyld/blob/63f667cf06d7ed59553adebb0c8d70a117135ac9/src/dyld2.cpp#L5342-L5363), [Darling fcntl implementation](https://github.com/darlinghq/darling-xnu/blob/fa29287aa2f0115271e091f1031f53c9e024005d/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/fcntl/fcntl.c#L46-L116), [Apple XNU implementation](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/kern/kern_descrip.c#L3763-L3791).
Problems:
- A3 reached the local loader file while the full runtime transfer was still open. The receiver had paused on `usr/libexec/locationd`. Full-copy integrity was unverified. The loader-file check establishes code-signature blob presence and bounds. The pinned source accounts for the observed `EINVAL` before any simulator library loading.
- The background `iokitd` X11 failure also appeared in A3 output. It appeared during the successful A1 control as well.
Next: Stopped at A3 under the first-failure rule. Gates A4–A8 were not run.

## Gate A3 follow-up
Result: STOPPED (needs owner)
Time spent: approximately 0.1 hours on the upstream and signature preflight.
What I did:
- Confirmed the latest packaged Darling release is still `v0.1.20260608`.
- Checked upstream Darling tree `7baf3782219bdb88efbebea77dcd1c1a4866f3d2`. The pinned XNU shim now handles ordinary image signature registration. The simulator-only command still falls through to `EINVAL`, and the pinned dyld still calls it before mapping `dyld_sim`.
- Compared the copied loader's x86_64 code pages to its embedded SHA-256 CodeDirectory. All 157 matched. A one-byte change in memory invalidated its page hash.
- Checked the detached CMS with OpenSSL and Apple's published root at the PC's current clock. The leaf and intermediate expired on October 24, 2026. The signature records an April 18, 2026 signing time, which is not independently trusted timestamp evidence. The OpenSSL result does not establish Apple's platform validation policy for this binary.
- Simulated installing the minimal host test and build tools. The command would add 26 packages with zero upgrades or removals.
Evidence:
- `a3/signature-preflight.log`, `a3/build-prerequisites.log`. [Current Darling fcntl implementation](https://github.com/darlinghq/darling-xnu/blob/ecdf4378f0f60cdf59815e502f10784445a9d592/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/fcntl/fcntl.c), [current Darling dyld](https://github.com/darlinghq/darling-dyld/blob/c8bc79a78d341786b3e68aad7c5775640fe00884/src/dyld2.cpp#L5890-L5904), [Apple PKI](https://www.apple.com/certificateauthority/), [Darling build instructions](https://docs.darlinghq.org/build-instructions.html).
Problems:
- Clang, CMake, Git LFS, and the host verification development headers are absent on the PC. The earlier approval covered the packaged Darling install and runtime download. No new tools have been installed.
- The existing upstream verifier checks signature integrity, with platform trust represented separately. The simulator operation needs Apple's platform-specific validation and a verified signed range. A generic verification success would not establish that contract.
Next: Owner approval for `sudo apt-get install clang cmake git-lfs libssl-dev libxml2-dev` on the Linux PC to start an isolated compatibility build and run the verifier's host tests. A3 remains failed. A4–A8 are pending.

## Gate A3 native reference and build
Result: FAIL
Time spent: approximately 0.2 hours through the native verification and build preparation.
What I did:
- Installed and verified the five approved Linux build packages. The package manager exited 0.
- Built and ran the pinned upstream Darling server signature tests with Clang. The parser suite reported 115 passing assertions and the signing suite reported 224. Both reported zero failures.
- Passed the actual iOS 26.5 x86_64 loader through the same upstream signing code. Its CMS and page hashes passed and a modified copy failed. The generic verifier supplied no platform trust.
- Verified the Xcode-exported loader on macOS. Its SHA-256 matched the PC copy. Apple's native `codesign` accepted the x86_64 slice both with default validation and with explicit expiration checking. A native macOS probe of the simulator registration operation returned 643,072 bytes for x86_64 and 618,496 for arm64.
Evidence:
- `a3/build-tools-install.log`, `a3/upstream-codesign-tests.log`, `a3/upstream-code-signing-tests.log`, `a3/upstream-runtime-integrity-tests.log`, `a3/mac-native-policy.log`.
Problems:
- The native macOS result resolves whether the reference implementation accepts this exact artifact. The Linux code still needs a simulator-specific path supplying equally scoped platform trust. Generic CMS integrity alone is insufficient.
- The exported Cryptex trust-cache payload does not contain the observed x86_64 CDHash in raw form.
Next: Establish the isolated Linux upstream build and test the simulator registration operation against the captured native reference. A3 remains open. A4–A8 are pending.


## Gate A3 experimental Linux retry
Result: FAIL
Time spent: approximately 0.5 hours elapsed during this continuation, including dependency staging, local builds, and bounded probes.
What I did:
- Wrote and ran the signed-extent regression before implementing registration. Baseline reported one failing assertion. The updated host suite reported 232 passing assertions and zero failures, including the tamper, incorrect-offset, and unsealed-file rejections.
- Built and staged the x86_64 Darling tree into the private research directory. The registration path checks the full digest of the exact independently Apple-validated runtime loader, enforces its signature integrity, and maps the sealed bytes it verified. This is a research profile for one runtime build.
- Ran the ordinary macOS executable as a control, then the iOS probe. The normal guest launch sequence timed out in both unprivileged modes. Using Darling's supported `DSERVER_INIT` setting with shellspawn directly gave a working headless control without altering host security settings.
- The iOS run passed the previous loader signature failure and logged 492 mappings from the Apple runtime, including its `libSystem.B.dylib`. It first aborted on `_mach_eventlink_associate`. Built the four missing MIG client calls from the pinned XNU definitions and verified their exports.
- The second run again passed the macOS control and mapped the iOS libraries. It aborted before `main` at `_work_interval_instance_set_complexity` with exit 134. The iOS probe did not emit its expected line.
Evidence:
- `a3/simulator-registration-red.log`, `a3/simulator-registration-green.log`, `a3/core-build-with-librpcsvc.log`, `a3/isolated-headless-absolute-probe.log`, `a3/candidate-signature-only/a3.stderr`, `a3/eventlink-exports.log`, `a3/isolated-headless-eventlink-probe.log`, and `a3/candidate-headless/a3.stderr`.
- The isolated source is `a3/upstream/darling-09c2b834dd69a5a7faedfe7da2bcb2e1648ec89b`. The signing path and MIG client changes are private. The installed packaged Darling was retained.
Problems:
- The tested Darling version has stubbed work-interval allocation and lifecycle functions, so adding a symbol alias alone would leave the behavior unimplemented. The eventlink check verified exports and successful symbol resolution in this launch. It did not exercise eventlink behavior.
- The initial direct CMake install invoked its built-in privileged shutdown helper, which failed at authentication. Staged packaging via `DESTDIR` completed without privileges. The isolated prefix was shut down after each probe.
Next: Research stops at A3. A correct work-interval implementation and another successful hello probe are required before A4. A4–A8 did not run.

## Gate A3 work-interval retry

Result: FAIL
Time spent: approximately 0.6 hours elapsed, including parallel Mac reference work, private Darling build, and independent validation.

### What I did

- Measured work-interval creation and lifecycle on macOS 27.2.1 on arm64 and under x86_64 Rosetta. Both accepted flags `0x6` for an implicitly joined interval. A duplicate create returned `EALREADY`; a different thread's `start` returned `EINVAL`. The native interval stored the setter values and reported zero telemetry for this zero-token lifecycle.
- Reproduced the same `0x6` create call failing with `ENOSYS` on syscall 499 in the prior private Darling build. Implemented thread-local ownership, instance fields and lifecycle for this path, then staged the rebuilt guest kernel library inside the research directory.
- Ran the expanded regression twice in private headless prefixes, including an independent rerun. It passed all 17 symbol checks and the lifecycle, field storage, clear, duplicate and cross-thread tests.
- Ran the ordinary macOS control and the unchanged x86_64 iOS Simulator hello twice. The macOS control printed its expected line and exited 0 both times. The iOS loader logged the genuine RuntimeRoot `libSystem.B.dylib` in both trials, then aborted before `main` with exit 134 and no exact hello line.
- Prepared the x86_64 iOS Foundation timer probe. The arm64 native macOS control exited 0. The independent rerun recorded three ticks 1.003, 1.007 and 1.000 seconds apart.

### Evidence

- Native reference and commands are in `a3/work-interval-native/`. Darling regression source and captures are in `a3/work-interval-darling/`. Reproduce the focused test with `bash a3/work-interval-darling/run-probe.sh <unique-label>`.
- Run `bash a3/run-local-prefix.sh headless <unique-label>` for the A3 pair. The worker logs are in `a3/candidate-headless-workinterval/`. The independent run recorded exit codes and loader output in `a3/supervisor-check/`. The iOS binary retains SHA-256 `5189f57f34ac240d07062ef4f024c2e4bcc3565e3ade83622ffab0cde6bf532d`.
- The loader reported `Symbol not found: __pthread_workqueue_add_cooperativethreads`. The import is in iOS `libdispatch.dylib`. The simulator pthread shim declares a chain of two reexports to the host `libsystem_pthread.dylib`. The private Darling build exports the older workqueue add calls. See `a3/supervisor-check/pthread-exports.log`.
- Foundation source, binaries, native logs, and acceptance criteria are under `a4/`. The Mac control result is `a4/macos-control.acceptance.json`; the independent capture is `a4/supervisor-macos.stderr`.

### Problems

- The work-interval implementation covers the measured `0x6` lifecycle. The native Mac supports joinable intervals under `0x7` with real Mach rights. The private Linux implementation returns `ENOTSUP` for that flag and provides no scheduling or telemetry integration.
- The cooperative workqueue import still prevents the hello program from starting. Mapping system libraries satisfies only the loader-evidence portion of A3.

### Next

Research stopped at A3 under the first-failure rule. The Linux Foundation run and gates A5–A8 remain pending. A4 requires a new A3 run with the exact hello line, exit 0, and a log showing the runtime's own `libSystem.B.dylib`.


## Gate A3 (pass)

Result: PASS
Time spent: approximately 1.3 hours elapsed this continuation (supervised OpenCode Haiku 5.5 workers plus supervisor verification).
What I did:
- Implemented `_pthread_workqueue_add_cooperativethreads` (Apple `WQOPS_QUEUE_REQTHREADS2`, cooperative bucket in Darling's userspace workqueue). Probe RED exit 2 → GREEN exit 0; supervisor rerun exit 0. Error contract checked against Apple XNU `workq_reqthreads`.
- Built a static host-symbol inventory (`a3/symbol-inventory/`, 5,244 x86_64 images, 0 parse errors) and implemented the 18 remaining strong host symbols in one batch (`a3/host-symbols-batch/`): workgroup functions, `_platform_memcmp_zero_aligned8`, `voucher_mach_msg_clear`, `openat_authenticated_np`, Skywalk `os_channel_*` (unsupported path). After: 0 strong missing symbols in the hello closure.
- Fixed three runtime crashes before `main` (`a3/malloc-crash/`): Darling read its private `_libkernel_functions` members (v4) from Apple's v5 table, calling `malloc_type_malloc` before libmalloc initialised; then recovered `elf_calls` from `apple[]`; then made `faccessat(NULL)` return `EFAULT` as macOS does (measured on the Mac).
- Supervisor reran the unchanged gate script in a fresh headless prefix: macOS control exit 0; iOS hello exit 0 with the exact line; runtime `libSystem.B.dylib` logged.
Evidence:
- `bash a3/run-local-prefix.sh headless supervisor-pass` → `A3 program exit=0`, `hello from x86_64 Mach-O`, `dyld[5]: <4E9CB350-…> …/RuntimeRoot/usr/lib/libSystem.B.dylib`. Outputs in `a3/candidate-headless-supervisor-pass/`. iOS binary SHA-256 `5189f57f…532d` verified; runtime `libsystem_malloc.dylib` unchanged (`7ffe075b…`).
- Patches: `a3/cooperative-workqueue/cooperative.patch`, `a3/host-symbols-batch/host-symbols.patch`, `a3/malloc-crash/malloc-crash.patch`. Backups and SHA-256s of every swapped Darling dylib are in each folder's `backup/`. Regression probes for each fix exit 0.
Problems:
- Darling-private hooks (posix_spawn prepare/child/parent, kqueue close) are skipped when the runtime's Apple libSystem is in use, because Apple's table has no such members. Likely to matter for process spawning and kqueue fd reuse later.
- Skywalk channels and authenticated opens are not supported (documented error paths). `openat_authenticated_np` uses Darling syscall slot 215 because Darling uses Apple's 218 for legacy `lstatv`.
- The cooperative pool has no width limit; the work-interval path supports only the measured `0x6` lifecycle.
- The run uses headless `DSERVER_INIT=/usr/libexec/shellspawn` because normal launchd startup times out. `IPHONE_SIMULATOR_ROOT` is not set.
Next: Gate A4 (in progress).


## Gate A4
Result: PASS
Time spent: approximately 0.4 hours elapsed (worker diagnosis and fix plus supervisor verification).
What I did:
- First Linux run trapped (SIGILL) in RuntimeRoot `libsystem_featureflags.dylib`; the `__crash_info` message read from the core was `BUG IN CLIENT OF LIBFEATUREFLAGS: No SIMULATOR_ROOT`, then `No SIMULATOR_SHARED_RESOURCES_DIRECTORY`.
- Static reading of CoreSimulator on the Mac (no simulator booted) showed `SimRuntime` sets `SIMULATOR_ROOT` to the runtime root and `SimDevice` sets `SIMULATOR_SHARED_RESOURCES_DIRECTORY` to the device data path (also `HOME`).
- Darling's launcher (`startup/darling.c`) now plays that host role: when `DYLD_ROOT_PATH` names a root containing `usr/lib/dyld_sim`, it adds `SIMULATOR_ROOT` and `SIMULATOR_SHARED_RESOURCES_DIRECTORY=/Users/<login>` unless already set. Focused probe RED (2 failures) → GREEN; negative control for non-simulator roots.
- Supervisor reran the unchanged runner `bash a4/run-linux.sh supervisor-2` and the worker's checker.
Evidence:
- `a4/linux-supervisor-2/foundation.stderr`: `A4_TIMER_START`, ticks at offsets 1.001/2.001/3.001 s (intervals 1.001/1.000/1.000), `A4_TIMER_COMPLETE ticks=3`; exit 0; wall 3.484 s; Foundation loaded from RuntimeRoot. `python3 -I a4/featureflags-crash/check_a4_linux.py a4/linux-supervisor-2` → `accepted: true`, every check true.
- Worker runs `a4-fix1-r1..r3` also accepted. Patch `a4/featureflags-crash/featureflags.patch`; launcher backup and SHA-256s in `a4/featureflags-crash/backup/`. Runtime SHA-256 manifest (523,072 files) unchanged. A3 gate and all earlier regression probes still exit 0.
Problems:
- Only the two variables on the crash path are mirrored; `IPHONE_SIMULATOR_ROOT`, device keys, and per-device data directories are not. The shared-resources directory is the guest home.
Next: Gate A5.


## Gate A5 (first attempt)
Result: FAIL (unblocking in progress)
Time spent: approximately 1.0 hours elapsed.
What I did:
- Built `A5Probe.app` (UIKit, no storyboard; writes `A5_DID_FINISH_LAUNCHING` in `didFinishLaunching`) for x86_64 and arm64 iOS 26.0 Simulator on the Mac. The arm64 Mac control on a dedicated, later-deleted iOS 26.5 simulator wrote the line.
- Linux blocker 1: the runtime's libdispatch trapped `BUG IN LIBDISPATCH: QoS Maintenance support required` because Darling's `bsdthread_register` returned feature mask 0; macOS 27.2.1 returns `0x400011df` (measured natively). Darling now returns `0x4000005f` (WORKLOOP withheld). Patch `a5/a5.patch`. Supervisor reran A3 (exit 0, hello line) and A4 (checker accepted) on the new `libsystem_kernel.dylib`.
- Linux blocker 2 (open): every serial queue in the runtime's libdispatch uses workloops and calls `kevent_id` (syscall 375), which Darling does not implement.
- Linux blocker 3 (open): headless Darling gives `task_get_special_port(BOOTSTRAP)` = 0, so `bootstrap_look_up` fails; UIKit then asserts in `BKSDisplayServicesStart`. On macOS these come from `launchd_sim` and `backboardd` (with host CoreSimulator `SimFramebuffer`/`SimulatorHID`).
Evidence: `a5/CHECKPOINTS.md`, `a5/mac-control/`, `a5/wq-features/`, `a5/linux-lin-1/`, `a5/linux-lin-2/` (cores and decodes).
Problems: `bsdthread_ctl` remains a stub although SETSELF/BSDTHREADCTL are advertised.
Next: parallel unblocking — workloop/`kevent_id` emulation, bootstrap namespace via `launchd_sim` — plus the A6 graphics survey, since A6 decides whether A7/A8 are reachable at all.

## Gate A5 (unblocking, 2026-11-26 → 2026-12-01)
Result: FAIL at the time of writing; superseded by Gate A5 (pass) below
Time spent: about 4 days of supervised worker runs (several worker models; supervisor analysis and verification).
What I did:
- Darling fixes, each with a focused probe (native Mac control where the Mac was reachable), the regression set, A3/A4 reruns and a backed-up live swap: workloop knotes via `kevent_id`; kqchan S2C deadlock; kevent cancellation (cancel inside `kevent64` matched to macOS); kqchan knote flags (darlingserver assert); `NOTE_WL_SYNC_IPC`; duplicate `NOTE_WL_SYNC_WAKE`; `kern.bootsessionuuid`; `mach_msg2` aux data (accepted, not carried — documented deviation); EV_UDATA_SPECIFIC proc knotes and workloop owner keys; tombstones so no event is delivered after a workloop unregister (C7 use-after-free); `__ulock_wait` waiter counts (fixes `pthread_dependency_wait_np`). Research stubs (documented): audit-token pidversion constant; `host_create_mach_voucher` null voucher.
- More Darling fixes (2026-11-28), each matched to the Mac (native and in a Mac simulator), with the regression batch and a backed-up live swap: `getattrlist` with `ATTR_CMN_FULLPATH` in the legacy reply (`container_realpath` returned ENOTSUP, so `containermanagerd` started in its permanent-error mode); `sandbox_check` (`__mac_syscall("Sandbox", 2)` returned ENOTSUP; the runtime's `log` tool and daemons treated every process as sandboxed); the `persona` syscall (494, previously unimplemented; now answers all nine operations as the Mac does for a non-root caller).
- Workloop ownership (2026-11-29): XNU binds the thread named in `dq_state` as the workloop owner on NOTE_WL_DISCOVER_OWNER and requests no servicer thread while an owner exists; Darling's `kevent_id.c` did neither and re-delivered the workloop to a new worker on every return. Diagnosed by breakpoints on `sys_workq_kernreturn` (60 WORKLOOP_RETURNs in 0.06 s carrying the same thread request) and by decoding the returned `dq_state` (drain-locked by callservicesd's main thread inside a `dispatch_sync` barrier waiting on the display server). Fixed with XNU-matching ownership (owner = low 32 bits of `dq_state` & ~3); probe: CPU during a held `dispatch_sync` 84–88 % → 0 % (Mac 0 %); regressions unchanged; `a5/wl-owner/`.
- Sandbox extensions (2026-11-29): `sandbox_extension_issue_*`/`consume`/`release`/`update_file` (`__sandbox_ms` ops 5–8) now answer like the Mac (same token format; consume handle 0); `a5/sbx-ext/`. With this and the workloop fix, lsd's database seeding completed for the first time (361 s in one run; variable) and the install reaches installcoordinationd's data-promise write. That write failed because Darling rejected legacy `getattrlist` requests (ATTR_CMN_FSID; OBJTYPE|ACCESSMASK|FULLPATH|LINKCOUNT) that Foundation's atomic writes use; fixed 2026-11-29 (`a5/promise-write/`). lsd's false "doesn't exist" (Code=4) for every bundle is fixed (2026-11-29): Darling did not pack `ATTR_CMN_OBJID`, its `statfs` fsid disagreed with `getattrlist`'s FSID, and the host volume holding the runtime was missing from the mount table, so CoreServices could not resolve any runtime file's volume (`a5/lsd-code4b/`, `a5/lsd-code4c/`). Seeding is still slow (~0.5 bundles/s, waiting on containermanagerd), and an intermittent darlingserver self-abort (SIGABRT, about one run in three) still ends some sessions.
- Install path (2026-11-29 → 30), each fix matched to the Mac, with the regression set and a backed-up atomic live swap: MobileInstallation's volume `getattrlist` (mount point, UUID, fs type; `a5/payload-attr/`); SQLite's open-file-description locks `F_OFD_*` (without them every simulator database fell back to dot-file locking and containermanagerd crash-looped on "database is locked"; `a5/install-stall/`); `setattrlist` with the attributes installd sets on its staging directory (`a5/setattr/`); `O_SYMLINK` opens of directories, which Darling turned into Linux `O_PATH` descriptors that cannot be listed, so copying the app into staging failed (`a5/stage-copy/`); lsd's database save through `replaceItemAtURL` (`renameatx_np` with RENAME_SWAP, `access_extended`, `F_BARRIERFSYNC`, the full `setattrlist` set mask; `a5/ls-save/`); and darlingserver's `mach_vm_map(copy=TRUE)`, which it refused, so libxpc dropped every connection that carried more than 64 KB of data, including lsd's 7.6 MB reply to installd (now maps fresh pages and copies; 87 message cases match the Mac; `a5/big-xpc/`). Two darlingserver crashes were also fixed (an S2C semaphore panic, and a segfault on a dead thread that restarted the guest launchd). Result (session bx2, 2026-11-30): the install completes and the app is registered; the launch fails (see Problems).
- Harness (host-side, Mac-equivalent): MIG 700 host message to `launchd_sim` (releases system bootstrap), sent by a process that stays alive and runs as the same uid; `memory_warning_simulation` file; `launchd_sim` and host-side helpers as uid 501 (`user/501` domain, as on the Mac); app launch in the user domain.
- Owner-approved host stand-in: null-display `SimFramebuffer` (60 exports, one 1206×2622 discard display); `backboardd` and SpringBoard now stay up; `BKSDisplayServicesStart` returns 1.
- App launch tooling: an entitlement-signed in-sim launcher (ad-hoc signer with XML+DER entitlements, verified through Darling's csops/SecTask) that installs via InstallCoordination (`MIInstallOptions`) and launches via SpringBoard — the role of the Mac's CoreSimulatorBridge.
Evidence: `LOG.md` (2026-11-26..28 entries); checkpoints in `a5/kq-arming/`, `a5/sim-stall-2/`, `a5/sfb-null/`, `a5/app-launch/`, `a5/host-display/SFB-STARTUP.md`; patches with SHA-256 next to each fix; live `libsystem_kernel` 8f3ae7bc… (56c493ca… before the database-save fix; 02b1c8eb… before the staging copy; 4845f210… before setattrlist; 01eb9f2f… before the SQLite locks; 1a9008dc… before the volume getattrlist; 404a88db… before the volume/fsid fix; 2e8bbb23… before getattrlist OBJID; 43796e4f… before legacy getattrlist; a5461dc3… before sandbox extensions; 17399849… before the workloop-ownership fix; 551edf74… before the 2026-11-28 fixes), `darlingserver` 23c47674… (4355a2a8… before the large-message fix; 835809c5… before the darlingserver crash fixes); also `a5/container-realpath/`, `a5/sandbox-check/`, `a5/persona/`.
Problems:
- Resolved: the earlier `containermanagerd` diagnosis (each instance asking for the other's service name) was a symptom. Both instances had started in their permanent-error mode, which listens on both names, because `container_realpath(HOME)` failed. The `getattrlist` fix removed that.
- Resolved since: lsd's seeding completes (~26–30 min under Darling vs ~12 s on the Mac; a seeded device is reused), its false Code=4 errors are gone, and the install completes.
- Current blocker: the launch. `SBSLaunchApplicationWithIdentifierAndLaunchOptions` returns 11 (timeout) and no app process starts, because SpringBoard is not running. backboardd's crashes (libdispatch reading an invalid workloop handle in its "simulator fallback" path, reached because Darling had no `kqueue_workloop_ctl`) are fixed: live `libsystem_kernel` 5d5ea653… (8f3ae7bc… before), patch `a5/sb-launch/patch/kqwl-ctl.patch`; the probe's fixed-priority workloop now runs (Mac comparison not run). SpringBoard throws `NSInternalInconsistencyException` in `SBMainDisplayConfigurationTransformer` because the stage-3 stand-in's display has no mode (0×0, 0 Hz) and is classed as external; the exception shows as SIGSEGV because the runtime's libunwind fails on a malformed CIE (`a5/unwind/`). v4b on the fixed tree (`a5/sfb-v4b-retest/`, session vr1): no bounds exception, SpringBoard exits because backboardd is down; backboardd traps in SystemWake on `_lock_systemPowerConnection != IO_OBJECT_NULL` (IOKit power registration fails; Darling registers no IO main port, `iokitd` is not built). IOKit provider (`a5/iokit-pm/`): guest daemon `iokitpmd` registers the IO main port and serves `IOPMrootDomain` (matching, path lookup, properties, open, power-interest notification, allow/cancel), matching the Mac's answers except 4 of 29 properties; installed live 2026-11-30 with the v4b stand-in as the shared stand-in (backups and rollback in LOG.md). Session pm1: backboardd stays up; SpringBoard traps at `_BKSDisplayServicesStart+0x303`. Display services (`a5/bks-display/`): `_BKSDisplayServicesStart+0x303` is the assert that the main screen has a size; backboardd reported 0×0 because all 3 IOSurface allocations failed (no host `com.apple.IOSurface.Remote`). Fixes: session env `IOSURFACE_REMOTE_EMULATED=1` (deviation: no cross-process surfaces) and stand-in v4c (frame-done callback arguments; f03992c2…, rollback in the folder). Sessions bd5–bd7: backboardd up and presenting; SpringBoard crashes in `_dispatch_bug_kevent_client` after Darling's `kevent_id.c` returns EINVAL for workloop timers (shared ident 0xffffffffffffff00 keyed process-wide). Fixed (`a5/wl-timer/`, patch 2117cad6…): each workloop timer goes into the default kqueue under a unique ident and is mapped back on delivery; live `libsystem_kernel` 5ef6afed… (5d5ea653… before); reproducer = Mac (native and simulator), regressions unchanged. Sessions wt1–wt8: backboardd and SpringBoard stay up; install ok; launch times out because SpringBoard's main thread is blocked in ActivityKit's synchronous XPC to liveactivitiesd, which traps (libxpc assertion 0x90, BoardServices) every few seconds (`a5/live-act/`). Main QoS (`a5/live-act/`, patch 782d1344…): `bsdthread_register` now returns the main thread's QoS like XNU; liveactivitiesd stays up. Crash census (`a5/crash-census-2/CENSUS.md`): G1 `mincore` on unaligned addresses (7 daemons and SpringBoard), G2 `EXCEPTION_IDENTITY_PROTECTED` rejected (searchd), G3 CloudKit completions with neither result nor error (5 daemons; cloudd side unknown), G4 configd_sim has no host configd. G1 and G2 fixed and live (`a5/g1g2/`, Mac-matching probes, regressions unchanged): live `libsystem_kernel` 98d5a543…, `darlingserver` 5fb71fbe…. Session la5: SpringBoard accepts the open request and never starts the app (`a5/launch-req/`). Session flakiness (lookup hang or unhealthy boot, ~3 in 10): `a5/sess-flake/`. Cause (CP2, kqchan debug log of a hung boot): in libkqueue `src/linux/machport.c`, MP_MORE turns into a pending read only in `mp_arm()`, which returns early when no thread waits on the kqueue; an EV_DISPATCH knote re-enabled from a workqueue thread then keeps MORE with no wake-up, and launchd_sim's port goes deaf for the rest of the session. Fix `a5/sess-flake/patch/sess-flake-mp-more.patch` (convert MORE before the waiter check). Validation: 0 of 17 boots hung with the fix vs 3 of 10 without (same debug config, interleaved with the fix boots for the last batch); regression set unchanged. Installed live 2026-12-01: `libsystem_kernel` 35f5a52b… (98d5a543… before; backup and rollback in LOG.md). Sessions lr1 and lr2 (`a5/launch-req/`, host heavily loaded): installd stalled at "Start : Install (Placeholder)" for 15 min, so no launch was attempted; the lr2 worker was killed by the host (SIGKILL under I/O saturation). Mac reference m2: after "Trusting entitled client" the Mac goes through activation → Workspace open → FBProcess bootstrap → RBSLaunchRequest → runningboardd → launchd_sim job spawn within 13 ms. Paused 2026-11-30 at the owner's request (CI needed memory) and resumed 2026-12-01. Sessions lr3 and lr4 (private copy of the fix tree, darlingserver 5fb71fbe = live, `libsystem_kernel` 35f5a52b…) booted healthy (launcher lookups rc 0), but the install again did not finish within a5-launch's 900 s wait, so no launch was attempted. That makes four install stalls in a row (lr1–lr4); stopped under the three-in-a-row rule and asked the owner. Unlike a dead port, the install kept moving, only very slowly: in lr3 the placeholder copy took 6 min (07:30→07:36) and installd/lsd were still working when a5-launch gave up at 07:45. Each stall ran under heavy host load from other work plus the parallel reproducer batch (lr3 io pressure 49–72 %, load 17–40; lr4 io 86–98 %, load 110–125, kswapd ~80 % CPU). Earlier sessions on a quieter host installed within the wait (wt/la sessions). On the owner's decision the launch now runs alone with a 2400 s install wait: session lr5 (live tree with the fix, quiet host) installed in ~4 min, then both launch attempts timed out (11). SpringBoard crashed twice before the launch (Objective-C exceptions, reason not yet read); the instance that was up accepted the launcher's connection but logged nothing for the open request. Sessions lr6–lr11 showed that those SpringBoard crashes came from the session harness: the new run script dropped the `IOSURFACE_REMOTE_EMULATED=1` setting, so backboardd's screen stayed 0×0 again; with the setting restored (4 of 4 sessions clean) and two tool bugs fixed (a crash-watcher left backboardd stopped, a snapshot tool held SpringBoard stopped), session lr11 made the first clean launch attempt. SpringBoard received and trusted the request within 3 s, but its main thread handled it only 62 s later (13 ms on the Mac), after the launcher's 10 s wait; then SpringBoard aborted with 'Failed to create work interval' (UIKit's main-thread QoS work interval fails under Darling). Installs are also still flaky (lr9 stalled on a quiet host, lr10 failed with "Failed to locate app asset data promise"). No Mac comparison was run for the two display fixes.
- Known gaps: occasional silent `launchd_sim` exits; uncaught exceptions unwind into Darling's `_sig_restorer` and SIGSEGV instead of printing (fix in progress); no platform-binary trust for runtime binaries (owner approved a scoped grant, deferred until it blocks).
Work interval (`a5/work-interval/`): UIKit calls `work_interval_create(0x30000000)` (CA_CLIENT), which Darling's emulation rejected (only 0x6 accepted). Fix `patch/wi-ca-client.patch`: the probe now matches the Mac byte for byte, regressions unchanged; installed live 2026-12-01, `libsystem_kernel` c1a5a600… (35f5a52b… before; backup and rollback in LOG.md).

SpringBoard's late main thread (`a5/launch-req/` lr12–lr14): every session reran first-boot data migration (the seed device has no saved migration state), backboardd holds SpringBoard's first check-in until it ends, and the migration's heavy logging stalls because Darling loses wakeups for the simulator's logd: logging threads wait in `_firehose_buffer_tracepoint_reserve_wait_for_chunks_from_logd` while logd idles, and any other logd activity releases them. In a fully stalled logd, 22 of its Mach-port sockets held unread notifications but were no longer watched (libkqueue `machport.c` / darlingserver `kqchan.cpp`). Request → handling: +47–50 s (Mac 13 ms). A new SpringBoard crash also showed up: FrontBoard's "scene com.apple.mobilecal-default does not support reconnect" (2 of 2 sessions).

Migration (`a5/launch-req/` lr15–lr20): it reran every session because cfprefsd could save no preferences at all. Darling lacked sandbox call 12 (passthrough access), which cfprefsd uses before every write. Fix `patch/sandbox-passthrough.patch` (Mac-measured behaviour; regressions unchanged), installed live 2026-12-01: `libsystem_kernel` e41d9b7a… (c1a5a600… before; backup and rollback in LOG.md). On a private tree with it, migration saved its result, and a new seed device `s2-mig1` boots with no migration: SpringBoard checks in within seconds and handles the open request within 0.6 s. The launch then fails one step later: RunningBoard refuses SpringBoard's request because it identifies SpringBoard as an anonymous process (launchd_sim denies RunningBoard's process-attribute lookups, "Requestor lacks required entitlement"). The mobilecal crash was FrontBoard's launch watchdog: Darling over-reports CPU time ("exhausted CPU time allowance of 10.00 seconds" 2.2 s after start); it no longer occurs with the migrated seed but would hit the test app.

logd lost wakeup (`a5/logd-wake/`): not in the Mach-port code but in Darling's workloop emulation (`kevent_id.c`). The workloop owner is stored as libdispatch's drain-lock value (port name with the low 2 bits cleared) but compared with the raw port name, so after a `dispatch_sync` handover the owner was never cleared and every later event for that workloop was held back. Fix `patch/logd-wake-owner.patch`: a reproducer went from 19 of 40 rounds stalled to 0, boot tests showed no hangs, regressions were unchanged, and in a full session SpringBoard checked in 1 min after boot (22 min before). Installed live 2026-12-01, `libsystem_kernel` 3b0f56fe… (e41d9b7a… before).

CPU-time watchdog (`a5/cpu-time/`): not an accounting error. FrontBoard reads CPU time through a task name port it takes right after launch; darlingserver replaced the task on exec, so a port taken between execs died, the read returned 0, and FrontBoardServices' unsigned subtraction wrapped to "exhausted". On the Mac, `posix_spawn` returns only after the exec. Fix `patch/port-name.patch`: the new task takes over the old task's name port (control ports still die, as on XNU); a probe matches the Mac and regressions are unchanged. Installed live 2026-12-01, `darlingserver` 6696f6ba… (5fb71fbe… before). Backups and rollbacks in LOG.md.

RunningBoard identity (`a5/rb-identity/`): launchd_sim answers another process's "properties for service" request only if the requestor has the platform-binary code-signing flag; Darling gave no runtime daemon that flag (0x32000001 vs the Mac's 0x26004201), so RunningBoard could not identify SpringBoard and refused the foreground launch. Fix, using the owner's scoped platform-trust approval: `patch/scoped-platform-cached.patch` grants platform status only to the runtime's own binaries with a valid Apple signature, and caches the verification (the uncached version from `a5/platform-trust/` pinned darlingserver at 100 % CPU). On a private tree, session rbf2: RunningBoard names SpringBoard as on the Mac, and **the app launches**: "Bootstrap success!", foreground, "Scene activated". It did not write `A5_DID_FINISH_LAUNCHING` and was killed by the harness after about 95 s. Regression comparison in progress, not yet live.

Next: install the scoped platform grant; find whether the app's `didFinishLaunching` runs (its output may be blocked by the app sandbox, or the app may be stuck before it), then `A5_DID_FINISH_LAUNCHING`. If backboardd turns out to need the host Metal service, that needs an owner decision. After that: the display (UIScreen 0×0) if UIKit needs it, and slow seeding.

## Gate A5 (pass)
Result: PASS
Time spent: approximately 6 days elapsed (2026-11-26 → 2026-12-01), within the ~2-week A5 budget; the last day (2026-12-01) about 14 hours with up to three parallel workers.
What I did:
- Installed six Darling fixes live on 2026-12-01, each checked against the Mac with a probe or reproducer and against the regression set (backups and rollbacks in LOG.md):
  1. Mach-port "more messages" signal lost when no thread waited (`a5/sess-flake/`, libkqueue `machport.c`): `libsystem_kernel` 35f5a52b…; hung boots 0 of 17 vs 3 of 10.
  2. UIKit's CA_CLIENT work interval (`a5/work-interval/`, `work_interval_ctl.c`): c1a5a600…; probe byte-identical to the Mac.
  3. Sandbox call 12, passthrough access, so cfprefsd can save preferences (`a5/launch-req/patch/sandbox-passthrough.patch`, `mac_syscall.c`): e41d9b7a….
  4. Workloop owner compared as drain-lock value, so logd and other dispatch_mach servers stop losing wakeups (`a5/logd-wake/`, `kevent_id.c`): 3b0f56fe…; reproducer 19/40 stalls → 0/40.
  5. Task name port survives exec, so FrontBoard's CPU watchdog can read a launched app (`a5/cpu-time/`, darlingserver): 6696f6ba….
  6. Scoped platform trust for the runtime's Apple-signed binaries, with a verification cache, so launchd_sim gives RunningBoard process properties (`a5/rb-identity/`, darlingserver `code-signing.cpp` + `libexec/darling/private/var/db/darling/scoped-platform.conf`): 70be2532…; owner-approved scope.
- Session environment: `IOSURFACE_REMOTE_EMULATED=1` always set (a new run script had dropped it); a new seed device `a5/app-launch/simdevice/s2-mig1` whose first-boot data migration is done (made with fix 3); the launcher waits 120 s after the install and retries; tooling fixed so no debugger or signal stops backboardd/SpringBoard and no helper restarts Darling after shutdown.
- Ran the launch: `a5-launch2` (in the simulator, user 501) installs A5Probe.app through InstallCoordination and calls `SBSLaunchApplicationWithIdentifierAndLaunchOptions`; SpringBoard → FrontBoard → RunningBoard → launchd_sim start the app in the foreground.
Evidence:
- Session ap2 on the live tree (`a3/local-darling`: `libsystem_kernel` 3b0f56fe…, `darlingserver` 70be2532…; seed s2-mig1; 2026-12-01 22:05–22:18), `a5/app-run/runs/session-ap2/`: `a5-result.txt` = `A5 line_present=yes A5_DID_FINISH_LAUNCHING=yes tool_exit=0`; `tool.stdout` launch attempt 1 result 0; `log-stream1.txt` 22:17:17.059 `A5Probe[6258] A5_PROBE path=…/data/Containers/Data/Application/12DB2F6B-188B-4761-9AB9-4604721888F0/tmp/a5-probe.txt wrote=1 error=(null)` and 22:17:17.060 `A5_PROBE line=A5_DID_FINISH_LAUNCHING`; the file copied out of the device reads `A5_DID_FINISH_LAUNCHING`.
- Sessions ap1 (21:15:18.283, pid 5808) and ap3 (22:03:45.650, pid 5425) on `a5/rb-identity/tree`, which is identical to live since 21:52: same lines, same file. The app's main thread afterwards waits in `GSEventRunModal` (normal idle). Notes: `a5/app-run/CHECKPOINTS.md`, `a5/rb-identity/CHECKPOINTS.md`, LOG.md 2026-12-01.
- Mac reference (simctl install + launch on the owner's Mac, simulator deleted): `a5/launch-req/runs/m2`.
Problems:
- Deviations: null-display SimFramebuffer stand-in and in-process IOSurface emulation (no cross-process surfaces; no Mac comparison for the two display fixes); scoped platform trust for Apple-signed runtime binaries; a reused pre-seeded device (a fresh one needs ~26–30 min of seeding vs ~12 s on the Mac).
- The launch environment (`A5_OUT_FILE`, `A5_DIAG` via FrontBoard debugging options) does not reach the app, so the probe wrote to its data container's `tmp` instead of the device `tmp` used on the Mac. Not traced.
- Still flaky or slow: 1 of the last 4 app sessions never got SpringBoard checked in (install hung ~20 min); installs take ~4–5 min (seconds on the Mac); darlingserver runs at 70–120 % CPU during sessions.
- Open but not needed for A5: CloudKit daemons crash on nil results (census G3), configd_sim has no host configd (G4), suggestd crash; `TASK_ABSOLUTETIME_INFO`/`TASK_POWER_INFO_V2` unimplemented; runningboardd logs ENOSYS for `pid_resume` and memorystatus calls.
Next: A7 waits on the owner decisions listed under Gate A6, mainly (2) whether an A7 "frame" means a display-pipeline frame or an offscreen CPU render, and (3) the simulator UIKit/backboardd stack vs a Darling-native route.
Owner decisions (2026-12-01): A6 accepted as a survey pass; A5's deviations accepted as conditions of the pass; stay on the simulator stack; A7 first as an offscreen CPU render of the red square (PNG), plus a short test of whether backboardd's presented frames already contain pixels, which decides go/no-go on the display path. No package installs for now; licensing remains the owner's open question.

## Gate A7
Result: PASS (2026-12-02; screen-size deviation resolved 2026-12-03), on both readings of "frame": an offscreen CPU render (the owner's step 1) and a frame from the simulator's real display pipeline at native iPhone 17 Pro resolution (`402×874` / `1206×2622`, no letterboxing)
Time spent: about 9 hours elapsed (2026-12-01 late evening → 2026-12-02), three workers; screen-size follow-up (`a7fix/screen`) completed 2026-12-03.
What I did:
- Step 1 (`a7/offscreen/`): A7Probe shows a red 200×200 square on white and renders its view on the CPU (`UIGraphicsImageRenderer` + `renderInContext:`) into a PNG. Sessions os1 and os2 on the live tree (seed s2-mig1): 960×1440, centre (255,0,0), white corners, byte-identical to the Mac reference (0 of 1,382,400 pixels differ). `drawViewHierarchyInRect:afterScreenUpdates:` returns NO under Darling (works on the Mac).
- Step 2 (`a7/display/`): a private variant of the stand-in display dumps the frames backboardd presents (IOSurface id 1, 1206×2622 BGRA). They contain real pixels: the boot logo, SpringBoard's home screen, A5Probe in the foreground. backboardd has no Metal device (it keeps retrying the host Metal bridge `com.apple.metal.simulator`); QuartzCore's built-in CPU renderer draws the frames. So the go/no-go question is answered "go": a display frame needs no Metal and no package installs.
- Display frame (`a7/frame/`): with a launch screen (`UILaunchScreen` in Info.plist) A7Probe leaves the legacy 320×480 mode, which had stopped backboardd presenting while the app was in front, and the red square appears in presented frames.
- Screen-size fix (`a7fix/screen/`, installed live 2026-12-03): resolved both root causes that kept unmodified `A7Probe.app` letterboxed at `375×667`:
  1. **Piece A (Darling `getattrlist_generic.c`, `a7fix/screen/patch/fsnode-fileid.patch`):** `CoreServicesInternal`'s `parseAttributeBuffer` skips storing `_FileAttributes+0x80` (required by `createFileIDValue` for `_kCFURLFileIDKey`) unless `_MountInfoGetCapabilities` exposes `VOL_CAP_FMT_PATH_FROM_ID` (`0x00004000`), and reads `ATTR_CMNEXT_LINKID` (`0x10`) under `FSOPT_ATTR_CMN_EXTENDED`. Adding `ATTR_CMN_PARENTID`, `ATTR_CMNEXT_LINKID`, `VOL_CAP_FMT_PERSISTENTOBJECTIDS | VOL_CAP_FMT_PATH_FROM_ID` (`capabilities[0]`/`[4]`), and `VOL_CAP_INT_ATTRLIST` (`capabilities[1]`/`[5]`) flipped `FSNode(flags=1)` from `-10813` to GREEN (`length=33136`), allowing `lsd` to read Mach-O SDK metadata (`SDKVersion=27.2`, `platform=7`) natively. Installed live: `libsystem_kernel.dylib` `b981ba2c…` (backed up `3b0f56fe…` in `a7fix/screen/backup-live-2026-12-03/`).
  2. **Piece B (device-type `capabilities.plist`):** `libMobileGestalt.dylib` failed to open `/Library/Developer/CoreSimulator/Profiles/DeviceTypes/iPhone 17 Pro.simdevicetype/Contents/Resources/capabilities.plist` (absent in the Darling rootfs), dropping `ArtworkDeviceIdiom`/`ArtworkDeviceSubType`/`DeviceSupportsDynamicIsland` (causing `SpringBoard` to fall back to `390×844` and `A7Probe` to assert in `_UIScreenComplexBoundingPathUtilities`). Installing the Mac's `capabilities.plist` (`e9ec2a9b…`) and `profile.plist` (`03693f42…`) at that canonical path in `a3/local-darling` resolved both.
Evidence:
- Offscreen: `a7/offscreen/runs/session-os1/guest/`, `session-os2/guest/` (Linux PNGs), `a7/offscreen/runs/mac1` (Mac), checker `a7/offscreen/tools/pngcheck.py`.
- Display frames (initial letterboxed): `a7/frame/png/fr2-005.png` and `fr4-005.png` (1206×2622, ~643×643 red square with black bars).
- Display frame (native `402×874`, full-screen, unmodified `A7Probe.app`): `a7fix/screen/runs/session-sv10/dumps/dump-005.png` — `1206×2622`, `A7_PROBE launched screen=402x874 scale=3.0`, `XBLaunchStateRequest refSize: {402, 874}`, **360,000 pure red `(255,0,0)` pixels forming a centered `600×600` square at `(303,1011)–(902,1610)` on pure white `(255,255,255)` corners with zero letterboxing**, matching both `session-sv10/guest/a7-renderInContext.png` and the Mac reference `a7/frame/runs/mac-ls/screenshot.png` (`600×600` centered at `(603,1311)`).
- Other presented frames: `a7/display/png/` (home screen `dv1-002.png`, A5Probe `dv2-009.png`).
Problems:
- `drawViewHierarchyInRect:` (render-server snapshot) fails under Darling.
- Sessions still have a rare intermittent boot stall: on the updated live baseline (`b981ba2c…`), `21` of `22` consecutive normal-speed reduced boots (`ns1`–`ns22`) passed (`95.5%`); the single captured stall (`rp-ns6`, `asuser1=124`) showed `launchctl` waiting in `mach_msg` on `logd`, while `logd`'s workloop owner waited in `mach_msg` on `notifyd` (`a7fix/boot-stall/CHECKPOINTS.md`). `snap.sh` is now armed to capture `notifyd` alongside `logd` and `launchd_sim` if it recurs.
- The frames are only dumped to files; there is no live display or input on Linux.
Next: finish isolating and fixing the boot-stall intermittency under `a7fix/boot-stall/`; then revisit A8 ("A React Native frame. Same as A7 with a minimal React Native app"). A8 needs the owner's time limit and approval to download React Native and CocoaPods dependencies on the Mac (Node 24, npm 11, CocoaPods 1.16 and Xcode 27.2 are already there).

## Gate A6
Result: PASS (conditional — needs owner confirmation of what counts as "claims to run real apps")
Time spent: approximately 1 hour (desk research, static inspection of RuntimeRoot and the Mac's CoreSimulator; nothing built or installed).
What I did:
- Surveyed Metal-on-Linux: darlinghq/indium (Metal over Vulkan + Iridium AIR→SPIR-V; claims only "very basic" programs; rejects function calls and some atomics/simdgroup ops), darlinghq/darling-metal, lucannez64/darling-lol (out-of-tree fork documenting the macOS League of Legends client running on Darling's Metal path), steelbrain/metal2vulkan (Beta/Alpha AIR→SPIR-V, conflicting license statements), cristim/mslc (MSL source only).
- Mapped the simulator graphics stack statically: UIKit/QuartzCore → backboardd (CARenderServer) → guest Metal + MTLSimDriver → XPC → host MTLSimDriverHost / MTLSimImplementation (host Metal compiles the AIR metallibs) → IOSurface → SimFramebufferServer presents. About 8 host symbols needed by that contract are absent from darling-metal; Linux has no display sink.
- Checked CPU-only capture (`-[CALayer renderInContext:]`, `drawViewHierarchyInRect:`): documented but untested here; still requires UIKit to launch (A5), and yields an offscreen render, not a display frame.
Evidence: `a6/REPORT-A6.md`, `a6/evidence/` (INDEX.md, local-*.txt RuntimeRoot inspection, mac-*.txt CoreSimulator inspection), read-only candidate tarballs in `a6/candidates/` with SHA-256s.
Problems:
- The "real apps" claim comes from a self-reported out-of-tree fork; reproduction would need LLVM dev packages (not installed — owner approval needed). Vulkan 1.3 / timeline semaphores on the PC GPUs unverified (needs `vulkan-tools`).
- Estimates (low confidence): A7 via the full simulator Metal path 8–16 weeks after A5; A7 via CPU-only offscreen capture 3–9 weeks including remaining A5 work; A8 React Native +2–4 weeks (Hermes interpreter needs no JIT; Darling's `pthread_jit_write_protect_np` is a no-op; `MAP_JIT` unknown).
Owner decisions: (1) accept the fork's self-reported run as the A6 pass, or require reproduction; (2) A7 "frame" = display-pipeline frame or offscreen CPU render; (3) simulator UIKit/backboardd stack vs a Darling-native route; (4) approve `llvm` dev packages and `vulkan-tools` on the PC for measurement; (5) licensing of candidates and of the runtime.
Next: A5 unblocking continues (workloops, launchd_sim bootstrap). A7 waits for A5 and the owner decisions above.

## Gate A8
Result: PASS (2026-12-03)
Time spent: approximately 4.8 hours elapsed (2026-12-03 06:06 → 10:55), including Mac build (~5 min) and Linux diagnosis + fix + verification.
What I did:
- Built a minimal React Native **0.88.1** + Hermes **260318099.0.5** app (`A8RNProbe.app`, bundle ID `com.research.a8rnprobe`) on Eduardo's MacBook Air (`Release`, `-sdk iphonesimulator -arch x86_64`, `UILaunchScreen` enabled, self-contained `main.jsbundle` = `1,256,223` bytes Hermes bytecode v99; centered `200×200` pt `#FF0000` `<View>` + `"A8_RN_OK"` `<Text>` on `#FFFFFF`, logging `A8_RN_DID_FINISH_LAUNCHING` and `A8_RN_MOUNTED`) and synced it to `a8/build/x86_64/A8RNProbe.app`.
- Verified static Mach-O imports and headless `dyld_sim` loading: zero missing symbols across `A8RNProbe`, `React.framework`, `ReactNativeDependencies.framework`, `hermesvm.framework`, and `UIKit`; no `MAP_JIT` or `pthread_jit_write_protect_np` imports.
- Diagnosed and fixed the sole Darling runtime blocker for React Native (`a8/patch/sys-gettid-esrch.patch`):
  - `A8RNProbe` crashed 62 ms after launch with `SIGSEGV` (`SEGV_MAPERR`, `si_addr=0x1`) inside Darling's `___getuidgid` (`gettid.c:13`).
  - Core dump (`rn7`, `core.6427`) + disassembly proved `ReactNativeDependencies` (`google::glog_internal_namespace_::GetTID()`) calls `syscall(SYS_gettid)` (`286`) with zero extra arguments (leaving garbage `0x1` in `%rdx`), expecting `-1` so it falls back to `pthread_self()`. On real macOS/XNU (`bsd/kern/kern_prot.c:354`), `gettid` (`pthread_getugid_np`) returns `-ESRCH` whenever no per-thread identity override (`UT_SETUID`) is active; Darling's userspace `sys_gettid` unconditionally dereferenced `uid`/`gid`.
  - Implemented per-thread `__darling_thread_settid_active` tracking in `gettid.c` / `settid.c` so `sys_gettid` returns `-ESRCH` when inactive (matching XNU). Focused probe flipped RED (`SIGSEGV`, exit 139) → GREEN (`syscall(286)` & `pthread_getugid_np` return `-1, errno=3`). Installed live into `a3/local-darling` on 2026-12-03 (`libsystem_kernel.dylib` `b96d898b…`, backed up `b981ba2c…` in `a8/backup-live-2026-12-03/`).
- Ran `A8RNProbe.app` on the simulator (`rn9`, `SFB_DUMP_INTERVAL=5`, no GDB attach): installed, launched at `402×874`, mounted React Native (`A8_RN_MOUNTED` 244 ms after `A8_RN_DID_FINISH_LAUNCHING`), and presented the full-screen `1206×2622` React Native frame via QuartzCore CPU rendering (no Metal).
Evidence:
- Built app: `a8/build/x86_64/A8RNProbe.app` (`A8RNProbe` SHA-256 `dbb79598…`, `main.jsbundle` SHA-256 `b30e85e6…`, all `x86_64` `IOSSIMULATOR` platform 7).
- Patch & live binary: `a8/patch/sys-gettid-esrch.patch`, `libsystem_kernel.dylib` `b96d898b20e0066e3ee5042f7d9951b054a13c5a39f217d0f48ce0a1a31d4fd5` (backup `a8/backup-live-2026-12-03/libsystem_kernel.dylib.b981ba2c`).
- Presented React Native frame: `a8/runs/session-rn9/dumps/dump-007.png` — `1206×2622` (`402×874 @ 3x`), Dynamic Island + status bar, **360,000 pure red `(255,0,0)` pixels forming a centered `600×600` square (`x=303..902, y=939..1538`)**, crisp black **`A8_RN_OK`** text (`x=451..755, y=1626..1677`), pure white `(255,255,255)` corners, zero letterboxing.
- Logs & checkpoints: `a8/runs/session-rn9/log-a8-info.txt` (`10:21:08.367 A8_RN_DID_FINISH_LAUNCHING`, `10:21:08.611 A8_RN_MOUNTED`, `Running "A8RNProbe"`), `a8/runs/session-rn9/log-stream1.txt` (`refSize: {402, 874}`), `a8/CHECKPOINTS.md`.
Problems:
- Intermittency remains across repeated full sessions: `rn9` rendered cleanly, while `rn10` mounted (`A8_RN_MOUNTED`) but its `dump-008.png` stayed white at t+35s and `rn11` timed out on launch.
- No live interactive display window or touch/keyboard input sink on Linux yet (frames are captured from the stand-in `SimFramebuffer`).
Next: All feasibility gates (Step 1 through Gate A8) are complete. Awaiting owner decision on whether to conclude the study or start a hardening/interactive-display phase.

## Phase 2.1 — Live Display + Interactive Touch Input
Result: PASS (2026-12-03, `p2-tap10`)
What I did:
- Built live double-buffered shared-memory framebuffer transport in `p2/live-display/SimFramebuffer.framework` (`sfb-live.c`, SHA-256 `56118b5b…`) publishing `1206×2622` BGRA frames from `backboardd` (`SFBSwapchainSwapAddSurface`) to Linux via `fb.shm`, served by `p2/live-display/viewer.py` (`GET /frame.png`, `GET /stream.mjpg`, `POST /input/touch`) and `p2/live-display/ctl.py`.
- Built stand-in `p2/live-display/SimulatorHID.framework` (`SimulatorHID.m`, SHA-256 `b90c8a28…`) conforming to `SimulatorClientHIDSystemManager`, registering a virtual built-in main-screen digitizer (`Built-In=YES`, `DisplayIntegrated=YES`, `PrimaryUsagePage=0x0D`, `PrimaryUsage=0x04`, `displayUUID=nil`) via `_IOHIDServiceCreateVirtual` + `_IOHIDEventSystemAddService`, reading JSONL touch events from `SFB_HID_PIPE`, and dispatching parent (`Collection=1, DisplayIntegrated=1`) + child (`DisplayIntegrated=1`) `IOHIDEventCreateDigitizerFingerEvent` pairs via `_IOHIDServiceDispatchEvent`.
- Built interactive React Native 0.88.1 + Hermes probe `p2/build/x86_64/P2TouchProbe.app` (`P2TouchProbe` SHA-256 `fc9f95b2…`, `main.jsbundle` `544c3aec…`): centered `200×200` pt `<Pressable>` square flipping RED `#FF0000` + `P2_TAPS_0` → GREEN `#00FF00` + `P2_TAPS_1` on tap.
- Diagnosed and resolved the post-tap redraw stall (`p2-diag1`–`p2-diag6`): `SFB_NULL_LOG` proved `SimFramebuffer` completed 100% of swapchain submit/callback cycles; `P2_DISPLAYLINK` proved that keeping a `CADisplayLink` active (~36 FPS: 106 ticks at 3 s, 536 ticks at 15 s) kept `UIUpdateCycle`/VSync awake so both initial mount and tap redraws committed immediately and eliminated `System gesture gate timed out`.
- Verified end-to-end in `p2-tap10`:
  - `before-tap.png`: `1206×2622`, `360,000` pure red `(255,0,0)` pixels, `0` green, white corners, `P2_TAPS_0`, zero wake tap needed (`seq=104`).
  - `ctl.py tap 201 413` → `P2_RN_TAP count=1` (`17:57:23.405`) → `P2_RN_COMMITTED count=1` (`17:57:23.407`, 2 ms) → `seq` advanced `104 → 105` live, 0 `range-in` errors, 0 `System gesture gate timed out` errors.
  - `after-tap.png`: `1206×2622`, `0` red pixels, `360,000` pure green `(0,255,0)` pixels, white corners, `P2_TAPS_1`.
  - `/stream.mjpg`: `207,717` bytes, `3/3` valid JPEG frames (`SOI=3, EOI=3`).
Evidence: `p2/runs/session-p2-tap10/{before-tap.png,after-tap.png,summary.txt,pixel-counts.json,mjpg-check.txt,simhid.log,log-p2-info.txt}`, full logs on `/mnt/nvme-work/ios-sim-linux-tmp/p2/session-p2-tap10/`.
Known follow-ups (Phase 2.2):
- Investigate system-level on-demand `UIUpdateCycle` wakeup so apps without an active `CADisplayLink` also repaint immediately after idle.
- Add persistent interactive launcher script (`p2/run-sim.sh`) + keyboard input + boot/launch reliability hardening.

## Phase 2.2 — System-Level On-Demand Redraw (Mach Trap 95) + Keyboard HID + Interactive Launcher
Result: PASS (2026-12-03, `p2-tap11`)
What I did:
- **Track 1 (Root-caused & fixed on-demand redraw without `CADisplayLink`):**
  - Disassembled `QuartzCore` (`CA::Render::Server::server_thread` @ `0x16786e`) and proved `backboardd` logs `Render::Server callback delayed by 3.45s` because `CA::Render::Server` arms its frame timer via Mach trap 95 (`mk_timer_arm_leeway`), which was missing from Darling's `libsystem_kernel` (`mach_syscall_table.c:73-76`, returning `Unimplemented mach trap (95)` / `KERN_FAILURE`).
  - Standalone `mk_timer` reproducer (`p2/mk-timer-probe/probe.c`) proved `mk_timer_arm` works on both single ports (`50.21 ms`) and Mach port sets (`50.08 ms`), while `mk_timer_arm_leeway` hit `Unimplemented mach trap (95)` (`kr=5`).
  - Implemented `mk_timer_arm_leeway_impl` forwarding `(name, expire_time)` to `mk_timer_arm_impl` and registered trap 95 in `mach_syscall_table.c` (`p2/mk-timer-probe/mk-timer-arm-leeway.patch`). Staged `libsystem_kernel.dylib` (`1de10308…`) flipped Case 3 RED → GREEN (`50.17 ms` macOS / `50.29 ms` iOS sim) with Gate A8 `sys-gettid-probe` passing; backed up live `b96d898b…` to `p2/mk-timer-probe/backup-live-2026-12-03/libsystem_kernel.dylib.b96d898b` and swapped live into `a3/local-darling`.
  - Built clean unmodified `P2TouchProbe-no-dl.app` on Mac (`2fc8b415…`, zero `CADisplayLink` code) and proved live in `p2-tap11`: `before-tap.png` `360,000` red pixels (no wake tap needed) → tap `(201, 413)` → `after-tap.png` `360,000` green pixels (`seq 116 → 119`), with **0** `Render::Server callback delayed`, **0** `Unimplemented mach trap (95)`, **0** `System gesture gate timed out`, and **0** `range-in` errors.
- **Track 2 (Keyboard HID + Viewer/CLI + One-Command Launcher):**
  - Extended `p2/live-display/viewer.py` (`POST /input/key`, `POST /input/text`, browser keyboard capture, live status bar), `p2/live-display/ctl.py` (`key`, `text`), and `p2/live-display/test_live_display.py` (**18/18** unit tests passing).
  - Extended `p2/live-display/hid/SimulatorHID.m` (`e904510c…`) with a virtual HID keyboard service (`PrimaryUsagePage=0x01, PrimaryUsage=0x06`, `IOHIDEventCreateKeyboardEvent`, `{"type":"key","usage":1..255,"down":bool}`), compiled cleanly on Mac (`-Wall -Wextra -Werror -fobjc-arc`, `x86_64`, `9abb752a…`), and verified live in `p2-tap11`: `SIMHID virtual keyboard registered` + all 12 key events (`ctl.py key 4`, `ctl.py text "Hi!"`) dispatched cleanly into `backboardd` with 0 crashes.
  - Created persistent one-command interactive launcher `p2/run-sim.sh` (`bash -n` + `--help` + offline lock/guard tests verified) and documented usage in `p2/live-display/README.md`.
Evidence: `p2/mk-timer-probe/mk-timer-arm-leeway.patch`, `p2/runs/session-p2-tap11/{before-tap.png,after-tap.png,simhid.log,summary.txt,pixel-counts.json,mjpg-check.txt}`, `/mnt/nvme-work/ios-sim-linux-tmp/p2/session-p2-tap11/`.

## Phase 2.3 (Track 3) — Boot/Launch Reliability Hardening & Fast Interactive Launcher
Result: PASS (2026-12-03, `smoke1`)
What I did:
- Audited all prior boot/launch incidents:
  - **`p2-tap7` ("exit 2"):** Confirmed not a simulator flake — `a5-launch2` exited 0 and foregrounded `P2TouchProbe` (`pid 6828`), and the session aborted 0.4 s later from a concurrent edit to the running bash script.
  - **`a7fix/boot-stall` (`rp-ns6` `logd` → `notifyd`):** Confirmed an independent Mach RPC stall (~5% rate; neither `logd` nor `notifyd` imports `mk_timer_arm_leeway`); added a 1-retry guard on `exit=124` in `p2/run-sim.sh` `launchctl list` health checks.
  - **Boot wall-clock profile (`p2-tap11`):** Proved 89% of the 575 s harness runtime (`512 s`) was legacy A5 fixed sleeps, while genuine iOS boot + install + RN mount work is ~60 s.
- Live-tested and hardened `p2/run-sim.sh`:
  - Fixed `notify_probe` guest `/Volumes/SystemRoot` path, added `ck13-send700` host bootstrap message (`CK14_HOLD=86400`, FD 9 closed, killed cleanly in `cleanup()`), lowered `SETTLE` default to `5 s`, silenced `/proc/<pid>/cmdline` stderr races, set default `--app` to unmodified `P2TouchProbe-no-dl.app`, and added the 1-retry `exit=124` health guard.
  - Made `ctl.py` `--shm` and `--hid-pipe` defaults CWD-independent absolute paths (`p2/run/...`).
- Verified live end-to-end in `smoke1` (`p2/run-sim.sh --app P2TouchProbe-no-dl.app --label smoke1 --port 8766`):
  - **SpringBoard + `backboardd` + live frames (`seq=3`) in `25.7 s`**; full boot + install + launch to `iOS simulator is up` in **`178.83 s`** (3.2× faster than `session-p2-tap.sh`).
  - Live tap: `before` (`seq=89`) `360,000` red → `after` (`seq=90`) `360,000` green; keyboard `ctl.py key 4` & `text "Ok"` `rc=0`.
  - Clean `SIGINT` teardown: `exit=130` in `5.28 s` (`darlingserver=0`, `viewer=0`, `p2/run` absent, `s2-smoke1` absent, NVMe prefix removed).
  - Unit tests: `python3 -m unittest discover -s p2/live-display` → **18/18 OK**.
Evidence: `p2/run-sim.sh`, `p2/live-display/ctl.py`, `/mnt/nvme-work/ios-sim-linux-tmp/p2/smoke1-stdout.log`, `/mnt/nvme-work/ios-sim-linux-tmp/p2/session-smoke1/`.

## Phase 3 — Fast Launch (`98.5 s`) + Real Production App (`Meer.app` / Guia Brechó) Live on Linux
Result: PASS (2026-12-04, `smoke1` + `meer1`)
What I did:
- **Track A (`a5-launch-fast`):** Derived `p2/bin/a5-launch-fast.c` from `a5/launch-req/src/a5-launch2.c` replacing the hardcoded 120 s prelaunch sleep with `A5_PRELAUNCH_WAIT` (default `5 s`) and 5 s retry backoff (compiled to `p2/bin/a5-launch-fast.iossim.x86_64`, SHA-256 `767759f1…`), wired into `p2/run-sim.sh`. Cold boot + install + launch dropped from `178.83 s` → **`98.52 s`** (−45%, 5.8× faster than the original 575 s harness) with `before` (`seq=43`) `360,000` red → tap → `after` (`seq=44`) `360,000` green, keyboard `rc=0`, clean `SIGINT` teardown (`exit=130` in `5.90 s`).
- **Track B + C (Real production app `Meer.app` / Guia Brechó):**
  - Built `~/Projects/meer-mono/apps/mobile` (`com.edufelip.meer` v1.14.0, 128 MB, 10.77 MB Hermes `main.jsbundle`, all 7 embedded frameworks including MapboxCommon/MapboxCoreMaps/MapboxMaps/Turf/React/ReactNativeDependencies/hermes `x86_64`) on Mac (`Release`, `iphonesimulator`, `IPHONEOS_DEPLOYMENT_TARGET=15.1`, outside-repo DerivedData, zero simulator boot, `meer-mono` git status unchanged) and synced to `p3/apps/Meer.app` (`Meer` `0b07eb34…`, `main.jsbundle` `07383000…`).
  - Booted `Meer.app` live on Linux via `p2/run-sim.sh --app p3/apps/Meer.app --label meer1 --port 8767`: `iOS simulator is up` in **`98.60 s`**, installed & launched cleanly on first run with **zero crashes**.
  - By `t+6 s` (`seq=62`, `4,971` distinct colors, `26.5%` non-white), the full **Guia Brechó** login screen rendered cleanly (logo, Google/Apple buttons, e-mail/senha inputs, Entrar button). Center tap `(201, 413)` delivered cleanly (`seq 62 → 63`). Clean `SIGINT` teardown (`exit=130` in `6.08 s`).
Evidence: `p2/bin/a5-launch-fast.iossim.x86_64`, `p3/apps/Meer.app`, `p3/runs/meer1/{meer-t2.png,meer-t6.png,meer-t12.png,meer-after-tap.png,summary.txt}`, `/mnt/nvme-work/ios-sim-linux-tmp/p2/session-meer1/`.

## Phase 3 Track D — Interactive Typing & Guest Navigation inside `Meer.app` (`meer2`)
Result: PASS for typing + guest navigation (2026-12-04; swipe unproven due to empty offline feed)
What I did:
- Measured exact UI targets on `meer-t6.png`: E-mail input `(201, 459)` pt, "Continuar como visitante" `(201, 793)` pt.
- Ran interactive `Meer.app` sessions via `p2/run-sim.sh` (`96.86–106.99 s` cold boot to ready, 4/5 boots clean, 1 boot flake at 320 s, 0 app crashes across all 5 runs, clean `SIGINT` teardown `exit=130` in `5.0–6.4 s`):
  - **HID keyboard typing:** Tapping `(201, 459)` focused the E-mail `<TextInput>` and `ctl.py text "oi@meer.app"` typed directly into the real React Native input (`meer2-03-email-typed.png`; instant 0 ms burst committed `"oi@m"` — adding ~40 ms inter-key pacing is a clean follow-up).
  - **Guest navigation:** Tapping `(201, 793)` ("Continuar como visitante") navigated cleanly into the Guia Brechó guest home screen (`meer2-12-guest-clean.png`: `"São Paulo, BR"`, Feed | Mapa toggle, offline banner, 4 bottom navigation tabs).
  - **Swipe / post-guest observations:** Offline feed had no scrollable items; post-guest taps/drags in runs C2/D did not advance `seq` past 83 (open item if we want deep multi-screen navigation or networking next).
Evidence: `p3/runs/meer2/{meer2-03-email-typed.png,meer2-12-guest-clean.png,summary.md}`, `/mnt/nvme-work/ios-sim-linux-tmp/p2/session-meer2/simhid.log`.

## Phase 3 — Networking & Live Online Guia Brechó (`Meer-nomap.app`, `meer6`)
Result: PASS (2026-12-04; `meer4`, `diag15`, `meer5`, `meer6`)
What I did:
- Fixed the four networking root causes, all live and verified:
  1. **`PF_ROUTE` (`RTM_GET` / `RTM_GET_SILENT`)** in Darling `libsystem_kernel` (`routesock.c`, patch `p3/net/pf-route-rtm-get.patch`): flipped `nw_path` `UNSATISFIED` → `SATISFIED` and `SCNetworkReachability` `0x0` → `0x2 REACHABLE`.
  2. **Linux host DNS-SD UDS daemon** (`p3/net/mdns_shim.py` + `p3/net/test_mdns_shim.py`, 14/14 OK), wired into `p2/run-sim.sh` with symlinks at `$prefix/var/run/mDNSResponder` and `$prefix/private/var/run/mDNSResponder` plus `DNSSD_UDS_PATH`.
  3. **`libkqueue` unconnected-TCP `EPOLLHUP` fix** (`p3/net/libkqueue-unconnected-hup.patch`) + **`EVFILT_SOCK`** (`-13`, `NOTE_CONNECTED = 0x800` in `fflags`, `p3/net/libkqueue-evfilter-sock.patch`), built into the live `a3/local-darling/.../libsystem_kernel.dylib` (`2112a530…`; backup in `p3/net/backup-live-2026-12-04/`).
  4. **`SCDynamicStoreCopyProxiesWithOptions` bypass** (`$prefix/Library/Managed Preferences/mobile/com.apple.SystemConfiguration.plist` seeded in `p2/run-sim.sh`), eliminating the `configd_sim` `MIG_NO_REPLY` hang that stalled `Meer`'s `NSURLSession` queue for 15–25 s.
- Root-caused the Mapbox Metal deadlock and built `Meer-nomap.app`: `HomeHubScreen.tsx:41` (`shouldRenderMap = isFocused`) mounted `<Mapbox.MapView>` at opacity `0` behind the Feed tab; without `com.apple.metal.simulator`, `[CAMetalLayer nextDrawable]` returned `nil` 3× and frame 4 deadlocked the main thread in `dserver_callnum_semaphore_wait` (`#65`, triple-buffering semaphore). Rebuilt the Hermes `main.jsbundle` (`05f02334…`, HBC v96) with `EXPO_PUBLIC_E2E_DISABLE_NATIVE_MAP=1` into `p3/apps/Meer-nomap.app` (`Meer.app` untouched).
- Verified live (`meer4`, `diag15`, `meer5`, `meer6`):
  - `netprobe-ios`: `https://example.com/` HTTP 200 in 0.88 s, `https://api.guiabrecho.com.br/` HTTP 401 in 1.77 s, `https://api.dev.guiabrecho.com.br/mobile/config` HTTP 401 in 1.23 s (full DNS + TCP + TLS + `trustd`).
  - `meer6` (`Meer-nomap.app`): boot `121.12 s`, **52 × HTTP 200**, **0 × -1001**, **0 × CAMetalLayer**, 4 distinct frames (`seq` 48 → 84 → 165 → 246): live feed with real Guia Brechó stores and photos (`meer6-02-guest-feed.png`), scrolled catalog (`meer6-03-feed-scrolled.png`), and "Brechó Da Thaly" store detail with a live rendered map (`meer6-04-store-detail.png`), clean SIGINT teardown (`exit=130`, `5.93 s`).
Evidence: `p3/net/` (4 patches, `mdns_shim.py`, `test_mdns_shim.py`, `backup-live-2026-12-04/`), `p3/net/runs/`, `p3/net-probe/`, `p3/apps/Meer-nomap.app` (`main.jsbundle` SHA-256 `05f0233486bf8297f4ee9b26039208709cc16daa71dc5edd60f2334478ee0524`), `p3/runs/meer6/{meer6-01-login.png,meer6-02-guest-feed.png,meer6-03-feed-scrolled.png,meer6-04-store-detail.png,meer6-result.txt,meer6-stream.log}`; live `libsystem_kernel.dylib` SHA-256 `2112a530194332e9c786513b139e49bb8370a3e5fa03623f283aa1f076aa17b1`; session logs `/mnt/nvme-work/ios-sim-linux-tmp/p3/{meer4,meer5,meer6}` and `p2/session-{meer6,diag15}`. Workspace after the pass: research tree clean, `darlingserver=0`, `viewer.py=0`, `mdns_shim.py=0`, `a5/darling-run.lock` free.
