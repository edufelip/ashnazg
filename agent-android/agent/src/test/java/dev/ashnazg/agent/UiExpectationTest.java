package dev.ashnazg.agent;

import org.json.JSONObject;
import org.json.JSONArray;
import org.junit.Test;
import static org.junit.Assert.*;

public class UiExpectationTest {
    @Test public void visibleExpectationHasOneTargetAndFiniteTimeout() throws Exception {
        JSONObject json = new JSONObject() {
            @Override public Object opt(String key) {
                if ("visible".equals(key)) return new JSONObject() {
                    @Override public Object opt(String nested) { return "testId".equals(nested) ? "submit" : null; }
                    @Override public boolean has(String nested) { return "testId".equals(nested); }
                };
                if ("timeoutMs".equals(key)) return 750;
                return null;
            }
            @Override public boolean has(String key) { return "visible".equals(key) || "timeoutMs".equals(key); }
            @Override public JSONArray names() { return new JSONArray(); }
        };
        UiExpectation expectation = UiExpectation.parse(json);
        assertEquals("submit", expectation.target.testId);
        assertEquals(750, expectation.timeoutMs);
        try {
            JSONObject invalid = new JSONObject() {
                @Override public Object opt(String key) { return "visible".equals(key) ? json.opt("visible") : 5001; }
                @Override public boolean has(String key) { return true; }
                @Override public JSONArray names() { return new JSONArray(); }
            };
            UiExpectation.parse(invalid);
            fail("expected bounded timeout rejection");
        } catch (IllegalArgumentException expected) { }
    }

    @Test public void visibleExpectationRetainsItsScopedTarget() throws Exception {
        UiExpectation expectation = UiExpectation.parse(new JSONObject(
                "{\"visible\":{\"testId\":\"delete\",\"scope\":{\"row\":{\"text\":\"Row B\"}}}}"));
        assertNotNull(expectation.target.scope);
        assertEquals(SelectorScope.Kind.ROW, expectation.target.scope.kind);
        assertEquals("Row B", expectation.target.scope.anchor.text);
    }
}
