package dev.ashnazg.agent;

import org.junit.Test;
import static org.junit.Assert.*;

public class DispatchProgressTest {
    @Test public void preflightAndObservationFailuresReportOnlyWhatWasSubmitted() {
        DispatchProgress progress = new DispatchProgress();
        assertEquals(DispatchOutcome.NOT_ATTEMPTED, progress.outcome());
        progress.attempt(() -> DispatchOutcome.ACCEPTED);
        assertEquals(DispatchOutcome.ACCEPTED, progress.outcome());
        progress.attempt(() -> DispatchOutcome.REJECTED);
        assertEquals(DispatchOutcome.UNKNOWN, progress.outcome());
    }

    @Test public void interruptedSequenceIsUnknownAndNeverRetried() {
        DispatchProgress progress = new DispatchProgress();
        int[] submissions = {0};
        try {
            progress.attempt(() -> {
                submissions[0]++;
                throw new IllegalStateException();
            });
            fail("lost exception");
        } catch (IllegalStateException expected) {
            assertEquals(1, submissions[0]);
            assertEquals(DispatchOutcome.UNKNOWN, progress.outcome());
        }
    }

    @Test public void noOutcomeLeaksAcrossRequests() {
        DispatchProgress first = new DispatchProgress();
        first.attempt(() -> DispatchOutcome.REJECTED);
        assertEquals(DispatchOutcome.REJECTED, first.outcome());
        assertEquals(DispatchOutcome.NOT_ATTEMPTED, new DispatchProgress().outcome());
    }
}
