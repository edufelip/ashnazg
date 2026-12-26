package dev.ashnazg.agent;

import android.app.Instrumentation;
import android.app.UiAutomation;
import android.accessibilityservice.AccessibilityService;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Rect;
import android.graphics.Typeface;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.ParcelFileDescriptor;
import android.os.SystemClock;
import android.util.Base64;
import android.util.Log;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.InputDevice;
import android.view.MotionEvent;
import android.view.accessibility.AccessibilityEvent;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;
import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.InputStreamReader;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.Deque;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;
import java.security.MessageDigest;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.AtomicLong;

final class UiController {
    private static final String TAG = "AshnazgAgent";
    private static final int MAX_NODES = 10000, MAX_DEPTH = 128, MAX_SCROLLS = 12;
    private final UiAutomation automation;
    private final Instrumentation instrumentation;
    private final String secretToken;
    private final Deque<String> logRing = new ArrayDeque<>();
    private final Object logLock = new Object();
    private final Object accessibilityEventMonitor = new Object();
    private final AtomicLong lastAccessibilityEventAtMs = new AtomicLong();
    private final AtomicLong accessibilityEventGeneration = new AtomicLong();
    private final AtomicLong windowEventGeneration = new AtomicLong();
    private final AtomicLong nextFrameId = new AtomicLong();
    private final LinkedHashMap<Integer, SnapshotState> history = new LinkedHashMap<Integer, SnapshotState>() {
        @Override protected boolean removeEldestEntry(Map.Entry<Integer, SnapshotState> eldest) { return size() > 8; }
    };
    private ParcelFileDescriptor logPipe;
    private final LogSourceState logSource = new LogSourceState();
    private Thread logThread;
    private boolean logTruncated;
    private int nextSnapshotId = 1;
    private int lastReadyWindowId = -1;
    private long lastReadyWindowGeneration = -1;
    private WindowGeometryStability.Bounds lastReadyWindowBounds;
    private Snapshot current;
    private ExploreObservation explorationObservation;
    private final ActivityGovernor governor;

    UiController(UiAutomation automation, Instrumentation instrumentation, String secretToken) {
        this(automation, instrumentation, secretToken, null);
    }

    UiController(UiAutomation automation, Instrumentation instrumentation, String secretToken,
                 ActivityGovernor governor) {
        this.governor = governor;
        this.automation = automation;
        this.instrumentation = instrumentation;
        this.secretToken = secretToken;
        automation.setOnAccessibilityEventListener(event -> {
            lastAccessibilityEventAtMs.set(SystemClock.elapsedRealtime());
            accessibilityEventGeneration.incrementAndGet();
            int type = event.getEventType();
            if (type == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED || type == AccessibilityEvent.TYPE_WINDOWS_CHANGED)
                windowEventGeneration.incrementAndGet();
            synchronized (accessibilityEventMonitor) { accessibilityEventMonitor.notifyAll(); }
            event.recycle();
        });
        startLogReader();
        Log.i(TAG, "agent-started version=0.1.0");
    }

    synchronized JSONObject snapshot(boolean includeInvisible) throws JSONException {
        return capture(includeInvisible).json;
    }

    synchronized JSONObject snapshot(JSONObject params) throws JSONException {
        boolean includeInvisible = booleanParam(params, "includeInvisible", false);
        boolean traceRequested = booleanParam(params, "trace", false);
        Long since = params.has("sinceSnapshotId") ? longParam(params, "sinceSnapshotId", -1) : null;
        Long maxBytes = params.has("maxBytes") ? longParam(params, "maxBytes", -1) : null;
        if (maxBytes != null && (maxBytes < SnapshotBudget.MIN_BYTES || maxBytes > SnapshotBudget.MAX_BYTES))
            throw new IllegalArgumentException("maxBytes must be between 32768 and 7500000");
        PhaseTrace trace = traceRequested ? new PhaseTrace(SystemClock::elapsedRealtimeNanos) : null;
        PhaseTrace.Scope phase = trace == null ? () -> {} : trace.begin("snapshot.capture");
        Snapshot snap;
        try { snap = capture(includeInvisible, maxBytes, since != null || maxBytes != null); }
        finally { phase.close(); }
        JSONObject result = snap.json;
        JSONArray fullNodes = result.getJSONArray("nodes");
        long b0 = Bench.now();
        if (since != null) result = withDiff(result, snap, since, includeInvisible);
        if (trace != null) result.put("trace", trace.toJson());
        Bench.add("diff", b0); b0 = Bench.now();
        try {
        if (maxBytes != null && (since != null || trace != null)
                && SnapshotBudget.fitResponse(result, fullNodes, maxBytes)) {
            snap.truncated = true;
            snap.budgetLimited = true;
            remember(snap, includeInvisible);
        }
        } finally { Bench.add("fit", b0); }
        return result;
    }

    synchronized JSONObject scopeForeground(JSONObject params) throws JSONException {
        ActionScope.requireEmpty(params);
        ActionScope.Foreground foreground = foreground();
        return new JSONObject().put("package", foreground.packageName)
                .put("scopeVersion", ActionScope.VERSION);
    }

    synchronized JSONObject scopedSnapshot(JSONObject wrapper) throws JSONException {
        ActionScope.Request request = ActionScope.request(wrapper);
        ActionScope.validateSnapshotParams(request.params);
        boolean includeInvisible = booleanParam(request.params, "includeInvisible", false);
        Long maxBytes = request.params.has("maxBytes")
                ? longParam(request.params, "maxBytes", -1) : null;
        Snapshot snap = captureScoped(request.packageName, includeInvisible, maxBytes,
                request.params.has("maxBytes"));
        return snap.json;
    }

    synchronized JSONObject scopedAct(JSONObject wrapper, DispatchProgress progress) throws Exception {
        ActionScope.Request request = ActionScope.request(wrapper);
        ActionScope.validateActionParams(request.params);
        foregroundForExpected(request.packageName);
        try (ActionDisplayLease display = new ActionDisplayLease(governor)) {
            return performAction(request.params, display, progress, request.packageName);
        }
    }

    /** Return a deliberately small semantic observation for the live explorer. */
    synchronized JSONObject scopedExploreSnapshot(JSONObject wrapper) throws JSONException {
        ActionScope.Request request = ActionScope.request(wrapper);
        ActionScope.validateExploreSnapshotParams(request.params);
        Snapshot snapshot = captureScoped(request.packageName, false, null, false);
        if (snapshot.truncated) throw new IllegalStateException("exploration observation is truncated");

        JSONArray nodes = new JSONArray();
        for (Record record : snapshot.records) {
            if (!isExploreSafeId(record, request.packageName)) continue;
            // Preserve duplicates, so the controller can reject ambiguous markers.
            nodes.put(new JSONObject().put("testId", record.testId)
                    .put("enabled", record.enabled).put("clickable", record.clickable && !record.editable)
                    .put("password", record.password));
        }
        String observation = UUID.randomUUID().toString();
        explorationObservation = new ExploreObservation(observation, request.packageName,
                explorationFingerprint(snapshot));
        return new JSONObject().put("observation", observation).put("truncated", false).put("nodes", nodes);
    }

    synchronized void invalidateExploration() {
        explorationObservation = null;
    }

    /** Consume one observation and dispatch exactly one node-bound click. */
    synchronized JSONObject scopedExploreTap(JSONObject wrapper, DispatchProgress progress) throws Exception {
        ActionScope.Request request = ActionScope.request(wrapper);
        ActionScope.validateExploreTapParams(request.params, request.packageName);
        String observationValue = request.params.optString("observation");
        String testId = request.params.getJSONObject("target").getString("testId");
        ExploreObservation expected = explorationObservation;
        if (expected == null || !expected.token.equals(observationValue)
                || !expected.packageName.equals(request.packageName))
            throw new IllegalStateException("exploration observation is stale");
        // captureScoped consumes the previous observation even on failure.
        // The fingerprint includes the window, full IDs, paths and actionable flags.
        Snapshot fresh = captureScoped(request.packageName, false, null, false);
        if (fresh.truncated || !MessageDigest.isEqual(expected.fingerprint, explorationFingerprint(fresh)))
            throw new IllegalStateException("exploration observation is stale");
        Record record = findExploreRecord(fresh, testId, request.packageName);
        if (record == null || !record.enabled || !record.clickable || record.password || record.editable)
            throw new IllegalArgumentException("exploration target is not actionable");
        ensureScopedRecord(request.packageName, record);
        if (!record.node.refresh() || !record.node.isVisibleToUser() || !record.node.isEnabled()
                || !record.node.isClickable() || record.node.isPassword() || record.node.isEditable()
                || !testId.equals(exploreTestId(record.node, request.packageName, record.composeTestTag))
                || !exploreRecordStillMatches(record, request.packageName))
            throw new IllegalStateException("exploration target is stale");
        try (ActionDisplayLease display = new ActionDisplayLease(governor)) {
            DispatchOutcome outcome = progress.attempt(() -> DispatchOutcome.fromInjection(
                    record.node.performAction(AccessibilityNodeInfo.ACTION_CLICK)));
            display.observe(outcome);
            boolean settled = outcome != DispatchOutcome.ACCEPTED
                    || awaitQuietWindow(SystemClock.elapsedRealtime());
            if (settled && outcome == DispatchOutcome.ACCEPTED) display.settled();
            return new JSONObject().put("settled", settled)
                    .put("dispatch", new JSONObject().put("outcome", outcome.wireName()));
        }
    }

    synchronized JSONObject act(JSONObject params, DispatchProgress progress) throws Exception {
        try (ActionDisplayLease display = new ActionDisplayLease(governor)) {
            return performAction(params, display, progress, null);
        }
    }

