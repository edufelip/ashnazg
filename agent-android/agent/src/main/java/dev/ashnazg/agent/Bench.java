package dev.ashnazg.agent;

import java.util.LinkedHashMap;
import java.util.Map;
import org.json.JSONObject;

/** Hunt-only phase timers and variant switch. flags=0 keeps the shipped code paths. */
final class Bench {
    static volatile int flags, strategy;
    /** Screenshot variant: base, jpeg:Q, pngfast:LEVEL:FILTER:THREADS. */
    static volatile String enc = "base";
    static volatile boolean cropFirst, splice;
    static final Map<String, long[]> phases = new LinkedHashMap<>();
    static boolean on(int bit) { return (flags & bit) != 0; }
    static long now() { return System.nanoTime(); }
    static void add(String name, long since) {
        synchronized (phases) { long[] v = phases.computeIfAbsent(name, k -> new long[2]); v[0] += System.nanoTime() - since; v[1]++; }
    }
    static void addNanos(String name, long nanos) {
        synchronized (phases) { long[] v = phases.computeIfAbsent(name, k -> new long[2]); v[0] += nanos; v[1]++; }
    }
    static JSONObject drain() throws org.json.JSONException {
        JSONObject out = new JSONObject();
        synchronized (phases) {
            for (Map.Entry<String, long[]> e : phases.entrySet())
                out.put(e.getKey(), new org.json.JSONArray().put(e.getValue()[0] / 1e6).put(e.getValue()[1]));
            phases.clear();
        }
        return out;
    }
}
