package dev.ashnazg.bigtree;

import android.app.Activity;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.view.View;
import android.view.accessibility.AccessibilityNodeInfo;
import android.widget.LinearLayout;
import java.util.StringJoiner;
import java.util.ArrayList;
import java.util.List;

/** When the screen really changed, on SystemClock.elapsedRealtime, and a text that changes without any event. */
final class Probe {
    private static final List<String> marks = new ArrayList<>();
    static volatile String silent = "calm";
    /** Moments after the next screen is first drawn: silent change, and back again if greater than zero, and slow content. */
    static volatile int changeAt = -1, backAfter = -1, loadAt = -1;
    private static final Handler handler = new Handler(Looper.getMainLooper());

    static synchronized void mark(String what) { marks.add(what + ":" + SystemClock.elapsedRealtime()); }
    static synchronized String drain() {
        StringJoiner out = new StringJoiner(",");
        for (String m : marks) out.add(m);
        marks.clear();
        return out.length() == 0 ? "-" : out.toString();
    }

    static View silentView(Activity a) {
        View v = new View(a) {
            @Override public void onInitializeAccessibilityNodeInfo(AccessibilityNodeInfo info) {
                super.onInitializeAccessibilityNodeInfo(info);
                info.setText("Silent " + silent);
            }
        };
        v.setMinimumHeight(20); v.setClickable(true); v.setLayoutParams(new LinearLayout.LayoutParams(-1, 20));
        return v;
    }

    /** Runs the plan once the view has been drawn. */
    static void onDrawn(View view, String name, Runnable load) {
        view.getViewTreeObserver().addOnDrawListener(new android.view.ViewTreeObserver.OnDrawListener() {
            boolean seen;
            @Override public void onDraw() {
                if (seen) return;
                seen = true;
                mark(name + ".drawn");
                int change = changeAt, back = backAfter, slow = loadAt;
                changeAt = backAfter = loadAt = -1;
                if (change >= 0) handler.postDelayed(() -> { silent = "changed"; mark("change"); }, change);
                if (change >= 0 && back > 0) handler.postDelayed(() -> { silent = "calm"; mark("change"); }, change + back);
                if (slow >= 0) handler.postDelayed(() -> { load.run(); mark("change"); }, slow);
            }
        });
    }
}