    private JSONObject performAction(JSONObject params, ActionDisplayLease display, DispatchProgress progress,
                                     String scopedPackage) throws Exception {
        String action = stringParam(params, "action", "");
        if (!List.of("tap", "long_press", "type", "clear", "scroll_to", "back", "deep_link").contains(action))
            throw new IllegalArgumentException("unsupported action");
        boolean traceRequested = booleanParam(params, "trace", false);
        UiExpectation expectation = params.has("expect") ? UiExpectation.parse(params.optJSONObject("expect")) : null;
        PhaseTrace trace = traceRequested ? new PhaseTrace(SystemClock::elapsedRealtimeNanos) : null;
        PhaseTrace.Scope resolvePhase = beginPhase(trace, "target.resolve");
        boolean requiresTarget = List.of("tap", "long_press", "type", "clear", "scroll_to").contains(action);
        if (params.has("target") && !(params.opt("target") instanceof JSONObject)) throw new IllegalArgumentException("target must be an object");
        JSONObject targetJson = params.optJSONObject("target");
        SelectorResolver.Target target = requiresTarget ? parseTarget(targetJson) : null;
        Snapshot before;
        if (scopedPackage != null) {
            before = captureScoped(scopedPackage, false, null, false);
        } else if (target != null && target.id != null) {
            if (current == null) throw new SelectorResolver.SelectorException(SelectorResolver.Failure.STALE, "stale target: no prior snapshot exists");
            before = current;
        } else if (target != null) before = ("tap".equals(action) || "long_press".equals(action)) ? null : capture(false);
        else before = current;
        boolean pointerAction = "tap".equals(action) || "long_press".equals(action);
        long pointerDeadline = (pointerAction || scopedPackage != null)
                ? SystemClock.elapsedRealtime() + 2000 : 0;
        Record selected = null;
        if (pointerAction || "type".equals(action) || "clear".equals(action)) {
            selected = selectRecord(before == null ? capturePointerSnapshot(pointerDeadline) : before, target);
        }
        resolvePhase.close();

        boolean acted = false;
        boolean navigationObserved = true;
        boolean mutationObserved = true;
        long[] navigationDeadline = {0};
        DispatchOutcome outcome = DispatchOutcome.beforeDispatch();
        PhaseTrace.Scope geometryPhase = beginPhase(trace, "target.geometry");
        try {
            switch (action) {
                case "tap": case "long_press": case "type": case "clear": {
                    if (pointerAction) {
                        if (scopedPackage != null) {
                            stabilizeBounds(selected, pointerDeadline);
                            geometryPhase.close();
                            PhaseTrace.Scope dispatchPhase = beginPhase(trace, "dispatch");
                            ensureScopedRecord(scopedPackage, selected);
                            int nodeAction = "long_press".equals(action)
                                    ? AccessibilityNodeInfo.ACTION_LONG_CLICK
                                    : AccessibilityNodeInfo.ACTION_CLICK;
                            Record dispatchRecord = selected;
                            outcome = progress.attempt(() -> DispatchOutcome.fromInjection(
                                    dispatchRecord.node.performAction(nodeAction)));
                            dispatchPhase.close();
                        } else {
                            PointerCoordinates pointer = preparePointerInput(selected, target, pointerDeadline);
                            geometryPhase.close();
                            PhaseTrace.Scope dispatchPhase = beginPhase(trace, "dispatch");
                            outcome = progress.attempt(() -> injectTap(pointer.x, pointer.y, "long_press".equals(action) ? 800 : 80));
                            dispatchPhase.close();
                        }
                    } else {
                        if (scopedPackage != null) stabilizeBounds(selected, pointerDeadline);
                        else refreshRecord(selected);
                        geometryPhase.close();
                        PhaseTrace.Scope dispatchPhase = beginPhase(trace, "dispatch");
                        MutationResult mutation = edit(selected, "type".equals(action), stringParam(params, "text", null), progress,
                                scopedPackage);
                        outcome = mutation.outcome;
                        dispatchPhase.close();
                        mutationObserved = mutation.observed;
                        acted = mutation.attempted;
                    }
                    if (pointerAction) acted = true;
                    break;
                }
                case "scroll_to": {
                    String direction = stringParam(params, "direction", "down");
                    if (!List.of("up", "down", "left", "right").contains(direction)) throw new IllegalArgumentException("invalid scroll direction");
                    for (int i = 0; i <= MAX_SCROLLS; i++) {
                        before = target.id == null ? capture(false) : before;
                        try { resolve(before, target); break; }
                        catch (SelectorResolver.SelectorException e) {
                            if (e.failure != SelectorResolver.Failure.NOT_FOUND || i == MAX_SCROLLS) throw e;
                            DispatchOutcome scroll = swipe(direction, progress);
                            display.observe(scroll);
                            outcome = DispatchOutcome.combine(outcome, scroll);
                            acted = true;
                            settle();
                        }
                    }
                    geometryPhase.close();
                    break;
                }
                case "back": {
                    boolean[] backAccepted = new boolean[1];
                    boolean[] invoked = new boolean[1];
                    navigationObserved = awaitNavigation(() -> {
                        invoked[0] = true;
                        backAccepted[0] = progress.attempt(() -> DispatchOutcome.fromInjection(
                                automation.performGlobalAction(AccessibilityService.GLOBAL_ACTION_BACK))) == DispatchOutcome.ACCEPTED;
                        display.observe(DispatchOutcome.fromInjection(backAccepted[0]));
                    }, navigationDeadline);
                    outcome = invoked[0] ? DispatchOutcome.fromInjection(backAccepted[0]) : DispatchOutcome.NOT_ATTEMPTED;
                    acted = invoked[0];
                    geometryPhase.close();
                    break;
                }
                case "deep_link": {
                    String link = stringParam(params, "text", "");
                    Uri uri = Uri.parse(link);
                    if (uri.getScheme() == null) throw new IllegalArgumentException("deep_link text must be an absolute URI");
                    Intent intent = new Intent(Intent.ACTION_VIEW, uri).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    boolean[] invoked = new boolean[1];
                    navigationObserved = awaitNavigation(() -> {
                        invoked[0] = true;
                        progress.attempt(() -> {
                            instrumentation.getTargetContext().startActivity(intent);
                            return DispatchOutcome.ACCEPTED;
                        });
                        display.observe(DispatchOutcome.ACCEPTED);
                    }, navigationDeadline);
                    outcome = invoked[0] ? DispatchOutcome.ACCEPTED : DispatchOutcome.NOT_ATTEMPTED;
                    acted = invoked[0];
                    geometryPhase.close();
                    break;
                }
            }
        } finally { geometryPhase.close(); }
        if (navigationDeadline[0] == 0 && !"scroll_to".equals(action)) display.observe(outcome);
        long actionCompletedAtMs = SystemClock.elapsedRealtime();
        long quietDeadline = navigationDeadline[0] == 0 ? actionCompletedAtMs + 2000 : navigationDeadline[0];
        PhaseTrace.Scope postPhase = beginPhase(trace, "postcondition");
        boolean quiet = !acted || awaitQuietWindow(actionCompletedAtMs, quietDeadline);
        boolean settled = !acted || (NavigationBarrier.settled(navigationObserved, true) &&
                NavigationBarrier.afterMutation(mutationObserved, true) && quiet);
        Snapshot freshSnapshot;
        JSONObject postcondition = null;
        if (expectation != null) {
            ExpectationResult result = awaitExpectation(expectation, capture(false));
            freshSnapshot = result.snapshot;
            postcondition = result.json;
        } else {
            freshSnapshot = null;
        }
        postPhase.close();
        PhaseTrace.Scope afterPhase = beginPhase(trace, "snapshot.after");
        // A matched predicate already owns its final snapshot. Reuse that observation.
        if (freshSnapshot == null) {
            freshSnapshot = scopedPackage == null
                    ? capture(false) : captureScoped(scopedPackage, false, null, false);
        }
        JSONObject response = new JSONObject().put("snapshot", freshSnapshot.json).put("settled", settled)
                .put("dispatch", new JSONObject().put("outcome", outcome.wireName()));
        if (postcondition != null) response.put("postcondition", postcondition);
        afterPhase.close();
        if (trace != null) response.put("trace", trace.toJson());
        if (settled && outcome == DispatchOutcome.ACCEPTED &&
                (postcondition == null || postcondition.optBoolean("matched"))) display.settled();
        return response;
    }

    synchronized JSONObject screenshot(JSONObject params) throws Exception {
        String format = stringParam(params, "format", "webp").toLowerCase(Locale.ROOT);
        if (!format.equals("webp") && !format.equals("png")) throw new IllegalArgumentException("format must be webp or png");
        boolean overlay = booleanParam(params, "somOverlay", false);
        long t0 = Bench.now();
        Snapshot snap = capture(false);
        t0 = lap("shot.snapshot", t0);
        JSONObject cropJson = params.optJSONObject("crop");
        SelectorResolver.Target cropTarget = null;
        Rect observedBounds = null;
        int paddingPx = 0;
        if (cropJson != null) {
            cropTarget = parseTarget(cropJson.optJSONObject("target"));
            paddingPx = Math.toIntExact(longParam(cropJson, "paddingPx", -1));
            if (paddingPx < 0 || paddingPx > 512) throw new IllegalArgumentException("paddingPx must be between 0 and 512");
            Record record = selectRecord(snap, cropTarget);
            observedBounds = stabilizeBounds(record, SystemClock.elapsedRealtime() + 2000);
            if (observedBounds.isEmpty()) throw new IllegalStateException("target has no actionable bounds");
        }
        t0 = lap("shot.stabilize", t0);
        boolean traceRequested = booleanParam(params, "trace", false);
        PhaseTrace trace = traceRequested ? new PhaseTrace(SystemClock::elapsedRealtimeNanos) : null;
        PhaseTrace.Scope capturePhase = beginPhase(trace, "screenshot.capture");
        Bitmap bitmap = automation.takeScreenshot();
        capturePhase.close();
        t0 = lap("shot.takeScreenshot", t0);
        if (bitmap == null) throw new IllegalStateException("UiAutomation.takeScreenshot returned no image");
        int width = bitmap.getWidth(), height = bitmap.getHeight();
        if (overlay && !(Bench.cropFirst && observedBounds != null)) {
            Bitmap mutable = bitmap.copy(Bitmap.Config.ARGB_8888, true);
            bitmap.recycle();
            if (mutable == null) throw new IllegalStateException("could not create mutable screenshot for overlay");
            bitmap = mutable;
        }
        t0 = lap("shot.overlayCopy", t0);
        JSONArray marks = new JSONArray();
        if (overlay && !(Bench.cropFirst && observedBounds != null)) drawOverlay(bitmap, snap, marks);
        t0 = lap("shot.overlayDraw", t0);
        Rect cropRect = null;
        if (observedBounds != null) {
            cropRect = FrameCrop.around(observedBounds, paddingPx, width, height);
            Bitmap cropped = Bitmap.createBitmap(bitmap, cropRect.left, cropRect.top, cropRect.width(), cropRect.height());
            bitmap.recycle();
            bitmap = cropped;
            if (overlay && Bench.cropFirst) {
                Bitmap mutable = cropped.copy(Bitmap.Config.ARGB_8888, true);
                cropped.recycle();
                bitmap = mutable;
                drawOverlay(bitmap, snap, marks, cropRect.left, cropRect.top);
            }
            width = cropRect.width();
            height = cropRect.height();
        }
        t0 = lap("shot.crop", t0);
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        Bitmap.CompressFormat compression = format.equals("png") ? Bitmap.CompressFormat.PNG : Bitmap.CompressFormat.WEBP_LOSSY;
        PhaseTrace.Scope encodePhase = beginPhase(trace, "screenshot.encode");
        byte[] image = benchEncode(bitmap, compression, format, out);
        encodePhase.close();
        bitmap.recycle();
        t0 = lap("shot.encode", t0);
        String mime = format.equals("png") ? "image/png" : "image/webp";
        String base64 = Base64.encodeToString(image, Base64.NO_WRAP);
        lap("shot.base64", t0);
        JSONObject response = new JSONObject().put("mimeType", mime).put("data", base64)
                .put("snapshotId", snap.id).put("marks", marks).put("width", width).put("height", height);
        if (cropRect != null) response.put("frameId", nextFrameId.incrementAndGet())
                .put("cropRect", new JSONArray().put(cropRect.left).put(cropRect.top).put(cropRect.right).put(cropRect.bottom));
        if (trace != null) response.put("trace", trace.toJson());
        return response;
    }

