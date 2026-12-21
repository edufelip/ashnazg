# Ashnazg controls implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** Add bounded, observable Android UI control primitives while keeping the current five-tool Android contract and the three-tool iOS fixture contract usable.

**Architecture:** Keep semantic capture, target resolution, geometry admission, dispatch, waiting, diffing and crop calculations in the Android agent. Make Rust MCP types and validation mirror the optional wire fields, then pass guest results through without inventing success. Existing requests keep their current response fields and action semantics. New fields are opt-in and every mutating operation remains single-dispatch.

**Tech Stack:** Java 17 Android UiAutomation and JUnit 4, Rust 2024 with rmcp, serde, schemars, serde_json and Tokio, the existing newline JSON-RPC guest transport, and the existing Python integration harness.

---

[Program](../2026-12-21-ashnazg.md) · [Integration order](backlog.md)

## Scope and file map

The parent plan is `../2026-12-21-ashnazg.md`. This document owns only UI control behavior. It does not edit the sibling plans or their implementation surfaces.

Files to create or modify

- `agent-android/agent/src/main/java/dev/ashnazg/agent/UiController.java` remains the orchestration point for snapshot, action, wait and screenshot flows.
- `agent-android/agent/src/main/java/dev/ashnazg/agent/RpcServer.java` gains the `ui_wait` guest method and structured dispatch error data.
- New Java helpers and focused tests cover phase traces, dispatch outcomes, snapshot budgets, semantic diffs, scoped selectors, wait predicates and crop rectangles.
- `src/mcp.rs`, `src/host.rs` and `src/guest.rs` mirror and validate the optional fields, preserve guest error data and keep the iOS adapter fail-closed.
- `runtime/mcp-tools.schema.json`, `docs/api.md` and `docs/protocol-v0.1.md` document the additive Android fields and the legacy defaults.
- `scripts/integration.py`, `tests/test_integration.py` and the relevant Rust tests exercise the wire and MCP contracts.

Out of scope

- The global Rust lease in `sessions.md`.
- The Android backend contract in `android.md`.
- Receipts in `evidence.md`.
- Recording behavior in `experience.md`.
- Display governance in `pool.md`.
- Any VM, device, display, release, receipt or external research work.

Commit boundaries follow the latest repository style with `fix(android)` or `fix(x86sim)` prefixes. The current branch has no ticket number, so the plan does not invent one. Each task below is one revertible commit and touches only its listed files. Roll back a task by reverting its recorded commit hash, then rerun the legacy contract checks.

## Shared contract decisions

Default requests retain the current fields. A plain `ui_snapshot` still returns `snapshotId`, `nodes` and `truncated`. A plain `ui_act` still returns `snapshot` and `settled`. A plain `ui_screenshot` still returns the current image and metadata fields. Optional trace, expectation, diff, budget, scope, wait and crop fields are rejected when malformed rather than silently ignored.

The Android guest remains the source of truth for dispatch, semantic state and frame identity. Rust validates request shape and preserves guest result data. Rust must not turn a timeout or a missing postcondition into success, and it must not retry a mutating guest call. A lost transport response is `UNKNOWN` unless the caller received an explicit dispatch outcome. A partial pointer sequence is also `UNKNOWN`. The iOS fixture adapter continues to expose only `ui_snapshot`, `ui_act` and `ui_screenshot`. It rejects Android-only `ui_wait`, scoped Android internals and crop requests instead of advertising unsupported behavior. The default MCP server keeps the legacy tool list. `ui_wait` is advertised only when an explicit control-extension option is enabled.

<a id="i41"></a>
### Task 1  I41 precise guest phase instrumentation

**Files**

- Create `agent-android/agent/src/main/java/dev/ashnazg/agent/PhaseTrace.java`.
- Create `agent-android/agent/src/test/java/dev/ashnazg/agent/PhaseTraceTest.java`.
- Modify `agent-android/agent/src/main/java/dev/ashnazg/agent/UiController.java`.
- Modify `src/mcp.rs`, `runtime/mcp-tools.schema.json`, `docs/api.md` and `docs/protocol-v0.1.md`.

- [ ] **Step 1  Add a failing deterministic phase test**

