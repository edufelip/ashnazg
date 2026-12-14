# Meer on x86Sim · rollout record

The [source CLI and setup guide](README.md) cover Linux x86_64, x86Sim 0.13.1, iOS 27.2 and the private scene-enabled arm64 simulator build of Meer DEV. The Linux PC has a separate installation under `~/.local/opt/ashnazg-x86sim`. The existing Darling installation remains available through `ashnazg linux-sim`. The native Rust entry point invokes the matching Python adapter and pinned engine.

## Promotion gate

**Passed on 14 December 2026.** The [offline verifier](qualify.py) accepted all 300 attempts in `guest300f` on 300 distinct fresh devices. The batch ran from 23:25:39 to 09:47:05 São Paulo time across 13–14 December, including host waits. The 3,600 steps, 900 screenshots and 10,533 command records covered guest entry, feed, Categories, DNS, stream checks and teardown. The verifier checked the pinned Meer and Hermes hashes and reported no violations.

All 300 app configuration GETs returned HTTP 200 within five seconds. The app logs and network capture each recorded zero timeouts through the stream check. The flows recorded 16,546 real HTTP 200s, including 1,804 from the DEV API, no mocks and no nil Metal layers. Host readiness took eight extra health probes and one extra configuration probe before launch. Each guest still needed its own network evidence. Both DNS origins showed cache hits on 283 devices. The other devices also met the guest DNS and HTTP criteria.

| Measured duration | Median | p95 | Maximum |
|---|---:|---:|---:|
| Created to home | 63.57 s | 66.23 s | 79.44 s |
| Install to registration | 12.46 s | 13.67 s | 25.88 s |
| Launch to login | 7.28 s | 8.32 s | 10.77 s |
| App configuration GET | 0.63 s | 1.16 s | 4.33 s |
| Guest flow | 10.65 s | 12.57 s | 15.12 s |
| Created to flow completion | 98.45 s | 102.88 s | 116.71 s |

The largest sampled device scope peak was 7.75 GiB. The lowest sampled host availability was 12.46 GiB. The exact one-sided 95% upper failure bound for zero failures in 300 independent, identical trials is `1 - 0.05^(1/300)`, about 0.994%. A single shared host, warm caches, readiness checks and repeated development batches limit that interpretation. This result describes this build under these conditions. It does not establish a production failure rate, prove which change prevented each timeout, or qualify CI on arbitrary commits.

The private batch log SHA-256 is `126fc5a102307e1f0607edc3e49052651927da443818500403e0263f1e102211`. The verdict in `rollout/guest300f-cli17.json` has SHA-256 `5bea930d5fa70cf082e4fb1757f69c73b7051216483de1afa34549870b305cb5`. The installed CLI and launcher manifests were verified before and after the batch. Individual trials record the two app hashes. The launcher used the private DNS build with `ASHNAZG_X86SIM_DNS_CACHE=1`.

## Earlier attempts and changes

The performance and functional checks below use separate trials. Only 300 consecutive, distinct fresh devices passing the [12-step guest journey](flows/ci-guest-smoke.json) qualify the new backend for default use. A failure ends that batch. The [50-device guest qualification](GUEST_QUALIFICATION.md) and [launch series](QUALIFICATION.md) do not count toward 300.

- `guest300a` passed two devices. On the third, `axf1aa`, host memory crossed the 6 GiB reserve during boot. Cleanup ran. Subsequent batches use `--quiet-host` to require at least 16 GiB available and one-minute load below 10 before each allocation. The runtime retains the 12 GiB device limit and zero device swap.
- `guest300b` passed 79 devices. On the 80th, `ax16c0`, the DEV health check passed in 1.301 seconds. The app's configuration GET failed after 5.306 seconds and its log contained one URL timeout. The first DEV IPv4 answer came in the same timestamp second as the query. The log line did not identify the request. This rules out treating a healthy service as proof that startup configuration will succeed.
- The revised runner checks both the health endpoint and the real DEV configuration endpoint before starting app capture. Each requires a valid HTTP 200 response in under two seconds, with a bounded 90-second wait per endpoint. The second check uses the public metadata from the tested 1.14.0 iOS client and requires the DEV environment. The app must still complete its own unmocked GET in under five seconds. Zero tolerance for timeouts and nil Metal layers remains in force. Private Meer diagnostic tails now retain up to 8 MiB per file to preserve early startup errors.

