package dev.ashnazg.agent;

import java.util.function.LongSupplier;

/** Counts events and wakes waiters. Mark before sampling, so an event during the sample is not lost. */
final class EventWake {
    private final LongSupplier clockMs;
    private long count;

    EventWake(LongSupplier clockMs) { this.clockMs = clockMs; }

    synchronized void signal() { count++; notifyAll(); }

    synchronized long mark() { return count; }

    /** Returns when an event arrived after the mark or the deadline passed. */
    synchronized void awaitAfter(long mark, long deadlineMs) throws InterruptedException {
        while (count == mark) {
            long remaining = deadlineMs - clockMs.getAsLong();
            if (remaining <= 0) return;
            wait(remaining);
        }
    }
}
