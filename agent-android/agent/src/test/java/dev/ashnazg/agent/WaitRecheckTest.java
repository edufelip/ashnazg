package dev.ashnazg.agent;

import org.junit.Test;
import static org.junit.Assert.*;

public class WaitRecheckTest {
    @Test public void looksAgainWithoutAnEvent() {
        assertEquals(100, WaitRecheck.sleepMs(5000, 3, true));
    }

    @Test public void slowReadsUseAtMostHalfOfTheTime() {
        assertEquals(400, WaitRecheck.sleepMs(5000, 400, true));
    }

    @Test public void neverSleepsPastTheDeadline() {
        assertEquals(30, WaitRecheck.sleepMs(30, 400, true));
    }

    @Test public void leavesTheLastReadToTheDeadline() {
        assertEquals(400, WaitRecheck.sleepMs(801, 400, true));
        assertEquals(800, WaitRecheck.sleepMs(800, 400, true));
    }

    @Test public void sleepsUntilAnEventWithoutTimedRechecks() {
        assertEquals(5000, WaitRecheck.sleepMs(5000, 3, false));
    }
}
