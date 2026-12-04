# iOS research boundary and experiment plan

This document records the original research plan reviewed on 2026-11-15. See the [iOS automation comparison](ios-mcp-comparison.md) for current XCTest and Xcode MCP fixture evidence.

## Recommended supported-platform track

Prototype a macOS-only backend using Xcode tooling and XCTest/XCUIAutomation, retaining the existing MCP tool concepts but defining platform-specific admission and error semantics explicitly. Apple documents `simctl` as an Xcode tool for Simulator control and `XCUIApplication` as a UI-test proxy for launching, monitoring, terminating and querying an application. These APIs establish a credible experiment surface; they do not prove Ashnazg has implemented a persistent all-app accessibility agent. [Xcode tool reference](https://developer.apple.com/documentation/xcode/xcode-command-line-tool-reference), [XCUIApplication](https://developer.apple.com/documentation/xcuiautomation/xcuiapplication).

A first experiment must use an app built for the iOS Simulator target and a dedicated simulator. It must record Xcode/macOS/runtime versions, exact fixture revision and simulator identifier. Launch/state waits must use observed app state with bounded deadlines. Do not infer iOS success from an Android build of shared React Native/Flutter code.

Proposed acceptance contract:

| Surface | Experiment required before claiming support |
| --- | --- |
| Snapshot/selectors | Query fixture elements through XCTest; verify stable IDs, text/state/bounds, stale references, ambiguous selectors and secure-field redaction. |
| Actions | Prove tap, long press, Unicode input/clear, scroll, Back-equivalent behavior and deep links individually; return explicit unsupported errors for actions without a platform mapping. |
| Screenshots/overlays | Capture actual Simulator/fixture images, correlate marks with the same element snapshot, test scale/orientation and secure content. No zero-copy claim without a measured implementation. |
| Logs/install/lifecycle | Verify package/runtime selection, bounded filters, ownership and cleanup; document signing/build-target requirements using real receipts. |
| Transport | Negotiate MCP against the same native host, authenticate any network endpoint and serialize mutations. Never replay ambiguous actions automatically. |
| Performance | Retain raw setup/snapshot/screenshot/action measurements and errors separately. A warm Simulator operation is not a cold runtime boot measurement. |

The prototype is complete only after these experiments have exact-source receipts and screenshots. This research phase performs no simulator operations and introduces no placeholder tools advertised as available.
