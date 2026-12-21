package dev.ashnazg.agent;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.Deque;

/** Byte budget for a valid prefix of a semantic snapshot. */
final class SnapshotBudget {
    static final int MIN_BYTES = 32 * 1024;
    static final int MAX_BYTES = 7_500_000;
    private final int requestedBytes;
    private final Deque<Integer> acceptedNodeBytes = new ArrayDeque<>();
    private int usedBytes;
    private int responseBytes = -1;
    private boolean truncated;

    SnapshotBudget(int requestedBytes) {
        if (requestedBytes <= 0) throw new IllegalArgumentException("requested bytes must be positive");
        this.requestedBytes = requestedBytes;
    }

    boolean accept(int encodedNodeBytes) {
        if (encodedNodeBytes < 0 || usedBytes > requestedBytes - encodedNodeBytes) {
            truncated = true;
            return false;
        }
        usedBytes += encodedNodeBytes;
        acceptedNodeBytes.addLast(encodedNodeBytes);
        return true;
    }

    boolean removeLastNode() {
        if (acceptedNodeBytes.isEmpty()) return false;
        usedBytes -= acceptedNodeBytes.removeLast();
        responseBytes = -1;
        return true;
    }

    boolean responseFits(int encodedResponseBytes) {
        if (encodedResponseBytes < 0 || encodedResponseBytes > requestedBytes) {
            truncated = true;
            return false;
        }
        responseBytes = encodedResponseBytes;
        return true;
    }

    void markTruncated() { truncated = true; }

    int requestedBytes() { return requestedBytes; }
    int usedBytes() { return responseBytes >= 0 ? responseBytes : usedBytes; }
    boolean truncated() { return truncated; }
    String reason() { return truncated ? "response_budget" : null; }

    /** Include optional diff and trace data in the final UTF-8 byte count. */
    static boolean fitResponse(JSONObject response, JSONArray fullNodes, long maxBytes) throws JSONException {
        JSONObject budget = response.getJSONObject("budget");
        boolean clipped = false;
        while (true) {
            int bytes = response.toString().getBytes(StandardCharsets.UTF_8).length;
            if (bytes <= maxBytes) {
                if (budget.getInt("usedBytes") == bytes) return clipped;
                budget.put("usedBytes", bytes);
                continue;
            }
            // Never emit a partial delta that a consumer could apply as complete.
            if (!response.has("nodes")) {
                long base = response.getJSONObject("diff").getLong("baseSnapshotId");
                response.put("nodes", fullNodes).put("diff", new JSONObject().put("mode", "full")
                        .put("baseSnapshotId", base).put("reason", "delta_budget").put("recovery", "full"));
                continue;
            }
            if (fullNodes.length() == 0) throw new IllegalStateException("snapshot metadata exceeds maxBytes");
            fullNodes.remove(fullNodes.length() - 1);
            budget.put("truncated", true).put("reason", "response_budget");
            response.put("truncated", true);
            clipped = true;
        }
    }
}
