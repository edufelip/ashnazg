package dev.ashnazg.agent;

import org.junit.Test;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicLong;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

public class ActivityGovernorTest {
    private static final long SECOND = 1_000_000_000L;
    private static final String FIRST = "00000000-0000-0000-0000-000000000001";
    private static final String SECOND_ACTION = "00000000-0000-0000-0000-000000000002";
    private static final int IDLE_1HZ = 0;
    private static final int ACTIVE_60HZ = 1;

    @Test public void defaultOffDoesNotRequestModesForActionsOrSnapshots() {
        AtomicLong clock = new AtomicLong();
        RecordingDisplay display = new RecordingDisplay();
        ActivityGovernor governor = new ActivityGovernor(clock::get, display);

        assertFalse(governor.actionStarted(FIRST));
        assertFalse(governor.actionStarted("snapshot"));
        assertFalse(governor.actionStarted("ping"));
        assertFalse(governor.actionSettled(FIRST));
        governor.tick();

        assertEquals(List.of(), display.requests);
        assertFalse(governor.isAvailable());
    }

    @Test public void actionBurstRequestsActiveOnceAndSettlesAfterQuietGrace() {
        AtomicLong clock = new AtomicLong();
        RecordingDisplay display = new RecordingDisplay();
        ActivityGovernor governor = new ActivityGovernor(clock::get, display, true);

        assertTrue(governor.actionStarted(FIRST));
        assertFalse(governor.actionStarted(FIRST));
        assertEquals(List.of(ACTIVE_60HZ), display.requests);

        assertTrue(governor.actionSettled(FIRST));
        clock.set(2 * SECOND - 1);
        assertFalse(governor.tick());
        assertEquals(List.of(ACTIVE_60HZ), display.requests);
        clock.set(2 * SECOND);
        assertTrue(governor.tick());
        assertEquals(List.of(ACTIVE_60HZ, IDLE_1HZ), display.requests);
    }

    @Test public void repeatedStartRenewsTheSameLeaseWithoutAnotherModeRequest() {
        AtomicLong clock = new AtomicLong();
        RecordingDisplay display = new RecordingDisplay();
        ActivityGovernor governor = new ActivityGovernor(clock::get, display, true);

        assertTrue(governor.actionStarted(FIRST));
        clock.set(29 * SECOND);
        assertFalse(governor.actionStarted(FIRST));
        clock.set(30 * SECOND);
        assertEquals(1, governor.activeCount());
        assertEquals(List.of(ACTIVE_60HZ), display.requests);
        clock.set(59 * SECOND - 1);
        assertEquals(1, governor.activeCount());
        clock.set(59 * SECOND);
        assertEquals(0, governor.activeCount());
        assertFalse(governor.actionStarted(FIRST));
        assertEquals(List.of(ACTIVE_60HZ), display.requests);
    }

    @Test public void settleReleasesOnlyMatchingActionAndForeignTokenIsIgnored() {
        AtomicLong clock = new AtomicLong();
        RecordingDisplay display = new RecordingDisplay();
        ActivityGovernor governor = new ActivityGovernor(clock::get, display, true);

        assertTrue(governor.actionStarted(FIRST));
        assertFalse(governor.actionStarted(SECOND_ACTION));
        assertFalse(governor.actionSettled("00000000-0000-0000-0000-000000000099"));
        assertEquals(2, governor.activeCount());
        assertTrue(governor.actionSettled(FIRST));
        assertEquals(1, governor.activeCount());
        assertEquals(List.of(ACTIVE_60HZ), display.requests);
        assertTrue(governor.actionSettled(SECOND_ACTION));
        clock.set(2 * SECOND);
        governor.tick();
        assertEquals(List.of(ACTIVE_60HZ, IDLE_1HZ), display.requests);
    }

    @Test public void unauthenticatedOrNonCanonicalActionDoesNotTouchDisplay() {
        AtomicLong clock = new AtomicLong();
        RecordingDisplay display = new RecordingDisplay();
        ActivityGovernor governor = new ActivityGovernor(clock::get, display, true);

        assertFalse(governor.actionStarted(FIRST, false));
        assertFalse(governor.actionStarted("not-a-uuid", true));
        assertFalse(governor.actionSettled("not-a-uuid"));
        assertEquals(List.of(), display.requests);
    }

    @Test public void missingHwcAcknowledgementDisablesGovernorAndNeverFakesSelection() {
        AtomicLong clock = new AtomicLong();
        RecordingDisplay display = new RecordingDisplay();
        display.acknowledge = false;
        ActivityGovernor governor = new ActivityGovernor(clock::get, display, true);

        assertFalse(governor.actionStarted(FIRST));
        assertEquals(List.of(ACTIVE_60HZ), display.requests);
        assertEquals(ActivityGovernor.IDLE_CONFIG, governor.selectedConfig());
        assertFalse(governor.isAvailable());

        display.acknowledge = true;
        clock.set(2 * SECOND);
        assertFalse(governor.tick());
        assertEquals(List.of(ACTIVE_60HZ), display.requests);
        assertEquals(ActivityGovernor.IDLE_CONFIG, governor.selectedConfig());
    }

    @Test public void mismatchedReadbackFailsClosed() {
        AtomicLong clock = new AtomicLong();
        RecordingDisplay display = new RecordingDisplay() {
            @Override public ActivityGovernor.ModeAcknowledgement requestConfig(int config) {
                requests.add(config);
                return ActivityGovernor.ModeAcknowledgement.acknowledged(
                        ActivityGovernor.IDLE_CONFIG, requests.size());
            }
        };
        ActivityGovernor governor = new ActivityGovernor(clock::get, display, true);

        assertFalse(governor.actionStarted(FIRST));
        assertEquals(ActivityGovernor.IDLE_CONFIG, governor.selectedConfig());
        assertFalse(governor.isAvailable());
    }

    private static class RecordingDisplay implements ActivityGovernor.Display {
        final List<Integer> requests = new ArrayList<>();
        boolean acknowledge = true;

        @Override public ActivityGovernor.ModeAcknowledgement requestConfig(int config) {
            requests.add(config);
            return acknowledge
                    ? ActivityGovernor.ModeAcknowledgement.acknowledged(config, requests.size())
                    : ActivityGovernor.ModeAcknowledgement.rejected(requests.size());
        }
    }
}
