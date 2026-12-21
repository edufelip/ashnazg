package dev.ashnazg.agent;

import java.util.ArrayList;
import java.util.List;

final class SelectorResolver {
    enum Failure { INVALID_SELECTOR, STALE, NOT_FOUND, AMBIGUOUS, DISABLED }
    static final class SelectorException extends RuntimeException {
        final Failure failure;
        final boolean preInputInvalidation;
        SelectorException(Failure failure, String message) { this(failure, message, false); }
        SelectorException(Failure failure, String message, boolean preInputInvalidation) {
            super(message); this.failure = failure; this.preInputInvalidation = preInputInvalidation;
        }
    }
    static final class Node {
        final int id;
        final String testId;
        final String text;
        final boolean enabled;
        Node(int id, String testId, String text, boolean enabled) {
            this.id = id; this.testId = emptyToNull(testId); this.text = emptyToNull(text); this.enabled = enabled;
        }
    }
    static final class Target {
        final String testId;
        final String text;
        final Integer id;
        final Integer snapshotId;
        final SelectorScope.Spec scope;
        Target(String testId, String text, Integer id, Integer snapshotId) {
            this(testId, text, id, snapshotId, null);
        }
        Target(String testId, String text, Integer id, Integer snapshotId, SelectorScope.Spec scope) {
            this.testId = emptyToNull(testId); this.text = emptyToNull(text); this.id = id; this.snapshotId = snapshotId;
            this.scope = scope;
        }
    }

    static Node resolve(List<Node> nodes, Target target, int currentSnapshotId) {
        if (target == null) throw invalid();
        int selectorCount = (target.testId != null ? 1 : 0) + (target.text != null ? 1 : 0) + (target.id != null ? 1 : 0);
        if (selectorCount != 1 || (target.id != null && target.snapshotId == null) ||
                (target.id == null && target.snapshotId != null)) throw invalid();
        if (target.id != null && target.snapshotId == null) throw invalid();
        if (target.id != null && target.snapshotId != currentSnapshotId) {
            throw new SelectorException(Failure.STALE, "stale target snapshotId");
        }
        List<Node> matches = new ArrayList<>();
        for (Node node : nodes) {
            boolean match = target.id != null ? node.id == target.id :
                    target.testId != null ? matchesTestId(target.testId, node.testId) : target.text.equals(node.text);
            if (match) matches.add(node);
        }
        if (matches.isEmpty()) throw new SelectorException(Failure.NOT_FOUND, "selector did not match a node");
        if (matches.size() != 1) throw new SelectorException(Failure.AMBIGUOUS, "ambiguous: selector matched multiple nodes");
        if (!matches.get(0).enabled) throw new SelectorException(Failure.DISABLED, "target node is disabled");
        return matches.get(0);
    }

    static String normalizeId(String id) {
        if (id == null) return null;
        int colon = id.lastIndexOf(':');
        int slash = id.lastIndexOf('/');
        return id.substring(Math.max(colon, slash) + 1);
    }
    static boolean matchesTestId(String selector, String nodeTestId) {
        if (nodeTestId == null) return false;
        if (selector.contains(":id/")) return selector.equals(nodeTestId);
        return selector.equals(normalizeId(nodeTestId));
    }
    static Target parseTarget(org.json.JSONObject json) {
        if (json == null) throw new IllegalArgumentException("target is required");
        org.json.JSONArray names = json.names();
        if (names != null) for (int i = 0; i < names.length(); i++) {
            String key = names.optString(i, "");
            if (!List.of("testId", "text", "id", "snapshotId", "scope").contains(key))
                throw new IllegalArgumentException("unknown target field: " + key);
        }
        String testId = json.has("testId") ? string(json, "testId") : null;
        String text = json.has("text") ? string(json, "text") : null;
        Integer id = json.has("id") ? integer(json, "id") : null;
        Integer snapshotId = json.has("snapshotId") ? integer(json, "snapshotId") : null;
        SelectorScope.Spec scope = null;
        if (json.has("scope")) {
            org.json.JSONObject scopeJson = json.optJSONObject("scope");
            if (scopeJson == null) throw new IllegalArgumentException("scope must be an object");
            org.json.JSONArray scopeNames = scopeJson.names();
            if (scopeNames == null || scopeNames.length() != 1)
                throw new IllegalArgumentException("scope must contain exactly one anchor");
            String kind = scopeNames.optString(0, "");
            org.json.JSONObject anchorJson = scopeJson.optJSONObject(kind);
            if (anchorJson == null) throw new IllegalArgumentException("scope anchor must be an object");
            SelectorResolver.Target anchor = parseTarget(anchorJson);
            if (anchor.id != null || anchor.snapshotId != null || anchor.scope != null)
                throw new IllegalArgumentException("scope anchors only support one semantic selector");
            SelectorScope.Kind scopeKind;
            try { scopeKind = SelectorScope.Kind.valueOf(kind.toUpperCase(java.util.Locale.ROOT)); }
            catch (IllegalArgumentException e) { throw new IllegalArgumentException("scope must be row, dialog, or ancestor"); }
            scope = new SelectorScope.Spec(scopeKind, anchor);
        }
        int selectors = (testId != null ? 1 : 0) + (text != null ? 1 : 0) + (id != null ? 1 : 0);
        if (selectors != 1 || (id != null) != (snapshotId != null) || (scope != null && id != null))
            throw invalid();
        return new Target(testId, text, id, snapshotId, scope);
    }
    private static String string(org.json.JSONObject json, String key) {
        Object value = json.opt(key);
        if (!(value instanceof String)) throw new IllegalArgumentException(key + " must be a string");
        return (String) value;
    }
    private static Integer integer(org.json.JSONObject json, String key) {
        Object value = json.opt(key);
        if (!(value instanceof Number)) throw new IllegalArgumentException(key + " must be an integer");
        double number = ((Number) value).doubleValue();
        if (!Double.isFinite(number) || number != Math.rint(number) || number < Integer.MIN_VALUE || number > Integer.MAX_VALUE)
            throw new IllegalArgumentException(key + " must be an integer");
        return ((Number) value).intValue();
    }
    private static SelectorException invalid() { return new SelectorException(Failure.INVALID_SELECTOR, "exactly one selector is required; numeric IDs require the matching snapshotId"); }
    private static String emptyToNull(String value) { return value == null || value.isEmpty() ? null : value; }
}
