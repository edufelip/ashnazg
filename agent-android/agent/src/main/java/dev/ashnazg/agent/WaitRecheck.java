package dev.ashnazg.agent;

/**
 * How long a wait may sleep for an accessibility event before it looks again. On a screen with nodes
 * from a provider, such as Compose, an event can end the sleep early but its absence proves nothing.
 */
final class WaitRecheck {
    static final long MIN_GAP_MS = 100;

    private WaitRecheck() {}

    /**
     * The gap is never shorter than the last read took, so repeated reads use at most half of the time.
     * Without {@code timed} only an event ends the sleep. That is right for a screen of plain views, and for a
     * numeric target, which belongs to one snapshot: another read can only make it stale.
     */
    static long sleepMs(long remainingMs, long lastReadMs, boolean timed) {
        long gap = Math.max(MIN_GAP_MS, lastReadMs);
        // A read that cannot finish in time would only delay the one that follows the deadline.
        return !timed || gap + lastReadMs >= remainingMs ? remainingMs : gap;
    }
}
