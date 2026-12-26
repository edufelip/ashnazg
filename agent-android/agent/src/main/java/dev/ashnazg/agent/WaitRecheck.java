package dev.ashnazg.agent;

/**
 * How long a wait may sleep for an accessibility event before it looks again. Compose, for one, sends no
 * events to a UiAutomation client, so an event can end the sleep early but its absence proves nothing.
 */
final class WaitRecheck {
    static final long MIN_GAP_MS = 100;

    private WaitRecheck() {}

    /**
     * The gap is never shorter than the last read took, so repeated reads use at most half of the time.
     * A numeric target belongs to one snapshot and another read can only make it stale: no timed re-check.
     */
    static long sleepMs(long remainingMs, long lastReadMs, boolean numericTarget) {
        long gap = Math.max(MIN_GAP_MS, lastReadMs);
        // A read that cannot finish in time would only delay the one that follows the deadline.
        return numericTarget || gap + lastReadMs >= remainingMs ? remainingMs : gap;
    }
}
