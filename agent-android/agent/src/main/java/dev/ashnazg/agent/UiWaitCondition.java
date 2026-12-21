package dev.ashnazg.agent;

import java.util.ArrayList;
import java.util.List;

/** Pure semantic evaluator shared by explicit waits and action expectations. */
final class UiWaitCondition {
    static final long DEFAULT_TIMEOUT_MS = 2_000;
    static final long MAX_TIMEOUT_MS = 5_000;

    static final class Node {
        final String selector;
        final String testId;
        final String role;
        final String text;
        final boolean visible;
        final boolean focused;
        final boolean enabled;
        final int id;
        final int parentId;
        final int windowId;

        Node(String selector, String role, String text, boolean visible, boolean focused) {
            this(selector, role, text, visible, focused, true, 1);
        }

        Node(String selector, String role, String text, boolean visible, boolean focused,
             boolean enabled, int id) {
            this(selector, selector, role, text, visible, focused, enabled, id, 0, 0);
        }

        Node(String selector, String role, String text, boolean visible, boolean focused,
             boolean enabled, int id, int parentId, int windowId) {
            this(selector, selector, role, text, visible, focused, enabled, id, parentId, windowId);
        }

        Node(String selector, String testId, String role, String text, boolean visible, boolean focused,
             boolean enabled, int id, int parentId, int windowId) {
            this.selector = selector;
            this.testId = testId;
            this.role = role;
            this.text = text == null ? "" : text;
            this.visible = visible;
            this.focused = focused;
            this.enabled = enabled;
            this.id = id;
            this.parentId = parentId;
            this.windowId = windowId;
        }
    }

    static final class Snapshot {
        final List<Node> nodes;
        final int snapshotId;
        final int currentWindowId;

        Snapshot(List<Node> nodes) { this(nodes, -1, -1); }
        Snapshot(List<Node> nodes, int currentWindowId) { this(nodes, -1, currentWindowId); }
        Snapshot(List<Node> nodes, int snapshotId, int currentWindowId) {
            this.nodes = List.copyOf(nodes == null ? List.of() : nodes);
            this.snapshotId = snapshotId;
            this.currentWindowId = currentWindowId;
        }
    }

    static final class Result {
        final boolean matched;
        final String reason;
        final long elapsedMs;
        final Snapshot snapshot;

        Result(boolean matched, String reason, long elapsedMs, Snapshot snapshot) {
            this.matched = matched;
            this.reason = reason;
            this.elapsedMs = elapsedMs;
            this.snapshot = snapshot;
        }
    }

    private static final class MatchSet {
        final List<Node> nodes;
        final String failure;

        MatchSet(List<Node> nodes, String failure) {
            this.nodes = nodes;
            this.failure = failure;
        }
    }

    private UiWaitCondition() {}

    static Result matches(Snapshot snapshot, String condition, SelectorResolver.Target target, String value) {
        if (snapshot == null || condition == null || target == null)
            return new Result(false, "invalid", 0, snapshot);
        if (target.id != null && target.snapshotId != null && snapshot.snapshotId >= 0 &&
                target.snapshotId != snapshot.snapshotId)
            return new Result(false, "stale", 0, snapshot);

        MatchSet matchSet = matching(snapshot, target);
        if ("disappeared".equals(condition)) {
            if (matchSet.failure != null && !"not_found".equals(matchSet.failure))
                return new Result(false, matchSet.failure, 0, snapshot);
            return new Result(matchSet.nodes.isEmpty(), matchSet.nodes.isEmpty() ? "matched" : "not_disappeared",
                    0, snapshot);
        }
        if (!List.of("visible", "focused", "value").contains(condition))
            return new Result(false, "invalid", 0, snapshot);
        if (matchSet.failure != null)
            return new Result(false, matchSet.failure, 0, snapshot);
        if (matchSet.nodes.size() != 1)
            return new Result(false, matchSet.nodes.isEmpty() ? "not_found" : "ambiguous", 0, snapshot);
        Node node = matchSet.nodes.get(0);
        boolean matched = node.visible && switch (condition) {
            case "visible" -> true;
            case "focused" -> node.focused;
            case "value" -> value != null && value.equals(node.text);
            default -> false;
        };
        return new Result(matched, matched ? "matched" : "not_matched", 0, snapshot);
    }

    static Result timeout(long elapsedMs, Snapshot finalSnapshot) {
        return new Result(false, "timeout", Math.max(0, elapsedMs), finalSnapshot);
    }

    private static MatchSet matching(Snapshot snapshot, SelectorResolver.Target target) {
        if (target.scope != null) {
            List<SelectorScope.Node> scopedNodes = new ArrayList<>();
            for (Node node : snapshot.nodes)
                scopedNodes.add(new SelectorScope.Node(node.id, node.testId, node.text, node.role,
                        node.parentId, node.windowId));
            try {
                int selectedId = SelectorScope.resolve(scopedNodes, target, snapshot.currentWindowId);
                for (Node node : snapshot.nodes) if (node.id == selectedId)
                    return new MatchSet(List.of(node), null);
                return new MatchSet(List.of(), "not_found");
            } catch (SelectorResolver.SelectorException failure) {
                return new MatchSet(List.of(), failure.failure == SelectorResolver.Failure.AMBIGUOUS
                        ? "ambiguous" : "not_found");
            }
        }
        List<Node> matches = new ArrayList<>();
        for (Node node : snapshot.nodes) {
            boolean matchesSelector = target.id != null ? node.id == target.id :
                    target.testId != null ? SelectorResolver.matchesTestId(target.testId, node.testId) :
                            target.text != null && target.text.equals(node.text);
            if (matchesSelector) matches.add(node);
        }
        return new MatchSet(matches, null);
    }
}