    private static long lap(String name, long since) { Bench.add(name, since); return Bench.now(); }

    private static byte[] benchEncode(Bitmap b, Bitmap.CompressFormat shipped, String format, ByteArrayOutputStream out) throws Exception {
        String[] a = Bench.enc.split(":");
        if (a[0].equals("pngfast")) return FastPng.encode(b, Integer.parseInt(a[1]), Integer.parseInt(a[2]), Integer.parseInt(a[3]));
        boolean jpeg = a[0].equals("jpeg");
        if (!b.compress(jpeg ? Bitmap.CompressFormat.JPEG : shipped, jpeg ? Integer.parseInt(a[1]) : format.equals("png") ? 100 : 82, out))
            throw new IllegalStateException("screenshot encoding failed");
        return out.toByteArray();
    }

    JSONObject logs(JSONObject params) throws JSONException {
        String failure = logSource.failure();
        if (failure != null) throw new IllegalStateException("app_logs unavailable: " + failure);
        String tagFilter = stringParam(params, "tagFilter", null);
        long since = longParam(params, "sinceMs", 0);
        if (since < 0) throw new IllegalArgumentException("sinceMs must be nonnegative");
        JSONArray lines = new JSONArray();
        long logsBegan = Bench.now();
        try { synchronized (logLock) {
            if (Bench.on(8)) for (String line : logRing) {
                if (since > 0 && LogLine.timestampMs(line) < since) continue;
                if (tagFilter != null && !FastLogLine.matchesTag(line, tagFilter)) continue;
                lines.put(line);
            } else for (String line : logRing) {
                if (tagFilter != null && !LogLine.matchesTag(line, tagFilter)) continue;
                if (since > 0 && LogLine.timestampMs(line) < since) continue;
                lines.put(line);
            }
            return new JSONObject().put("lines", lines).put("truncated", logTruncated);
        } } finally { Bench.add("filter", logsBegan); }
    }

    private Snapshot capture(boolean includeInvisible) throws JSONException {
        return capture(includeInvisible, null, false);
    }

    private Snapshot captureScoped(String expectedPackage, boolean includeInvisible, Long maxBytes,
                                   boolean keyed) throws JSONException {
        invalidateExploration();
        releaseCurrent();
        int id = nextSnapshotId++;
        Snapshot snap = new Snapshot(id);
        automation.clearCache();
        AccessibilityNodeInfo root = automation.getRootInActiveWindow();
        if (root == null) throw new NoActiveWindowException();
        try {
            ActionScope.Foreground foreground = foregroundRoot(root);
            ActionScope.requireForeground(expectedPackage, foreground);
            snap.windowId = foreground.windowId;
            long w0 = Bench.now();
            endRootPrefetch(root);
            walk(root, 0, snap, includeInvisible, 0, "0", expectedPackage, foreground.windowId);
            Bench.add("walk", w0);
            snap.json = toJson(snap, maxBytes, keyed);
            remember(snap, includeInvisible);
            current = snap;
            return snap;
        } catch (JSONException | RuntimeException error) {
            discard(snap);
            throw error;
        } finally {
            root.recycle();
        }
    }

    synchronized void benchClear() { automation.clearCache(); }

    /** Set after a batched read timed out: the rest of this walk reads node by node. */
    private boolean batchOff;

    /** Bench.strategy: 0 as shipped, 1 depth first, 2 depth first uninterruptible, 3 hybrid uninterruptible,
     *  4 breadth first uninterruptible, 5 as 2 plus siblings for a first child, 6 as 2 after the root's own prefetch has ended. */
    private AccessibilityNodeInfo childOf(AccessibilityNodeInfo node, int i) {
        int depth = AccessibilityNodeInfo.FLAG_PREFETCH_DESCENDANTS_DEPTH_FIRST, flags;
        if (Bench.strategy == 0 || batchOff) return node.getChild(i);
        if (Bench.strategy == 1) return node.getChild(i, depth);
        switch (Bench.strategy) {
            case 3: flags = AccessibilityNodeInfo.FLAG_PREFETCH_DESCENDANTS_HYBRID; break;
            case 4: flags = AccessibilityNodeInfo.FLAG_PREFETCH_DESCENDANTS_BREADTH_FIRST; break;
            case 5: flags = depth | (i == 0 && node.getChildCount() > 1 ? AccessibilityNodeInfo.FLAG_PREFETCH_SIBLINGS : 0); break;
            default: flags = depth;
        }
        long began = SystemClock.elapsedRealtime();
        AccessibilityNodeInfo child = null;
        // An earlier interruptible prefetch can answer this request through the single-node callback. The batch is
        // then null (user builds) or the platform's own check throws (debuggable builds). Neither means "no child".
        try { child = node.getChild(i, flags | AccessibilityNodeInfo.FLAG_PREFETCH_UNINTERRUPTIBLE); }
        catch (NullPointerException lost) { Bench.addNanos("batch lost, threw", 1000000L); }
        if (child != null) return child;
        Bench.addNanos("batch read again", 1000000L);
        if (SystemClock.elapsedRealtime() - began > 1000) { batchOff = true; Bench.addNanos("batch timeouts", 1000000L); }
        return node.getChild(i, 0);
    }

    /** A read of the root without prefetch returns only after the app has ended the prefetch that came with the root. */
    private void endRootPrefetch(AccessibilityNodeInfo root) {
        batchOff = false;
        if (Bench.strategy == 6) { long b = Bench.now(); root.refresh(); Bench.add("root refresh", b); }
    }

    /** Everything the walk keeps for each node, hidden nodes included, for comparing two ways of reading. */
    synchronized JSONObject benchDump(boolean clear) throws JSONException {
        if (clear) automation.clearCache();
        Snapshot snap = capture(true);
        JSONArray out = new JSONArray();
        for (Record r : snap.records)
            out.put(r.path + "|" + r.parentId + "|" + r.windowId + "|" + r.rect.toShortString() + "|" + r.role + "|" + r.packageName + "|" + r.testId + "|" + r.text + "|" + r.hint + "|"
                    + r.contentDescription + "|" + r.enabled + r.focused + r.clickable + r.editable + r.password + r.checkable + r.checked + r.selected + r.scrollable + r.longClickable
                    + r.node.isVisibleToUser() + r.node.getChildCount());
        return new JSONObject().put("visited", snap.visited).put("truncated", snap.truncated).put("nodes", out);
    }

    private Snapshot capture(boolean includeInvisible, Long maxBytes, boolean keyed) throws JSONException {
        invalidateExploration();
        long b0 = Bench.now();
        releaseCurrent();
        Bench.add("release", b0); b0 = Bench.now();
        int id = nextSnapshotId++;
        Snapshot snap = new Snapshot(id);
        AccessibilityNodeInfo root = automation.getRootInActiveWindow();
        if (root == null) throw new NoActiveWindowException();
        Bench.add("root", b0); b0 = Bench.now();
        endRootPrefetch(root);
        walk(root, 0, snap, includeInvisible, 0, "0", null, -1);
        root.recycle();
        Bench.add("walk", b0); Bench.addNanos("walk.getChild", snap.childNanos); Bench.addNanos("walk.getChild over 0.2 ms", snap.slowNanos); Bench.addNanos("count over 0.2 ms", snap.slowCount * 1000000L); Bench.addNanos("visited", snap.visited * 1000000L); b0 = Bench.now();
        snap.json = toJson(snap, maxBytes, keyed);
        Bench.add("toJson", b0); b0 = Bench.now();
        remember(snap, includeInvisible);
        Bench.add("remember", b0);
        current = snap;
        return snap;
    }

