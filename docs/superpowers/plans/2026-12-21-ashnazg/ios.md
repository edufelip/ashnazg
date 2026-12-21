# Cross-platform checks

Use [Xcode and a dedicated macOS Simulator](../../../../platform/ios/README.md) for iOS measurements. Record the build, target and execution mode with each result.

<a id="i65"></a>

## I65

Check [session status](../../../session-contract.md) against the shared schema. Keep owner, readiness, reserve and cleanup evidence separate.

<a id="i67"></a>

## I67

Separate interactive reuse and fresh-device qualification. Never include a warm result in a fresh-device cohort.

<a id="i69"></a>

## I69

Use [portable flows](../../../flows.md) with the same assertion IDs and platform-specific selectors.

<a id="i71"></a>

## I71

Require observable movement after a pan. Reject static screenshots and blank frames.

<a id="i72"></a>

## I72

Keep profiles independent. Compare [retained results](../../../platform-comparison.md) only when both runs preserve the same intent and observed action identities.
