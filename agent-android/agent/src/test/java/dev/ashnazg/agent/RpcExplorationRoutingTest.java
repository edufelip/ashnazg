package dev.ashnazg.agent;

import org.junit.Test;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

/** The host asks for foreground scope before each live tap; that read must not consume the token. */
public class RpcExplorationRoutingTest {
    @Test public void snapshotForegroundTapKeepsTheObservationSlot() {
        boolean observationPending = false;
        for (String method : new String[]{"scoped_explore_snapshot", "scope_foreground", "scoped_explore_tap"}) {
            if (RpcServer.invalidatesExploration(method)) observationPending = false;
            if ("scoped_explore_snapshot".equals(method)) observationPending = true;
        }
        assertTrue("scope_foreground must preserve the live observation", observationPending);
        assertFalse(RpcServer.invalidatesExploration("scoped_explore_snapshot"));
        assertFalse(RpcServer.invalidatesExploration("scope_foreground"));
        assertFalse(RpcServer.invalidatesExploration("scoped_explore_tap"));
        assertTrue(RpcServer.invalidatesExploration("scoped_ui_snapshot"));
        assertTrue(RpcServer.invalidatesExploration("ui_act"));
    }
}