```java
@Test public void closesMonotonicGuestSpansWithoutWallClockValues() {
    AtomicLong clock = new AtomicLong(10_000_000_000L);
    PhaseTrace trace = new PhaseTrace(clock::get);
    PhaseTrace.Scope scope = trace.begin("resolve_target");
    clock.addAndGet(37_000_000L);
    scope.close();

    assertEquals(List.of(new PhaseTrace.Phase("resolve_target", 0, 37)), trace.phases());
    assertTrue(trace.toJson().getJSONArray("phases").getJSONObject(0).has("durationMs"));
    assertFalse(trace.toJson().getJSONArray("phases").getJSONObject(0).has("startNs"));
}
```

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.PhaseTraceTest)`.

Expected failure is `PhaseTrace cannot be resolved`.

- [ ] **Step 2  Implement the bounded trace helper and wire opt-in tracing**

```java
final class PhaseTrace {
    interface Scope extends AutoCloseable { @Override void close(); }
    static final int MAX_PHASES = 32;
    private final LongSupplier clockNs;
    private final List<Phase> phases = new ArrayList<>();
    PhaseTrace(LongSupplier clockNs) { this.clockNs = clockNs; }
    Scope begin(String name) {
        if (name == null || name.isEmpty() || phases.size() == MAX_PHASES) return () -> {};
        long start = clockNs.getAsLong();
        return () -> phases.add(new Phase(name, 0, Math.max(0, (clockNs.getAsLong() - start) / 1_000_000)));
    }
    List<Phase> phases() { return List.copyOf(phases); }
    JSONObject toJson() throws JSONException {
        JSONArray values = new JSONArray();
        for (Phase phase : phases) values.put(new JSONObject().put("name", phase.name).put("durationMs", phase.durationMs));
        return new JSONObject().put("phases", values);
    }
    static final class Phase {
        final String name; final long startMs, durationMs;
        Phase(String name, long startMs, long durationMs) { this.name=name; this.startMs=startMs; this.durationMs=durationMs; }
        @Override public boolean equals(Object value) { return value instanceof Phase other && name.equals(other.name) && durationMs == other.durationMs; }
    }
}
```

Parse optional `trace` as a boolean in Rust `SnapshotParams`, `ActParams` and `ScreenshotParams`. When true, create one trace at the guest method boundary and close named spans for `snapshot.capture`, `target.resolve`, `target.geometry`, `dispatch`, `postcondition`, `snapshot.after`, `screenshot.capture` and `screenshot.encode`. Return `trace:{phases:[{name,durationMs}]}` only when requested. Use `SystemClock.elapsedRealtimeNanos` and never expose wall-clock timestamps, tokens, text or raw accessibility errors. Rust passes the Android trace result through and does not synthesize host timing.

- [ ] **Step 3  Run focused tests and verify legacy output**

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.PhaseTraceTest)`, then `cargo test --locked mcp::tests::acceptance_schema_fixture_matches_all_production_tool_inputs`.

Expected result is a passing Java helper test and a passing Rust schema test. A request without `trace` must serialize exactly the pre-existing response keys.

Failure signal is an unknown trace field rejected by Rust or an unrequested `trace` key in a legacy response. Roll back the task commit and keep timing internal until the additive schema is corrected.

Commit `fix(android): add opt-in guest phase traces`.

<a id="i42"></a>
### Task 2  I42 bounded semantic postconditions

**Files**

- Create `agent-android/agent/src/main/java/dev/ashnazg/agent/UiExpectation.java`.
- Create `agent-android/agent/src/test/java/dev/ashnazg/agent/UiExpectationTest.java`.
- Modify `UiController.java`, `src/mcp.rs`, `src/host.rs`, `runtime/mcp-tools.schema.json`, `docs/api.md` and `docs/protocol-v0.1.md`.

- [ ] **Step 1  Add a failing parser and timeout test**

