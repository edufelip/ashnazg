# Meer DEV on Linux • 12 December 2026

**Update** — The [full guest qualification](GUEST_QUALIFICATION.md) subsequently passed 50 consecutive fresh devices with a DEV health check before launch. The original measurements below retain the earlier network failure.

## Fresh-device qualification

**50 consecutive passes on 50 distinct x86Sim devices.** The second batch ran serially from 11:36:53 to 12:51:57 São Paulo time. Each trial created an iPhone 17 Pro, waited for home and input readiness, checked that the app was absent, installed Meer once, verified LaunchServices registration, launched once and observed the foreground app with a visible guest-login button. Stop, deletion, an empty device list and cleanup checks were required. This measures readiness for interaction. The guest journey was measured separately.

The first batch stopped at preflight 45 after 44 successes. One-minute host load was 37.2 against the engine limit of 32. No device existed for that preflight. The original batch fails verification and its successes are excluded from the table. The second batch waited up to 900 seconds before allocating each run for host load below 16 and at least 14 GiB available. Device admission and the original limits still applied. A failed admission, device, install, launch or cleanup would end that batch.

| Measurement | Median | p95 | Range |
|---|---:|---:|---:|
| Creation complete to home | 61.50 s | 63.47 s | 59.42–71.42 s |
| Install request to registration | 12.35 s | 14.49 s | 7.89–18.39 s |
| Launch request to interactive login | 7.89 s | 10.22 s | 5.56–11.75 s |
| Creation complete to interactive login | 84.11 s | 89.50 s | 77.20–93.81 s |
| Stop command, excluding deletion | 0.72 s | 3.94 s | 0.45–6.15 s |
| Device scope peak | 5.53 GiB | 5.75 GiB | 5.05–5.79 GiB |
| Peak sampled PSS | 4.97 GiB | 5.05 GiB | 4.42–5.08 GiB |
| Last sampled device CPU time | 701.38 CPU s | 722.73 CPU s | 574.44–725.19 CPU s |

Percentiles use nearest rank and durations use monotonic stage differences. Each row covers all 50 devices. Creation to login includes readiness checks between stages. Hardware and translation caches were already warm. Scope measurements end before stop. The 3,186 scope samples showed zero device swap. Minimum observed host memory available was 14.53 GiB. PSS includes readable processes only. Peak sampled NVIDIA helper framebuffer memory had a median of 670.5 MB and ranged from 370 to 758 MB. Each of the 50 helpers matched its device PID and exited. GPU sampling was missing for the first eight devices of the earlier failed batch.

The [offline verifier](qualify.py) cross-checked the ordered batch log, per-device stages, 875 command records, foreground and login evidence, resource limits, cleanup and app hashes. It rejected the interrupted four-attempt pilot and the failed first qualification batch. Receipts are local observations, without independent attestation. Under an independent constant failure probability model, zero failures in 50 gives a one-sided 95% upper bound of 5.82% on that probability (1 − 0.05^(1/50)). One host and shared caches limit the inference. This result alone cannot certify a failure rate below 1%.

## Reproduction and evidence

Follow the [private setup](README.md). From this directory, with the isolated root and app already prepared, use a fresh log name and keep evidence private.

```sh
umask 077
python3 trial.py --app "$X86SIM_TRIAL_ROOT/mapapp/Meer.app" --count 50 --wait-for-host 900 >batch.log 2>&1
python3 qualify.py batch.log --count 50 \
  --expect-meer-sha256 3acc7e4dd35fbb94cae25456aa3edb359e9f145305cf8cab1647c92c5637fcdb \
  --expect-hermes-sha256 bcdae737d187fcdd8bdda0fc855a6c090f087c3cb58448a1068fe71069d8ef14
```

The private host root is `$X86SIM_TRIAL_ROOT`. The original batch is in `logs/q50.log` and `q50/verdict.json`. The complete series is in `logs/q50b.log`, `q50b/verdict.json` and `logs/summary-q50b.json`. The frozen runner is under `q50b/harness`. The optional NVIDIA sampler is separate from the verifier. Both batches ran in bounded user services. The [earlier proof](REPORT.md) documents the private scene build, Mapbox configuration, host and runtime versions.

## Matched workload on the two Linux backends

**x86Sim reached the login screen in 3/3 runs and passed the entire guest flow in 2/3. The reduced Ashnazg setup installed the app in 3/3 and reached login in 0/3.** There are no completed Ashnazg login times to use for an end-to-end speed ratio.

The inputs were the two simulator slices from one universal Meer DEV 1.14.0 (1) scene build, signed separately with identical Hermes bytecode. Of 1,155 files, 1,146 matched byte-for-byte. The main executable, seven framework binaries and signature manifest differed. The x86_64 executable SHA-256 was `dbf5b74516fe159844b29e7e59373d383b9a96b060db3a2615300dd5b8aa1762`. The [12-step guest flow](flows/ci-guest-smoke.json) SHA-256 was `e3a7a491711ed02b137086f4cd8def200b96646ef936a95b84cf36dc42ab8129`.

