package dev.ashnazg.agent;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Bounded semantic postcondition accepted by one ui_act request. */
final class UiExpectation {
    static final long DEFAULT_TIMEOUT_MS = 2_000;
    static final long MAX_TIMEOUT_MS = 5_000;
    final SelectorResolver.Target target;
    final long timeoutMs;

    private UiExpectation(SelectorResolver.Target target, long timeoutMs) {
        this.target = target;
        this.timeoutMs = timeoutMs;
    }

    static UiExpectation parse(JSONObject json) throws JSONException {
        if (json == null) throw new IllegalArgumentException("expectation is required");
        JSONArray names = json.names();
        if (names != null) for (int i = 0; i < names.length(); i++) {
            String key = names.optString(i, "");
            if (!"visible".equals(key) && !"timeoutMs".equals(key))
                throw new IllegalArgumentException("unknown expectation field: " + key);
        }
        Object visibleValue = json.opt("visible");
        JSONObject visible = visibleValue instanceof JSONObject ? (JSONObject) visibleValue : null;
        if (visible == null) throw new IllegalArgumentException("expect.visible is required");
        SelectorResolver.Target target = SelectorResolver.parseTarget(visible);
        long timeout = json.has("timeoutMs") ? number(json, "timeoutMs") : DEFAULT_TIMEOUT_MS;
        if (timeout < 0 || timeout > MAX_TIMEOUT_MS)
            throw new IllegalArgumentException("expect.timeoutMs must be between 0 and 5000");
        return new UiExpectation(target, timeout);
    }

    private static long number(JSONObject json, String key) {
        Object value = json.opt(key);
        if (!(value instanceof Number)) throw new IllegalArgumentException(key + " must be an integer");
        double number = ((Number) value).doubleValue();
        if (!Double.isFinite(number) || number != Math.rint(number) || number < 0 || number > Long.MAX_VALUE)
            throw new IllegalArgumentException(key + " must be an integer");
        return ((Number) value).longValue();
    }
}
