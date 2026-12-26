package dev.ashnazg.agent;

import java.util.ArrayList;
import java.util.List;
import org.json.JSONArray;
import org.json.JSONObject;

/** Hunt-only switches and time marks. flags=0, hold=80 and longHold=800 keep the shipped behaviour. */
final class Bench {
    static final int PACE = 1, QUIET_FROM_UP = 2, PRECISE = 4, SWIPE_PACE = 8, SWIPE_STOP = 16, SCROLL_QUIET = 32,
            ASYNC_DOWN = 64, ASYNC_UP = 128, POLL = 256, FRESH = 512;
    static volatile int flags, hold = 80, longHold = 800;
    static volatile long upCalledAtMs, swipeEndedAtMs;
    private static final List<Object[]> marks = new ArrayList<>();
    static boolean on(int bit) { return (flags & bit) != 0; }
    /** nanoTime and uptimeMillis share one clock on Android, so app logs can be compared directly. */
    static void mark(String name) {
        synchronized (marks) { if (marks.size() < 1500) marks.add(new Object[] {name, System.nanoTime() / 1e6}); }
    }
    static JSONObject drain() throws org.json.JSONException {
        JSONArray out = new JSONArray();
        synchronized (marks) {
            for (Object[] m : marks) out.put(new JSONArray().put(m[0]).put(Math.round((Double) m[1] * 100) / 100.0));
            marks.clear();
        }
        return new JSONObject().put("marks", out);
    }
}
