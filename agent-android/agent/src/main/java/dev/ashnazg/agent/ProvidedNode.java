package dev.ashnazg.agent;

import android.graphics.Rect;
import android.view.accessibility.AccessibilityNodeInfo;
import java.lang.reflect.Method;

/**
 * Tells nodes that Android's own View code describes from nodes that an AccessibilityNodeProvider makes up.
 * Views report their changes to every client. A provider may not: Compose skips it when UiAutomation is the only one.
 */
final class ProvidedNode {
    private static final int HOST_VIEW_ID = -1;
    private static final Method SOURCE_ID = sourceId();

    private ProvidedNode() {}

    /** When in doubt the answer is yes, which costs a slower read and never an old one. */
    static boolean matches(AccessibilityNodeInfo node) {
        if (SOURCE_ID == null) return true;
        try {
            if (isVirtual((Long) SOURCE_ID.invoke(node))) return true;
        } catch (ReflectiveOperationException | RuntimeException error) {
            return true;
        }
        // The provider's host has no virtual ID, and an empty one has no virtual children either.
        // View always fills in both rectangles. Compose fills in only the one on screen.
        Rect bounds = new Rect();
        node.getBoundsInParent(bounds);
        if (!bounds.isEmpty()) return false;
        node.getBoundsInScreen(bounds);
        return !bounds.isEmpty();
    }

    /** The upper half of a source ID is the virtual descendant, or -1 for the view itself. */
    static boolean isVirtual(long sourceNodeId) { return (int) (sourceNodeId >> 32) != HOST_VIEW_ID; }

    private static Method sourceId() {
        // Not in the SDK, but on Android's list of hidden methods that every app may call.
        try { return AccessibilityNodeInfo.class.getMethod("getSourceNodeId"); }
        catch (ReflectiveOperationException | RuntimeException error) { return null; }
    }
}