```java
@Test public void visibleExpectationHasOneTargetAndFiniteTimeout() throws Exception {
    JSONObject json = new JSONObject("{\"visible\":{\"testId\":\"submit\"},\"timeoutMs\":750}");
    UiExpectation expectation = UiExpectation.parse(json);
    assertEquals("submit", expectation.target.testId);
    assertEquals(750, expectation.timeoutMs);
    assertThrows(IllegalArgumentException.class, () -> UiExpectation.parse(
            new JSONObject("{\"visible\":{\"testId\":\"submit\"},\"timeoutMs\":5001}")));
}
```

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.UiExpectationTest)`.

Expected failure is `UiExpectation cannot be resolved`.

- [ ] **Step 2  Add the additive `ui_act` request and response fields**

Use this Rust shape in `src/mcp.rs` and the corresponding JSON schema

```rust
#[derive(Debug, Clone, Deserialize, schemars::JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct ExpectParams {
    pub visible: Target,
    #[serde(default)]
    pub timeout_ms: Option<u64>,
}
```

Validate `timeoutMs` in `0..=5_000`, defaulting to `2_000`. The guest parser accepts exactly one semantic target in `visible`, plus `timeoutMs`. After one accepted dispatch, evaluate the fresh snapshots until the target is visible or the absolute deadline expires. Return the additive result

```json
{"postcondition": {"condition":"visible","matched":false,"reason":"timeout","timeoutMs":2000}}
```

with the final `snapshot` and existing `settled` field. A matched condition returns `matched:true` and `elapsedMs`. An expectation timeout is an observed false postcondition, not permission to call `ui_act` again. A malformed expectation remains `-32602` before dispatch.

- [ ] **Step 3  Prove the action runs once**

Add a Rust guest fixture test that sends one `ui_act` request with `expect.visible` and a target that never appears. Assert one guest dispatch, `matched:false`, a final snapshot and no second request. Run `cargo test --locked mcp::tests::ui_act_expectation_is_bounded_and_not_replayed`.

Expected result is one request in the fixture log and a passing timeout assertion. If the fixture sees two mutation calls, fail the task and roll back the commit. The recovery is an explicit false postcondition, not a retry loop.

Commit `fix(android): add bounded semantic action expectations`.

<a id="i43"></a>
### Task 3  I43 pre-observe stable geometry with all guardrails

**Files**

- Create `agent-android/agent/src/main/java/dev/ashnazg/agent/StableTargetObservation.java`.
- Create `agent-android/agent/src/test/java/dev/ashnazg/agent/StableTargetObservationTest.java`.
- Modify `UiController.java`, `WindowGeometryStability.java`, `TargetWindowWaitPolicy.java`, `SemanticPreInputRecovery.java` and their tests.

- [ ] **Step 1  Add a failing all-guardrail test**

```java
@Test public void observationRequiresCoherentActiveGeometryAndKeepsTheOriginalDeadline() {
    StableTargetObservation policy = new StableTargetObservation(2_000);
    assertEquals(StableTargetObservation.Decision.WAIT,
            policy.observe(7, 4, 4, bounds(40, 200, 440, 320), bounds(0, 120, 1080, 1920), true, true, 0));
    assertEquals(StableTargetObservation.Decision.WAIT,
            policy.observe(7, 4, 5, bounds(40, 200, 440, 320), bounds(0, 120, 1080, 1920), true, true, 120));
    assertEquals(StableTargetObservation.Decision.REJECT,
            policy.observe(8, 5, 5, bounds(40, 200, 440, 320), bounds(0, 120, 1080, 1920), true, true, 121));
    assertEquals(StableTargetObservation.Decision.EXPIRED,
            policy.observe(7, 4, 4, bounds(40, 200, 440, 320), bounds(0, 120, 1080, 1920), true, true, 2_000));
}
```

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.StableTargetObservationTest)`.

Expected failure is the missing helper class.

- [ ] **Step 2  Refactor pointer preparation into one reusable observation**

```java
private StableTargetObservation.Result observeStableTarget(Record record, long deadline,
        TargetWindowWaitPolicy windowWait, SemanticIdentity original, String packageName) {
    WindowGeometryStability stability = new WindowGeometryStability(
            lastReadyWindowId, lastReadyWindowGeneration, lastReadyWindowBounds);
    while (SystemClock.elapsedRealtime() < deadline) {
        long before = windowEventGeneration.get();
        automation.clearCache();
        Rect screen = refreshRecord(record);
        int windowId = windowWait.validateRefreshedWindowId(record.node.getWindowId());
        Rect inWindow = new Rect(); record.node.getBoundsInWindow(inWindow);
        WindowSnapshot window = findWindow(windowId);
        long after = windowEventGeneration.get();
        if (window != null && before == after && (window.active || window.focused)) {
            if (stability.observe(window.id, before, after, geometry(screen), geometry(inWindow), window.bounds,
                    window.active, window.focused, SystemClock.elapsedRealtime())) {
                return new StableTargetObservation.Result(new Rect(screen), window.id, after, original, packageName);
            }
        } else {
            stability.resetAfterMissingWindow();
        }
        SystemClock.sleep(16);
    }
    throw new IllegalStateException("target geometry did not become stable within 2 seconds");
}
```

The production expression must use parentheses around the active/focused test. The method must enforce all existing guardrails before any pointer event

- a two-second absolute deadline shared by lookup, one semantic reacquisition and geometry
- one exact selector with numeric IDs bound to their original snapshot
- same semantic identity and nonempty package on semantic reacquisition
- the original accessibility window ID for the whole preparation
- nonempty target screen and window bounds
- coherent accessibility event generations
- active or focused target window
- 120 ms for an unchanged ready window and 500 ms after a frame, generation or window change
- one dispatch only after a final deadline check

