package dev.ashnazg.agent;

import org.junit.Test;
import java.util.List;
import static org.junit.Assert.*;

public class SelectorScopeTest {
    private static SelectorScope.Node node(int id, String selector, String role, int parentId) {
        return new SelectorScope.Node(id, selector, role, parentId, 7);
    }
    @Test public void selectsDuplicateChildOnlyInsideTheRequestedRow() {
        List<SelectorScope.Node> nodes = List.of(node(1, "row-a", "row", 0), node(2, "row-b", "row", 0),
                node(3, "delete", "button", 1), node(4, "delete", "button", 2));
        SelectorResolver.Target target = new SelectorResolver.Target("delete", null, null, null,
                new SelectorScope.Spec(SelectorScope.Kind.ROW, new SelectorResolver.Target("row-b", null, null, null)));
        assertEquals(4, SelectorScope.resolve(nodes, target, 7));
        assertThrows(SelectorResolver.SelectorException.class,
                () -> SelectorScope.resolve(nodes, target, 9));
    }

    @Test public void exactTextScopeMatchesTaggedAnchorText() {
        List<SelectorScope.Node> nodes = List.of(
                new SelectorScope.Node(1, "row-b", "Row B", "row", 0, 9),
                new SelectorScope.Node(2, "delete", "Delete", "button", 1, 9));
        SelectorResolver.Target target = new SelectorResolver.Target("delete", null, null, null,
                new SelectorScope.Spec(SelectorScope.Kind.ROW, new SelectorResolver.Target(null, "Row B", null, null)));
        assertEquals(2, SelectorScope.resolve(nodes, target, 9));
    }

    @Test public void duplicateScopedChildrenRemainAmbiguous() {
        List<SelectorScope.Node> nodes = List.of(
                new SelectorScope.Node(1, "row-a", "Row A", "row", 0, 9),
                new SelectorScope.Node(2, "delete", "Delete", "button", 1, 9),
                new SelectorScope.Node(3, "delete", "Delete again", "button", 1, 9));
        SelectorResolver.Target target = new SelectorResolver.Target("delete", null, null, null,
                new SelectorScope.Spec(SelectorScope.Kind.ROW, new SelectorResolver.Target("row-a", null, null, null)));
        try {
            SelectorScope.resolve(nodes, target, 9);
            fail("expected scoped ambiguity");
        } catch (SelectorResolver.SelectorException expected) {
            assertEquals(SelectorResolver.Failure.AMBIGUOUS, expected.failure);
        }
    }
}
