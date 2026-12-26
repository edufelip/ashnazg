package dev.ashnazg.agent;

/** Pure admission state for one stable target/window observation. */
final class StableTargetObservation {
    enum Decision { WAIT, READY, REJECT, EXPIRED }

    static final long STEADY_WINDOW_MS = 120;
    static final long CHANGED_WINDOW_MS = 500;
    static final long SAMPLE_MS = 16;

    static final class Result {
        final android.graphics.Rect bounds;
        final int windowId;
        final long generation;
        final SemanticIdentity identity;
        final String packageName;

        Result(android.graphics.Rect bounds, int windowId, long generation,
               SemanticIdentity identity, String packageName) {
            this.bounds = new android.graphics.Rect(bounds);
            this.windowId = windowId;
            this.generation = generation;
            this.identity = identity;
            this.packageName = packageName;
        }
    }

    private final long deadlineMs;
    private final int previouslyReadyWindowId;
    private final long previouslyReadyGeneration;
    private final WindowGeometryStability.Bounds previouslyReadyWindowBounds;
    private Integer firstWindow;
    private long stableSince = -1;
    private WindowGeometryStability.Bounds lastNode, lastNodeWindow, lastWindow;
    private long lastGeneration = -1;
    private boolean changedWindow;

    StableTargetObservation(long timeoutMs) {
        this(timeoutMs, -1, -1, null);
    }

    StableTargetObservation(long timeoutMs, int previouslyReadyWindowId, long previouslyReadyGeneration,
                            WindowGeometryStability.Bounds previouslyReadyWindowBounds) {
        if (timeoutMs < 0) throw new IllegalArgumentException("timeout must be nonnegative");
        this.deadlineMs = timeoutMs;
        this.previouslyReadyWindowId = previouslyReadyWindowId;
        this.previouslyReadyGeneration = previouslyReadyGeneration;
        this.previouslyReadyWindowBounds = previouslyReadyWindowBounds;
        this.changedWindow = previouslyReadyWindowId < 0 || previouslyReadyWindowBounds == null;
    }

    Decision observe(int windowId, long beforeGeneration, long afterGeneration,
                     WindowGeometryStability.Bounds nodeScreen,
                     WindowGeometryStability.Bounds nodeWindow,
                     WindowGeometryStability.Bounds windowScreen,
                     boolean active, boolean focused, long elapsedMs) {
        if (elapsedMs < 0 || elapsedMs >= deadlineMs) return Decision.EXPIRED;
        if (firstWindow == null) firstWindow = windowId;
        if (windowId != firstWindow) return Decision.REJECT;
        if (beforeGeneration != afterGeneration || (!active && !focused) || empty(nodeScreen)
                || empty(windowScreen) || !containsTargetCenter(windowScreen, nodeScreen)) {
            reset();
            return Decision.WAIT;
        }
        // Compose virtual accessibility nodes may expose screen bounds only.
        // Compare the optional local rectangle when present and invalidate
        // stability if that information appears or disappears between samples.
        if (empty(nodeWindow)) nodeWindow = null;
        boolean unchangedReadyWindow = windowId == previouslyReadyWindowId
                && beforeGeneration == previouslyReadyGeneration
                && windowScreen.equals(previouslyReadyWindowBounds);
        boolean firstSample = lastNode == null;
        boolean changed = firstSample || !lastNode.equals(nodeScreen)
                || !java.util.Objects.equals(lastNodeWindow, nodeWindow) || lastWindow == null
                || !lastWindow.equals(windowScreen) || lastGeneration != beforeGeneration;
        if (changed) {
            lastNode = nodeScreen; lastNodeWindow = nodeWindow; lastWindow = windowScreen; stableSince = elapsedMs;
            lastGeneration = beforeGeneration;
            if (firstSample) changedWindow = changedWindow || !unchangedReadyWindow;
            else changedWindow = true;
            return Decision.WAIT;
        }
        return elapsedMs - stableSince >= (changedWindow ? CHANGED_WINDOW_MS : STEADY_WINDOW_MS)
                ? Decision.READY : Decision.WAIT;
    }

    /** Pause before the next sample: the usual interval, or less when the window ends sooner. */
    long nextSampleMs(long elapsedMs) {
        if (lastNode == null) return SAMPLE_MS;
        long remaining = (changedWindow ? CHANGED_WINDOW_MS : STEADY_WINDOW_MS) - (elapsedMs - stableSince);
        return Math.min(SAMPLE_MS, Math.max(1, remaining));
    }

    void resetAfterMissingWindow() { reset(); }

    private void reset() {
        stableSince = -1;
        lastNode = null;
        lastNodeWindow = null;
        lastWindow = null;
        lastGeneration = -1;
        changedWindow = true;
    }

    private static boolean empty(WindowGeometryStability.Bounds bounds) {
        return bounds == null || bounds.isEmpty();
    }

    private static boolean containsTargetCenter(WindowGeometryStability.Bounds window,
                                                WindowGeometryStability.Bounds node) {
        long x = ((long) node.left + node.right) >> 1;
        long y = ((long) node.top + node.bottom) >> 1;
        return x >= window.left && x < window.right && y >= window.top && y < window.bottom;
    }
}
