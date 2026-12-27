package dev.ashnazg.agent;

import org.junit.Test;
import static org.junit.Assert.*;

public class StableTargetObservationTest {
    @Test public void virtualNodeNeedsStableScreenBoundsInsideTheSameActiveWindow() {
        StableTargetObservation policy = new StableTargetObservation(2000);
        WindowGeometryStability.Bounds missing = bounds(0, 0, 0, 0);
        assertEquals(StableTargetObservation.Decision.WAIT,
                policy.observe(7, 4, 4, NODE_SCREEN, missing, WINDOW_SCREEN, true, true, 0));
        assertEquals(StableTargetObservation.Decision.READY,
                policy.observe(7, 4, 4, NODE_SCREEN, missing, WINDOW_SCREEN, true, true, 500));
        assertEquals(StableTargetObservation.Decision.WAIT,
                policy.observe(7, 4, 4, NODE_SCREEN, NODE_WINDOW, WINDOW_SCREEN, true, true, 510));
        assertEquals(StableTargetObservation.Decision.WAIT,
                policy.observe(7, 4, 4, bounds(0, 0, 12, 20), missing, WINDOW_SCREEN, true, true, 1200));
        assertEquals(StableTargetObservation.Decision.WAIT,
                policy.observe(7, 4, 4, bounds(0, 0, 12, 20), missing, WINDOW_SCREEN, true, true, 1800));
    }

    private static final WindowGeometryStability.Bounds NODE_SCREEN = bounds(40, 200, 440, 320);
    private static final WindowGeometryStability.Bounds NODE_WINDOW = bounds(40, 80, 440, 200);
    private static final WindowGeometryStability.Bounds WINDOW_SCREEN = bounds(0, 120, 1080, 1920);

    @Test public void requiresAStableActiveGeometryAndKeepsOneDeadline() {
        StableTargetObservation policy = new StableTargetObservation(2000);
        assertEquals(StableTargetObservation.Decision.WAIT,
                observe(policy, 7, 4, 4, true, true, 0));
        assertEquals(StableTargetObservation.Decision.WAIT,
                observe(policy, 7, 4, 5, true, true, 120));
        assertEquals(StableTargetObservation.Decision.REJECT,
                observe(policy, 8, 5, 5, true, true, 121));
        assertEquals(StableTargetObservation.Decision.EXPIRED,
                observe(policy, 7, 4, 4, true, true, 2000));
    }

    @Test public void unchangedReadyWindowUses120msAndChangedGenerationUses500ms() {
        StableTargetObservation steady = new StableTargetObservation(2000, 7, 4, WINDOW_SCREEN);
        assertEquals(StableTargetObservation.Decision.WAIT,
                observe(steady, 7, 4, 4, true, true, 0));
        assertEquals(StableTargetObservation.Decision.READY,
                observe(steady, 7, 4, 4, true, true, 120));

        StableTargetObservation changed = new StableTargetObservation(2000, 7, 4, WINDOW_SCREEN);
        assertEquals(StableTargetObservation.Decision.WAIT,
                observe(changed, 7, 5, 5, true, true, 0));
        assertEquals(StableTargetObservation.Decision.WAIT,
                observe(changed, 7, 5, 5, true, true, 499));
        assertEquals(StableTargetObservation.Decision.READY,
                observe(changed, 7, 5, 5, true, true, 500));
    }

    @Test public void nextSampleLandsOnTheEndOfTheWindow() {
        StableTargetObservation steady = new StableTargetObservation(2000, 7, 4, WINDOW_SCREEN);
        assertEquals(16, steady.nextSampleMs(0));
        observe(steady, 7, 4, 4, true, true, 10);
        assertEquals(16, steady.nextSampleMs(12));
        assertEquals(5, steady.nextSampleMs(125));
        assertEquals(1, steady.nextSampleMs(140));

        StableTargetObservation changed = new StableTargetObservation(2000);
        observe(changed, 7, 4, 4, true, true, 10);
        assertEquals(16, changed.nextSampleMs(125));
        assertEquals(5, changed.nextSampleMs(505));
    }

    @Test public void inactiveOrEmptyGeometryNeverBecomesReady() {
        StableTargetObservation policy = new StableTargetObservation(2000);
        assertEquals(StableTargetObservation.Decision.WAIT,
                observe(policy, 7, 4, 4, false, false, 0));
        assertEquals(StableTargetObservation.Decision.WAIT,
                policy.observe(7, 4, 4, NODE_SCREEN, null, WINDOW_SCREEN, true, true, 120));
        assertEquals(StableTargetObservation.Decision.WAIT,
                observe(policy, 7, 4, 4, true, true, 120));
        assertEquals(StableTargetObservation.Decision.READY,
                observe(policy, 7, 4, 4, true, true, 620));
    }

    private static StableTargetObservation.Decision observe(StableTargetObservation policy,
                                                             int windowId, long before, long after,
                                                             boolean active, boolean focused, long elapsed) {
        return policy.observe(windowId, before, after, NODE_SCREEN, NODE_WINDOW, WINDOW_SCREEN,
                active, focused, elapsed);
    }

    private static WindowGeometryStability.Bounds bounds(int left, int top, int right, int bottom) {
        return new WindowGeometryStability.Bounds(left, top, right, bottom);
    }
}