Reuse the same result for target screenshots and waits that need a target rectangle. Extend `WindowGeometryStabilityTest`, `TargetWindowWaitPolicyTest` and `SemanticPreInputRecoveryTest` with missing-window, inactive-window, generation-change, window-change, package-change, empty-bound and deadline cases.

- [ ] **Step 3  Run the guardrail suite**

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.StableTargetObservationTest)`, then `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.WindowGeometryStabilityTest --tests dev.ashnazg.agent.TargetWindowWaitPolicyTest --tests dev.ashnazg.agent.SemanticPreInputRecoveryTest)`.

Expected result is PASS with no test using a device. Any accepted coordinate without a stable active or focused window is a failure. Roll back this commit if a guardrail becomes optional or if the old 120 and 500 ms behavior changes.

Commit `fix(android): centralize pre-dispatch geometry admission`.

<a id="i44"></a>
### Task 4  I44 explicit dispatch outcomes and no mutation replay

**Files**

- Create `agent-android/agent/src/main/java/dev/ashnazg/agent/DispatchOutcome.java`.
- Create `agent-android/agent/src/test/java/dev/ashnazg/agent/DispatchOutcomeTest.java`.
- Modify `UiController.java`, `RpcServer.java`, `src/guest.rs` and `src/mcp.rs`.

- [ ] **Step 1  Add a failing outcome test**

```java
@Test public void rejectedInjectionIsDistinctFromAcceptedDispatch() {
    assertEquals(DispatchOutcome.ACCEPTED, DispatchOutcome.fromInjection(true));
    assertEquals(DispatchOutcome.UNKNOWN, DispatchOutcome.combine(DispatchOutcome.ACCEPTED, DispatchOutcome.REJECTED));
    assertEquals(DispatchOutcome.NOT_ATTEMPTED, DispatchOutcome.beforeDispatch());
}
```

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.DispatchOutcomeTest)`.

Expected failure is `DispatchOutcome cannot be resolved`.

- [ ] **Step 2  Return explicit outcomes at the dispatch boundary**

```java
enum DispatchOutcome { NOT_ATTEMPTED, ACCEPTED, REJECTED, UNKNOWN }

private DispatchOutcome injectMotion(long downTime, long eventTime, int action, float x, float y) {
    MotionEvent event = MotionEvent.obtain(downTime, eventTime, action, x, y, 0);
    try {
        event.setSource(InputDevice.SOURCE_TOUCHSCREEN);
        return automation.injectInputEvent(event, true) ? DispatchOutcome.ACCEPTED : DispatchOutcome.REJECTED;
    } finally { event.recycle(); }
}
```

Aggregate down and up events into one `dispatch` object. `ACTION_SET_TEXT` returning false is `REJECTED`. A down event accepted followed by an up event rejected or interrupted is `UNKNOWN`, because a partial pointer sequence may have changed the UI. An accepted dispatch followed by a quiet-window or expectation timeout is still `ACCEPTED` with `settled:false`. A guest response that explicitly includes an outcome may be trusted. A host timeout, EOF or malformed response has no observed outcome and is `UNKNOWN`; it must never be changed to `ACCEPTED` by guessing. The guest `RpcServer` adds an error data object without changing existing code or message fields. `GuestError::Remote` in `src/guest.rs` preserves optional error data and `src/mcp.rs` maps it into `ErrorData`. No caller retries a mutation after `UNKNOWN`.

Use one request lock and no retry in `GuestClient`. The Rust fixture test must count the received mutating frames

```rust
assert_eq!(received.iter().filter(|call| call.method == "ui_act").count(), 1);
assert_eq!(response["dispatch"]["outcome"], "accepted");
assert_eq!(response["settled"], false);
```

- [ ] **Step 3  Verify accepted, rejected and not-attempted paths**

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.DispatchOutcomeTest)`, then `cargo test --locked guest::tests::mutating_timeout_preserves_dispatch_outcome`, then `cargo test --locked mcp::tests::ui_act_does_not_replay_after_accepted_dispatch`.

Expected result is PASS with exactly one mutation frame in timeout tests. Roll back if a rejected event is reported as accepted or if any error path invokes the mutation again. Keep the old `settled` field as a compatibility projection of observation, not dispatch acceptance.

Commit `fix(android): report single-dispatch outcomes`.

<a id="i45"></a>
### Task 5  I45 incremental semantic diff with full recovery

**Files**

- Create `agent-android/agent/src/main/java/dev/ashnazg/agent/SemanticDiff.java`.
- Create `agent-android/agent/src/test/java/dev/ashnazg/agent/SemanticDiffTest.java`.
- Modify `UiController.java`, `src/mcp.rs`, `runtime/mcp-tools.schema.json`, `docs/api.md` and `docs/protocol-v0.1.md`.

- [ ] **Step 1  Add a failing diff test**

```java
private static SemanticDiff.Node node(String text, boolean enabled) {
    return new SemanticDiff.Node("button", text, enabled, false, false);
}

