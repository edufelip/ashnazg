package dev.ashnazg.agent;

import java.util.concurrent.TimeUnit;

/**
 * Admission fence for RPC work that may need the UiController monitor.
 *
 * <p>Shutdown closes admission first.  A request admitted before shutdown must
 * re-check {@link #isStopping()} after it acquires the UI monitor; this keeps a
 * queued request from dispatching after the owner has begun teardown.  The
 * owner may wait for admitted work for a bounded interval, but must not clean
 * up the UI while the interval still contains an active request.</p>
 */
final class RpcShutdownGate {
    private final Object monitor = new Object();
    private boolean stopping;
    private int active;

    boolean enter() {
        synchronized (monitor) {
            if (stopping) return false;
            active++;
            return true;
        }
    }

    void leave() {
        synchronized (monitor) {
            if (active <= 0) throw new IllegalStateException("RPC dispatch admission underflow");
            active--;
            if (active == 0) monitor.notifyAll();
        }
    }

    boolean begin() {
        synchronized (monitor) {
            if (stopping) return false;
            stopping = true;
            monitor.notifyAll();
            return true;
        }
    }

    boolean isStopping() {
        synchronized (monitor) {
            return stopping;
        }
    }

    boolean awaitIdle(long timeout, TimeUnit unit) {
        if (timeout < 0 || unit == null) throw new IllegalArgumentException("invalid shutdown timeout");
        long remaining = unit.toNanos(timeout);
        long deadline = System.nanoTime() + remaining;
        synchronized (monitor) {
            while (active != 0) {
                if (remaining <= 0) return false;
                try {
                    TimeUnit.NANOSECONDS.timedWait(monitor, remaining);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    return false;
                }
                remaining = deadline - System.nanoTime();
            }
            return true;
        }
    }
}