- `guest300c` passed 28 devices. On device 29, `axb1ed`, both host probes succeeded in under one second. The simulator logged an API lookup at 12:09:50 and its first IPv4 answer at 12:09:55. The device configuration GET failed after 5.0035 seconds. Capture recorded one timeout. Two app log lines recorded the URL timeout. These counts can include both sides of the same intercepted request. The additional host probe alone did not solve the issue.
- `guest300d` used a [private launcher with a per-device TTL cache](README.md#dns-cache-for-the-guest-qualification). It passed 97 consecutive devices with zero app or capture timeouts. Both hosts had cache hits in 96 of those trials. On device 98, `axe6df`, two accessibility snapshots took 5.936 and 3.973 seconds. The Categories tap command timed out with 4.891 seconds of its original 15-second budget left at dispatch. The device was removed. It is unknown whether the tap reached the app. The verifier rejected the batch.
- For `guest300e`, a tap immediately followed by an explicit visibility assertion uses `tap REF --after none`. x86Sim still checks the ref against the current screen. The next step checks the destination instead of taking an additional, unused snapshot inside the tap. No tap is retried. The verifier accepts the extra flag only in that position. The same tap, destination, health and network deadlines apply.

- `guest300e` passed 155 consecutive devices with zero app and capture timeouts. Device 156, `axceca`, started with 18.42 GiB available. A separate Actions worker started about 13 seconds later. By 106 seconds, available memory was 6.05 GiB and the device scope used 3.18 GiB. The reserve guard stopped boot before app installation and the device was deleted. The earlier passes do not carry over.
- `guest300f` retains the load, memory and application checks. Quiet admission now also waits for other active Actions workers to finish. A new job can start after admission. The check does not reserve the shared PC or stop other jobs.

## Separate functional evidence

Private run directories are under `$X86SIM_TRIAL_ROOT/runs`. The short names identify the actual receipts. No app, Apple runtime, private logs or screenshots are bundled here.

| Check | Evidence and limits |
|---|---|
| CLI lifecycle | Interactive runs `axf428` and `ax0284` reached login, took a PNG and navigated by test ID. Each stopped and deleted its device. The diagnostic scripts then in use failed on an inspector schema assumption and a system URL prompt respectively. The automated link check below handles the prompt. |
| Extended canary | `ax0cac` passed 55 steps, including eight tab cycles and five distinct PNGs. The verifier checked 41 HTTP 200s, five from the DEV API, the app configuration GET at 653.7 ms, zero timeouts and zero nil Metal layers. Earlier attempts stopped at Favorites. VoiceOver omits the wrapper. The adapter now checks both localized texts in order above the unique visible guest login button. Profile uses a similar check plus the exact scroll ancestor. The app's original test IDs were preserved. |
| Authentication and links | `ax0f63` used a separate signed fixture bundle. A loopback server required the exact synthetic login payload. Search opened by URL, a confirmed process exit and relaunch restored the session, Profile opened by URL, logout returned to login and local session revocation succeeded. Six setup attempts exposed input focus, first-use keyboard UI, a masked value and OS prompts. No real credentials or mail were used. |
| Keychain | `axad16` rebooted an empty device before installation. The entitled probe wrote a random value, terminated and verified its hash after process relaunch. This checks persistence across process exit only. |
| Search | `axb0a2` and `axd584` missed the first two-second readback. The driver now connects the hardware keyboard for this flow and spends the existing pacing interval before polling within the same deadline. `axba44` passed 23 steps with six exact prefix readbacks and one confirmed exact-query DEV store response with HTTP 200. |
| Map | `axc7a1` confirmed the native Mapbox view, panned once, tapped Search Here and observed the control disappear. The automated result remains inconclusive for rendering. Visual review confirmed roads and labels before and after the pan, moving from República and Liberdade toward Mooca and Cambuci. |

## Reuse experiments

Three serial trials each booted a fresh device, stopped it, copied the empty device to a new identity and booted that copy. Each copy was removed before rebooting the original. The original then received one installation and two verified launches separated by process exit. The first exploratory attempt used an unsupported clone argument order and was cleaned up. The measurements below use the corrected positional command.

| Original and copy | Initial boot | Copy | Copy boot | Reboot | Install | Launch | Relaunch |
|---|---:|---:|---:|---:|---:|---:|---:|
| axeeb6, ax0848 | 79.249 | 0.986 | 27.080 | 27.085 | 14.442 | 6.967 | 5.414 |
| ax3e86, axa791 | 115.363 | 1.077 | 27.587 | 24.937 | 12.800 | 6.568 | 5.223 |
| ax94e1, axde2c | 97.888 | 1.976 | 28.104 | 31.196 | 16.936 | 7.109 | 5.601 |

Times are seconds. Boot ends at service readiness, installation at registration and launch at the visible login control. A disk copy uses a stopped device on ext4. It includes no RAM snapshot. Use same-session relaunch for interactive work. Keep fresh devices in qualification and CI to prevent state leakage. Sequential ordering, cache effects and shared host load limit generalization.

## Meer CI

The companion Meer checkout adds the non-blocking `ios-x86sim-canary` job to the mobile selective workflow based on develop revision `5ce0edf0e`. This job and the original canary use the same runner queue and cannot overlap on the host. It rebuilds JavaScript and assets from the checked-out head, compiles Hermes bytecode and signs a disposable copy of the prebuilt scene-enabled DEV app. Only eligible non-native mobile changes run. Fork PRs are excluded. Native changes require a new compatible base app. Private receipts stay on the runner. The local script exercise used the real test runner and the offline verifier. GitHub Actions deployment is separate.

The canary checks pinned SHA-256 manifests for the CLI package and DNS launcher and verifies every listed file before staging. It enables the DNS cache and uses the same quiet-host thresholds with a 300-second admission wait. The script links each cleaned CI result to its private evidence directory. Future runs expire marked pairs older than 14 days only when the run ID, cleanup stage and file identity still match. Unmarked qualification runs, interrupted sessions and earlier manual evidence are retained for inspection.

### Final check and routing

After the 300-device verifier passed, the locally installed CLI and pinned resolver ran the companion script on a fresh device, `ax2b3a`. It rebuilt the JavaScript and assets, signed a staged copy and passed all 55 steps in 38.176 seconds after login. Capture recorded 43 HTTP 200s, five from the API, a 444.7 ms app configuration response, zero timeouts and zero nil Metal layers. Both DNS hosts had cache hits. The extended verifier passed and the device, GPU helper and staging directory were gone after teardown. The private verdict `canary.D8gJ2G42/verdict.json` has SHA-256 `8b8681a54e51f48f18fd09cfce603658223ea42f5cfcc6e78dc5cfdde9e85703`.

The **local** Meer workflow now defaults to x86Sim for eligible non-native changes. Both canaries remain advisory. Change the Actions repository variable `MEER_LINUX_IOS_MODE` to select a backend.

| Setting | Eligible non-native changes |
|---|---|
| Unset, empty or `x86sim` | x86Sim |
| `darling` or unknown | Darling |
| `parallel` | Both in the shared serial queue |

Manual runs with native or unknown classification retain Darling. Other native or unclassified changes skip both canaries. The native base must be refreshed separately when it changes. The canary pins the two manifest digests below. Verify a replacement release in a separate prefix and qualify it before changing either pin.

- CLI package `7ee5f531b56178afad17bce0c00351f8e15bb9465b9ad6d134474b43257af2a8`
- Resolver package `cf682138eaf9a76f9d7cd70f4bb507d1c89bd4deb1206a61e1a1acae083a7fad`

All 142 tests in the four affected Meer suites passed after routing changed. Actionlint passed with exclusions for the repository's existing runner labels and `queue: max` syntax. This was a local exercise on Linux. No GitHub Actions run or repository variable was changed. The stock global CLI and Darling research installation remain unchanged. The separate Darling install callback investigation is unresolved.