@Test public void reportsAddedRemovedAndChangedNodesByStableKey() {
    Map<String, SemanticDiff.Node> before = Map.of("testId:row-1", node("Old", true));
    Map<String, SemanticDiff.Node> after = Map.of(
            "testId:row-1", node("New", true),
            "testId:row-2", node("Second", true));
    SemanticDiff.Result result = SemanticDiff.compute(before, after);
    assertEquals(List.of("testId:row-2"), result.addedKeys());
    assertEquals(List.of(), result.removedKeys());
    assertEquals(List.of("testId:row-1"), result.changedKeys());
}
```

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.SemanticDiffTest)`.

Expected failure is `SemanticDiff cannot be resolved`.

- [ ] **Step 2  Add opt-in `sinceSnapshotId` recovery semantics**

Add `sinceSnapshotId` to `SnapshotParams` and pass the complete params object to the guest. Keep a bounded semantic-only history so recycling `AccessibilityNodeInfo` records does not leak nodes. Use a test ID plus role and occurrence for keyed nodes. Use traversal path plus role for untagged nodes. If a key is duplicated, if either snapshot is truncated or budget-limited, if visibility mode differs or if the base snapshot is absent, return a full snapshot with

```json
{"diff": {"mode":"full","baseSnapshotId":41,"recovery":"full","reason":"base_unavailable"}}
```

For a valid base return only the delta node arrays in the opt-in response

```json
{"diff": {"mode":"delta","baseSnapshotId":41,"snapshotId":42,
          "added":[{"key":"testId:row-2","text":"Second"}],
          "removed":[],"changed":[{"key":"testId:row-1","before":"Old","after":"New"}]}}
```

The default request still returns the complete `nodes` array with no `diff` key. A delta request must never claim an incomplete diff. Document that callers replace their local state with the full recovery snapshot.

- [ ] **Step 3  Test history loss and recovery**

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.SemanticDiffTest)`, then `cargo test --locked mcp::tests::snapshot_delta_schema_is_additive`.

Expected result is PASS for a valid delta and a full recovery after an unknown base. Failure is any response with `mode:delta` when the base is unavailable. Roll back the task commit rather than weakening the recovery rule.

Commit `feat(android): add recoverable semantic snapshot diffs`.

<a id="i46"></a>
### Task 6  I46 actionable snapshot response budgets

**Files**

- Create `agent-android/agent/src/main/java/dev/ashnazg/agent/SnapshotBudget.java`.
- Create `agent-android/agent/src/test/java/dev/ashnazg/agent/SnapshotBudgetTest.java`.
- Modify `UiController.java`, `src/mcp.rs`, `runtime/mcp-tools.schema.json`, `docs/api.md` and `docs/protocol-v0.1.md`.

- [ ] **Step 1  Add a failing byte-budget test**

```java
@Test public void stopsBeforeTheNextNodeAndExplainsTheTruncation() {
    SnapshotBudget budget = new SnapshotBudget(64);
    assertTrue(budget.accept(40));
    assertFalse(budget.accept(40));
    assertEquals("response_budget", budget.reason());
    assertEquals(40, budget.usedBytes());
}
```

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.SnapshotBudgetTest)`.

Expected failure is `SnapshotBudget cannot be resolved`.

- [ ] **Step 2  Bound serialized snapshots and return next action**

Accept optional `maxBytes` in `ui_snapshot` with a range of `32_768..=7_500_000`. Measure UTF-8 JSON bytes before adding each node, while retaining the existing 10,000-node and 128-level caps. On a budget stop return the already valid prefix and additive metadata

```json
{"budget": {"requestedBytes":65536,"usedBytes":65120,"truncated":true,
            "reason":"response_budget","recovery":"raise_maxBytes_or_request_a_smaller_scope"}}
```

Reserve room for the metadata envelope and final encoded length before accepting another node. Check the complete serialized result against the requested budget. If `maxBytes` is absent, retain the current traversal and 8 MiB transport behavior. Include the budget state in diff recovery decisions so a budget-limited base cannot seed a false delta.