    private void walk(AccessibilityNodeInfo node, int depth, Snapshot snap, boolean includeInvisible,
                      int parentId, String path, String scopedPackage, int scopedWindowId) throws JSONException {
        if (depth > MAX_DEPTH || snap.visited >= MAX_NODES) { snap.truncated = true; return; }
        snap.visited++;
        boolean visible = node.isVisibleToUser();
        CharSequence raw = node.getText();
        boolean password = node.isPassword();
        String viewId = node.getViewIdResourceName();
        boolean composeTestTag = false;
        if ((viewId == null || viewId.isEmpty()) && node.getExtras() != null) {
            Bundle extras = node.getExtras();
            CharSequence tag = extras.getCharSequence("androidx.compose.ui.semantics.testTag");
            if (tag != null) { viewId = tag.toString(); composeTestTag = true; }
        }
        CharSequence description = node.getContentDescription();
        String contentDescription = description == null || password ? "" : description.toString();
        String text = NodeText.displayText(raw, password, node.isShowingHintText(), contentDescription);
        CharSequence rawHint = node.getHintText();
        String hint = rawHint == null || password ? "" : rawHint.toString();
        boolean enabled = node.isEnabled(), clickable = node.isClickable();
        boolean editable = node.isEditable();
        boolean meaningful = !text.isEmpty() || !contentDescription.isEmpty() || viewId != null || clickable || node.isLongClickable() || editable || node.isCheckable() || node.isScrollable();
        int semanticParent = parentId;
        if (meaningful && (includeInvisible || visible)) {
            int nodeId = snap.records.size() + 1;
            Rect rect = new Rect(); node.getBoundsInScreen(rect);
            CharSequence rawPackage = node.getPackageName();
            String packageName = rawPackage == null ? null : rawPackage.toString();
            if (scopedPackage != null
                    && (!scopedPackage.equals(packageName) || node.getWindowId() != scopedWindowId))
                throw new IllegalStateException("foreground scope changed");
            AccessibilityNodeInfo retained = Bench.on(2) ? node : AccessibilityNodeInfo.obtain(node);
            Record record = new Record(nodeId, viewId, composeTestTag, text, role(node, editable), packageName, rect, enabled, node.isFocused(), clickable,
                    editable, password, node.isCheckable(), node.isChecked(), node.isSelected(), node.isScrollable(), node.isLongClickable(),
                    hint, contentDescription, retained, parentId, node.getWindowId(), path);
            snap.records.add(record);
            semanticParent = nodeId;
        }
        for (int i = 0; i < node.getChildCount(); i++) {
            long childBegan = Bench.now();
            AccessibilityNodeInfo child = childOf(node, i);
            childBegan = Bench.now() - childBegan;
            snap.childNanos += childBegan;
            if (childBegan > 200000) { snap.slowNanos += childBegan; snap.slowCount++; }
            if (child != null) {
                try {
                    walk(child, depth + 1, snap, includeInvisible, semanticParent, path + "/" + i,
                            scopedPackage, scopedWindowId);
                } finally { child.recycle(); }
            }
            if (snap.visited >= MAX_NODES) { snap.truncated = true; break; }
        }
    }

    private ActionScope.Foreground foreground() {
        automation.clearCache();
        AccessibilityNodeInfo root = automation.getRootInActiveWindow();
        if (root == null) throw new NoActiveWindowException();
        try { return foregroundRoot(root); }
        finally { root.recycle(); }
    }

    private ActionScope.Foreground foregroundRoot(AccessibilityNodeInfo root) {
        CharSequence rawPackage = root.getPackageName();
        String packageName = rawPackage == null ? null : rawPackage.toString();
        WindowSnapshot window = findWindow(root.getWindowId());
        if (packageName == null || packageName.isEmpty() || window == null || (!window.active && !window.focused))
            throw new IllegalStateException("foreground package unavailable");
        return new ActionScope.Foreground(packageName, root.getWindowId());
    }

    private ActionScope.Foreground foregroundForExpected(String expectedPackage) {
        ActionScope.Foreground actual = foreground();
        ActionScope.requireForeground(expectedPackage, actual);
        return actual;
    }

    private void ensureScopedRecord(String expectedPackage, Record record) {
        ActionScope.Foreground foreground = foregroundForExpected(expectedPackage);
        // Geometry stabilization refreshes the node. Check the refreshed identity too.
        CharSequence actual = record.node.getPackageName();
        ActionScope.requireTarget(foreground, expectedPackage,
                actual == null ? null : actual.toString(), record.node.getWindowId());
        if (record.windowId != foreground.windowId)
            throw new IllegalStateException("target window changed before dispatch");
    }

    private void discard(Snapshot snap) {
        for (Record record : snap.records) record.node.recycle();
        snap.records.clear();
    }

