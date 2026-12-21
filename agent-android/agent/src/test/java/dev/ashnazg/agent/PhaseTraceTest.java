package dev.ashnazg.agent;

import org.junit.Test;
import java.util.List;
import java.util.concurrent.atomic.AtomicLong;
import static org.junit.Assert.*;

public class PhaseTraceTest {
    @Test public void closesMonotonicGuestSpansWithoutWallClockValues() {
        AtomicLong clock = new AtomicLong(10_000_000_000L);
        PhaseTrace trace = new PhaseTrace(clock::get);
        PhaseTrace.Scope scope = trace.begin("resolve_target");
        clock.addAndGet(37_000_000L);
        scope.close();
        assertEquals(List.of(new PhaseTrace.Phase("resolve_target", 0, 37)), trace.phases());
        assertEquals(37, trace.phases().get(0).durationMs);
    }

    @Test public void boundsTraceToThirtyTwoPhasesAndMakesCloseIdempotent() {
        AtomicLong clock = new AtomicLong();
        PhaseTrace trace = new PhaseTrace(clock::get);
        for (int i = 0; i < 40; i++) { PhaseTrace.Scope scope = trace.begin("phase"); scope.close(); scope.close(); }
        assertEquals(32, trace.phases().size());
    }
}
