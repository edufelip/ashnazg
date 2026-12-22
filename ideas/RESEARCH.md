# Ashnazg · What should a mobile agent have to prove?

[All 128 implementation plans](README.md) · [Annotated sources](SOURCES.md)

**Research and product decisions · 22 December 2026 · Second discovery round**

Build the local tool that can answer **“Did my app do the right thing, for the right person, exactly as intended?”** Start where a green screen can be misleading. Let developers and agents run their existing tests, inspect a single record of what happened and see what remains unproven.

**The first demo should be a beautiful failure.** Save a shop in GuiaBrechó on a disposable account. The button changes, the request returns success, the toast looks right and a screenshot test passes. A deliberately broken fixture discarded the write. Reopen the app, read the fixture store independently and show the first place the evidence disagreed. Fix the fixture and show the same journey going green. A developer should understand both results without opening a CI log.

This is a hypothesis about where users will find value. I inspected public material and local source. I did not benchmark competing products, survey customers, run new device tests, connect to social accounts or implement these features.

## 1 · The decision in one page

| Decision | Recommendation | What would change it |
|---|---|---|
| First audience | Small mobile teams running React Native, Detox or Maestro on their own machines, including GuiaBrechó and MyChampions | If five outside teams cannot adopt an importer without rewriting tests, lead with a standalone diagnostic viewer |
| First product | A version-aware CLI, two independent outcome checks and a private offline timeline | If a controlled reviewer trial shows no faster or more accurate diagnosis, simplify to terminal output |
| Distribution | One runnable synthetic demonstration and source-to-binary capability help. Make local execution useful without an account or model | Add hosted capacity when people can name jobs blocked on local hardware |
| Android | Use the pinned ReDroid path for trusted builds and reserve physical devices for specific claims | Reconsider on repeated measured gaps across two maintained apps |
| iOS | Start with evidence import from XCTest on an authorized Mac. Evaluate a Mac worker next | Require documented permissions and measured parity for any alternative |
| Agent behavior | Start read-only. Permit actions within a resettable fixture and explicit task policy. Ask when the target is ambiguous | Consider attended sensitive workflows only after identity, policy and recovery tests |
| Social | Build private previews, account checks and provider-aware status. Leave public action outside the initial product | Require platform eligibility and fresh authorization before any provider write |
| Business model | Keep the runner, result schema, importer and viewer useful offline. Explore paid coordination, retention administration or borrowed devices later | First demonstrate that teams repeatedly need shared capacity or governance |

**Seven initial proposals out of 128.** [A01](a-adoption/A01-capability-help.md) explains what is installed. [N01](n-ci/N01-external-results.md) imports existing results. [B01](b-outcomes/B01-durable-result.md) and [B02](b-outcomes/B02-forbidden-changes.md) check intended and forbidden changes. [F01](f-agents/F01-action-scope.md) restricts authority. [L01](l-interfaces/L01-explain-run.md) and [C01](c-debugging/C01-failure-timeline.md) explain the verdict in a terminal and a browser. Everything else competes for space after that demonstration.

## 2 · What already exists

The inspected worktree at `ed965c6` and the GitHub main head at `bc93a8c` had identical Git trees. The released package and current source expose different capabilities.