The standard Ashnazg control, `q50d01`, reached its first frame at 32.29 s and hit the 12 GiB scope ceiling while setting up configd. The host monitor requested stop at 43.00 s when anonymous, shared and kernel memory exceeded 11.5 GiB. The kernel killed processes in the constrained scope during shutdown. Installation never started. The CLI stop returned success despite a Darling shutdown error. The scope, clone, prefix, pidfile and ports were clear afterward.

For a second comparison, I used an isolated Ashnazg copy with 115 Apple daemon labels common to the two runtimes. I deferred 25 jobs to first use and omitted 204 daemon files. This is an experimental service configuration. The private launcher retained configd, the UI inspector and the usual six launch attempts. Both sides used fresh devices, a 12 GiB scope limit with no swap, a 6 GiB host reserve, no injected Metal guard and the same host. The three blocks alternated order. No devices overlapped.

| Block | Backend and run | Install | Login | Full flow | Peak scope |
|---|---|---:|---:|---:|---:|
| 1 | Reduced Ashnazg q50d02 | 10.50 s | Failed | Unreached | 12.00 GiB |
| 1 | x86Sim ax7e34 | 8.39 s | 85.23 s | Failed at 12 | 6.64 GiB |
| 2 | x86Sim axfa82 | 12.49 s | 85.92 s | 96.35 s | 5.84 GiB |
| 2 | Reduced Ashnazg q50d03 | 11.21 s | Failed | Unreached | 11.52 GiB |
| 3 | Reduced Ashnazg q50d04 | 14.20 s | Failed | Unreached | 11.50 GiB |
| 3 | x86Sim axa3fa | 9.12 s | 80.76 s | 87.91 s | 5.57 GiB |

For this comparison the clock starts before device creation or cloning, after host checks. Installation is a separate interval ending at verified registration on x86Sim and at the install callback on Ashnazg. Ashnazg log polling adds about 0.2 s resolution. The two backends use different graphics, observers, scope membership, caches and operating systems. x86Sim translates arm64 iOS 27.2 and the Ashnazg Darling backend runs x86_64 iOS 26.5. Measurements describe these configurations. They cannot isolate the cost of translation or establish a general memory ratio. The scope peak includes reclaimable cache.

All three x86Sim trials reached Categories. In the first, 48 HTTP 200s included five DEV API responses, but the checker counted one `Code=-1001` in Meer's log. The network capture counted zero timeouts. The retained 64 KiB app-log tail lacks the line, so its origin is unknown. Both later runs passed with six DEV API 200s each and zero reported timeouts or nil Metal layers.

Each reduced Ashnazg run reported a successful install followed by six launch timeouts. In runs 03 and 04 I collected read-only diagnostics after the first timeout. The guest job table showed SpringBoard had exited with status −4. Its log recorded a libdispatch main-queue assertion before application launch. Run 02 lacks that diagnostic. These are launch failures. They do not establish the cause of the separate ET-633 missing installation callback.

The private protocol, collectors, input checksums and paired measurements are in `q50/protocol.txt`, `q50/darling.py`, `q50/service-plan.py`, `q50/comparison.sha256`, `q50/pairs.py` and `q50/comparison.json`. Test logs are under `logs/matchx*.log` and `logs/q50d*.log`. The SHA-256 manifests for the two app trees are `q50/arm.sha256` and `q50/intel.sha256`.

## Follow-up diagnostics and initial decision

The [later rollout](ROLLOUT.md) supersedes this initial backend recommendation.

Five additional private Ashnazg runs explored the launch failure. They are separate from the paired workload.

- **q50d05** restored eight service definitions and added SpringBoard logging. Installation completed. SpringBoard again exited with the main-queue assertion.
- **q50d06 and q50d07** used a different mix of launch jobs, including widget and push services, with fewer unrelated background services. The first failed both launchd health probes and the notification round trip before installation. The repeat booted, installed and returned launch success on attempt two. A Meer log and inspector listener appeared, but the guest login element was never verified during the 45-second wait. CLI launch success alone is insufficient.
- **q50d08 and q50d09** added the existing Metal guard to that mix. Both installed Meer and encountered the SpringBoard main-queue assertion before app launch. These trials cannot establish whether the workaround resolves the missing login. No individual service has been identified as the cause.

Keep x86Sim as an opt-in Linux backend for this private DEV build. Keep the existing CI path in place until the guest journey has been qualified over repeated runs and the app-log timeout is understood. Preserve the distinction between launch readiness and workflow reliability. For a future speed comparison the Ashnazg control needs to sustain SpringBoard and verify the same login target under the same limits. Production builds, authenticated sessions, and hardware-native iOS performance remain outside these measurements.
