# Meer DEV guest qualification on Linux

**50 of 50 fresh devices passed all 12 steps, including the network checks.** The serial run lasted 85 minutes 39 seconds on 12 December 2026, from 13:52:13 to 15:17:52 São Paulo time. The first qualification batch completed without a device or app retry. All 600 steps, 150 screenshots and 1,737 command records passed the [offline checks](qualify.py). Stop and deletion succeeded for every device. The final private device list and GPU helper list were empty.

This qualifies guest login, feed and Categories on this private Meer DEV build with a ready DEV service. This initial run kept the backend opt-in. The [300-device rollout](ROLLOUT.md) records the later decision. No shared CI, DNS, backend or production app setting changed. The [earlier 50-device series](QUALIFICATION.md) measured launch readiness only and is excluded here.

## What changed

The earlier matched run `ax7e34` counted one `Code=-1001` in Meer's log and zero network-capture timeouts. The retained 64 KiB tail lacks that line. The first DEV lookup started at 12:59:16 and the first IPv4 answer arrived at 12:59:21. That delay spans the five-second timeout for the startup configuration GET. Both later matched runs received an answer within the query's timestamp second. Three separate diagnostic journeys passed before this change. The original failing request remains unidentified.

The [runner](trial.py) now checks DEV health over HTTPS after installation and before guest launch. Only a response with HTTP 200, status UP and elapsed time below two seconds permits launch. Slow or failed probes can retry within 90 seconds. Exhaustion fails the trial. This warms the host resolver and service. App capture starts afterward, so the probe contributes no app responses.

The [journey](journey.py) records response status and timing for Meer's own configuration request. The guest run requires at least one real HTTPS GET to the DEV `/mobile/config` endpoint. Every matching request must complete successfully in under five seconds. The flow still requires positive DNS evidence for both hosts, at least five real HTTP 200 responses, zero timeouts in each source and zero nil Metal layers. On an app timeout the evidence includes flags for the URL error domain, DEV host and configuration path when present on the same line. It stores no raw request strings in these fields.

## Network observations

45 devices launched after the first probe. Runs 19, 20, 22 and 41 needed two probes each. Run 42 needed three. Of 56 host probes, four completed too slowly and two reached the five-second curl limit. All six unsuccessful probes remain in the evidence. All five affected runs subsequently completed Meer's own configuration GET in under 1.7 seconds. The host check encountered the intended delay in real use. There was no simultaneous unprepared control to establish which attempts would have failed without it.

Each device recorded exactly one successful configuration GET and six DEV API 200s. The 50 streams contained 2,695 HTTP 200 responses in total, with zero mocked entries, zero captured timeouts, zero app-log timeout markers and zero nil Metal layers. The first recorded DEV IPv4 answer fell within the query's timestamp second on 48 runs and the following second on two. Resolver timestamps have one-second resolution and do not distinguish local or cached answers. Network and app observations end at the flow check. They cannot establish reliability for later background activity.

| Measurement across 50 devices | Median | p95 | Maximum |
|---|---:|---:|---:|
| Final healthy host probe | 0.763 s | 1.558 s | 1.661 s |
| Meer configuration GET | 0.651 s | 1.530 s | 2.776 s |
| Install to registration | 11.960 s | 14.046 s | 18.686 s |
| Launch request to interactive login | 7.431 s | 8.459 s | 9.328 s |
| Interactive login to completed guest flow | 11.239 s | 13.267 s | 14.889 s |
| Creation complete to completed flow, including all probes | 96.605 s | 104.292 s | 107.606 s |
| Peak device scope memory | 5.763 GiB | 6.020 GiB | 6.390 GiB |

The verifier calculates durations before rounding and uses nearest-rank p95. The device scope had a 12 GiB limit and zero swap in 3,634 samples. Minimum sampled host availability was 14.071 GiB against a 6 GiB reserve. The machine, resolver and translation caches were shared across trials. Under an independent constant-risk model, 50 successes give a one-sided 95% upper failure bound of 5.82%. This series does not establish a sub-1% failure rate, cold-service reliability or a fix for the separate Darling installation callback issue.

## Reproduction and evidence

Use the [private setup and repeated check](README.md#repeated-guest-check) with x86Sim v0.13.1, iOS 27.2 and iPhone 17 Pro. This run used the [scene-enabled DEV build](REPORT.md) with its Mapbox configuration and translated arm64 simulator slice. The app tree and frozen runner verified against their pre-run SHA-256 manifests after cleanup.

| Input | SHA-256 |
|---|---|
| Meer executable | `3acc7e4dd35fbb94cae25456aa3edb359e9f145305cf8cab1647c92c5637fcdb` |
| Embedded Hermes bundle | `bcdae737d187fcdd8bdda0fc855a6c090f087c3cb58448a1068fe71069d8ef14` |
| [Guest flow](flows/ci-guest-smoke.json) | `e3a7a491711ed02b137086f4cd8def200b96646ef936a95b84cf36dc42ab8129` |
| Complete batch log | `15a5d6d0a119cf875fc4bbc06f24bb5b5443ed7288dba0673bcab6826d3b75b4` |

The private root is `$X86SIM_TRIAL_ROOT`. The original log is `logs/guest50a.log`. The frozen runner and manifest are `guest/g1/` and `guest/g1.sha256`. The strict verifier output is `guest/verdict.json`. Run directories contain private logs and screenshots. Verification checks consistency of local receipts and does not authenticate them independently.