    private JSONObject toJson(Snapshot snap, Long maxBytes, boolean keyed) throws JSONException {
        JSONArray nodes = new JSONArray();
        Map<String, Integer> occurrences = new HashMap<>();
        SnapshotBudget budget = maxBytes == null ? null : new SnapshotBudget(Math.toIntExact(maxBytes));
        for (Record record : snap.records) {
            JSONObject item = new JSONObject().put("id", record.id).put("role", record.role).put("text", record.text)
                    .put("rect", new JSONArray().put(record.rect.left).put(record.rect.top).put(record.rect.right).put(record.rect.bottom))
                    .put("enabled", record.enabled).put("focused", record.focused).put("clickable", record.clickable)
                    .put("checkable", record.checkable).put("checked", record.checked).put("selected", record.selected)
                    .put("scrollable", record.scrollable).put("password", record.password).put("longClickable", record.longClickable);
            if (record.testId != null && !record.testId.isEmpty()) item.put("testId", record.testId);
            if (!record.hint.isEmpty()) item.put("hint", record.hint);
            if (!record.contentDescription.isEmpty()) item.put("contentDescription", record.contentDescription);
            if (keyed) item.put("key", semanticKey(record, occurrences));
            if (budget != null && !budget.accept(item.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8).length)) {
                snap.truncated = true;
                break;
            }
            nodes.put(item);
        }
        JSONObject result = snapshotJson(snap, nodes, budget);
        if (budget != null && Bench.on(4)) {
            // Node bytes are already known. Only the envelope changes between passes.
            int nodeBytes = budget.usedBytes();
            JSONArray none = new JSONArray();
            while (true) {
                long bs = Bench.now();
                int encodedBytes = snapshotJson(snap, none, budget).toString().getBytes(java.nio.charset.StandardCharsets.UTF_8).length
                        + nodeBytes + Math.max(0, nodes.length() - 1);
                Bench.add("trimPass", bs);
                if (budget.responseFits(encodedBytes)) {
                    int finalBytes = snapshotJson(snap, none, budget).toString().getBytes(java.nio.charset.StandardCharsets.UTF_8).length
                            + nodeBytes + Math.max(0, nodes.length() - 1);
                    if (budget.responseFits(finalBytes) && finalBytes == encodedBytes) {
                        result = snapshotJson(snap, nodes, budget);
                        break;
                    }
                    continue;
                }
                if (!budget.removeLastNode())
                    throw new IllegalStateException("snapshot response envelope exceeds maxBytes");
                nodeBytes = budget.usedBytes();
                nodes.remove(nodes.length() - 1);
                snap.truncated = true;
            }
            snap.budgetLimited = budget.truncated();
        } else if (budget != null) {
            while (true) {
                long bs = Bench.now();
                int encodedBytes = result.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8).length;
                Bench.add("trimPass", bs);
                if (budget.responseFits(encodedBytes)) {
                    JSONObject finalResult = snapshotJson(snap, nodes, budget);
                    int finalBytes = finalResult.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8).length;
                    if (budget.responseFits(finalBytes) && finalBytes == encodedBytes) {
                        result = snapshotJson(snap, nodes, budget);
                        break;
                    }
                    result = finalResult;
                    continue;
                }
                if (!budget.removeLastNode())
                    throw new IllegalStateException("snapshot response envelope exceeds maxBytes");
                nodes.remove(nodes.length() - 1);
                snap.truncated = true;
                result = snapshotJson(snap, nodes, budget);
            }
            snap.budgetLimited = budget.truncated();
        }
        return result;
    }

    private JSONObject snapshotJson(Snapshot snap, JSONArray nodes, SnapshotBudget budget) throws JSONException {
        JSONObject result = new JSONObject().put("snapshotId", snap.id).put("nodes", nodes).put("truncated", snap.truncated);
        if (budget != null) {
            result.put("budget", new JSONObject().put("requestedBytes", budget.requestedBytes())
                    .put("usedBytes", budget.usedBytes()).put("truncated", budget.truncated())
                    .put("reason", budget.reason()).put("recovery", "raise_maxBytes_or_request_a_smaller_scope"));
        }
        return result;
    }

    private Record findExploreRecord(Snapshot snapshot, String testId, String expectedPackage) {
        Record match = null;
        for (Record record : snapshot.records) {
            if (!testId.equals(record.testId)) continue;
            if (!isExploreSafeId(record, expectedPackage)) continue;
            if (match != null) throw new IllegalStateException("exploration observation is ambiguous");
            match = record;
        }
        return match;
    }

    private boolean isExploreSafeId(Record record, String expectedPackage) {
        return ActionScope.validExploreSelector(record.testId, expectedPackage, record.composeTestTag);
    }

    private String exploreTestId(AccessibilityNodeInfo node, String expectedPackage, boolean composeTestTag) {
        String id = node.getViewIdResourceName();
        if (!composeTestTag)
            return id != null && ActionScope.validExploreSelector(id, expectedPackage, false) ? id : null;
        if (id != null && !id.isEmpty()) return null;
        Bundle extras = node.getExtras();
        CharSequence tag = extras == null ? null : extras.getCharSequence("androidx.compose.ui.semantics.testTag");
        String value = tag == null ? null : tag.toString();
        return ActionScope.validExploreSelector(value, expectedPackage, true) ? value : null;
    }

    private boolean exploreRecordStillMatches(Record record, String expectedPackage) {
        CharSequence rawPackage = record.node.getPackageName();
        if (rawPackage == null || !expectedPackage.equals(rawPackage.toString())
                || record.node.getWindowId() != record.windowId) return false;
        boolean password = record.node.isPassword();
        boolean editable = record.node.isEditable();
        if (password != record.password || editable != record.editable
                || record.node.isEnabled() != record.enabled || record.node.isClickable() != record.clickable
                || record.node.isCheckable() != record.checkable || record.node.isChecked() != record.checked
                || record.node.isSelected() != record.selected || record.node.isFocused() != record.focused
                || record.node.isScrollable() != record.scrollable || record.node.isLongClickable() != record.longClickable
                || !record.role.equals(role(record.node, editable)))
            return false;
        CharSequence description = record.node.getContentDescription();
        String freshDescription = description == null || password ? "" : description.toString();
        if (!record.contentDescription.equals(freshDescription)) return false;
        if (!record.text.equals(NodeText.displayText(record.node.getText(), password,
                record.node.isShowingHintText(), freshDescription))) return false;
        CharSequence hint = record.node.getHintText();
        String freshHint = hint == null || password ? "" : hint.toString();
        if (!record.hint.equals(freshHint)) return false;
        Rect bounds = new Rect();
        record.node.getBoundsInScreen(bounds);
        return record.rect.equals(bounds);
    }

    private byte[] explorationFingerprint(Snapshot snapshot) {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            fingerprintInt(digest, snapshot.windowId);
            for (Record record : snapshot.records) {
                fingerprintString(digest, record.testId);
                fingerprintString(digest, record.text);
                fingerprintString(digest, record.role);
                fingerprintString(digest, record.packageName);
                fingerprintString(digest, record.hint);
                fingerprintString(digest, record.contentDescription);
                fingerprintString(digest, record.path);
                fingerprintBoolean(digest, record.composeTestTag);
                fingerprintBoolean(digest, record.enabled);
                fingerprintBoolean(digest, record.focused);
                fingerprintBoolean(digest, record.clickable);
                fingerprintBoolean(digest, record.editable);
                fingerprintBoolean(digest, record.password);
                fingerprintBoolean(digest, record.checkable);
                fingerprintBoolean(digest, record.checked);
                fingerprintBoolean(digest, record.selected);
                fingerprintBoolean(digest, record.scrollable);
                fingerprintBoolean(digest, record.longClickable);
                fingerprintInt(digest, record.rect.left);
                fingerprintInt(digest, record.rect.top);
                fingerprintInt(digest, record.rect.right);
                fingerprintInt(digest, record.rect.bottom);
                fingerprintInt(digest, record.parentId);
                fingerprintInt(digest, record.windowId);
            }
            return digest.digest();
        } catch (java.security.NoSuchAlgorithmException error) {
            throw new IllegalStateException("exploration fingerprint unavailable");
        }
    }

    private static void fingerprintString(MessageDigest digest, String value) {
        if (value == null) { fingerprintInt(digest, -1); return; }
        byte[] bytes = value.getBytes(StandardCharsets.UTF_8);
        fingerprintInt(digest, bytes.length);
        digest.update(bytes);
    }

    private static void fingerprintBoolean(MessageDigest digest, boolean value) {
        digest.update((byte) (value ? 1 : 0));
    }

    private static void fingerprintInt(MessageDigest digest, int value) {
        digest.update((byte) (value >>> 24));
        digest.update((byte) (value >>> 16));
        digest.update((byte) (value >>> 8));
        digest.update((byte) value);
    }

    private Record resolve(Snapshot snap, SelectorResolver.Target target) {
        Record record = selectRecord(snap, target);
        refreshRecord(record);
        return record;
    }

    private Record selectRecord(Snapshot snap, SelectorResolver.Target target) {
        if (snap == null) throw new SelectorResolver.SelectorException(SelectorResolver.Failure.STALE, "take a snapshot before using an ID selector");
        List<SelectorResolver.Node> nodes = new ArrayList<>();
        Map<Integer, Record> byId = new HashMap<>();
        List<SelectorScope.Node> scopedNodes = new ArrayList<>();
        for (Record record : snap.records) {
            nodes.add(new SelectorResolver.Node(record.id, record.testId, record.text, record.enabled));
            scopedNodes.add(new SelectorScope.Node(record.id, record.testId, record.text, record.role,
                    record.parentId, record.windowId));
            byId.put(record.id, record);
        }
        if (target.scope != null) {
            int selectedId = SelectorScope.resolve(scopedNodes, target, snap.records.isEmpty() ? -1 : snap.records.get(0).windowId);
            Record record = byId.get(selectedId);
            if (record == null || !record.enabled) throw new SelectorResolver.SelectorException(SelectorResolver.Failure.DISABLED, "target node is disabled");
            return record;
        }
        SelectorResolver.Node selected = SelectorResolver.resolve(nodes, target, snap.id);
        return byId.get(selected.id);
    }

    private Rect refreshRecord(Record record) {
        if (!record.node.refresh()) throw preInputInvalidation("stale target accessibility node was invalidated");
        if (!record.node.isVisibleToUser()) throw preInputInvalidation("stale target is no longer visible");
        if (!record.node.isEnabled()) throw new SelectorResolver.SelectorException(SelectorResolver.Failure.DISABLED, "target node is disabled");
        boolean freshPassword = record.node.isPassword();
        boolean showingHint = record.node.isShowingHintText();
        String freshText = NodeText.snapshotText(record.node.getText(), freshPassword, showingHint);
        String freshId = record.node.getViewIdResourceName();
        if (freshId == null || freshId.isEmpty()) {
            Bundle extras = record.node.getExtras();
            CharSequence tag = extras == null ? null : extras.getCharSequence("androidx.compose.ui.semantics.testTag");
            if (tag != null) freshId = tag.toString();
        }
        CharSequence currentDescription = record.node.getContentDescription();
        if (freshText.isEmpty() && !freshPassword && !showingHint && currentDescription != null) freshText = currentDescription.toString();
        SemanticIdentity captured = new SemanticIdentity(record.testId, record.text, record.role, record.password);
        SemanticIdentity fresh = new SemanticIdentity(freshId, freshText, role(record.node, record.node.isEditable()), freshPassword);
        if (!captured.matches(fresh)) throw new SelectorResolver.SelectorException(SelectorResolver.Failure.STALE, "stale target identity changed since the snapshot");
        record.node.getBoundsInScreen(record.rect);
        if (record.rect.isEmpty()) throw preInputInvalidation("target has no actionable bounds");
        return record.rect;
    }

    private SelectorResolver.Target parseTarget(JSONObject json) {
        return SelectorResolver.parseTarget(json);
    }

    private PointerCoordinates preparePointerInput(Record record, SelectorResolver.Target target, long deadline) throws JSONException {
        SemanticIdentity originalIdentity = identity(record);
        String originalPackage = record.packageName;
        int reacquisitions = 0;
        // Keep the first refreshed window pinned across the entire preparation,
        // including any permitted same-identity node reacquisition.
        TargetWindowWaitPolicy windowWait = new TargetWindowWaitPolicy(deadline);
        while (true) {
            try {
                Rect bounds = stabilizeBounds(record, deadline, windowWait);
                if (!SemanticPreInputRecovery.beforeDeadline(SystemClock.elapsedRealtime(), deadline))
                    throw new IllegalStateException("target preparation exceeded its two-second deadline before input");
                return new PointerCoordinates(bounds.centerX(), bounds.centerY());
            } catch (SelectorResolver.SelectorException invalidated) {
                if (!invalidated.preInputInvalidation) throw invalidated;
                long now = SystemClock.elapsedRealtime();
                if (!SemanticPreInputRecovery.canBeginReacquisition(target, reacquisitions, now, deadline)) throw invalidated;
                reacquisitions++;
                Snapshot fresh = capturePointerSnapshot(deadline);
                // Resolver failures (missing, ambiguous, disabled) are final. Never use the old record.
                record = selectRecord(fresh, target);
                if (SystemClock.elapsedRealtime() >= deadline ||
                        !SemanticPreInputRecovery.sameIdentityAndPackage(originalIdentity, originalPackage,
                                identity(record), record.packageName))
                    throw new SelectorResolver.SelectorException(SelectorResolver.Failure.STALE,
                            "stale target semantic identity or package changed before input");
            }
        }
    }

    private Snapshot capturePointerSnapshot(long deadline) throws JSONException {
        while (SemanticPreInputRecovery.beforeDeadline(SystemClock.elapsedRealtime(), deadline)) {
            try {
                return capture(false);
            } catch (NoActiveWindowException unavailable) {
                long remaining = deadline - SystemClock.elapsedRealtime();
                if (remaining <= 0) throw unavailable;
                SystemClock.sleep(Math.min(16, remaining));
            }
        }
        throw new IllegalStateException("target preparation exceeded its two-second deadline before input");
    }

    private SemanticIdentity identity(Record record) {
        return new SemanticIdentity(record.testId, record.text, record.role, record.password);
    }

    private SelectorResolver.SelectorException preInputInvalidation(String message) {
        return new SelectorResolver.SelectorException(SelectorResolver.Failure.STALE, message, true);
    }

    private MutationResult edit(Record record, boolean append, String value, DispatchProgress progress,
                                String scopedPackage) throws Exception {
        if (!record.editable) throw new IllegalArgumentException("target is not editable");
        if (append && value == null) throw new IllegalArgumentException("type requires text");
        if (NodeText.isNoop(record.node.getText(), append, value, record.password, record.node.isShowingHintText()))
            return new MutationResult(DispatchOutcome.NOT_ATTEMPTED, true, false);
        String newText = value == null ? "" : value;
        if (append) {
            String existing = NodeText.appendBase(record.node.getText(), record.password, record.node.isShowingHintText());
            newText = existing + newText;
        }
        Bundle args = new Bundle(); args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, newText);
        if (scopedPackage != null) ensureScopedRecord(scopedPackage, record);
        if (progress.attempt(() -> DispatchOutcome.fromInjection(
                record.node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args))) == DispatchOutcome.REJECTED)
            return new MutationResult(DispatchOutcome.REJECTED, false, true);
        return new MutationResult(DispatchOutcome.ACCEPTED, awaitExpectedText(record, newText), true);
    }

    private DispatchOutcome swipe(String direction, DispatchProgress progress) {
        Record scrollable = null;
        if (current != null) for (Record record : current.records) {
            if (record.node.isScrollable()) { scrollable = record; break; }
        }
        if (scrollable == null) throw new IllegalStateException("no stable scrollable target is available");
        Rect bounds = stabilizeBounds(scrollable);
        if (bounds.isEmpty()) throw new IllegalStateException("scrollable target has no actionable bounds");
        return progress.attempt(() -> injectSwipe(direction, bounds));
    }

    private DispatchOutcome injectSwipe(String direction, Rect bounds) {
        float cx = bounds.centerX(), cy = bounds.centerY(), fromX = cx, fromY = cy, toX = cx, toY = cy;
        switch (direction) {
            case "down": fromY = bounds.top + bounds.height() * .8f; toY = bounds.top + bounds.height() * .2f; break;
            case "up": fromY = bounds.top + bounds.height() * .2f; toY = bounds.top + bounds.height() * .8f; break;
            case "left": fromX = bounds.left + bounds.width() * .8f; toX = bounds.left + bounds.width() * .2f; break;
            case "right": fromX = bounds.left + bounds.width() * .2f; toX = bounds.left + bounds.width() * .8f; break;
        }
        long downTime = SystemClock.uptimeMillis();
        DispatchOutcome outcome = injectMotion(downTime, downTime, MotionEvent.ACTION_DOWN, fromX, fromY);
        for (int i = 1; i <= 12; i++) {
            float fraction = i / 12f;
            long eventTime = downTime + i * 25L;
            outcome = DispatchOutcome.combine(outcome, injectMotion(downTime, eventTime, MotionEvent.ACTION_MOVE, fromX + (toX - fromX) * fraction, fromY + (toY - fromY) * fraction));
            SystemClock.sleep(25);
        }
        return DispatchOutcome.combine(outcome, injectMotion(downTime, SystemClock.uptimeMillis(), MotionEvent.ACTION_UP, toX, toY));
    }

    private DispatchOutcome injectTap(float x, float y, long durationMs) {
        long downTime = SystemClock.uptimeMillis();
        DispatchOutcome outcome = injectMotion(downTime, downTime, MotionEvent.ACTION_DOWN, x, y);
        SystemClock.sleep(durationMs);
        return DispatchOutcome.combine(outcome, injectMotion(downTime, SystemClock.uptimeMillis(), MotionEvent.ACTION_UP, x, y));
    }
    private DispatchOutcome injectMotion(long downTime, long eventTime, int action, float x, float y) {
        MotionEvent event = MotionEvent.obtain(downTime, eventTime, action, x, y, 0);
        try {
            event.setSource(InputDevice.SOURCE_TOUCHSCREEN);
            boolean accepted = automation.injectInputEvent(event, true);
            return DispatchOutcome.fromInjection(accepted);
        } finally {
            event.recycle();
        }
    }

    private boolean settle() {
        return awaitQuietWindow(SystemClock.elapsedRealtime());
    }

    private Rect stabilizeBounds(Record record) {
        return stabilizeBounds(record, SystemClock.elapsedRealtime() + 2000);
    }

    private Rect stabilizeBounds(Record record, long deadline) {
        return stabilizeBounds(record, deadline, new TargetWindowWaitPolicy(deadline));
    }

    private Rect stabilizeBounds(Record record, long deadline, TargetWindowWaitPolicy windowWait) {
        long started = SystemClock.elapsedRealtime();
        StableTargetObservation stability = new StableTargetObservation(
                Math.max(0, deadline - started), lastReadyWindowId, lastReadyWindowGeneration,
                lastReadyWindowBounds);
        while (SystemClock.elapsedRealtime() < deadline) {
            long generationBefore = windowEventGeneration.get();
            automation.clearCache();
            Rect nodeScreen = refreshRecord(record);
            int targetWindowId = windowWait.validateRefreshedWindowId(record.node.getWindowId());
            Rect nodeWindowRect = new Rect();
            record.node.getBoundsInWindow(nodeWindowRect);
            WindowSnapshot window = findWindow(targetWindowId);
            long generationAfter = windowEventGeneration.get();
            long now = SystemClock.elapsedRealtime();
            TargetWindowWaitPolicy.Decision windowDecision = windowWait.observe(
                    window == null ? null : window.id, now);
            if (windowDecision == TargetWindowWaitPolicy.Decision.WAIT) {
                stability.resetAfterMissingWindow();
                SystemClock.sleep(Math.min(16, Math.max(1, deadline - now)));
                continue;
            }
            if (windowDecision == TargetWindowWaitPolicy.Decision.EXPIRED)
                throw new IllegalStateException("target accessibility window did not become available within 2 seconds");
            StableTargetObservation.Decision decision = stability.observe(window.id, generationBefore, generationAfter,
                    geometry(nodeScreen), geometry(nodeWindowRect), window.bounds,
                    window.active, window.focused, now - started);
            if (decision == StableTargetObservation.Decision.REJECT)
                throw new SelectorResolver.SelectorException(SelectorResolver.Failure.STALE,
                        "target accessibility window changed while stabilizing geometry");
            if (decision == StableTargetObservation.Decision.EXPIRED) break;
            if (decision == StableTargetObservation.Decision.READY && windowEventGeneration.get() == generationAfter) {
                lastReadyWindowId = window.id;
                lastReadyWindowGeneration = generationAfter;
                lastReadyWindowBounds = window.bounds;
                return new Rect(nodeScreen);
            }
            SystemClock.sleep(16);
        }
        throw new IllegalStateException("target window geometry did not become stable and active/focused within 2 seconds");
    }

    private WindowSnapshot findWindow(int windowId) {
        List<android.view.accessibility.AccessibilityWindowInfo> windows = automation.getWindows();
        int[] firstWindowIds = new int[8];
        int totalWindows = 0;
        try {
            for (android.view.accessibility.AccessibilityWindowInfo window : windows) {
                int visibleWindowId = window.getId();
                if (totalWindows < firstWindowIds.length) firstWindowIds[totalWindows] = visibleWindowId;
                totalWindows++;
                if (visibleWindowId != windowId) continue;
                Rect bounds = new Rect();
                window.getBoundsInScreen(bounds);
                return new WindowSnapshot(window.getId(), geometry(bounds), window.isActive(), window.isFocused());
            }
            if (instrumentation instanceof AgentInstrumentation &&
                    ((AgentInstrumentation) instrumentation).traceWindowLookupMissEnabled()) {
                Log.w(TAG, WindowLookupMissDiagnostic.format(windowId, totalWindows, firstWindowIds));
            }
            return null;
        } finally {
            for (android.view.accessibility.AccessibilityWindowInfo window : windows) window.recycle();
        }
    }

    private WindowGeometryStability.Bounds geometry(Rect rect) {
        return new WindowGeometryStability.Bounds(rect.left, rect.top, rect.right, rect.bottom);
    }

    private boolean awaitQuietWindow(long actionCompletedAtMs) {
        return awaitQuietWindow(actionCompletedAtMs, actionCompletedAtMs + 2000);
    }

    private boolean awaitQuietWindow(long actionCompletedAtMs, long deadline) {
        while (true) {
            long now = SystemClock.elapsedRealtime();
            long remainingOverall = deadline - now;
            if (remainingOverall <= 0) return false;
            long lastEvent = lastAccessibilityEventAtMs.get();
            long remainingQuiet = QuietWindowPolicy.remainingMs(actionCompletedAtMs, lastEvent, now, 120);
            if (remainingQuiet == 0) return true;
            synchronized (accessibilityEventMonitor) {
                if (lastAccessibilityEventAtMs.get() != lastEvent) continue;
                try { accessibilityEventMonitor.wait(Math.min(remainingQuiet, remainingOverall)); }
                catch (InterruptedException e) { Thread.currentThread().interrupt(); return false; }
            }
        }
    }

    private boolean awaitNavigation(Runnable action, long[] deadlineHolder) {
        long deadline = SystemClock.elapsedRealtime() + 5000;
        deadlineHolder[0] = deadline;
        NavigationPostcondition.State before = null;
        while (SystemClock.elapsedRealtime() < deadline) {
            long b = SystemClock.elapsedRealtime();
            before = navigationState();
            Bench.nav("before", b);
            if (SystemClock.elapsedRealtime() >= deadline) return false;
            if (before != null && before.coherent && before.rootReady()) break;
            waitForNavigationSample(deadline);
        }
        if (before == null || !before.coherent || !before.rootReady() || SystemClock.elapsedRealtime() >= deadline)
            return false;

        // Invoke once. Accessibility events only wake the postcondition sampler.
        long d = SystemClock.elapsedRealtime();
        action.run();
        Bench.nav("dispatch", d);
        if (Bench.on(Bench.HOLD)) SystemClock.sleep(400);
        NavigationPostcondition postcondition = new NavigationPostcondition(before);
        NavigationPostcondition.State previous = null;
        long firstSeen = 0;
        while (SystemClock.elapsedRealtime() < deadline) {
            long began = SystemClock.elapsedRealtime(), events = accessibilityEventGeneration.get();
            NavigationPostcondition.State candidate = navigationState();
            long now = SystemClock.elapsedRealtime();
            boolean done = postcondition.observe(candidate, now, deadline);
            String kind = candidate == null ? "null" : !candidate.coherent ? "moving" : !candidate.rootReady() ? "unready"
                    : !postcondition.tracking() ? "same" : done ? "accepted" : candidate.sameAs(previous) ? "stable" : "new";
            Bench.nav(kind, began);
            if (done) return true;
            if (now >= deadline) return false;
            if (kind.equals("new")) firstSeen = now;
            previous = postcondition.tracking() ? candidate : null;
            if (Bench.on(Bench.ENDS) && previous != null) {
                // Prototype only: trust events between the first and the last full read.
                while (accessibilityEventGeneration.get() == events && SystemClock.elapsedRealtime() < Math.min(deadline, firstSeen + 500)) SystemClock.sleep(5);
                continue;
            }
            if (Bench.on(Bench.PACE)) {
                long rest = Math.min(Math.min(now - began, 250) - 50, deadline - SystemClock.elapsedRealtime());
                if (rest > 0) SystemClock.sleep(rest);
            }
            waitForNavigationSample(deadline);
        }
        return false;
    }

    /** Window events seen when the running walk began, or -1 to never stop early. */
    private long walkGeneration = -1;

    private static NavigationPostcondition.State rejected(int windowId, long generation) {
        return new NavigationPostcondition.State(windowId, null, null, List.of(), false, false, generation, false);
    }

    private NavigationPostcondition.State navigationState() {
        long generationBefore = windowEventGeneration.get();
        automation.clearCache();
        AccessibilityNodeInfo root = automation.getRootInActiveWindow();
        if (root == null) return null;
        int rootWindowId = root.getWindowId();
        CharSequence rawPackage = root.getPackageName();
        String packageName = rawPackage == null ? null : rawPackage.toString();
        long f0 = Bench.now();
        endRootPrefetch(root);
        if (Bench.on(Bench.PRE)) {
            // Windows are cached until the next event, so drop them again before the check after the walk.
            WindowSnapshot window = findWindow(rootWindowId);
            if (window == null || (!window.active && !window.focused) || windowEventGeneration.get() != generationBefore) {
                root.recycle();
                return rejected(rootWindowId, generationBefore);
            }
        }
        walkGeneration = Bench.on(Bench.ABORT) ? generationBefore : -1;
        String fingerprint = semanticFingerprint(root);
        if (Bench.on(Bench.ABORT) && windowEventGeneration.get() != generationBefore) {
            root.recycle();
            return rejected(rootWindowId, generationBefore);
        }
        if (Bench.on(Bench.PRE)) automation.clearCache();
        Bench.add("navigation walk", f0);
        root.recycle();

        List<NavigationPostcondition.Window> windows = new ArrayList<>();
        boolean rootActive = false, rootFocused = false;
        List<android.view.accessibility.AccessibilityWindowInfo> infos = automation.getWindows();
        try {
            for (android.view.accessibility.AccessibilityWindowInfo info : infos) {
                int type = info.getType();
                if (type != android.view.accessibility.AccessibilityWindowInfo.TYPE_APPLICATION &&
                        type != android.view.accessibility.AccessibilityWindowInfo.TYPE_INPUT_METHOD) continue;
                Rect bounds = new Rect();
                info.getBoundsInScreen(bounds);
                int policyType = type == android.view.accessibility.AccessibilityWindowInfo.TYPE_APPLICATION ?
                        NavigationPostcondition.APPLICATION : NavigationPostcondition.INPUT_METHOD;
                windows.add(new NavigationPostcondition.Window(info.getId(), policyType, info.isActive(), info.isFocused(),
                        new NavigationPostcondition.Bounds(bounds.left, bounds.top, bounds.right, bounds.bottom)));
                if (info.getId() == rootWindowId) {
                    rootActive = info.isActive();
                    rootFocused = info.isFocused();
                }
            }
        } finally {
            for (android.view.accessibility.AccessibilityWindowInfo info : infos) info.recycle();
        }
        Collections.sort(windows, Comparator.comparingInt(window -> window.id));
        long generationAfter = windowEventGeneration.get();
        return new NavigationPostcondition.State(rootWindowId, packageName, fingerprint, windows,
                rootActive, rootFocused, generationAfter, generationBefore == generationAfter);
    }

    private String semanticFingerprint(AccessibilityNodeInfo root) {
        StringBuilder fingerprint = new StringBuilder();
        int[] visited = {0};
        appendSemanticFingerprint(root, fingerprint, visited, 0);
        return fingerprint.toString();
    }

    private void appendSemanticFingerprint(AccessibilityNodeInfo node, StringBuilder out, int[] visited, int depth) {
        if (node == null || depth > MAX_DEPTH || visited[0] >= MAX_NODES) return;
        if (walkGeneration >= 0 && windowEventGeneration.get() != walkGeneration) return;
        visited[0]++;
        if (node.isVisibleToUser()) {
            boolean password = node.isPassword();
            String text = NodeText.snapshotText(node.getText(), password, node.isShowingHintText());
            CharSequence description = node.getContentDescription();
            if (text.isEmpty() && !password && description != null) text = description.toString();
            String safeDescription = description == null || password ? "" : description.toString();
            CharSequence rawHint = node.getHintText();
            String safeHint = rawHint == null || password ? "" : rawHint.toString();
            CharSequence rawId = node.getViewIdResourceName();
            String id = rawId == null ? "" : rawId.toString();
            if (id.isEmpty()) {
                Bundle extras = node.getExtras();
                CharSequence tag = extras == null ? null : extras.getCharSequence("androidx.compose.ui.semantics.testTag");
                if (tag != null) id = tag.toString();
            }
            appendFingerprintField(out, id);
            appendFingerprintField(out, role(node, node.isEditable()));
            appendFingerprintField(out, text);
            appendFingerprintField(out, safeDescription);
            appendFingerprintField(out, safeHint);
            out.append(node.isEnabled() ? '1' : '0').append(node.isFocused() ? '1' : '0')
                    .append(node.isCheckable() ? '1' : '0').append(node.isChecked() ? '1' : '0')
                    .append(node.isSelected() ? '1' : '0').append(node.isClickable() ? '1' : '0')
                    .append(node.isLongClickable() ? '1' : '0').append(node.isEditable() ? '1' : '0')
                    .append(node.isScrollable() ? '1' : '0').append(password ? '1' : '0').append(';');
        }
        for (int i = 0; i < node.getChildCount() && visited[0] < MAX_NODES; i++) {
            AccessibilityNodeInfo child = childOf(node, i);
            if (child != null) {
                try { appendSemanticFingerprint(child, out, visited, depth + 1); }
                finally { child.recycle(); }
            }
        }
    }

    private void appendFingerprintField(StringBuilder out, String value) {
        String safe = value == null ? "" : value;
        out.append(safe.length()).append(':').append(safe).append('|');
    }

    private void waitForNavigationSample(long deadline) {
        long remaining = deadline - SystemClock.elapsedRealtime();
        if (remaining <= 0) return;
        long observedEvent = lastAccessibilityEventAtMs.get();
        synchronized (accessibilityEventMonitor) {
            if (lastAccessibilityEventAtMs.get() != observedEvent) return;
            try { accessibilityEventMonitor.wait(Math.min(50, remaining)); }
            catch (InterruptedException e) { Thread.currentThread().interrupt(); }
        }
    }

    private boolean awaitExpectedText(Record record, String expected) {
        long deadline = SystemClock.elapsedRealtime() + 2000;
        while (true) {
            automation.clearCache();
            boolean refreshed = record.node.refresh();
            if (refreshed && record.node.isVisibleToUser()) {
                CharSequence actual = record.node.getText();
                if (NodeText.matchesExpected(actual, expected, record.node.isPassword(), record.node.isShowingHintText()))
                    return true;
            } else if (!refreshed) {
                return false;
            }
            long remaining = deadline - SystemClock.elapsedRealtime();
            if (remaining <= 0) return false;
            long lastEvent = lastAccessibilityEventAtMs.get();
            synchronized (accessibilityEventMonitor) {
                if (lastAccessibilityEventAtMs.get() != lastEvent) continue;
                try { accessibilityEventMonitor.wait(Math.min(25, remaining)); }
                catch (InterruptedException e) { Thread.currentThread().interrupt(); return false; }
            }
        }
    }

    private PhaseTrace.Scope beginPhase(PhaseTrace trace, String name) {
        return trace == null ? () -> {} : trace.begin(name);
    }

    private ExpectationResult awaitExpectation(UiExpectation expectation, Snapshot initial) throws JSONException {
        long started = SystemClock.elapsedRealtime();
        long deadline = started + expectation.timeoutMs;
        Snapshot sample = initial;
        while (true) {
            UiWaitCondition.Result match = UiWaitCondition.matches(waitSnapshot(sample), "visible", expectation.target, null);
            rejectStaleWait(match);
            if (match.matched) {
                return new ExpectationResult(sample, new JSONObject().put("condition", "visible")
                        .put("matched", true).put("elapsedMs", Math.max(0, SystemClock.elapsedRealtime() - started)));
            }
            long now = SystemClock.elapsedRealtime();
            if (now >= deadline) break;
            long generation = accessibilityEventGeneration.get();
            synchronized (accessibilityEventMonitor) {
                if (accessibilityEventGeneration.get() != generation) continue;
                long remaining = deadline - SystemClock.elapsedRealtime();
                if (remaining > 0) {
                    try { accessibilityEventMonitor.wait(remaining); }
                    catch (InterruptedException e) { Thread.currentThread().interrupt(); break; }
                }
            }
            if (SystemClock.elapsedRealtime() < deadline) sample = capture(false);
        }
        // Always take one final semantic sample after the deadline. The event is
        // only a wake-up; it never proves the postcondition by itself.
        Snapshot finalSample = expectation.target.id != null ? sample : capture(false);
        UiWaitCondition.Result finalResult = UiWaitCondition.matches(waitSnapshot(finalSample), "visible", expectation.target, null);
        rejectStaleWait(finalResult);
        if (finalResult.matched) {
            return new ExpectationResult(finalSample, new JSONObject().put("condition", "visible")
                    .put("matched", true).put("elapsedMs", Math.max(0, SystemClock.elapsedRealtime() - started)));
        }
        return new ExpectationResult(finalSample, new JSONObject().put("condition", "visible")
                .put("matched", false).put("reason", "timeout").put("timeoutMs", expectation.timeoutMs));
    }

    private UiWaitCondition.Snapshot waitSnapshot(Snapshot snapshot) {
        List<UiWaitCondition.Node> nodes = new ArrayList<>();
        for (Record record : snapshot.records) {
            String selector = record.testId == null ? record.text : record.testId;
            nodes.add(new UiWaitCondition.Node(selector, record.testId, record.role, record.text, true,
                    record.focused, record.enabled, record.id, record.parentId, record.windowId));
        }
        int windowId = snapshot.records.isEmpty() ? -1 : snapshot.records.get(0).windowId;
        return new UiWaitCondition.Snapshot(nodes, snapshot.id, windowId);
    }

    synchronized JSONObject waitFor(JSONObject params) throws Exception {
        String condition = stringParam(params, "condition", "");
        SelectorResolver.Target target = parseTarget(params.optJSONObject("target"));
        String value = stringParam(params, "value", null);
        if ("value".equals(condition) && value == null) throw new IllegalArgumentException("value is required for the value condition");
        if (!"value".equals(condition) && params.has("value")) throw new IllegalArgumentException("value is only valid for the value condition");
        if (!List.of("visible", "disappeared", "focused", "value").contains(condition)) throw new IllegalArgumentException("unsupported wait condition");
        long timeoutMs = params.has("timeoutMs") ? longParam(params, "timeoutMs", -1) : UiWaitCondition.DEFAULT_TIMEOUT_MS;
        if (timeoutMs < 0 || timeoutMs > UiWaitCondition.MAX_TIMEOUT_MS) throw new IllegalArgumentException("timeoutMs must be between 0 and 5000");
        long started = SystemClock.elapsedRealtime();
        long deadline = started + timeoutMs;
        Snapshot sample = target.id != null && current != null && target.snapshotId != null
                && target.snapshotId == current.id ? current : capture(false);
        while (true) {
            UiWaitCondition.Result result = UiWaitCondition.matches(waitSnapshot(sample), condition, target, value);
            rejectStaleWait(result);
            if (result.matched) return new JSONObject().put("matched", true).put("reason", "matched")
                    .put("elapsedMs", Math.max(0, SystemClock.elapsedRealtime() - started)).put("snapshot", sample.json);
            if (SystemClock.elapsedRealtime() >= deadline) break;
            long generation = accessibilityEventGeneration.get();
            synchronized (accessibilityEventMonitor) {
                if (accessibilityEventGeneration.get() != generation) continue;
                long remaining = deadline - SystemClock.elapsedRealtime();
                if (remaining > 0) {
                    try { accessibilityEventMonitor.wait(remaining); }
                    catch (InterruptedException e) { Thread.currentThread().interrupt(); break; }
                }
            }
            if (SystemClock.elapsedRealtime() < deadline) sample = capture(false);
        }
        Snapshot finalSample = target.id != null ? sample : capture(false);
        UiWaitCondition.Result finalResult = UiWaitCondition.matches(waitSnapshot(finalSample), condition, target, value);
        rejectStaleWait(finalResult);
        if (finalResult.matched) return new JSONObject().put("matched", true).put("reason", "matched")
                .put("elapsedMs", Math.max(0, SystemClock.elapsedRealtime() - started)).put("snapshot", finalSample.json);
        return new JSONObject().put("matched", false).put("reason", "timeout")
                .put("elapsedMs", timeoutMs).put("snapshot", finalSample.json);
    }

    private void rejectStaleWait(UiWaitCondition.Result result) {
        if (result != null && "stale".equals(result.reason))
            throw new SelectorResolver.SelectorException(SelectorResolver.Failure.STALE,
                    "numeric target is bound to a different snapshot");
    }

    private static String semanticKey(Record record, Map<String, Integer> occurrences) {
        String base = record.testId == null || record.testId.isEmpty()
                ? "path:" + record.path + ":" + record.role
                : "testId:" + record.testId + ":" + record.role;
        return base + ":" + occurrences.merge(base, 1, Integer::sum);
    }

    private void remember(Snapshot snap, boolean includeInvisible) {
        Map<String, SemanticDiff.Node> nodes = new LinkedHashMap<>();
        Map<String, Integer> occurrences = new HashMap<>();
        for (Record record : snap.records) {
            String key = semanticKey(record, occurrences);
            nodes.put(key, new SemanticDiff.Node(record.role, record.text, record.enabled, record.focused, record.selected));
        }
        boolean duplicate = occurrences.size() != nodes.size();
        history.put(snap.id, new SnapshotState(nodes, snap.truncated, snap.budgetLimited, includeInvisible, duplicate));
    }

    private JSONObject withDiff(JSONObject full, Snapshot snap, long since, boolean includeInvisible) throws JSONException {
        SnapshotState base = since > Integer.MAX_VALUE ? null : history.get((int) since);
        SnapshotState currentState = history.get(snap.id);
        String reason = base == null ? "base_unavailable" :
                base.truncated || base.budgetLimited || snap.truncated || snap.budgetLimited ? "base_incomplete" :
                base.includeInvisible != includeInvisible ? "visibility_mode_changed" :
                base.duplicate || currentState == null || currentState.duplicate ? "duplicate_key" : null;
        if (reason != null) {
            full.put("diff", new JSONObject().put("mode", "full").put("baseSnapshotId", since)
                    .put("recovery", "full").put("reason", reason));
            return full;
        }
        SemanticDiff.Result diff = SemanticDiff.compute(base.nodes, currentState.nodes);
        JSONObject delta = diff.toJson().put("mode", "delta").put("baseSnapshotId", since).put("snapshotId", snap.id);
        full.remove("nodes");
        full.put("diff", delta);
        return full;
    }

    private void drawOverlay(Bitmap bitmap, Snapshot snap, JSONArray marks) throws JSONException { drawOverlay(bitmap, snap, marks, 0, 0); }

    private void drawOverlay(Bitmap bitmap, Snapshot snap, JSONArray marks, int left, int top) throws JSONException {
        Canvas canvas = new Canvas(bitmap);
        canvas.translate(-left, -top);
        Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG); paint.setColor(Color.MAGENTA); paint.setStyle(Paint.Style.STROKE); paint.setStrokeWidth(3);
        Paint label = new Paint(Paint.ANTI_ALIAS_FLAG); label.setColor(Color.WHITE); label.setTextSize(24); label.setTypeface(Typeface.DEFAULT_BOLD);
        Paint fill = new Paint(Paint.ANTI_ALIAS_FLAG); fill.setColor(0xCCAA00AA); fill.setStyle(Paint.Style.FILL);
        for (Record record : snap.records) {
            if (!record.clickable && !record.longClickable && !record.editable && !record.checkable) continue;
            canvas.drawRect(record.rect, paint);
            float x = Math.max(0, record.rect.left), y = Math.max(24, record.rect.top);
            canvas.drawRect(x, y - 24, x + 42, y + 4, fill); canvas.drawText(Integer.toString(record.id), x + 8, y - 4, label);
            marks.put(new JSONObject().put("id", record.id).put("rect", new JSONArray().put(record.rect.left).put(record.rect.top).put(record.rect.right).put(record.rect.bottom)));
        }
    }

    private void startLogReader() {
        try {
            long startWindowMs = System.currentTimeMillis();
            logPipe = automation.executeShellCommand(LogcatCommand.sinceEpochMillis(startWindowMs));
            if (logPipe == null) throw new IllegalStateException("logcat command returned no pipe");
            logSource.started();
            logThread = new Thread(() -> {
                try (BufferedReader reader = new BufferedReader(new InputStreamReader(new ParcelFileDescriptor.AutoCloseInputStream(logPipe)))) {
                    String line;
                    while ((line = reader.readLine()) != null) addLog(line);
                    logSource.ended();
                } catch (Exception e) { logSource.failed(e); }
            }, "ashnazg-logcat-reader");
            logThread.setDaemon(true); logThread.start();
        } catch (Exception e) { logSource.failed(e); }
    }
    private void addLog(String line) {
        String sanitized = LogSanitizer.redact(line, secretToken);
        synchronized (logLock) { if (logRing.size() == 2000) { logRing.removeFirst(); logTruncated = true; } logRing.addLast(sanitized); }
    }

    private String role(AccessibilityNodeInfo node, boolean editable) {
        if (editable) return "textbox";
        CharSequence name = node.getClassName();
        String cls = name == null ? "" : name.toString();
        if (node.isHeading()) return "heading";
        if (cls.endsWith("Button") || cls.endsWith("ImageButton")) return "button";
        if (cls.endsWith("CheckBox")) return "checkbox";
        if (cls.endsWith("RadioButton")) return "radio";
        if (cls.endsWith("Switch")) return "switch";
        if (cls.endsWith("TextView")) return "text";
        if (node.isScrollable()) return "scrollable";
        return "view";
    }

    synchronized void close() {
        logSource.close();
        try { if (logPipe != null) logPipe.close(); } catch (Exception ignored) { }
        if (logThread != null) logThread.interrupt();
        releaseCurrent();
    }

    private String stringParam(JSONObject object, String key, String fallback) {
        if (!object.has(key)) return fallback;
        Object value = object.opt(key);
        if (!(value instanceof String)) throw new IllegalArgumentException(key + " must be a string");
        return (String) value;
    }
    boolean booleanParam(JSONObject object, String key, boolean fallback) {
        if (!object.has(key)) return fallback;
        Object value = object.opt(key);
        if (!(value instanceof Boolean)) throw new IllegalArgumentException(key + " must be a boolean");
        return (Boolean) value;
    }
    private Integer integerParam(JSONObject object, String key) {
        long value = longParam(object, key, Long.MIN_VALUE);
        if (value < Integer.MIN_VALUE || value > Integer.MAX_VALUE) throw new IllegalArgumentException(key + " must fit a 32-bit integer");
        return (int) value;
    }
    private long longParam(JSONObject object, String key, long fallback) {
        if (!object.has(key)) return fallback;
        Object value = object.opt(key);
        if (!(value instanceof Number)) throw new IllegalArgumentException(key + " must be an integer");
        double number = ((Number) value).doubleValue();
        if (!Double.isFinite(number) || number != Math.rint(number) || number < Long.MIN_VALUE || number > Long.MAX_VALUE)
            throw new IllegalArgumentException(key + " must be an integer");
        return ((Number) value).longValue();
    }

    private void releaseCurrent() { if (current != null) { for (Record record : current.records) record.node.recycle(); current = null; } }
    private static final class Snapshot {
        final int id; final List<Record> records = new ArrayList<>(); int visited; int windowId = -1; boolean truncated; boolean budgetLimited; JSONObject json; long childNanos, slowNanos, slowCount;
        Snapshot(int id) { this.id = id; }
    }
    private static final class ExploreObservation {
        final String token, packageName;
        final byte[] fingerprint;

        ExploreObservation(String token, String packageName, byte[] fingerprint) {
            this.token = token;
            this.packageName = packageName;
            this.fingerprint = fingerprint;
        }
    }
    private static final class SnapshotState {
        final Map<String, SemanticDiff.Node> nodes;
        final boolean truncated, budgetLimited, includeInvisible, duplicate;
        SnapshotState(Map<String, SemanticDiff.Node> nodes, boolean truncated, boolean budgetLimited,
                      boolean includeInvisible, boolean duplicate) {
            this.nodes = Map.copyOf(nodes); this.truncated = truncated; this.budgetLimited = budgetLimited;
            this.includeInvisible = includeInvisible; this.duplicate = duplicate;
        }
    }
    private static final class ExpectationResult {
        final Snapshot snapshot; final JSONObject json;
        ExpectationResult(Snapshot snapshot, JSONObject json) { this.snapshot = snapshot; this.json = json; }
    }
    private static final class MutationResult {
        final DispatchOutcome outcome; final boolean observed, attempted;
        MutationResult(DispatchOutcome outcome, boolean observed, boolean attempted) {
            this.outcome = outcome; this.observed = observed; this.attempted = attempted;
        }
    }
    private static final class PointerCoordinates {
        final float x, y;
        PointerCoordinates(float x, float y) { this.x = x; this.y = y; }
    }
    private static final class NoActiveWindowException extends IllegalStateException {
        NoActiveWindowException() { super("no active accessibility window"); }
    }
    private static final class WindowSnapshot {
        final int id;
        final WindowGeometryStability.Bounds bounds;
        final boolean active, focused;
        WindowSnapshot(int id, WindowGeometryStability.Bounds bounds, boolean active, boolean focused) {
            this.id = id; this.bounds = bounds; this.active = active; this.focused = focused;
        }
    }
    private static final class Record {
        final int id; final String testId, text, role, packageName, hint, contentDescription, path; final Rect rect; final boolean composeTestTag, enabled, focused, clickable, editable, password, checkable, checked, selected, scrollable, longClickable; final AccessibilityNodeInfo node; final int parentId, windowId;
        Record(int id, String testId, boolean composeTestTag, String text, String role, String packageName, Rect rect, boolean enabled, boolean focused, boolean clickable, boolean editable, boolean password, boolean checkable, boolean checked, boolean selected, boolean scrollable, boolean longClickable, String hint, String contentDescription, AccessibilityNodeInfo node, int parentId, int windowId, String path) {
            this.id=id; this.testId=testId; this.composeTestTag=composeTestTag; this.text=text; this.role=role; this.packageName=packageName; this.rect=rect; this.enabled=enabled; this.focused=focused; this.clickable=clickable; this.editable=editable; this.password=password; this.checkable=checkable; this.checked=checked; this.selected=selected; this.scrollable=scrollable; this.longClickable=longClickable; this.hint=hint; this.contentDescription=contentDescription; this.node=node; this.parentId=parentId; this.windowId=windowId; this.path=path;
        }
    }
}
