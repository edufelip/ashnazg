package dev.ashnazg.agent;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;

/** Deterministic diff over caller-owned stable semantic keys. */
final class SemanticDiff {
    static final class Node {
        final String role, text;
        final boolean enabled, focused, selected;

        Node(String role, String text, boolean enabled, boolean focused, boolean selected) {
            this.role = role == null ? "" : role;
            this.text = text == null ? "" : text;
            this.enabled = enabled;
            this.focused = focused;
            this.selected = selected;
        }

        @Override public boolean equals(Object value) {
            if (!(value instanceof Node other)) return false;
            return role.equals(other.role) && text.equals(other.text) && enabled == other.enabled &&
                    focused == other.focused && selected == other.selected;
        }

        @Override public int hashCode() {
            int result = role.hashCode();
            result = 31 * result + text.hashCode();
            result = 31 * result + (enabled ? 1 : 0);
            result = 31 * result + (focused ? 1 : 0);
            return 31 * result + (selected ? 1 : 0);
        }
    }

    static final class Result {
        private final List<String> added, removed, changed;
        private final Map<String, Node> before, after;

        Result(List<String> added, List<String> removed, List<String> changed,
               Map<String, Node> before, Map<String, Node> after) {
            this.added = List.copyOf(added); this.removed = List.copyOf(removed); this.changed = List.copyOf(changed);
            this.before = before; this.after = after;
        }

        List<String> addedKeys() { return added; }
        List<String> removedKeys() { return removed; }
        List<String> changedKeys() { return changed; }

        JSONObject toJson() throws JSONException {
            JSONArray add = new JSONArray(), remove = new JSONArray(), update = new JSONArray();
            for (String key : added) add.put(nodeJson(key, after.get(key)));
            for (String key : removed) remove.put(new JSONObject().put("key", key));
            for (String key : changed) update.put(new JSONObject().put("key", key)
                    .put("before", nodeJson(key, before.get(key)))
                    .put("after", nodeJson(key, after.get(key))));
            return new JSONObject().put("added", add).put("removed", remove).put("changed", update);
        }

        private static JSONObject nodeJson(String key, Node node) throws JSONException {
            return new JSONObject().put("key", key).put("role", node.role).put("text", node.text)
                    .put("enabled", node.enabled).put("focused", node.focused).put("selected", node.selected);
        }
    }

    private SemanticDiff() {}

    static Result compute(Map<String, Node> before, Map<String, Node> after) {
        Map<String, Node> oldMap = before == null ? Map.of() : before;
        Map<String, Node> newMap = after == null ? Map.of() : after;
        List<String> added = new ArrayList<>(), removed = new ArrayList<>(), changed = new ArrayList<>();
        for (String key : newMap.keySet()) {
            if (!oldMap.containsKey(key)) added.add(key);
            else if (!newMap.get(key).equals(oldMap.get(key))) changed.add(key);
        }
        for (String key : oldMap.keySet()) if (!newMap.containsKey(key)) removed.add(key);
        Collections.sort(added); Collections.sort(removed); Collections.sort(changed);
        return new Result(added, removed, changed, oldMap, newMap);
    }
}
