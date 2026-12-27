package dev.ashnazg.agent;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertThrows;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public class EventWakeTest {
    private static long now() { return System.nanoTime() / 1_000_000; }

    @Test(timeout = 5000) public void anEventDuringASampleIsNotLost() throws Exception {
        EventWake wake = new EventWake(EventWakeTest::now);
        long mark = wake.mark();
        wake.signal();
        // Must return at once. A mark read after the sample would sleep through this event.
        wake.awaitAfter(mark, now() + 60_000);
        assertEquals(mark + 1, wake.mark());
    }

    @Test(timeout = 5000) public void aLaterEventWakesTheWaiter() throws Exception {
        EventWake wake = new EventWake(EventWakeTest::now);
        long mark = wake.mark();
        Thread source = new Thread(wake::signal);
        source.start();
        wake.awaitAfter(mark, now() + 60_000);
        source.join();
    }

    @Test(timeout = 5000) public void anInterruptEndsTheWaitEvenWhenEventsKeepArriving() {
        EventWake wake = new EventWake(EventWakeTest::now);
        long mark = wake.mark();
        wake.signal();
        Thread.currentThread().interrupt();
        assertThrows(InterruptedException.class, () -> wake.awaitAfter(mark, now() + 60_000));
    }

    @Test(timeout = 5000) public void silenceEndsAtTheDeadline() throws Exception {
        EventWake wake = new EventWake(EventWakeTest::now);
        long started = now();
        wake.awaitAfter(wake.mark(), started + 40);
        assertTrue(now() - started >= 40);
    }
}
