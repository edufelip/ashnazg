package dev.ashnazg.agent;

import org.junit.Test;
import static org.junit.Assert.*;

public class ProvidedNodeTest {
    private static long id(int view, int virtual) { return ((long) virtual << 32) | view; }

    @Test public void aViewIsNotVirtual() {
        assertFalse(ProvidedNode.isVirtual(id(0, -1)));
        assertFalse(ProvidedNode.isVirtual(id(Integer.MAX_VALUE - 1, -1)));
    }

    @Test public void aProvidersNodesAreVirtual() {
        assertTrue(ProvidedNode.isVirtual(id(12, 0)));
        assertTrue(ProvidedNode.isVirtual(id(12, 7)));
        assertTrue(ProvidedNode.isVirtual(id(12, -2)));
    }

    @Test public void anUndefinedNodeIsNotTrusted() {
        assertTrue(ProvidedNode.isVirtual(id(Integer.MAX_VALUE, Integer.MAX_VALUE)));
    }
}
