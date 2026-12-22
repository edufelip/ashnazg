package dev.ashnazg.agent;

import java.util.ArrayList;
import java.util.List;

/** Explicit same-window ancestry scopes; no coordinate or proximity inference. */
final class SelectorScope {
    enum Kind { ROW, DIALOG, ANCESTOR }

    static final class Spec {
        final Kind kind;
        final SelectorResolver.Target anchor;

        Spec(Kind kind, SelectorResolver.Target anchor) {
            if (kind == null || anchor == null || anchor.id != null || anchor.scope != null ||
                    (anchor.testId == null && anchor.text == null) || (anchor.testId != null && anchor.text != null))
                throw new IllegalArgumentException("scope anchor must be one semantic selector without nesting");
            this.kind = kind;
            this.anchor = anchor;
        }
    }

    static final class Node {
        final int id;
        final String selector;
        final String text;
        final String role;
        final int parentId;
        final int windowId;

        Node(int id, String selector, String role, int parentId, int windowId) {
            this(id, selector, selector, role, parentId, windowId);
        }

        Node(int id, String selector, String text, String role, int parentId, int windowId) {
            this.id = id; this.selector = selector; this.text = text; this.role = role;
            this.parentId = parentId; this.windowId = windowId;
        }
    }

    private SelectorScope() {}

    static int resolve(List<Node> nodes, SelectorResolver.Target target, int currentWindowId) {
        if (target == null || target.scope == null) throw new IllegalArgumentException("scope is required");
        List<Node> children = select(nodes, target);
        if (children.isEmpty()) throw new SelectorResolver.SelectorException(SelectorResolver.Failure.NOT_FOUND, "selector did not match a node");
        int scopedMatch = 0;
        for (Node child : children) {
            if (currentWindowId >= 0 && child.windowId != currentWindowId) continue;
            if (withinScope(nodes, child, target.scope)) scopedMatch = scopedMatch == 0 ? child.id : -1;
        }
        if (scopedMatch > 0) return scopedMatch;
        if (scopedMatch < 0) throw new SelectorResolver.SelectorException(SelectorResolver.Failure.AMBIGUOUS, "ambiguous: scoped selector matched multiple nodes");
        throw new SelectorResolver.SelectorException(SelectorResolver.Failure.NOT_FOUND, "scope anchor not found in target ancestry");
    }

    private static boolean withinScope(List<Node> nodes, Node child, Spec scope) {
        Node cursor = child;
        while (cursor.parentId != 0) {
            Node parent = find(nodes, cursor.parentId);
            if (parent == null || parent.windowId != child.windowId) break;
            if (matches(parent, scope.anchor)) return true;
            cursor = parent;
        }
        return false;
    }

    private static List<Node> select(List<Node> nodes, SelectorResolver.Target target) {
        List<Node> matches = new ArrayList<>();
        for (Node node : nodes) if (matches(node, target)) matches.add(node);
        return matches;
    }

    private static boolean matches(Node node, SelectorResolver.Target target) {
        if (target.testId != null) return SelectorResolver.matchesTestId(target.testId, node.selector);
        return target.text != null && target.text.equals(node.text);
    }

    private static Node find(List<Node> nodes, int id) {
        for (Node node : nodes) if (node.id == id) return node;
        return null;
    }
}
