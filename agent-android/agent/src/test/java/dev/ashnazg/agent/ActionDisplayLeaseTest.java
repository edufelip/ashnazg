package dev.ashnazg.agent;

import org.junit.Test;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicLong;
import static org.junit.Assert.*;

public class ActionDisplayLeaseTest {
    @Test public void onlyAcceptedInputsHoldDisplayUntilSettlementOrFailure() {
        AtomicLong clock = new AtomicLong();
        List<Integer> requested = new ArrayList<>();
        ActivityGovernor governor = new ActivityGovernor(clock::get, mode -> {
            requested.add(mode);
            return ActivityGovernor.ModeAcknowledgement.acknowledged(mode, requested.size());
        }, true);
        try (ActionDisplayLease first = new ActionDisplayLease(governor)) {
            first.observe(DispatchOutcome.REJECTED);
            first.observe(DispatchOutcome.NOT_ATTEMPTED);
            first.observe(DispatchOutcome.UNKNOWN);
            assertTrue(requested.isEmpty());
            first.observe(DispatchOutcome.ACCEPTED);
            first.observe(DispatchOutcome.ACCEPTED);
            assertEquals(1, governor.activeCount());
            try (ActionDisplayLease failed = new ActionDisplayLease(governor)) {
                failed.observe(DispatchOutcome.ACCEPTED);
                assertEquals(2, governor.activeCount());
            }
            assertEquals(1, governor.activeCount());
            first.settled();
            assertEquals(0, governor.activeCount());
        }
        assertEquals(List.of(1), requested);
        clock.addAndGet(2_100_000_000L);
        assertTrue(governor.tick());
        assertEquals(List.of(1, 0), requested);
    }

    @Test public void defaultOffAndUnavailableDisplayDoNotAffectInput() {
        for (ActivityGovernor governor : new ActivityGovernor[] {
                null, new ActivityGovernor(() -> 1, null, true),
                new ActivityGovernor(() -> 1, config -> { throw new AssertionError("default off"); })
        }) {
            try (ActionDisplayLease lease = new ActionDisplayLease(governor)) {
                lease.observe(DispatchOutcome.ACCEPTED);
                lease.settled();
            }
        }
    }
}