- [ ] **Step 3  Verify exact budget and legacy defaults**

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.SnapshotBudgetTest)`, then `cargo test --locked mcp::tests::snapshot_budget_is_validated_and_schema_is_additive`.

Expected result is PASS with a response budget diagnostic and unchanged plain `ui_snapshot` shape. Roll back if the default request becomes smaller or if a budget response lacks a recovery instruction.

Commit `feat(android): make snapshot limits actionable`.

<a id="i47"></a>
### Task 7  I47 scoped row, dialog and ancestor selectors

**Files**

- Create `agent-android/agent/src/main/java/dev/ashnazg/agent/SelectorScope.java`.
- Create `agent-android/agent/src/test/java/dev/ashnazg/agent/SelectorScopeTest.java`.
- Modify `SelectorResolver.java`, `UiController.java`, `src/mcp.rs`, `src/host.rs`, `runtime/mcp-tools.schema.json`, `docs/api.md` and `docs/protocol-v0.1.md`.

- [ ] **Step 1  Add a failing scoped-resolution test**

```java
private static SelectorScope.Node node(int id, String selector, String role, int parentId) {
    return new SelectorScope.Node(id, selector, role, parentId, 7);
}

@Test public void selectsDuplicateChildOnlyInsideTheRequestedRow() {
    List<SelectorScope.Node> nodes = List.of(
            node(1, "row-a", "row", 0), node(2, "row-b", "row", 0),
            node(3, "delete", "button", 1), node(4, "delete", "button", 2));
    SelectorResolver.Target target = new SelectorResolver.Target("delete", null, null, null,
            new SelectorScope.Spec(SelectorScope.Kind.ROW,
                    new SelectorResolver.Target("row-b", null, null, null)));
    assertEquals(4, SelectorScope.resolve(nodes, target, 9).id);
}
```

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.SelectorScopeTest)`.

Expected failure is the missing scope type or constructor.

- [ ] **Step 2  Add explicit ancestry scope without changing unscoped selectors**

Use an additive target field with one or more explicit anchors

```json
{"testId":"delete","scope":{"row":{"testId":"row-b"}}}
```

The supported keys are `row`, `dialog` and `ancestor`. Each value is one semantic target using `testId` or exact `text`; numeric IDs and nested scopes are rejected. Capture an internal parent path, window ID and role for each record. Resolve the child selector first, then require the requested anchor in its ancestor chain. `ancestor` accepts any matching ancestor. `row` and `dialog` use the named anchor and same-window boundary, and fail closed when that anchor is absent. Do not infer a row or dialog from coordinates, text proximity or the first match. Existing unscoped `testId`, text and numeric snapshot selectors use the current `SelectorResolver` behavior.

- [ ] **Step 3  Verify ambiguity and window isolation**

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.SelectorScopeTest)`, then `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.SelectorResolverTest)`, then `cargo test --locked mcp::tests::scoped_target_schema_rejects_numeric_scope_ids`.

Expected result is PASS for the selected row and `AMBIGUOUS` or `NOT_FOUND` for duplicate or cross-window scopes. Roll back if an unscoped selector changes behavior or if a scoped selector can cross an accessibility window.

Commit `feat(android): add ancestry-scoped semantic selectors`.

<a id="i48"></a>
### Task 8  I48 event-driven `ui_wait` with a final check

**Files**

- Create `agent-android/agent/src/main/java/dev/ashnazg/agent/UiWaitCondition.java`.
- Create `agent-android/agent/src/test/java/dev/ashnazg/agent/UiWaitConditionTest.java`.
- Create `runtime/mcp-tools.extensions.schema.json` for the opt-in tool schema.
- Modify `UiController.java`, `RpcServer.java`, `src/mcp.rs`, `src/main.rs`, `runtime/mcp-tools.schema.json`, `docs/api.md`, `docs/protocol-v0.1.md`, `scripts/integration.py` and `tests/test_integration.py`.

- [ ] **Step 1  Add failing condition tests**

```java
@Test public void evaluatesVisibleDisappearedFocusedAndValue() {
    UiWaitCondition.Snapshot snapshot = new UiWaitCondition.Snapshot(List.of(
            new UiWaitCondition.Node("submit", "button", "Ready", true, false)));
    SelectorResolver.Target target = new SelectorResolver.Target("submit", null, null, null);
    assertTrue(UiWaitCondition.matches(snapshot, "visible", target, null).matched);
    assertFalse(UiWaitCondition.matches(snapshot, "disappeared", target, null).matched);
    assertTrue(UiWaitCondition.matches(snapshot, "value", target, "Ready").matched);
    assertFalse(UiWaitCondition.matches(snapshot, "focused", target, null).matched);
}

