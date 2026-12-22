package dev.ashnazg.agent;

import org.json.JSONException;
import org.json.JSONObject;
import java.util.HashSet;
import java.util.Iterator;
import java.util.Set;
import java.nio.charset.StandardCharsets;
import java.util.regex.Pattern;

/** Small, transport-independent checks for the guest's explicit action scope. */
final class ActionScope {
    static final int VERSION = 1;
    private static final int MAX_EXPLORE_SELECTOR_BYTES = 384;
    private static final Pattern EXPLORE_NAME = Pattern.compile("[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}");
    private static final Pattern UUID_V4 = Pattern.compile(
            "[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}");

    static final class Foreground {
        final String packageName;
        final int windowId;

        Foreground(String packageName, int windowId) {
            this.packageName = packageName;
            this.windowId = windowId;
        }
    }

    static final class Request {
        final String packageName;
        final JSONObject params;

        Request(String packageName, JSONObject params) {
            this.packageName = packageName;
            this.params = params;
        }
    }

    static Request request(JSONObject wrapper) throws JSONException {
        requireKeys(wrapper, "package", "params");
        Object packageValue = wrapper.opt("package");
        Object paramsValue = wrapper.opt("params");
        if (!(packageValue instanceof String) || !validPackage((String) packageValue))
            throw new IllegalArgumentException("scope package is invalid");
        if (!(paramsValue instanceof JSONObject)) throw new IllegalArgumentException("scope params must be an object");
        return new Request((String) packageValue, (JSONObject) paramsValue);
    }

    static void requireEmpty(JSONObject params) throws JSONException {
        requireKeys(params);
    }

    static void validateExploreSnapshotParams(JSONObject params) throws JSONException {
        requireEmpty(params);
    }

    static void validateExploreTapParams(JSONObject params, String expectedPackage) throws JSONException {
        requireKeys(params, "action", "target", "observation");
        if (!(params.opt("action") instanceof String) || !"tap".equals(params.optString("action")))
            throw new IllegalArgumentException("exploration action is not permitted");
        Object observation = params.opt("observation");
        if (!(observation instanceof String) || !UUID_V4.matcher((String) observation).matches())
            throw new IllegalArgumentException("exploration observation is invalid");
        Object rawTarget = params.opt("target");
        if (!(rawTarget instanceof JSONObject)) throw new IllegalArgumentException("exploration target is invalid");
        JSONObject target = (JSONObject) rawTarget;
        requireKeys(target, "testId");
        Object rawTestId = target.opt("testId");
        if (!(rawTestId instanceof String) || !validExploreSelector((String) rawTestId, expectedPackage, false))
            throw new IllegalArgumentException("exploration target is invalid");
    }

    static boolean validExploreSelector(String selector, String expectedPackage, boolean composeTestTag) {
        if (selector == null || expectedPackage == null
                || selector.getBytes(StandardCharsets.UTF_8).length > MAX_EXPLORE_SELECTOR_BYTES)
            return false;
        // Compose and React Native can expose a test tag as a view ID.
        // Always compare the whole ID. Never derive an unqualified alias.
        if (EXPLORE_NAME.matcher(selector).matches()) return true;
        if (composeTestTag) return false;
        String prefix = expectedPackage + ":id/";
        return selector.startsWith(prefix) && EXPLORE_NAME.matcher(selector.substring(prefix.length())).matches();
    }

    static void validateSnapshotParams(JSONObject params) throws JSONException {
        requireKeys(params, "includeInvisible", "maxBytes", "trace");
        if (params.has("includeInvisible") && !(params.opt("includeInvisible") instanceof Boolean))
            throw new IllegalArgumentException("includeInvisible must be boolean");
        if (params.has("trace") && !Boolean.FALSE.equals(params.opt("trace")))
            throw new IllegalArgumentException("scope trace is not permitted");
        if (params.has("maxBytes")) validateMaxBytes(params.opt("maxBytes"));
    }

    static void validateActionParams(JSONObject params) throws JSONException {
        Object value = params.opt("action");
        if (!(value instanceof String)) throw new IllegalArgumentException("scope action is required");
        String action = (String) value;
        if (!action.equals("tap") && !action.equals("long_press") && !action.equals("type") && !action.equals("clear"))
            throw new IllegalArgumentException("scope action is not permitted");
        if (action.equals("type")) requireKeys(params, "action", "target", "text", "trace");
        else requireKeys(params, "action", "target", "trace");
        if (params.has("trace") && !Boolean.FALSE.equals(params.opt("trace")))
            throw new IllegalArgumentException("scope trace is not permitted");
        Object targetValue = params.opt("target");
        if (!(targetValue instanceof JSONObject)) throw new IllegalArgumentException("scope target must be an object");
        JSONObject target = (JSONObject) targetValue;
        requireKeys(target, "testId", "text", "scope");
        SelectorResolver.parseTarget(target);
        Object testId = target.opt("testId");
        Object text = target.opt("text");
        if ((testId == null || testId == JSONObject.NULL) == (text == null || text == JSONObject.NULL))
            throw new IllegalArgumentException("scope target needs exactly one semantic selector");
        Object selected = testId == null || testId == JSONObject.NULL ? text : testId;
        if (!(selected instanceof String) || ((String) selected).trim().isEmpty())
            throw new IllegalArgumentException("scope target selector is invalid");
        if (action.equals("type") && !(params.opt("text") instanceof String))
            throw new IllegalArgumentException("scope type text is required");
    }

    static boolean matches(Foreground expected, Foreground actual) {
        return expected != null && actual != null && expected.packageName.equals(actual.packageName)
                && expected.windowId == actual.windowId;
    }

    static void requireForeground(String expectedPackage, Foreground actual) {
        if (!validPackage(expectedPackage) || actual == null || !expectedPackage.equals(actual.packageName))
            throw new IllegalStateException("foreground scope mismatch");
    }

    static void requireTarget(Foreground foreground, String expectedPackage, String targetPackage, int targetWindowId) {
        if (!validPackage(expectedPackage) || foreground == null || !expectedPackage.equals(targetPackage)
                || !matches(foreground, new Foreground(targetPackage, targetWindowId)))
            throw new IllegalStateException("scoped target is no longer active");
    }

    private static boolean validPackage(String value) {
        if (value == null || value.isEmpty() || value.length() > 255) return false;
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            if (Character.isWhitespace(c) || Character.isISOControl(c)) return false;
        }
        return true;
    }

    private static void validateMaxBytes(Object value) {
        if (!(value instanceof Number)) throw new IllegalArgumentException("maxBytes must be an integer");
        double number = ((Number) value).doubleValue();
        if (!Double.isFinite(number) || number != Math.rint(number)
                || number < 32768 || number > 7500000)
            throw new IllegalArgumentException("maxBytes must be between 32768 and 7500000");
    }

    private static void requireKeys(JSONObject object, String... allowed) throws JSONException {
        if (object == null) throw new IllegalArgumentException("scope params must be an object");
        Set<String> expected = new HashSet<>();
        for (String key : allowed) expected.add(key);
        Iterator<String> keys = object.keys();
        while (keys.hasNext()) {
            String key = keys.next();
            if (!expected.contains(key)) throw new IllegalArgumentException("scope parameter is not permitted");
        }
    }
}
