package dev.ashnazg.agent;

import org.junit.Test;
import static org.junit.Assert.*;

public class SnapshotBudgetTest {
    @Test public void oversizedDeltaFallsBackAndCountsTraceAndUtf8() throws Exception {
        org.json.JSONArray nodes = new org.json.JSONArray().put("label").put("界".repeat(200));
        org.json.JSONObject response = new org.json.JSONObject()
                .put("trace", new org.json.JSONObject().put("phases", new org.json.JSONArray()))
                .put("budget", new org.json.JSONObject().put("usedBytes", 0))
                .put("diff", new org.json.JSONObject().put("mode", "delta")
                        .put("baseSnapshotId", 7).put("added", "界".repeat(300)));
        assertTrue(SnapshotBudget.fitResponse(response, nodes, 512));
        assertEquals("full", response.getJSONObject("diff").getString("mode"));
        assertEquals(1, response.getJSONArray("nodes").length());
        int bytes = response.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8).length;
        assertTrue(bytes <= 512);
        assertEquals(bytes, response.getJSONObject("budget").getInt("usedBytes"));
        assertTrue(response.getBoolean("truncated"));
    }

    @Test public void stopsBeforeTheNextNodeAndExplainsTheTruncation() {
        SnapshotBudget budget = new SnapshotBudget(64);
        assertTrue(budget.accept(40));
        assertFalse(budget.accept(40));
        assertEquals("response_budget", budget.reason());
        assertEquals(40, budget.usedBytes());
    }

    @Test public void recordsTheFinalResponseBytesSeparatelyFromNodeAccounting() {
        SnapshotBudget budget = new SnapshotBudget(128);
        assertTrue(budget.accept(40));
        assertTrue(budget.responseFits(96));
        assertEquals(96, budget.usedBytes());
        assertFalse(budget.responseFits(129));
        assertTrue(budget.truncated());
    }
}
