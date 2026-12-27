package dev.ashnazg.agent;

import org.junit.Test;
import java.util.List;
import java.util.concurrent.atomic.AtomicLong;
import static org.junit.Assert.*;

public class NavigationWalkTest {
    private final AtomicLong generation = new AtomicLong(7);
    private int fetched;

    /** Reads a tree the way the fingerprint does. Each node has {@code width} children, {@code levels} deep. */
    private void read(NavigationWalk walk, int width, int levels, int depth, int eventAtFetch) {
        if (!walk.enter(depth) || depth == levels) return;
        for (int i = 0; i < width && walk.canContinue(); i++) {
            if (++fetched == eventAtFetch) generation.incrementAndGet();
            read(walk, width, levels, depth + 1, eventAtFetch);
        }
    }

    @Test public void readsTheWholeTreeWhileNoWindowEventArrives() {
        NavigationWalk walk = new NavigationWalk(5000, 100, 7, generation::get);
        read(walk, 5, 3, 0, -1);
        assertEquals(5 + 25 + 125, fetched);
        assertFalse(walk.interrupted());
    }

    @Test public void fetchesNothingMoreAtAnyLevelAfterAWindowEvent() {
        NavigationWalk walk = new NavigationWalk(5000, 100, 7, generation::get);
        read(walk, 5, 3, 0, 10);
        assertEquals(10, fetched);
        assertTrue(walk.interrupted());
    }

    @Test public void anEventBeforeTheFirstNodeStopsTheRead() {
        generation.incrementAndGet();
        NavigationWalk walk = new NavigationWalk(5000, 100, 7, generation::get);
        read(walk, 5, 3, 0, -1);
        assertEquals(0, fetched);
        assertTrue(walk.interrupted());
    }

    @Test public void nodeAndDepthLimitsStayAndAreNotInterruptions() {
        NavigationWalk few = new NavigationWalk(10, 100, 7, generation::get);
        read(few, 5, 3, 0, -1);
        assertEquals(9, fetched);
        assertFalse(few.interrupted());
        NavigationWalk shallow = new NavigationWalk(5000, 1, 7, generation::get);
        assertTrue(shallow.enter(1));
        assertFalse(shallow.enter(2));
        assertFalse(shallow.interrupted());
    }

    @Test public void anInterruptedSampleRestartsTheStabilityInterval() {
        NavigationPostcondition.Bounds frame = new NavigationPostcondition.Bounds(0, 0, 1080, 2400);
        NavigationPostcondition policy = new NavigationPostcondition(screen(1, "Home", frame));
        assertFalse(policy.observe(screen(2, "Detail", frame), 0, 5000));
        assertFalse(policy.observe(NavigationPostcondition.State.incoherent(2, 5), 400, 5000));
        assertFalse(policy.observe(screen(2, "Detail", frame), 600, 5000));
        assertFalse(policy.observe(screen(2, "Detail", frame), 1099, 5000));
        assertTrue(policy.observe(screen(2, "Detail", frame), 1100, 5000));
    }

    private static NavigationPostcondition.State screen(int window, String text, NavigationPostcondition.Bounds frame) {
        return new NavigationPostcondition.State(window, "fixture", text,
                List.of(new NavigationPostcondition.Window(window, NavigationPostcondition.APPLICATION, true, true, frame)), true, true, 5, true);
    }
}
