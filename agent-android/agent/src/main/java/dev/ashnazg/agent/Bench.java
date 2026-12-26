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
    /** Navigation switches: stop a walk whose window generation changed; check the window before the walk; rest after slow walks; full reads only at both ends. */
    static final int ABORT = 16, PRE = 32, PACE = 64, ENDS = 128;
    /** Diagnosis only: no reads for 400 ms after the dispatch, to see if our reads slow the app down. */
    static final int HOLD = 256;
    private static org.json.JSONArray nav = new org.json.JSONArray();
    /** [what, began, ended] on SystemClock.elapsedRealtime, the clock that the test app uses too. */
    static void nav(String what, long began) { synchronized (phases) { nav.put(new org.json.JSONArray().put(what).put(began).put(android.os.SystemClock.elapsedRealtime())); } }
    static org.json.JSONArray drainNav() { synchronized (phases) { org.json.JSONArray out = nav; nav = new org.json.JSONArray(); return out; } }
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