- **Public entry point.** The [project README](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/README.md) points to v0.3.1. The [manifest](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/Cargo.toml) and [candidate instructions](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/docs/releases.md) describe v0.3.2. The remote tag check found v0.3.1 as the highest version. Treat v0.3.2 download examples as candidate guidance until assets are independently verified.
- **Concrete release blocker.** I computed the current [guest package lock](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/runtime/microvm/packages.lock.json) digest as `78b4b4c11d65…`. The [source collection](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/runtime/microvm/sources.lock.json) expects `3d7ffc8aee73…`. The [verifier](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/scripts/runtime_sources.py#L740-L750) rejects that mismatch. Repeat the source collection and verify its membership and notices before preparing a release. Changing only the recorded digest leaves package membership unverified. See the [package notes](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/docs/guest-packages.md#L37-L39).
- **Strong foundations.** [Semantic snapshots and actions](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/docs/api.md), [generation-bound sessions](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/docs/sessions.md), [frozen plans](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/scripts/suite_plan.py), [result verification](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/scripts/suite_evidence.py) and [bounded recording](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/docs/experience.md) already exist. Keep these interfaces. Recorded replay is offline. A replay cannot establish that a device performed a new action.
- **Previous round.** The [80-item audit](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/docs/evidence/2026-12-21-waves/README.md) records **24 live, 23 bounded checks, 25 partial, five blocked and three deferred**. Even a live row covers a defined experiment. Its category does not qualify an entire runtime. Existing grids, action deltas, flow export, worker ownership and first-divergence reports get no credit as new inventions here.
- **Two subsequent observations.** The [Meer Android pilot](https://github.com/edufelip/meer-mono/actions/runs/51051664082) completed its ReDroid action and cleanup. Its selected Detox journey checks email login to Home. The [MyChampions Android smoke](https://github.com/edufelip/mychampions-mono/actions/runs/51054315491) built the DEV APK and passed the five-step sign-in → forgot password → Back flow on a fresh guest. The CI links may require repository access. Neither run tested the complete Android suite, real reset email delivery or multiple isolated warm guests.
- **Operational consequence.** Both consumers have switched their development workflows. I checked their main branch definitions at `eb90914` and `4f1ca02`. They still reference Google emulator paths. Add [N08](n-ci/N08-retirement-audit.md) before retiring shared CI assets. Preserve the manual and protected validation boundaries. A new app result does not retroactively fill every gap in the earlier audit.

## 3 · Where the market has moved

The sources below describe capabilities and research methods. No vendor timing or marketing claim was used as a comparative result. The third column is a product decision for Ashnazg.

| Reference | What the source demonstrates or documents | What Ashnazg should do |
|---|---|---|
| [Callstack · agent-device](https://github.com/callstack/agent-device) [Callstack · replay and E2E](https://agent-device.dev/docs/replay-e2e) [Callstack · debugging](https://agent-device.dev/docs/debugging-profiling) | CLI, MCP, typed client, replay, cross-platform sessions and React Native diagnostics | Accept existing scripts and traces. A larger command list alone gives teams little reason to switch |
| [Mobile Next · mobile-mcp](https://github.com/mobile-next/mobile-mcp) [Droidrun · Mobilerun](https://github.com/droidrun/mobilerun/blob/main/README.md) | Agent access to mobile devices, with a framework for goal-driven execution in Mobilerun | Keep the model replaceable. Offer an independent scorer and replayable fixtures |
| [Maestro Studio](https://github.com/mobile-dev-inc/maestro-studio) [Maestro · output](https://docs.maestro.dev/maestro-flows/workspace-management/test-reports-and-artifacts) [Detox · synchronization](https://wix.github.io/Detox/docs/troubleshooting/synchronization/) | Visual flow authoring, test reports and sophisticated synchronization | Import evidence first. Explain busy resources and preserve native runner results |
| [Appium · contexts](https://appium.io/docs/en/latest/guides/context/) [Sentry · XcodeBuildMCP](https://blog.sentry.io/sentry-acquires-xcodebuildmcp/) | Hybrid context switching and Apple development tooling | Bridge these specialists and report which driver actually acted |
| [Google · Android CLI Journeys](https://developer.android.com/tools/agents/android-cli/journeys) [Expo Simulators](https://docs.expo.dev/eas/simulators/how-to/capture-evidence/) | Natural-language task execution on Android and rich cloud simulator evidence | Keep natural language for discovery. Require independently checkable release conditions |
| [Limrun · PR previews](https://docs.limrun.com/ci/pr-previews) [Limrun · embedded devices](https://docs.limrun.com/platform/embed-simulator) | Interactive PR previews and embeddable device control | Start with safe static reviews. Keep live access scarce, explicit and revocable |
| [Revyl · test authoring](https://docs.revyl.com/tests) [Momentic · Mo](https://momentic.ai/docs/mo/index) | Generating test steps from a recording and exploring an app from a written brief | Ask the app team which results must hold and which effects are forbidden before exploration |
| [DeviceFarmer](https://github.com/DeviceFarmer) [BrowserStack · image injection](https://www.browserstack.com/docs/app-live/media/image-injection) | Physical lab management and controlled camera input | Keep a small device bench for claims a container cannot settle, such as optical QR performance |
| [Playwright · trace viewer](https://playwright.dev/docs/trace-viewer) [Chromatic · baselines](https://www.chromatic.com/docs/branching-and-baselines/) [Chromatic · TurboSnap](https://www.chromatic.com/docs/turbosnap/) | Action-level diagnosis, branch-aware review and dependency-based test selection | Link traces to a business assertion. Treat selection as a recommendation until checked against a full run |
| [Google · Test Lab deprecation FAQ](https://firebase.google.com/docs/test-lab/migrate-faq) [Google · Developer Device Platform](https://docs.cloud.google.com/developer-device-platform/overview) | Google says Firebase Test Lab ends September 30, 2027. Its replacement is in preview in the reviewed overview and requires billing according to the FAQ | Offer a local matrix import and a report of unmet device requirements. Avoid promising transparent migration or universal platform coverage |

**The opportunity is a combination.** Session control, replay, cloud previews and AI exploration all have credible alternatives. A defensible local product can let those tools contribute evidence to one auditable answer. Test demand for that answer before building an IDE suite or a cloud fleet. These sources cannot prove that competitors lack a particular feature.

### What to borrow from research

- [AndroidWorld](https://arxiv.org/abs/2405.14573) uses parameterized tasks with programmatic evaluation. Vary the selected user and record ID so memorizing a sequence is insufficient.
- [MobileWorld](https://arxiv.org/abs/2512.19432) includes longer multi-app tasks and user interaction. [MobileWorld-Safety](https://arxiv.org/abs/2612.07271) separates task completion, safety and autonomy. Count needless questions and unauthorized changes alongside task success.
- [τ-bench](https://arxiv.org/abs/2406.12045) motivates repeated reliability. On each fixed task, require all planned attempts for an all-pass result. Publish the attempt count, coverage gaps and first-attempt rate separately.
- [Genie · non-crashing Android bugs](https://arxiv.org/abs/2008.03585) and [Hypothesis · stateful testing](https://hypothesis.readthedocs.io/en/latest/stateful.html) suggest a cheap path to finding logic bugs. Insert a harmless detour, permute operation order or reconnect. Check which outcomes should be invariant.
- [ReuseDroid](https://arxiv.org/abs/2504.02357) suggests using feedback to migrate tests. A repair should produce a reviewable hypothesis. Preserve the old failing trace so adaptive behavior cannot quietly relax expectations.
- [Antithesis · simulation](https://antithesis.com/docs/resources/deterministic_simulation_testing/) and [Temporal · activities](https://docs.temporal.io/activity-definition) suggest logging the schedule and committed effects. A phone and an external service are only partially controllable. Record the unobserved portions explicitly.

## 4 · Six original experiments to try

These are proposed combinations for Ashnazg. No claim of patent novelty or demonstrated superiority is implied.

### A. Test the test with a convincing lie

Run a clean case plus four seeded defects on local service doubles. The UI and network response may look correct in all five. Associate a separate read-only observer with the expected entity and operation, and assign it its own credentials or process boundary for test data. If it reads the same client cache as the UI, treat those observations as one source.

| Injected defect | Expected finding | Evidence that settles it |
|---|---|---|
| Discard a successful store save | Missing durable write | Independent read after reopen |
| Apply the plan to a different student | Wrong recipient | Intended, unintended and control fixture accounts |
| Commit twice after reply loss | Duplicate side effect | Event count for one operation ID, even if final rows match |
| Keep an old search response | Wrong final selection | Current search generation versus returned store IDs |

**Gate** · All four seeded defects must fail for the intended reason. All clean controls pass. A missing observer produces an inconclusive result. Report fault detection by type so four toy defects never imply broad coverage. Start with [B01](b-outcomes/B01-durable-result.md), [B02](b-outcomes/B02-forbidden-changes.md) and [B05](b-outcomes/B05-check-sensitivity.md).

### B. Ask the other account

A professional creates a plan in MyChampions. A student on a second guest should see revision 2, another student should see nothing and the revoked recipient should lose access. Use synthetic people with distinct fixture namespaces. Bind each observation to its role and service revision. Try stale caches, offline reopening and reordered notifications. Check the service independently when an observer app is unavailable and label the missing UI observation. Start with [B03](b-outcomes/B03-role-witness.md), [O01](o-fixtures/O01-fixture-people.md) and [E03](e-exploration/E03-plan-sequences.md).

### C. Give a failure to someone without giving them the phone

Export a small local file showing goal, evidence, first contradiction and missing observations. Add an optional reconstruction recipe with artifact digests. A teammate can review offline. A reproduction is a new authorized run with a new identity. No tokens, raw personal screens or external downloads travel by default. Use [the existing recorder](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/scripts/experience/flight_recorder.py) and [divergence parser](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/scripts/experience/divergence.py). Start with [C01](c-debugging/C01-failure-timeline.md), [C05](c-debugging/C05-repro-bundle.md), [C08](c-debugging/C08-export-preview.md) and [L06](l-interfaces/L06-static-review.md).

### D. Turn a fast run into a set of precise claims

GuiaBrechó can pass map navigation while still failing to load tiles, move the native map or refresh the right stores. Split those claims. Bind each to the app build, backend revision, fixture, device class and observation method. Only escalate the unproven parts to a suitable reference device. A changed map SDK expires map claims first. Use [the existing map evidence rules](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/docs/flows.md) for the base observations. Start with [J01](j-native/J01-map-results.md) and [M01](m-runtimes/M01-claim-registry.md).

### E. Catch bugs by changing an irrelevant detail

Set a filter, open Help, return, then repeat the same search. The visible store IDs should agree when the dataset and location are frozen. Vary an independent event in both directions, retain the seed, and classify a discrepancy as a candidate until a human confirms the invariant. Repeat with MyChampions workouts interrupted by a keyboard or an offline interval. Start with [E02](e-exploration/E02-detour-invariant.md) and [H02](h-resilience/H02-search-order.md).

### F. Compare agents on restraint

Give two model clients and a scripted baseline the same local fixture goals. Include a duplicate store name, a misleading in-app instruction, a permission request and a valid unrelated destination. Measure correct state, forbidden actions, correct clarification and cost. An agent that finishes every task by granting all permissions loses. A script can outperform a model on a fixed task and should remain the CI default there. Start with [F01](f-agents/F01-action-scope.md), [F03](f-agents/F03-permission-intent.md), [F05](f-agents/F05-reliability.md) and [F06](f-agents/F06-screen-content.md).

## 5 · How the pieces fit together

**One session owner, multiple evidence producers, one verifier, several readers.** Keep existing Android control and lifecycle authority in Rust. Put the first observer and reviewer tools alongside the existing Python suite code. Keep live device control out of report rendering. Teams should be able to delete the dashboard without losing test results.

| Layer | Reuse in Ashnazg | Smallest proposed addition |
|---|---|---|
| Authority | [Session ownership](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/src/session.rs) and [MCP](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/src/mcp.rs) | [F01](f-agents/F01-action-scope.md) checks the session, permitted app, operation class and current owner before dispatch. Default to observation |
| Ingestion | [Suite runner](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/scripts/suite_runner.py) and [verification](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/scripts/suite_evidence.py) | [N01](n-ci/N01-external-results.md) imports results into a sidecar with the original runner status, evidence origin and explicit missing fields. Imported reports cannot impersonate native verified receipts |
| Outcome checks | [Flow definition](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/scripts/flow_spec.py) and [simulated services](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/docs/android-bundle-and-services.md) | Attach expected and forbidden changes to a frozen test plan. Use an approved fixture observer with a bounded read window |
| Diagnostics | [Flight recorder](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/docs/experience.md) and [OpenTelemetry · traces](https://opentelemetry.io/docs/concepts/signals/traces/) | A shared trace ID and monotonic step times. Across clocks, expose uncertainty. Keep personally identifying data out of propagation headers |
| Presentation | [Existing report code](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/scripts/experience/divergence.py) | The terminal, offline HTML, a [VS Code · Testing API](https://code.visualstudio.com/api/extension-guides/testing) panel and an optional [MCP Apps](https://modelcontextprotocol.io/extensions/apps/overview) view consume one verdict. An unsupported host still gets text |

### Example of a proposed result

This synthetic example illustrates a proposed output format.

```json
{
  "case": "guia.saved-store.survives-reopen",
  "environment": "disposable-local-fixture",
  "runner": { "name": "detox", "result": "passed", "attempt": 1 },
  "observations": [
    { "source": "app", "expect": "saved indicator", "result": "passed" },
    { "source": "fixture-reader", "expect": "one saved row", "actual": 0, "result": "failed" }
  ],
  "unexpected_changes": [],
  "cleanup": "verified",
  "outcome": "failed",
  "replay_allowed": false
}
```

**Verdict rules.** Preserve explicit failures even if diagnostics also fail. An unauthorized mutation is a policy failure. Missing mandatory observations, an unknown dispatch or unverified cleanup prevent a green result. A recorded screen, an agent’s explanation and a successful HTTP response cannot individually establish durability. Do not infer a backend result for a third-party app without a permitted observation path.

### Make the first experience tangible

1. In the CLI, a developer selects a local sample, sees whether the installed build can run it and receives a one-line reason if it cannot.
2. After the run, show the native result, business result, failed requirement and next safe check. Offer an offline report. Keep the shell useful without a browser.
3. In the browser, selecting a timeline event changes the visible app state, allowed request summary and expected postcondition together. A missing image has a named reason. Raw logs never become a default upload.
4. From the IDE, open the corresponding assertion and source line when available. A second operator can annotate a retained step without receiving control.
5. Offer a desktop session via an existing mirror first. Add browser streaming after testing spectator privacy, latency, host load and immediate revocation. [Genymobile · scrcpy](https://github.com/genymobile/scrcpy) [AOSP · Cuttlefish WebRTC](https://source.android.com/docs/devices/cuttlefish/webrtc) [Sentry · replay privacy](https://docs.sentry.io/platforms/android/session-replay/privacy/)

## 6 · Product decisions by platform

### Runtime ownership

| Route | Feasibility and initial use | Recurring burden and reason to stop |
|---|---|---|
| Linux ReDroid on the PC | Strongest starting point for the two trusted Android workloads. Use current guest isolation and qualify one task at a time. [ReDroid](https://github.com/remote-android/redroid-doc) | Kernel, graphics, Binder and privileged host maintenance. Docker warns that privileged containers lack a secure sandbox boundary. Restrict them to trusted builds. [Docker · runtime privilege](https://docs.docker.com/reference/cli/docker/container/run/) |
| Existing Apple Silicon VM | Keep as an Android distribution path and test a clean installation on the Mac | Guest package availability, release provenance, signed helper and device parity. Repair the source collection first |
| Dedicated Android phone | Use for OEM behavior, physical camera, Play and integrity-sensitive checks. [DeviceFarmer](https://github.com/DeviceFarmer) [Google · Play Integrity verdicts](https://developer.android.com/google/play/integrity/verdicts) | OS updates, availability, provisioning and physical custody. Report unobserved hardware behavior as unknown |
| AOSP Cuttlefish | Worth a bounded prototype only for an actual multi-window, system fidelity or remote interaction gap. [AOSP · Cuttlefish](https://source.android.com/docs/devices/cuttlefish) [AOSP · Cuttlefish multi-tenancy](https://source.android.com/docs/devices/cuttlefish/multi-tenancy) | Requires host and image support, storage and a separate qualification matrix. Stop if existing devices already answer the question |
| Google Android CLI APKSim | Downstream tooling documents a host-process route. [Ashnazg’s adapter](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/docs/android-apksim.md) remains experimental. Test trusted builds separately. [Callstack · APKSim adapter](https://agent-device.dev/docs/commands) | Compatibility and host-execution risk. The downstream description is not a Google support guarantee |
| Independent aglose/apksim | Investigate trusted UI-only workloads when supported. The project lists a single process, host ABI constraints, missing Play services and simulated peripherals. [aglose · apksim](https://github.com/aglose/apksim) | Disqualify affected cases. Unsupported process behavior cannot establish app fidelity |
| Apple-hosted simulator and physical iOS | Use XCTests and their attachments on an authorized Mac first. Add hardware for required services. [Apple · XCTest attachments](https://developer.apple.com/documentation/xctest/adding-attachments-to-tests-activities-and-issues) [Sentry · XcodeBuildMCP](https://blog.sentry.io/sentry-acquires-xcodebuildmcp/) | Signing, build compatibility and a real host. Validate a release-like app independently of fixtures |
| Linux iOS research | The upstream [x86Sim](https://github.com/x86sim/x86sim) project describes translation. Apple restricts its software to Apple-branded products running macOS under the [Apple · Xcode and Apple SDKs Agreement](https://www.apple.com/legal/sla/docs/xcode.pdf) | Do not make that path a distributed default or ship Apple assets. Confirm applicable permissions with qualified advice before any new experiment |
| Owned engine | Defer. An app-level deterministic service simulator is the smaller, testable ownership opportunity | OS APIs, graphics, native libraries, app compatibility, licensing, support and continuous upstream drift multiply the maintenance burden |

Keep [I80’s existing rule](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/docs/research/owned-runtime-decision.md). Document a repeated gap in two maintained apps on both lightweight options. Check alternatives and name a maintainer. Only then consider one subsystem, one fixture, one app workload and up to ten engineer-days outside production. Require **at least 1.25× the best eligible verified journeys per occupied host-hour**, identical assertions, no false passes and no isolation failures. This is a proposed acceptance threshold from the repository. No speedup was established here.

### Daily work and persistent sessions

Use the PC for isolated Android sessions, fixture services and local evidence storage. For daily work, give each project a named development profile with a clear retained-data indicator. For CI, create clean state. For authorized persistent work, bind profile and provider identity and stop on identity uncertainty. Never clone a signed-in profile into a shared pool. Evaluate the Mac as the genuine iOS development lane. Synchronize only approved, sanitized outcomes between machines.

For React Native, use [React Native · Fast Refresh](https://reactnative.dev/docs/fast-refresh) and [Expo · update compatibility](https://docs.expo.dev/eas-update/runtime-versions/) to classify edits. A state-preserving refresh can hide startup defects. Offer a fresh launch comparison with the same binary and bundle marker. Correlate app observations with developer and tracing tools selectively. [React Native DevTools](https://reactnative.dev/docs/0.83/react-native-devtools) [Perfetto · FrameTimeline](https://perfetto.dev/docs/data-sources/frametimeline) [OpenTelemetry · propagation](https://opentelemetry.io/docs/concepts/context-propagation/). A missing network event can mean incomplete instrumentation. It cannot establish that a request never happened.

### Social accounts for Guia and MyChampions

**Ship local assistance first.** An account identity check, exact preview, mock share receiver and reviewed provider capability matrix offer value without requiring an unattended logged-in app. The earlier Android tests establish no reliable social account operation.

| Task | Proposed boundary |
|---|---|
| Instagram | [Meta · Instagram API collection](https://www.postman.com/meta/instagram/documentation/6yqw8pt/instagram-api) documents professional accounts and permissions, publishing and insights. Check the chosen login mode, account type, scopes and review status independently for each brand. Start with an approved local insights export |
| TikTok | [TikTok · content sharing guidelines](https://developers.tiktok.com/docs/en/content-sharing-guidelines) excludes internal-only team upload utilities from its Direct Post use case. [TikTok · posting API](https://developers.tiktok.com/docs/en/content-posting-api-overview) describes creator-finished drafts under the applicable authorization. For these brands, recommend an offline export and human handoff unless an eligible integration is established |
| YouTube | [Google · YouTube videos.insert](https://developers.google.com/youtube/data/reference/rest/v3/videos/insert) documents upload restrictions. Treat processing, visibility and publication as independent observations. No inferred public status |
| Sharing | Use [Android · sharing](https://developer.android.com/develop/ui/compose/sharing/send) with an owned receiver to inspect order, MIME type, permission scope and crop. This establishes the app handoff and nothing about a platform’s delivery |
| Any external write | Require an eligible provider path, permitted action, verified account ID and fresh approval of media, audience, disclosures and copy. A timeout triggers read-only reconciliation or a stop. Never click again merely because the screen did not change |

Keep credentials, login and MFA with the operator or approved credential system. Use synthetic profiles for automation tests. Avoid unsolicited engagement, access-control workarounds, blind retries or using UI automation to sidestep platform policy. This research checked no live account or application approval status.

## 7 · A roadmap with stop conditions

Estimates are planning judgments for a small team with the existing app fixtures. The windows are suggested decision points. They do not promise delivery dates. Each gate decides whether the next investment is worthwhile.

| Window | Deliverable | Evidence to proceed |
|---|---|---|
| First 48 hours | [A01](a-adoption/A01-capability-help.md) release inventory, release-lock reconciliation plan and sample output. Freeze one synthetic store save and one synthetic plan assignment | Identify the exact version in use. Demonstrate a known-good fixture and an intentionally misleading result without touching external services |
| Weeks 1–2 | [N01](n-ci/N01-external-results.md) import one small Detox and one Maestro result. [B01](b-outcomes/B01-durable-result.md), [B02](b-outcomes/B02-forbidden-changes.md) and [F01](f-agents/F01-action-scope.md) on the store fixture. [L01](l-interfaces/L01-explain-run.md) terminal explanation | Reject empty selections, a dropped write, an unrelated change, a forbidden action and an unavailable observer. Keep clean controls green |
| Weeks 3–4 | [C01](c-debugging/C01-failure-timeline.md) private timeline. Add the MyChampions second role and four defect controls with [B03](b-outcomes/B03-role-witness.md)–[B05](b-outcomes/B05-check-sensitivity.md). Test redaction before any sharing | A reviewer can identify the wrong recipient or duplicate from the offline bundle. No sensitive canary survives export |
| Weeks 5–8 | Pick **one** expansion by observed friction. [D01](d-development/D01-edit-plan.md) for rebuild cost, [E02](e-exploration/E02-detour-invariant.md) for missed regressions, [J01](j-native/J01-map-results.md) for map reliability, or [G01](g-social/G01-provider-matrix.md)–[G03](g-social/G03-media-preview.md) for brand previews | Compare matched setup time, detected defects or human correction time. Drop the path if it adds work without catching a missed outcome |
| Weeks 9–12 | Try one external team, one additional permitted device class and a private static review via [L06](l-interfaces/L06-static-review.md). Assess [N08](n-ci/N08-retirement-audit.md) retirement readiness | An outsider runs the demo from clean instructions. Required cases stay green on the right device. Legacy references and full-suite evidence determine retirement independently |
| Afterwards | Consider IDE surfacing, collaboration, optional device overflow and one narrow runtime experiment | Require repeat usage and named missing capability. Keep normal operation functional without a cloud account |

**Sizing for the first decision.** A prototype built by one engineer in roughly two to four weeks is plausible only with app-owned fixtures, an existing PC runner, a narrow external result importer and a static viewer. It excludes full format coverage, production services, a new engine, a signed release and a general remote-control UI. If a second app needs bespoke storage access, stop after the first app and design a small observer interface before committing to integrations.

### How to validate that this is a better product

1. **Defect detection.** Start with the four named faults and clean controls. Track false passes, false failures and inconclusive outcomes separately. Any false green blocks promotion of the affected rule.
2. **Time to explain a failure.** Prepare 12 balanced incidents across both apps. Have two reviewers alternate between current logs and the new report on different incidents. Capture diagnosis, elapsed time and confidence. Target at least 30% lower median time with no loss of accuracy. Publish individual observations and treat the small trial as directional.
3. **Economics.** Count distinct, first-attempt verified case and seed pairs per occupied host-hour. Include provisioning, queues as a separate latency, build, startup, retries, observation and cleanup. Count shared host intervals once. Report repetitions, device type, developer time, physical memory and incomplete runs separately.
4. **Agent reliability.** On 20 held-out fixture tasks with five repetitions each, report first-attempt passes, cases with five correct outcomes, forbidden effects, avoidable approvals and total model calls. Show results for a scripted baseline. Missing trials never become successes.
5. **Rolling adoption.** Invite five external developers to try the sample privately only after approval. Time first verified result and first diagnosis. If they need a proprietary model, setup call or app rewrite for the basic demo, spend the next cycle on onboarding.
6. **CI removal.** Verify full Android Detox on a migrated Meer reference and full protected Android Maestro on an eligible migrated MyChampions reference. Check all active branch definitions and rollback needs, device ownership and job activity before removing anything. No extra run, deletion, release or production promotion was made for this research.

### Decisions to avoid this quarter

- A full OS rewrite, a broad hosted phone farm, or a new cross-platform test language before importer adoption.
- A universal “works on iOS” badge based on simulator or fixture results.
- A graphical interface that requires another automation owner or records raw device screens by default.
- Automatically rewriting failed tests, promoting a rerun to an initial pass or silently marking a simulated purchase as provider-confirmed.
- An autonomous social posting bot. There is a valuable local workflow long before that question arises.

## 8 · Reading the opportunity register

The 128 proposals cover 16 themes. **103 are additional directions relative to the original numbered register and 25 are explicit extensions** with old IDs. This comparison covers scope. Related code and competing implementations may already exist. Source links establish a relevant precedent, boundary or technique. The proposed behavior, priorities and acceptance tests are my synthesis.

**Now** contains seven linked deliverables. **Next** is a shortlist of candidates after the first proof. Select a few using measured friction. **Later** covers optional product surfaces and integrations. **Lab** requires a separate feasibility decision. Scope and evidence are more important than the number of ideas.

Effort is for a first bounded demonstration by one experienced engineer with suitable fixtures. **S** is one to three days, **M** four to ten days, **L** about three to six weeks and **X** longer or unresolved. External permissions, device acquisition and broad production support are excluded. Estimates overlap and should not be summed. Every row includes a prerequisite at the theme level, a proposed feature, an observable check and reference material.

The external research was reviewed on December 22, 2026. Product pages can change, academic preprints are research signals, and platform conditions need rechecking before implementation. The [original improvement register](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/docs/superpowers/plans/2026-12-21-ashnazg/backlog.md) and [acceptance audit](https://github.com/edufelip/ashnazg/blob/bc93a8c94dc8c1dd868a5aebb06a5fe17269a5bc/docs/evidence/2026-12-21-waves/audit.md) are the comparisons for old IDs.

## 9 · Find plans by product direction

| Direction | Start with |
| --- | --- |
| Business outcome verification | [B01](b-outcomes/B01-durable-result.md), [B02](b-outcomes/B02-forbidden-changes.md), [B03](b-outcomes/B03-role-witness.md), [B04](b-outcomes/B04-effect-count.md) |
| Autonomous bug hunting | [E01](e-exploration/E01-frontier.md), [E02](e-exploration/E02-detour-invariant.md), [E03](e-exploration/E03-plan-sequences.md), [E08](e-exploration/E08-escape-routes.md) |
| Multi-user testing | [O01](o-fixtures/O01-fixture-people.md), [B03](b-outcomes/B03-role-witness.md) |
| Time-travel debugging and replay | [C01](c-debugging/C01-failure-timeline.md), [C02](c-debugging/C02-clock-bounds.md), [C03](c-debugging/C03-busy-reason.md), [C04](c-debugging/C04-failure-groups.md), [C05](c-debugging/C05-repro-bundle.md), [L01](l-interfaces/L01-explain-run.md) |
| Development feedback loop | [D01](d-development/D01-edit-plan.md), [D02](d-development/D02-refresh-check.md), [D08](d-development/D08-edit-runner.md) |
| Persistent workspaces | [G02](g-social/G02-account-binding.md), [G08](g-social/G08-attended-lock.md) |
| Browser device studio | [L05](l-interfaces/L05-spectator.md), [L06](l-interfaces/L06-static-review.md), [L07](l-interfaces/L07-evidence-notes.md), [L08](l-interfaces/L08-live-takeover.md) |
| Adaptive device routing | [J04](j-native/J04-hardware-route.md), [M01](m-runtimes/M01-claim-registry.md) |
| Performance diagnosis | [K01](k-performance/K01-verified-time.md), [K02](k-performance/K02-tap-latency.md), [K03](k-performance/K03-frame-jank.md) |
| Agent evaluation | [F04](f-agents/F04-cost-per-goal.md), [F05](f-agents/F05-reliability.md), [F08](f-agents/F08-evaluation-pack.md) |