@Test public void timeoutReturnsTheFinalSample() {
    UiWaitCondition.Result result = UiWaitCondition.timeout(250, new UiWaitCondition.Snapshot(List.of(
            new UiWaitCondition.Node("submit", "button", "Ready", true, false))));
    assertFalse(result.matched);
    assertEquals("timeout", result.reason);
    assertEquals(250, result.elapsedMs);
}
```

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.UiWaitConditionTest)`.

Expected failure is `UiWaitCondition cannot be resolved`.

- [ ] **Step 2  Add the new guest method and event-driven loop**

The Rust tool request is

```rust
#[derive(Debug, Clone, Deserialize, schemars::JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WaitParams {
    pub condition: WaitCondition,
    pub target: Target,
    #[serde(default)] pub value: Option<String>,
    #[serde(default)] pub timeout_ms: Option<u64>,
}
```

`WaitCondition` is `visible`, `disappeared`, `focused` or `value`. Require `value` only for `value`, reject it for the other conditions and cap `timeoutMs` at 5,000 with a default of 2,000. Add `ui_wait` to the Android guest dispatch and to the RMCP router, then disable its advertisement by default. Introduce `ControlExtensions { ui_wait: bool }` with `false` as the default. Add an explicit `--ui-extensions` MCP option that passes `ControlExtensions { ui_wait: true }` to the Android server. `AshnazgServer::new`, the legacy external server and the native server without that option keep the current five-tool list. The extension server advertises `ui_wait` and uses `runtime/mcp-tools.extensions.schema.json`. The iOS fixture always keeps `ui_wait` disabled.

The guest loop captures a semantic sample, evaluates the condition, then waits on `accessibilityEventMonitor` until the listener increments a general event generation or the deadline expires. It must not poll with a fixed sleep. `visible`, `focused` and `value` require one unique matching node. `disappeared` succeeds only when the target has no matching node. A timeout always captures and evaluates one final snapshot after the wait deadline, then returns

```json
{"matched":false,"reason":"timeout","elapsedMs":2000,
 "snapshot":{"snapshotId":42,"nodes":[],"truncated":false}}
```

The event is only a wake-up. The semantic sample is the proof. Reuse this condition evaluator for `ui_act.expect` so action expectations and explicit waits cannot diverge.

- [ ] **Step 3  Add the race and wake tests**

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.UiWaitConditionTest)`, then `cargo test --locked mcp::tests::ui_wait_is_bounded_and_finally_rechecked`, then `python3 -m unittest tests.test_integration.McpIntegrationTests.test_mcp_hides_wait_without_extensions`, then `python3 -m unittest tests.test_integration.McpIntegrationTests.test_mcp_lists_android_wait_with_extensions`.

Expected result is PASS for event wake before timeout, no-event timeout, disappeared targets and a value change that happens immediately before the deadline. A response that says matched without a final semantic check is a failure. Roll back if `ui_wait` introduces polling, an unbounded timeout or an iOS tool advertisement.

Commit `feat(android): add event-driven semantic waits`.

<a id="i53"></a>
### Task 9  I53 target crops with frame identity

**Files**

- Create `agent-android/agent/src/main/java/dev/ashnazg/agent/FrameCrop.java`.
- Create `agent-android/agent/src/test/java/dev/ashnazg/agent/FrameCropTest.java`.
- Modify `UiController.java`, `src/mcp.rs`, `runtime/mcp-tools.schema.json`, `docs/api.md`, `docs/protocol-v0.1.md`, `scripts/integration.py` and `tests/test_integration.py`.

- [ ] **Step 1  Add a failing crop geometry test**

```java
@Test public void clampsPaddedTargetToTheCapturedFrame() {
    Rect crop = FrameCrop.around(new Rect(90, 80, 180, 160), 20, 200, 120);
    assertEquals(new Rect(70, 60, 200, 120), crop);
}

@Test public void rejectsEmptyTargetAndNegativePadding() {
    assertThrows(IllegalArgumentException.class, () -> FrameCrop.around(new Rect(), 4, 200, 120));
    assertThrows(IllegalArgumentException.class, () -> FrameCrop.around(new Rect(1, 1, 2, 2), -1, 200, 120));
}
```

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.FrameCropTest)`.

Expected failure is `FrameCrop cannot be resolved`.

- [ ] **Step 2  Capture and identify one frame**

Add an optional screenshot request field

```json
{"crop":{"target":{"testId":"submit"},"paddingPx":24},"format":"png"}
```

Before capture, use the I43 stable target observation and retain the target rectangle from that observation. Call `UiAutomation.takeScreenshot` once, increment a guest-local monotonic `frameId`, clamp the padded rectangle to the bitmap, crop and encode that bitmap. Return `frameId`, `snapshotId`, `width`, `height` and additive crop metadata with the source rectangle. The frame ID is a correlation identity for the one captured bitmap and does not claim atomic accessibility and pixel capture.

