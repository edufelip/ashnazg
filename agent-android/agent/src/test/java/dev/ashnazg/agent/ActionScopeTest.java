package dev.ashnazg.agent;

import org.json.JSONObject;
import org.junit.Test;
import java.util.concurrent.atomic.AtomicInteger;
import static org.junit.Assert.*;

public class ActionScopeTest {
    @Test public void wrapperRequiresOnlyPackageAndParams() throws Exception {
        ActionScope.Request request = ActionScope.request(new JSONObject()
                .put("package", "dev.example.app")
                .put("params", new JSONObject().put("includeInvisible", false)));
        assertEquals("dev.example.app", request.packageName);
        assertFalse(request.params.optBoolean("includeInvisible", true));
        assertThrows(IllegalArgumentException.class, () -> ActionScope.request(new JSONObject()
                .put("package", "dev.example.app").put("params", new JSONObject()).put("extra", true)));
    }

    @Test public void snapshotAllowsOnlyBoundedReadOptions() throws Exception {
        ActionScope.validateSnapshotParams(new JSONObject()
                .put("includeInvisible", false).put("maxBytes", 32768).put("trace", false));
        assertThrows(IllegalArgumentException.class, () -> ActionScope.validateSnapshotParams(new JSONObject()
                .put("sinceSnapshotId", 1)));
        assertThrows(IllegalArgumentException.class, () -> ActionScope.validateSnapshotParams(new JSONObject()
                .put("trace", true)));
    }

    @Test public void actionAllowsSemanticScopedTargetsButNoMutationExtensions() throws Exception {
        ActionScope.validateActionParams(new JSONObject().put("action", "tap")
                .put("target", new JSONObject().put("testId", "save")
                        .put("scope", new JSONObject().put("row", new JSONObject().put("text", "Row")))));
        ActionScope.validateActionParams(new JSONObject().put("action", "type")
                .put("target", new JSONObject().put("text", "Name")).put("text", "Ada").put("trace", false));
        assertThrows(IllegalArgumentException.class, () -> ActionScope.validateActionParams(new JSONObject()
                .put("action", "deep_link").put("text", "example://outside")));
        assertThrows(IllegalArgumentException.class, () -> ActionScope.validateActionParams(new JSONObject()
                .put("action", "tap").put("target", new JSONObject().put("id", 2).put("snapshotId", 1))));
        assertThrows(IllegalArgumentException.class, () -> ActionScope.validateActionParams(new JSONObject()
                .put("action", "tap").put("target", new JSONObject().put("testId", "save"))
                .put("expect", new JSONObject())));
    }

    @Test public void wrongForegroundPackageOrWindowFailsClosed() {
        ActionScope.Foreground expected = new ActionScope.Foreground("dev.example.app", 8);
        assertTrue(ActionScope.matches(expected, new ActionScope.Foreground("dev.example.app", 8)));
        assertFalse(ActionScope.matches(expected, new ActionScope.Foreground("dev.other.app", 8)));
        assertFalse(ActionScope.matches(expected, new ActionScope.Foreground("dev.example.app", 9)));
        assertThrows(IllegalStateException.class, () -> ActionScope.requireTarget(expected,
                "dev.example.app", "dev.other.app", 8));
        assertThrows(IllegalStateException.class, () -> ActionScope.requireTarget(expected,
                "dev.example.app", "dev.example.app", 9));
    }

    @Test public void foregroundRaceLeavesMutationAtZero() {
        ActionScope.Foreground expected = new ActionScope.Foreground("dev.example.app", 8);
        ActionScope.Foreground current = new ActionScope.Foreground("dev.other.app", 8);
        AtomicInteger mutations = new AtomicInteger();
        try {
            ActionScope.requireForeground(expected.packageName, current);
            mutations.incrementAndGet();
            fail("foreground change must stop dispatch");
        } catch (IllegalStateException expectedFailure) {
            assertEquals(0, mutations.get());
        }
    }
}
