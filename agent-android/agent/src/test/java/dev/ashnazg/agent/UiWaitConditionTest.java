package dev.ashnazg.agent;

import org.junit.Test;
import java.util.List;
import static org.junit.Assert.*;

public class UiWaitConditionTest {
    @Test public void evaluatesVisibleDisappearedFocusedAndValue() {
        UiWaitCondition.Snapshot snapshot = new UiWaitCondition.Snapshot(List.of(
                new UiWaitCondition.Node("submit", "button", "Ready", true, false)));
        SelectorResolver.Target target = new SelectorResolver.Target("submit", null, null, null);
        assertTrue(UiWaitCondition.matches(snapshot, "visible", target, null).matched);
        assertFalse(UiWaitCondition.matches(snapshot, "disappeared", target, null).matched);
        assertTrue(UiWaitCondition.matches(snapshot, "value", target, "Ready").matched);
        assertFalse(UiWaitCondition.matches(snapshot, "focused", target, null).matched);
    }
    @Test public void timeoutReturnsTheFinalSample() {
        UiWaitCondition.Result result = UiWaitCondition.timeout(250, new UiWaitCondition.Snapshot(List.of()));
        assertFalse(result.matched);
        assertEquals("timeout", result.reason);
        assertEquals(250, result.elapsedMs);
    }

    @Test public void scopedVisibleConditionUsesTheRequestedAncestry() {
        UiWaitCondition.Snapshot snapshot = new UiWaitCondition.Snapshot(List.of(
                new UiWaitCondition.Node("row-a", "row", "Row A", true, false, true, 1, 0, 7),
                new UiWaitCondition.Node("row-b", "row", "Row B", true, false, true, 2, 0, 7),
                new UiWaitCondition.Node("delete", "button", "Delete", true, false, true, 3, 1, 7),
                new UiWaitCondition.Node("delete", "button", "Delete", true, false, true, 4, 2, 7)), 7);
        SelectorResolver.Target target = new SelectorResolver.Target("delete", null, null, null,
                new SelectorScope.Spec(SelectorScope.Kind.ROW,
                        new SelectorResolver.Target("row-b", null, null, null)));
        UiWaitCondition.Result result = UiWaitCondition.matches(snapshot, "visible", target, null);
        assertTrue(result.matched);
        assertEquals("matched", result.reason);
    }

    @Test public void scopedAmbiguityFailsClosedEvenForDisappeared() {
        UiWaitCondition.Snapshot snapshot = new UiWaitCondition.Snapshot(List.of(
                new UiWaitCondition.Node("row-a", "row", "Row A", true, false, true, 1, 0, 7),
                new UiWaitCondition.Node("delete", "button", "Delete", true, false, true, 2, 1, 7),
                new UiWaitCondition.Node("delete", "button", "Delete again", true, false, true, 3, 1, 7)), 7);
        SelectorResolver.Target target = new SelectorResolver.Target("delete", null, null, null,
                new SelectorScope.Spec(SelectorScope.Kind.ROW,
                        new SelectorResolver.Target("row-a", null, null, null)));
        assertFalse(UiWaitCondition.matches(snapshot, "visible", target, null).matched);
        UiWaitCondition.Result disappeared = UiWaitCondition.matches(snapshot, "disappeared", target, null);
        assertFalse(disappeared.matched);
        assertEquals("ambiguous", disappeared.reason);
    }

    @Test public void visibleDoesNotTreatDisabledNodeAsAbsent() {
        UiWaitCondition.Snapshot snapshot = new UiWaitCondition.Snapshot(List.of(
                new UiWaitCondition.Node("submit", "button", "Submit", true, false, false, 1, 0, 7)), 7);
        SelectorResolver.Target target = new SelectorResolver.Target("submit", null, null, null);
        assertTrue(UiWaitCondition.matches(snapshot, "visible", target, null).matched);
        assertFalse(UiWaitCondition.matches(snapshot, "disappeared", target, null).matched);
    }

    @Test public void numericTargetIsStaleOutsideItsSnapshot() {
        UiWaitCondition.Snapshot snapshot = new UiWaitCondition.Snapshot(List.of(
                new UiWaitCondition.Node("submit", "button", "Submit", true, false, true, 1, 0, 7)), 42, 7);
        SelectorResolver.Target target = new SelectorResolver.Target(null, null, 1, 41);
        UiWaitCondition.Result result = UiWaitCondition.matches(snapshot, "visible", target, null);
        assertFalse(result.matched);
        assertEquals("stale", result.reason);
    }
}
