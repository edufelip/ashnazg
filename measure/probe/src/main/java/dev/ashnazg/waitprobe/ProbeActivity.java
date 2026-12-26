package dev.ashnazg.waitprobe;

import android.app.Activity;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.util.Log;
import android.view.View;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import java.util.Random;

/**
 * Measurement only. "Start" begins a round: the result shows "Working n" and later "Ready n".
 * mode=read: the change is triggered by the agent reading the screen, so it lands during a snapshot.
 * mode=time: the change comes at a random moment, like data from a network. It does not know about snapshots.
 */
public final class ProbeActivity extends Activity {
    private final Handler handler = new Handler(Looper.getMainLooper());
    private TextView result, busy, ticker;
    private int round, ticks;
    private boolean armed;
    private Random random;

    private int number(String key, int fallback) {
        Uri u = getIntent().getData(); String v = u == null ? null : u.getQueryParameter(key);
        return v == null ? fallback : Integer.parseInt(v);
    }
    private void note(String what) { Log.i("WAITPROBE", "run=" + number("run", 0) + " round=" + round + " t=" + SystemClock.uptimeMillis() + " " + what); }

    private void change(int current) {
        if (current != round) return;
        result.setText("Ready " + current);
        note("change");
        int hold = number("hold", 0);
        // A message that goes away again by itself.
        if (hold > 0) handler.postDelayed(() -> { if (current == round) { result.setText("Gone " + current); note("gone"); } }, hold);
    }

    private void start() {
        int current = ++round;
        result.setText("Working " + current);
        note("start");
        if (number("read", 0) == 1) {
            int arm = number("arm", 0);
            if (arm == 0) armed = true;
            // The label change makes the next snapshot read the app instead of the accessibility cache.
            else handler.postDelayed(() -> { busy.setText("Armed " + current); armed = true; note("armed"); }, arm);
        } else {
            busy.setVisibility(View.VISIBLE);
            int first = 50 + random.nextInt(1451), gap = number("steps", 1) == 2 ? random.nextInt(201) : 0;
            if (number("steps", 1) == 2) handler.postDelayed(() -> { busy.setVisibility(View.INVISIBLE); note("step"); }, first);
            handler.postDelayed(() -> change(current), first + gap);
        }
    }

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        random = new Random(number("seed", 1));
        LinearLayout root = new LinearLayout(this) {
            @Override public boolean onRequestSendAccessibilityEvent(View child, AccessibilityEvent event) {
                note("event");
                return super.onRequestSendAccessibilityEvent(child, event);
            }
        };
        root.setOrientation(LinearLayout.VERTICAL); root.setPadding(20, 200, 20, 150);
        Button start = new Button(this); start.setAllCaps(false); start.setText("Start"); start.setOnClickListener(v -> start());
        root.addView(start);
        result = new TextView(this); result.setText("Idle"); root.addView(result);
        busy = new TextView(this); busy.setText("Loading"); root.addView(busy);
        ticker = new TextView(this); ticker.setText("Tick 0"); root.addView(ticker);
        ScrollView scroll = new ScrollView(this);
        LinearLayout list = new LinearLayout(this); list.setOrientation(LinearLayout.VERTICAL);
        for (int i = 0, count = number("rows", 10); i < count; i++) {
            // at: which row's read triggers the change. The result, at the top, was read before any of them.
            TextView row = i != number("at", 0) ? new TextView(this) : new TextView(this) {
                @Override public void onInitializeAccessibilityNodeInfo(AccessibilityNodeInfo info) {
                    super.onInitializeAccessibilityNodeInfo(info);
                    if (!armed) return;
                    armed = false;
                    note("read");
                    int current = round;
                    handler.postDelayed(() -> change(current), random.nextInt(6));
                }
            };
            row.setText("Row " + i); row.setPadding(0, 30, 0, 30); list.addView(row);
        }
        scroll.addView(list);
        root.addView(scroll, new LinearLayout.LayoutParams(-1, 0, 1f));
        int tick = number("tick", 0);
        if (tick > 0) handler.post(new Runnable() {
            @Override public void run() {
                // raw=1 sends an event every time; text changes are limited by Android to about 10 a second.
                if (number("raw", 0) == 1) ticker.sendAccessibilityEvent(AccessibilityEvent.TYPE_VIEW_SELECTED);
                else ticker.setText("Tick " + ++ticks);
                handler.postDelayed(this, tick);
            }
        });
        setContentView(root);
    }
}
