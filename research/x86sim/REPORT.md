# Meer on x86Sim, 12 December 2026

The [subsequent 50-device qualification and matched comparison](QUALIFICATION.md) supersede the initial reliability and performance assessment below.

This was a private compatibility trial on Linux x86_64. The [reproduction steps](README.md) use a separate backend and isolated device state. Keep the existing CI path in place.

**Decision.** The patched Meer DEV app works on x86Sim. The same arm64 executable and Hermes bundle passed ten consecutive fresh installations and interactive launches, guest smoke (12/12), search (23/23 plus the submitted query check) and the separate Mapbox interaction with visual review. Keychain persistence passed in an isolated probe. The production app, account sign-in, and a full Linux native build remain unqualified.

## Fresh-device reliability

The first batch completed three trials. A signal interrupted the fourth during boot, before installation. Cleanup succeeded. I retained that attempt, moved the driver to a bounded user service and restarted the count at zero. The complete batch ran serially on 12 December from 10:07 to 10:22 local time. Each device had one successful install, registration, one launch, a foreground process, a visible guest-login button and verified cleanup. No command failed or retried installation. Guest, search and map journeys were separate runs.

| Measurement across 10 devices | Median | Range |
|---|---:|---:|
| Device created to home | 61.45 s | 61.42–69.46 s |
| Install request to verified registration | 12.23 s | 7.93–17.37 s |
| Launch request to interactive login | 7.58 s | 5.62–11.08 s |
| Device created to interactive login | 83.69 s | 77.32–90.93 s |
| Stop command, excluding device deletion | 0.70 s | 0.65–0.77 s |
| Device memory peak | 5.51 GiB | 5.35–5.67 GiB |
| Peak sampled proportional memory | 4.98 GiB | 4.74–5.12 GiB |
| Last sampled cumulative device CPU time | 696.52 CPU s | 592.71–716.30 CPU s |
| Peak sampled NVIDIA helper framebuffer memory | 638.5 MB | 597–710 MB |

Each boot used a fresh device with existing translation caches. The sampled minimum host reserve was 15.81 GiB and device swap stayed at zero. PSS covers readable processes in the device scope. GPU data comes from NVIDIA pmon matched to the recorded mtlvk helper PIDs. GPU memory is separate from host memory. The timings include orchestration and observation overhead. All ten helper PIDs exited. Final checks found no device, prefix, scope, owned listener or active trial. The four tracked files in the shared installation retained their original hashes.

The private experiment root is `$X86SIM_TRIAL_ROOT`. See `logs/ten01.log` for the interruption, `logs/ten02.log` for the uninterrupted series and `logs/summary-ten02.json` for the per-device measurements. Run directories in order are `axd969`, `ax717d`, `axc001`, `axe18d`, `ax6cea`, `ax4329`, `axa169`, `axa514`, `axed72` and `ax57fd`. The executable SHA-256 was `3acc7e4dd35fbb94cae25456aa3edb359e9f145305cf8cab1647c92c5637fcdb` and the Hermes SHA-256 was `bcdae737d187fcdd8bdda0fc855a6c090f087c3cb58448a1068fe71069d8ef14`.

## Inputs and controls

- x86Sim v0.13.1, commit `46efe482e14ee0fe6d28aa325ed415954b0d06b6`. The launcher verifies the release SHA-256. CoreSimulator 1174.21 came from Xcode 27.2. The iOS 27.2 runtime build was 24B8117, archive SHA-256 `cf0271763d4ff4f1b3ed4623c0e74dae4d522b716e0e949bfbd4d7a9e6c9ff80`.
- One iPhone 17 Pro at a time, NVIDIA RTX 4060 Ti, no injected Metal guard, 12 GiB device cap, no device swap, 6 GiB host reserve. Initial parallel framework extraction exhausted its preparation scope. Constraining extraction to two workers completed all 113 frameworks. An early preflight failed before the runtime was ready. The device trials reused a translation cache.
- Meer DEV 1.14.0 (1) from the Mac build near `34d8fc8f0` with local iOS edits. The main executable and all seven embedded frameworks include arm64 simulator slices. No device executable was converted. The DEV API health endpoint was probed during testing, so these results do not characterize API cold starts.

## UIKit and Keychain

The original app installed in 10.60 s on `axbec7`. UIKit rejected the launch because this SDK build requires the scene lifecycle. Adding only a scene manifest on `ax1123` produced a foreground process with a black screen. A separate scene-enabled build starts React Native in a window bound to the scene. That build reached guest login. It has the same embedded URL set but a different Hermes bundle hash, so the native patch was not the only changed input. The scene build archive SHA-256 is `a926bfc836b3c79f836f2083e61ccb2e72664964d6babfd28fc20fcec1200f36`. The application checkout was left unchanged. Deep links and authenticated sessions remain untested.

