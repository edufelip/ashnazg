package dev.ashnazg.agent;

import org.junit.Test;
import static org.junit.Assert.*;

public class DispatchOutcomeTest {
    @Test public void rejectedInjectionIsDistinctFromAcceptedDispatch() {
        assertEquals(DispatchOutcome.ACCEPTED, DispatchOutcome.fromInjection(true));
        assertEquals(DispatchOutcome.UNKNOWN, DispatchOutcome.combine(DispatchOutcome.ACCEPTED, DispatchOutcome.REJECTED));
        assertEquals(DispatchOutcome.NOT_ATTEMPTED, DispatchOutcome.beforeDispatch());
    }

    @Test public void noOpAndPartialSequencesNeverClaimAnAcceptedDispatch() {
        assertEquals(DispatchOutcome.NOT_ATTEMPTED,
                DispatchOutcome.combine(DispatchOutcome.NOT_ATTEMPTED, DispatchOutcome.NOT_ATTEMPTED));
        assertEquals(DispatchOutcome.UNKNOWN,
                DispatchOutcome.combine(DispatchOutcome.ACCEPTED, DispatchOutcome.REJECTED));
        assertEquals(DispatchOutcome.REJECTED,
                DispatchOutcome.combine(DispatchOutcome.NOT_ATTEMPTED, DispatchOutcome.REJECTED));
    }
}
