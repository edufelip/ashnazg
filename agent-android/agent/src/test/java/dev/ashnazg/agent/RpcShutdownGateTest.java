package dev.ashnazg.agent;

import org.junit.Test;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

public class RpcShutdownGateTest {
    @Test public void shutdownRejectsNewDispatchesAndWaitsForBlockedWorkerBoundedly() throws Exception {
        RpcShutdownGate gate = new RpcShutdownGate();
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        AtomicBoolean gateEntered = new AtomicBoolean();
        AtomicReference<Throwable> failure = new AtomicReference<>();
        Thread blocked = new Thread(() -> {
            try {
                if (!gate.enter()) throw new AssertionError("dispatch was rejected before shutdown");
                gateEntered.set(true);
                entered.countDown();
                try { release.await(); }
                catch (InterruptedException e) { Thread.currentThread().interrupt(); }
            } catch (Throwable t) {
                failure.set(t);
            } finally {
                if (gateEntered.get()) gate.leave();
            }
        }, "rpc-shutdown-blocked-test");
        blocked.start();
        assertTrue(entered.await(1, TimeUnit.SECONDS));
        assertTrue(gate.begin());
        assertFalse(gate.enter());

        long started = System.nanoTime();
        assertFalse(gate.awaitIdle(40, TimeUnit.MILLISECONDS));
        long elapsedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started);
        assertTrue("blocked shutdown wait exceeded bound: " + elapsedMs, elapsedMs < 500);

        release.countDown();
        assertTrue(gate.awaitIdle(1, TimeUnit.SECONDS));
        blocked.join(1000);
        assertFalse(blocked.isAlive());
        assertTrue("blocked worker failed: " + failure.get(), failure.get() == null);
    }

    @Test public void admittedRequestRechecksShutdownAfterWaitingForUiMonitor() throws Exception {
        RpcShutdownGate gate = new RpcShutdownGate();
        Object uiMonitor = new Object();
        CountDownLatch admitted = new CountDownLatch(1);
        CountDownLatch proceed = new CountDownLatch(1);
        AtomicBoolean acted = new AtomicBoolean();
        AtomicBoolean gateEntered = new AtomicBoolean();
        AtomicReference<Throwable> failure = new AtomicReference<>();

        synchronized (uiMonitor) {
            Thread request = new Thread(() -> {
                try {
                    if (!gate.enter()) throw new AssertionError("dispatch was rejected before shutdown");
                    gateEntered.set(true);
                    admitted.countDown();
                    synchronized (uiMonitor) {
                        if (!gate.isStopping()) acted.set(true);
                    }
                } catch (Throwable t) {
                    failure.set(t);
                } finally {
                    if (gateEntered.get()) gate.leave();
                    proceed.countDown();
                }
            }, "rpc-shutdown-monitor-test");
            request.start();
            assertTrue(admitted.await(1, TimeUnit.SECONDS));
            assertTrue(gate.begin());
            // The request is still waiting on the UI monitor while shutdown is active.
        }

        assertTrue(proceed.await(1, TimeUnit.SECONDS));
        assertFalse(acted.get());
        assertTrue("monitor worker failed: " + failure.get(), failure.get() == null);
        assertTrue(gate.awaitIdle(1, TimeUnit.SECONDS));
    }
}
