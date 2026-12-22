# Sources for the 128 plans

[All plans](README.md) · [Research and decisions](RESEARCH.md)

The 85 sources below informed the December 22, 2026 research. Each entry links back to the plans that use it. Confirm platform requirements against the current source when implementing.

## aglose · apksim

[aglose · apksim](https://github.com/aglose/apksim) — Published process, ABI and service limitations.

Used in [M03](m-runtimes/M03-lightweight-shadow.md).

## Allow to Achieve

[Allow to Achieve](https://arxiv.org/abs/2608.04755) — Unnecessary permission grants during mobile tasks.

Used in [F01](f-agents/F01-action-scope.md), [F03](f-agents/F03-permission-intent.md).

## Android · accessibility checking

[Android · accessibility checking](https://developer.android.com/training/testing/espresso/accessibility-checking) — Automated accessibility checks for Android views.

Used in [U01](u-accessibility/U01-native-audit.md), [U02](u-accessibility/U02-reachable-target.md), [U03](u-accessibility/U03-focus-path.md).

## Android · build-managed devices

[Android · build-managed devices](https://developer.android.com/studio/test/managed-devices) — Optimized automated test devices.

Used in [M01](m-runtimes/M01-claim-registry.md).

## Android · extended controls

[Android · extended controls](https://developer.android.com/studio/run/emulator-extended-controls) — Location and camera reference behaviors.

Used in [J01](j-native/J01-map-results.md), [J05](j-native/J05-route-replay.md).

## Android · Macrobenchmark

[Android · Macrobenchmark](https://developer.android.com/topic/performance/benchmarking/macrobenchmark-metrics) — Initial and full display metrics.

Used in [K01](k-performance/K01-verified-time.md), [K03](k-performance/K03-frame-jank.md), [K04](k-performance/K04-compile-states.md), [K07](k-performance/K07-device-energy.md), [K08](k-performance/K08-comparison-decision.md).

## Android · sharing

[Android · sharing](https://developer.android.com/develop/ui/compose/sharing/send) — Sharesheet and URI grants.

Used in [G03](g-social/G03-media-preview.md), [G04](g-social/G04-share-receiver.md), [J06](j-native/J06-file-roundtrip.md).

## Android · testing different screens

[Android · testing different screens](https://developer.android.com/training/testing/different-screens) — Screen and window configurations.

Used in [U02](u-accessibility/U02-reachable-target.md), [U04](u-accessibility/U04-clipping.md), [U05](u-accessibility/U05-width-search.md), [U07](u-accessibility/U07-motion-audit.md), [U08](u-accessibility/U08-theme-contrast.md).

## Android · UI Automator

[Android · UI Automator](https://developer.android.com/training/testing/other-components/ui-automator) — Window handling and bounded UI queries.

Used in [F03](f-agents/F03-permission-intent.md), [H04](h-resilience/H04-process-restore.md), [H06](h-resilience/H06-link-resume.md), [H08](h-resilience/H08-notification-order.md), [J01](j-native/J01-map-results.md).

## AndroidControl

[AndroidControl](https://arxiv.org/abs/2406.03679) — High-level tasks and low-level instructions.

Used in [E04](e-exploration/E04-goal-variants.md), [E07](e-exploration/E07-story-candidates.md), [F02](f-agents/F02-clarify-target.md).

## AndroidWorld

[AndroidWorld](https://arxiv.org/abs/2405.14573) — Parameterized tasks and programmatic rewards.

Used in [B01](b-outcomes/B01-durable-result.md), [B06](b-outcomes/B06-observer-lineage.md), [E04](e-exploration/E04-goal-variants.md), [F05](f-agents/F05-reliability.md), [F06](f-agents/F06-screen-content.md), [F08](f-agents/F08-evaluation-pack.md), [J02](j-native/J02-qr-binding.md), [O01](o-fixtures/O01-fixture-people.md).

## Antithesis · simulation

[Antithesis · simulation](https://antithesis.com/docs/resources/deterministic_simulation_testing/) — Controlled exploration and reproducing schedules.

Used in [B05](b-outcomes/B05-check-sensitivity.md), [E06](e-exploration/E06-path-coverage.md), [H05](h-resilience/H05-fixture-clock.md), [M04](m-runtimes/M04-overlay-cycles.md), [M05](m-runtimes/M05-dependency-sim.md).

## AOSP · Cuttlefish

[AOSP · Cuttlefish](https://source.android.com/docs/devices/cuttlefish) — Local and remote virtual Android devices.

Used in [M02](m-runtimes/M02-cuttlefish-trial.md), [M08](m-runtimes/M08-isolated-external.md).

## AOSP · Cuttlefish multi-tenancy

[AOSP · Cuttlefish multi-tenancy](https://source.android.com/docs/devices/cuttlefish/multi-tenancy) — Per-instance writable overlays.

Used in [M04](m-runtimes/M04-overlay-cycles.md).

## AOSP · Cuttlefish WebRTC

[AOSP · Cuttlefish WebRTC](https://source.android.com/docs/devices/cuttlefish/webrtc) — Browser control, camera and microphone transport.

Used in [L05](l-interfaces/L05-spectator.md), [M02](m-runtimes/M02-cuttlefish-trial.md).

## Appium · contexts

[Appium · contexts](https://appium.io/docs/en/latest/guides/context/) — Transitions between native and web views.

Used in [A08](a-adoption/A08-adapter-conformance.md), [F07](f-agents/F07-route-coverage.md), [H07](h-resilience/H07-web-context.md), [J06](j-native/J06-file-roundtrip.md), [O05](o-fixtures/O05-observer-import.md).

## Apple · accessibility audits

[Apple · accessibility audits](https://developer.apple.com/documentation/accessibility/performing-accessibility-audits-for-your-app) — Auditing screens in UI tests.

Used in [U01](u-accessibility/U01-native-audit.md), [U03](u-accessibility/U03-focus-path.md), [U04](u-accessibility/U04-clipping.md), [U08](u-accessibility/U08-theme-contrast.md).

## Apple · App Intents Testing

[Apple · App Intents Testing](https://developer.apple.com/documentation/AppIntentsTesting) — Out-of-process validation of intents and queries.

Used in [P01](p-ios/P01-intent-parity.md).

## Apple · Audio session interruptions

[Apple · Audio session interruptions](https://developer.apple.com/documentation/AVFAudio/handling-audio-interruptions) — Interruption and resumption behavior.

Used in [P05](p-ios/P05-audio-resume.md).

## Apple · Live Activities

[Apple · Live Activities](https://developer.apple.com/documentation/ActivityKit/starting-and-updating-live-activities-with-activitykit-push-notifications) — Updates and termination.

Used in [P03](p-ios/P03-activity-end.md).

## Apple · PhotoKit privacy

[Apple · PhotoKit privacy](https://developer.apple.com/documentation/photokit/delivering-an-enhanced-privacy-experience-in-your-photos-app) — Limited access to selected items.

Used in [P04](p-ios/P04-photo-scope.md).

## Apple · StoreKit tests

[Apple · StoreKit tests](https://developer.apple.com/documentation/xcode/testing-in-app-purchases-with-storekit-transaction-manager-in-code) — Testing transaction states under Xcode.

Used in [J03](j-native/J03-billing-tiers.md).

## Apple · UIKeyCommand

[Apple · UIKeyCommand](https://developer.apple.com/documentation/uikit/uikeycommand) — Key commands for hardware keyboards.

Used in [P08](p-ios/P08-key-routing.md).

## Apple · UITextInput

[Apple · UITextInput](https://developer.apple.com/documentation/uikit/uitextinput/markedtextrange) — Provisional marked text before confirmation.

Used in [P07](p-ios/P07-composition.md).

## Apple · Universal links

[Apple · Universal links](https://developer.apple.com/documentation/Technotes/tn3155-debugging-universal-links) — Association and troubleshooting.

Used in [P06](p-ios/P06-link-association.md).

## Apple · WidgetKit timelines

[Apple · WidgetKit timelines](https://developer.apple.com/documentation/widgetkit/timeline) — Timeline entries and scheduling.

Used in [P02](p-ios/P02-widget-timeline.md).

## Apple · Xcode and Apple SDKs Agreement

[Apple · Xcode and Apple SDKs Agreement](https://www.apple.com/legal/sla/docs/xcode.pdf) — Execution and distribution terms for Apple software.

Used in [M06](m-runtimes/M06-apple-worker.md), [M07](m-runtimes/M07-ios-research.md).

## Apple · XCTest attachments

[Apple · XCTest attachments](https://developer.apple.com/documentation/xctest/adding-attachments-to-tests-activities-and-issues) — Screenshots and data attached to test results.

Used in [N01](n-ci/N01-external-results.md).

## BrowserStack · image injection

[BrowserStack · image injection](https://www.browserstack.com/docs/app-live/media/image-injection) — Camera simulation for images and QR codes.

Used in [J02](j-native/J02-qr-binding.md), [J07](j-native/J07-optical-matrix.md).

## Callstack · agent-device

[Callstack · agent-device](https://github.com/callstack/agent-device) — Multi-platform commands, typed client, remote sessions and replay.

Used in [A01](a-adoption/A01-capability-help.md), [A02](a-adoption/A02-project-profile.md), [A06](a-adoption/A06-save-demo.md), [A07](a-adoption/A07-typed-client.md), [M03](m-runtimes/M03-lightweight-shadow.md), [N02](n-ci/N02-shared-preflight.md).

## Callstack · APKSim adapter

[Callstack · APKSim adapter](https://agent-device.dev/docs/commands) — Google Android CLI integration as described by a downstream tool.

Used in [M03](m-runtimes/M03-lightweight-shadow.md).

## Callstack · debugging

[Callstack · debugging](https://agent-device.dev/docs/debugging-profiling) — Profiling and React Native runtime inspection.

Used in [C06](c-debugging/C06-symbolicate.md), [D03](d-development/D03-source-lookup.md), [D06](d-development/D06-retention-probe.md), [K05](k-performance/K05-soak-trends.md).

## Callstack · replay and E2E

[Callstack · replay and E2E](https://agent-device.dev/docs/replay-e2e) — Recorded scripts and suite execution.

Used in [O06](o-fixtures/O06-flow-import.md).

## Chromatic · baselines

[Chromatic · baselines](https://www.chromatic.com/docs/branching-and-baselines/) — Branch-aware visual review.

Used in [U05](u-accessibility/U05-width-search.md), [U06](u-accessibility/U06-visual-masks.md), [L07](l-interfaces/L07-evidence-notes.md).

## Chromatic · TurboSnap

[Chromatic · TurboSnap](https://www.chromatic.com/docs/turbosnap/) — Change and dependency based visual selection.

Used in [C07](c-debugging/C07-regression-search.md), [N04](n-ci/N04-feature-selection.md), [O07](o-fixtures/O07-assertion-review.md).

## Detox · synchronization

[Detox · synchronization](https://wix.github.io/Detox/docs/troubleshooting/synchronization/) — Diagnosing busy state during waits.

Used in [C03](c-debugging/C03-busy-reason.md), [N01](n-ci/N01-external-results.md).

## DeviceFarmer

[DeviceFarmer](https://github.com/DeviceFarmer) — Self-hosted physical device labs.

Used in [J04](j-native/J04-hardware-route.md), [J07](j-native/J07-optical-matrix.md), [J08](j-native/J08-device-drift.md), [K07](k-performance/K07-device-energy.md), [M01](m-runtimes/M01-claim-registry.md), [N06](n-ci/N06-overflow-plan.md).

## Docker · runtime privilege

[Docker · runtime privilege](https://docs.docker.com/reference/cli/docker/container/run/) — Security boundary for privileged containers.

Used in [M08](m-runtimes/M08-isolated-external.md).

## DroidBot

[DroidBot](https://github.com/honeynet/droidbot) — Exploration and transition graphs.

Used in [E01](e-exploration/E01-frontier.md), [E08](e-exploration/E08-escape-routes.md).

## Droidrun · Mobilerun

[Droidrun · Mobilerun](https://github.com/droidrun/mobilerun/blob/main/README.md) — Agent planning and scriptable device operations.

Used in [F08](f-agents/F08-evaluation-pack.md).

## Expo Simulators

[Expo Simulators](https://docs.expo.dev/eas/simulators/how-to/capture-evidence/) — Session activity, logs, recordings and request inspection.

Used in [C04](c-debugging/C04-failure-groups.md), [D07](d-development/D07-flag-fixture.md).

## Expo · update compatibility

[Expo · update compatibility](https://docs.expo.dev/eas-update/runtime-versions/) — Native runtime and update matching.

Used in [A03](a-adoption/A03-split-plan.md), [D01](d-development/D01-edit-plan.md), [D04](d-development/D04-update-compat.md), [H03](h-resilience/H03-upgrade-path.md), [K04](k-performance/K04-compile-states.md).

## Firebase · Robo test

[Firebase · Robo test](https://firebase.google.com/docs/test-lab/android/robo-ux-test) — Directed exploration and recorded paths.

Used in [E08](e-exploration/E08-escape-routes.md).

## Genie · non-crashing Android bugs

[Genie · non-crashing Android bugs](https://arxiv.org/abs/2008.03585) — Independent event insertions and metamorphic testing.

Used in [B05](b-outcomes/B05-check-sensitivity.md), [E02](e-exploration/E02-detour-invariant.md).

## Genymobile · scrcpy

[Genymobile · scrcpy](https://github.com/genymobile/scrcpy) — Local Android mirroring and control.

Used in [K06](k-performance/K06-observer-cost.md), [L04](l-interfaces/L04-desktop-console.md).

## GitHub · workflow artifacts

[GitHub · workflow artifacts](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts) — Build provenance and artifact attestations.

Used in [A01](a-adoption/A01-capability-help.md), [A04](a-adoption/A04-offline-kit.md), [A05](a-adoption/A05-upgrade-rehearsal.md), [A08](a-adoption/A08-adapter-conformance.md), [C05](c-debugging/C05-repro-bundle.md), [C07](c-debugging/C07-regression-search.md), [D04](d-development/D04-update-compat.md), [N02](n-ci/N02-shared-preflight.md), [N03](n-ci/N03-pin-audit.md), [N08](n-ci/N08-retirement-audit.md), [O07](o-fixtures/O07-assertion-review.md).

## Google Play · billing tests

[Google Play · billing tests](https://developer.android.com/google/play/billing/test) — License testing and Play Billing Lab.

Used in [J03](j-native/J03-billing-tiers.md).

## Google · Android CLI Journeys

[Google · Android CLI Journeys](https://developer.android.com/tools/agents/android-cli/journeys) — Natural-language test instructions in the agent workflow.

Used in [E07](e-exploration/E07-story-candidates.md).

## Google · bundletool

[Google · bundletool](https://github.com/google/bundletool) — Matching split APKs to a device.

Used in [A03](a-adoption/A03-split-plan.md).

## Google · Developer Device Platform

[Google · Developer Device Platform](https://docs.cloud.google.com/developer-device-platform/overview) — Preview scope for remote devices.

Used in [N05](n-ci/N05-lab-import.md), [N06](n-ci/N06-overflow-plan.md).

## Google · Play Integrity verdicts

[Google · Play Integrity verdicts](https://developer.android.com/google/play/integrity/verdicts) — Device and app environment signals.

Used in [J04](j-native/J04-hardware-route.md), [J08](j-native/J08-device-drift.md).

## Google · Test Lab deprecation FAQ

[Google · Test Lab deprecation FAQ](https://firebase.google.com/docs/test-lab/migrate-faq) — Shutdown timeline, billing and migration.

Used in [N05](n-ci/N05-lab-import.md).

## Google · YouTube videos.insert

[Google · YouTube videos.insert](https://developers.google.com/youtube/data/reference/rest/v3/videos/insert) — Upload and visibility constraints.

Used in [G06](g-social/G06-publication-status.md).

## Hypothesis · stateful testing

[Hypothesis · stateful testing](https://hypothesis.readthedocs.io/en/latest/stateful.html) — Sequences of rules and invariants.

Used in [B02](b-outcomes/B02-forbidden-changes.md), [B07](b-outcomes/B07-transient-privacy.md), [E03](e-exploration/E03-plan-sequences.md), [E06](e-exploration/E06-path-coverage.md), [H02](h-resilience/H02-search-order.md), [H03](h-resilience/H03-upgrade-path.md), [H04](h-resilience/H04-process-restore.md), [H08](h-resilience/H08-notification-order.md), [O02](o-fixtures/O02-fixture-drift.md).

## Limrun · embedded devices

[Limrun · embedded devices](https://docs.limrun.com/platform/embed-simulator) — Reusable live device interface.

Used in [L05](l-interfaces/L05-spectator.md), [L08](l-interfaces/L08-live-takeover.md).

## Limrun · PR previews

[Limrun · PR previews](https://docs.limrun.com/ci/pr-previews) — Browser previews and saved state on supported flows.

Used in [L06](l-interfaces/L06-static-review.md).

## Maestro Studio

[Maestro Studio](https://github.com/mobile-dev-inc/maestro-studio) — Interactive flow authoring and inspection.

Used in [A02](a-adoption/A02-project-profile.md), [L04](l-interfaces/L04-desktop-console.md).

## Maestro · output

[Maestro · output](https://docs.maestro.dev/maestro-flows/workspace-management/test-reports-and-artifacts) — Reports, screenshots and recordings.

Used in [A06](a-adoption/A06-save-demo.md), [L01](l-interfaces/L01-explain-run.md), [N01](n-ci/N01-external-results.md), [O06](o-fixtures/O06-flow-import.md).

## MCP Apps

[MCP Apps](https://modelcontextprotocol.io/extensions/apps/overview) — Host-rendered interactive tool interfaces.

Used in [L03](l-interfaces/L03-chat-evidence.md).

## MCP · security guidance

[MCP · security guidance](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices) — Audience checks and consent boundaries.

Used in [G02](g-social/G02-account-binding.md), [G08](g-social/G08-attended-lock.md), [L03](l-interfaces/L03-chat-evidence.md), [L08](l-interfaces/L08-live-takeover.md).

## Meta · Instagram API collection

[Meta · Instagram API collection](https://www.postman.com/meta/instagram/documentation/6yqw8pt/instagram-api) — Professional accounts, publishing, media and access modes.

Used in [G01](g-social/G01-provider-matrix.md), [G02](g-social/G02-account-binding.md), [G04](g-social/G04-share-receiver.md), [G05](g-social/G05-content-approval.md), [G06](g-social/G06-publication-status.md), [G07](g-social/G07-insights-compare.md).

## Mobile Next · mobile-mcp

[Mobile Next · mobile-mcp](https://github.com/mobile-next/mobile-mcp) — Mobile control through MCP.

Used in [A07](a-adoption/A07-typed-client.md), [O05](o-fixtures/O05-observer-import.md).

## MobileWorld

[MobileWorld](https://arxiv.org/abs/2512.19432) — User interaction and tool-augmented evaluation.

Used in [B03](b-outcomes/B03-role-witness.md), [E07](e-exploration/E07-story-candidates.md), [F02](f-agents/F02-clarify-target.md), [F04](f-agents/F04-cost-per-goal.md), [F07](f-agents/F07-route-coverage.md), [F08](f-agents/F08-evaluation-pack.md), [H06](h-resilience/H06-link-resume.md), [O08](o-fixtures/O08-community-pack.md).

## MobileWorld-Safety

[MobileWorld-Safety](https://arxiv.org/abs/2612.07271) — Safety and task fulfillment as distinct evaluation concerns.

Used in [B02](b-outcomes/B02-forbidden-changes.md), [F01](f-agents/F01-action-scope.md), [F06](f-agents/F06-screen-content.md), [G08](g-social/G08-attended-lock.md).

## Momentic · Mo

[Momentic · Mo](https://momentic.ai/docs/mo/index) — Mobile app exploration from a brief.

Used in [E01](e-exploration/E01-frontier.md).

## OpenFeature · OFREP

[OpenFeature · OFREP](https://openfeature.dev/docs/reference/other-technologies/ofrep/) — Provider-neutral flag evaluation.

Used in [D07](d-development/D07-flag-fixture.md).

## OpenTelemetry · propagation

[OpenTelemetry · propagation](https://opentelemetry.io/docs/concepts/context-propagation/) — Correlation across processes.

Used in [B08](b-outcomes/B08-action-reconcile.md), [C02](c-debugging/C02-clock-bounds.md), [D05](d-development/D05-duplicate-fetch.md), [K02](k-performance/K02-tap-latency.md).

## OpenTelemetry · traces

[OpenTelemetry · traces](https://opentelemetry.io/docs/concepts/signals/traces/) — Spans, events and links.

Used in [B06](b-outcomes/B06-observer-lineage.md), [C01](c-debugging/C01-failure-timeline.md), [C04](c-debugging/C04-failure-groups.md).

## Perfetto · FrameTimeline

[Perfetto · FrameTimeline](https://perfetto.dev/docs/data-sources/frametimeline) — Expected and actual frame timing.

Used in [C02](c-debugging/C02-clock-bounds.md), [C06](c-debugging/C06-symbolicate.md), [D06](d-development/D06-retention-probe.md), [U07](u-accessibility/U07-motion-audit.md), [K02](k-performance/K02-tap-latency.md), [K03](k-performance/K03-frame-jank.md), [K05](k-performance/K05-soak-trends.md), [K06](k-performance/K06-observer-cost.md).

## Playwright · trace viewer

[Playwright · trace viewer](https://playwright.dev/docs/trace-viewer) — Action timeline with UI state and network context.

Used in [C01](c-debugging/C01-failure-timeline.md), [C05](c-debugging/C05-repro-bundle.md), [C08](c-debugging/C08-export-preview.md), [F04](f-agents/F04-cost-per-goal.md), [U06](u-accessibility/U06-visual-masks.md), [K01](k-performance/K01-verified-time.md), [L01](l-interfaces/L01-explain-run.md), [L02](l-interfaces/L02-vscode-results.md), [L06](l-interfaces/L06-static-review.md), [L07](l-interfaces/L07-evidence-notes.md), [O04](o-fixtures/O04-retention-log.md).

## React Native DevTools

[React Native DevTools](https://reactnative.dev/docs/0.83/react-native-devtools) — Performance timeline and network coverage limitations.

Used in [C03](c-debugging/C03-busy-reason.md), [D02](d-development/D02-refresh-check.md), [D03](d-development/D03-source-lookup.md), [D05](d-development/D05-duplicate-fetch.md).

## React Native · Fast Refresh

[React Native · Fast Refresh](https://reactnative.dev/docs/fast-refresh) — When an edit retains component state.

Used in [D01](d-development/D01-edit-plan.md), [D02](d-development/D02-refresh-check.md), [D08](d-development/D08-edit-runner.md).

## ReDroid

[ReDroid](https://github.com/remote-android/redroid-doc) — Linux Android containers and GPU options.

Used in [M01](m-runtimes/M01-claim-registry.md), [M08](m-runtimes/M08-isolated-external.md), [N08](n-ci/N08-retirement-audit.md).

## ReuseDroid

[ReuseDroid](https://arxiv.org/abs/2504.02357) — Test transfer with active feedback.

Used in [E05](e-exploration/E05-selector-repair.md).

## Revyl · test authoring

[Revyl · test authoring](https://docs.revyl.com/tests) — AI conversion of an exploratory session to steps.

Used in [E05](e-exploration/E05-selector-repair.md).

## Sentry · replay privacy

[Sentry · replay privacy](https://docs.sentry.io/platforms/android/session-replay/privacy/) — Masking limitations on custom-drawn content.

Used in [C08](c-debugging/C08-export-preview.md), [G07](g-social/G07-insights-compare.md), [O03](o-fixtures/O03-synthetic-recipe.md), [O04](o-fixtures/O04-retention-log.md).

## Sentry · XcodeBuildMCP

[Sentry · XcodeBuildMCP](https://blog.sentry.io/sentry-acquires-xcodebuildmcp/) — Apple build, test and debug tools for coding agents.

Used in [M06](m-runtimes/M06-apple-worker.md).

## Shopify · Toxiproxy

[Shopify · Toxiproxy](https://github.com/shopify/toxiproxy) — Controlled network degradation.

Used in [B04](b-outcomes/B04-effect-count.md), [H01](h-resilience/H01-commit-disconnect.md).

## Temporal · activities

[Temporal · activities](https://docs.temporal.io/activity-definition) — Retry semantics and idempotent side effects.

Used in [B04](b-outcomes/B04-effect-count.md), [B08](b-outcomes/B08-action-reconcile.md), [G06](g-social/G06-publication-status.md), [H01](h-resilience/H01-commit-disconnect.md), [N07](n-ci/N07-retry-debt.md).

## TikTok · content sharing guidelines

[TikTok · content sharing guidelines](https://developers.tiktok.com/docs/en/content-sharing-guidelines) — Direct Post audience and creator control requirements.

Used in [G01](g-social/G01-provider-matrix.md), [G05](g-social/G05-content-approval.md).

## TikTok · posting API

[TikTok · posting API](https://developers.tiktok.com/docs/en/content-posting-api-overview) — Direct posting versus creator-finished drafts.

Used in [G01](g-social/G01-provider-matrix.md), [G03](g-social/G03-media-preview.md).

## VS Code · Testing API

[VS Code · Testing API](https://code.visualstudio.com/api/extension-guides/testing) — Test discovery and results in the editor.

Used in [D08](d-development/D08-edit-runner.md), [L02](l-interfaces/L02-vscode-results.md).

## WireMock · stateful behavior

[WireMock · stateful behavior](https://wiremock.org/docs/stateful-behaviour/) — Scenario states and transitions.

Used in [B01](b-outcomes/B01-durable-result.md), [B03](b-outcomes/B03-role-witness.md), [B07](b-outcomes/B07-transient-privacy.md), [H02](h-resilience/H02-search-order.md), [H05](h-resilience/H05-fixture-clock.md), [H07](h-resilience/H07-web-context.md), [J05](j-native/J05-route-replay.md), [M05](m-runtimes/M05-dependency-sim.md), [O01](o-fixtures/O01-fixture-people.md), [O02](o-fixtures/O02-fixture-drift.md), [O03](o-fixtures/O03-synthetic-recipe.md).

## x86Sim

[x86Sim](https://github.com/x86sim/x86sim) — Upstream simulator translation project.

Used in [M07](m-runtimes/M07-ios-research.md).

## τ-bench

[τ-bench](https://arxiv.org/abs/2406.12045) — Reliability over repeated attempts.

Used in [F05](f-agents/F05-reliability.md), [K08](k-performance/K08-comparison-decision.md), [N07](n-ci/N07-retry-debt.md), [O08](o-fixtures/O08-community-pack.md).