The ad hoc KeyProbe control on `axf83f` failed SecItemAdd with -34018. With the probe's own synthetic access group, `ax9def` and `axa366` each wrote and read a random value, terminated, and matched its stored digest after relaunch. On `ax9def` home readiness took 70.02 s from creation and 9.91 s on a warm boot. This establishes probe persistence across process restarts only.

## Developer workflow

Expo iOS prebuild and a separate 10.9 MB Hermes export completed on Linux. CocoaPods resolved 167 pods from 127 dependencies, including Mapbox, in a private copy of the checked-in Meer project. The generated project also needed the DEV configuration file, modular headers and removal of a literal placeholder credential on public Mapbox downloads. The native build then stopped at `xcbuild: error: no darwin SDK bundle`. Simulator resources alone do not supply that SDK. The running app was built on the Mac. Metro attachment, Fast Refresh, interactive React Native debugging, XCTest and Detox remain unqualified. The existing Detox configuration expects Xcode and Apple's simulator.

## Existing Ashnazg path and ET-633

The isolated iOS 26.5 control used the original app's x86_64 slice with the Metal guard. Two attempts hit memory limits, one stalled in configd, one crossed the host reserve during installation and one was refused before boot. These are failed or skipped controls. They cannot support a paired speed comparison. The older installer sends its request directly to IXAppInstallCoordinator. x86Sim uses CoreSimulatorBridge and has a separate 120 s client wait and 300 s guest wait. An x86Sim success cannot identify the cause of a missing Darling callback.

The updated Ashnazg CLI waits for a successful requested app exit as well as the ready banner. A forced 2 s install timeout on `xsbase05` returned a phase-specific error and cleaned up. A stop during installation on `xsbase07` took about 24 s because the child inherited an ignored SIGINT. After resetting it, `xsbase08` stopped on the first interrupt in 9.01 s with exit 130. The shell now waits interruptibly and protects teardown from repeated signals. Cold and warm app operations validate APP_TIMEOUT and retain the 300 s default. The tool's advertised 2400 s internal wait does not override the outer cap.

This fixes false readiness and interrupted teardown. The intermittent missing completion remains unexplained. Before changing the shared backend, capture a natural stall with timestamped installer callbacks, service lifetime and memory pressure, and compare guest registration at the timeout against an eventual reply. Avoid a blind retry while installation may still be in progress.

## Meer journeys

The first scene build omitted the public Mapbox client setting. The map screen explicitly requested it on `ax3847`. For a second variant I reused the public client setting from the existing local Meer simulator app, exported a new DEV Hermes bundle with a clean Metro cache on Linux, copied it into a private arm64 scene build and signed that copy. No public client value is included in this repository. Both variants are separate from the installed backend.

- **Guest** passed 12/12 on `ax0ab5` and on the Mapbox build `ax2ca0`. The latter recorded 6 DEV API 200s. Earlier `ax6bf9` showed the populated Categories page but the initial adapter missed the list container. The corrected check inspects the exact ancestor of a visible card.
- **Search** passed 23/23 on `axc637` and again with stricter checks on `ax4a15` using the Mapbox build. The latter observed B, Br, Bre, Brec, Brech and Brecho in 5.654 s before Enter. Both localized chip IDs disappeared from the full accessibility tree. The fresh app made one completed, unmocked GET to the DEV stores endpoint with the case-insensitive query brecho and HTTP 200. The returned card was visible. The field displayed **Brecht** after submission, a visible autocorrection discrepancy. Only the later run checked the actual request.
- **Network and graphics logs** on `ax2ca0` and `ax4a15` showed no -1001 timeouts or nil Metal layers during the checks. Resolver and successful HTTP evidence were present for the hosts requested by each flow. These checks cover the capture window only.
- **Mapbox** on `ax01fa` showed streets and landmarks around República and Liberdade before one swipe and Cambuci and Museu da Imigração afterward. Search Here appeared and disappeared on tap with the native map still present. I inspected both PNGs. An earlier diagnostic on `ax176e` showed tiles after manual interaction, but its automated check missed the map ancestor and timed out. The updated adapter verifies the Mapbox view in the attribution button's path. The recorded `ax01fa` pass includes a separate manual visual review here. Future automated runs return inconclusive until visual review.

The search development attempts remain failures. On `ax94ba`, the CLI interpreted a single decimal digit as text. On `ax0268`, hex key dispatch waited for UI settling and exhausted the typing budget. The correction sends zero-padded decimal HID usages. On the Mapbox variant, `axd807` was interrupted during typing and required separate cleanup. On `ax5340` the first readback matched too late. The runner now skips heavy synchronous process scanning on short calls, keeps the memory reserve check, and still rejects late replies. Neither deadline was increased.
