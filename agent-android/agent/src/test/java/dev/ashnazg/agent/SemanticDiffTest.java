package dev.ashnazg.agent;

import org.junit.Test;
import org.json.JSONObject;
import java.util.Map;
import static org.junit.Assert.*;

public class SemanticDiffTest {
    private static SemanticDiff.Node node(String text, boolean enabled) {
        return new SemanticDiff.Node("button", text, enabled, false, false);
    }
    @Test public void reportsAddedRemovedAndChangedNodesByStableKey() {
        Map<String, SemanticDiff.Node> before = Map.of("testId:row-1:1", node("Old", true));
        Map<String, SemanticDiff.Node> after = Map.of("testId:row-1:1", node("New", true), "testId:row-2:1", node("Second", true));
        SemanticDiff.Result result = SemanticDiff.compute(before, after);
        assertEquals(java.util.List.of("testId:row-2:1"), result.addedKeys());
        assertEquals(java.util.List.of(), result.removedKeys());
        assertEquals(java.util.List.of("testId:row-1:1"), result.changedKeys());
    }

    @Test public void changedNodesCarryEveryFieldNeededForRecovery() throws Exception {
        Map<String, SemanticDiff.Node> before = Map.of(
                "testId:row-1:1", new SemanticDiff.Node("button", "Old", true, false, false));
        Map<String, SemanticDiff.Node> after = Map.of(
                "testId:row-1:1", new SemanticDiff.Node("switch", "Old", false, true, true));

        JSONObject changed = SemanticDiff.compute(before, after).toJson()
                .getJSONArray("changed").getJSONObject(0);
        assertEquals("testId:row-1:1", changed.getString("key"));
        assertEquals("button", changed.getJSONObject("before").getString("role"));
        assertTrue(changed.getJSONObject("before").getBoolean("enabled"));
        assertEquals("switch", changed.getJSONObject("after").getString("role"));
        assertFalse(changed.getJSONObject("after").getBoolean("enabled"));
        assertTrue(changed.getJSONObject("after").getBoolean("focused"));
        assertTrue(changed.getJSONObject("after").getBoolean("selected"));
    }
}