```java
private JSONObject encodeFrame(CropSpec cropSpec, StableTargetObservation.Result observed,
        Snapshot snap) throws Exception {
    long frameId = ++nextFrameId;
    Bitmap source = automation.takeScreenshot();
    if (source == null) throw new IllegalStateException("UiAutomation.takeScreenshot returned no image");
    Rect crop = cropSpec == null ? new Rect(0, 0, source.getWidth(), source.getHeight())
            : FrameCrop.around(observed.bounds, cropSpec.paddingPx, source.getWidth(), source.getHeight());
    Bitmap output = Bitmap.createBitmap(source, crop.left, crop.top, crop.width(), crop.height());
    source.recycle();
    ByteArrayOutputStream encoded = new ByteArrayOutputStream();
    if (!output.compress(Bitmap.CompressFormat.PNG, 100, encoded))
        throw new IllegalStateException("screenshot encoding failed");
    output.recycle();
    return new JSONObject().put("frameId", frameId).put("snapshotId", snap.id)
            .put("width", crop.width()).put("height", crop.height())
            .put("cropRect", new JSONArray().put(crop.left).put(crop.top).put(crop.right).put(crop.bottom))
            .put("data", Base64.encodeToString(encoded.toByteArray(), Base64.NO_WRAP));
}
```

Require `paddingPx` in `0..=512`, fail before capture for an invalid selector, and fail closed if the stable target observation expires. Do not use an old screenshot or silently return the full frame after a crop failure. The Rust host requires `frameId` and `cropRect` for Android crop responses and preserves the old full-frame metadata for requests without `crop`. iOS rejects `crop` because it has no equivalent frame identity contract.

- [ ] **Step 3  Verify frame correlation and legacy screenshots**

Run `(cd agent-android && ./gradlew :agent:testDebugUnitTest --tests dev.ashnazg.agent.FrameCropTest)`, then `cargo test --locked mcp::tests::screenshot_crop_requires_frame_identity`, then `python3 -m unittest tests.test_integration.McpIntegrationTests.test_mcp_installs_use_fixture_apk_supplied_by_root`.

Expected result is PASS for clamped PNG and WebP crops, a monotonically increasing frame ID, and unchanged full screenshot behavior. Roll back if a crop can be returned with a missing or mismatched frame identity.

Commit `feat(android): add frame-identified target crops`.

## Integration and compatibility gate

- [ ] Update `runtime/mcp-tools.schema.json` from the Rust tool schemas and keep `additionalProperties:false` on all new objects. Default Android discovery must remain five tools. `runtime/mcp-tools.extensions.schema.json` covers explicit extension discovery with six tools including `ui_wait`. The iOS fixture discovery must remain exactly three tools.
- [ ] Update `src/host.rs::validate_ui_act` for `expect`, `scope` and all bounds. Unknown fields, multiple selectors, numeric scoped IDs, invalid timeout ranges and invalid crop padding return `-32602` before the guest sees the request.
- [ ] Update `src/guest.rs` to retain optional JSON-RPC error data. `src/mcp.rs` maps it without retrying or exposing secrets. Existing `GuestError` messages and legacy result keys remain valid.
- [ ] Add Python assertions for one-dispatch mutation behavior, visible expectation timeout, all four `ui_wait` conditions, full diff recovery, budget instructions, scoped rows, crop metadata and frame identity. Keep old integration assertions for `settled`, fresh snapshots, password redaction, stale IDs, screenshots and MCP authentication.
- [ ] Run `cargo fmt --check`, `cargo test --locked`, `(cd agent-android && ./gradlew :agent:testDebugUnitTest lint assembleDebug)`, `python3 -B -m unittest discover -s tests -p 'test_integration.py' -v && python3 -B -m unittest discover -s tests -p 'test_native_cli_acceptance.py' -v` and `git diff --check` after all task commits. The live Android fixture gate remains a separate owner-approved acceptance step and no device is used by these unit checks.
- [ ] Run an opt-in live fixture on an owned session. Verify one counter increment in the semantic tree and fresh pixels. Queue a stale selector and inject a lost reply in a disposable fixture. Confirm there is exactly one increment and the reply loss is marked unknown. Check normal and extended tool discovery separately.

The complete implementation is ready for the parent plan only when every additive contract test passes and the legacy matrix still passes. If any task fails review, revert only that task commit and leave the earlier compatible tasks intact. Preserve the existing single-device path throughout rollout.
