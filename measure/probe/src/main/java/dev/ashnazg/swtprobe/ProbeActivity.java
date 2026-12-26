package dev.ashnazg.swtprobe;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.util.Log;
import android.view.MotionEvent;
import android.view.View;
import android.view.accessibility.AccessibilityEvent;
import android.view.inputmethod.InputMethodManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

/**
 * Measurement only. A touch that is on neither button counts as a miss. Each move, touch and
 * accessibility event of a screen is logged with its uptime, so a silent move can be shown to be silent.
 */
public final class ProbeActivity extends Activity {
    private static int hits, misses;
    private static ProbeActivity previous;
    private TextView status;
    private Button go, next;
    private EditText input;

    private String text(String key) { Uri u = getIntent().getData(); return u == null ? null : u.getQueryParameter(key); }
    private int number(String key, int fallback) { String v = text(key); return v == null ? fallback : Integer.parseInt(v); }
    private void note(String what) { Log.i("SWT", "run=" + text("run") + " t=" + SystemClock.uptimeMillis() + " " + what); }
    private void show() { status.setText("Hits " + hits + " Misses " + misses); }

    private static boolean on(View view, float x, float y) {
        int[] at = new int[2];
        view.getLocationOnScreen(at);
        return x >= at[0] && x < at[0] + view.getWidth() && y >= at[1] && y < at[1] + view.getHeight();
    }

    @Override public boolean dispatchTouchEvent(MotionEvent event) {
        if (event.getActionMasked() == MotionEvent.ACTION_DOWN) {
            float x = event.getRawX(), y = event.getRawY();
            boolean target = on(go, x, y) || on(next, x, y);
            note("down on=" + target);
            if (!target) { misses++; status.post(this::show); }
        }
        return super.dispatchTouchEvent(event);
    }

    @Override protected void onResume() { super.onResume(); show(); }

    private void move(int to, int durationMs, String name) {
        note(name);
        go.animate().translationY(to).setDuration(durationMs).start();
    }

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        note("create");
        if (number("reset", 0) == 1) {
            hits = 0; misses = 0;
            // Keep one screen, so timers of an earlier sample cannot disturb this one.
            if (previous != null) previous.finish();
        }
        previous = this;
        LinearLayout root = new LinearLayout(this) {
            @Override public boolean onRequestSendAccessibilityEvent(View child, AccessibilityEvent event) {
                note("event type=" + event.getEventType());
                return super.onRequestSendAccessibilityEvent(child, event);
            }
        };
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(20, 200, 20, 150);
        status = new TextView(this);
        root.addView(status);
        next = new Button(this); next.setAllCaps(false); next.setText("Open next");
        next.setOnClickListener(v -> startActivity(new Intent(Intent.ACTION_VIEW,
                Uri.parse("swtprobe://home?depth=" + (number("depth", 0) + 1)), this, ProbeActivity.class)));
        root.addView(next);
        input = new EditText(this); input.setHint("Input");
        root.addView(input);
        go = new Button(this); go.setAllCaps(false); go.setText("Go");
        go.setOnClickListener(v -> { hits++; show(); });
        boolean bottom = number("bottom", 0) == 1;
        LinearLayout.LayoutParams size = new LinearLayout.LayoutParams(400, 130);
        if (!bottom) { root.addView(go, size); root.addView(new View(this), new LinearLayout.LayoutParams(-1, 500)); }
        TextView depth = new TextView(this); depth.setText("Depth " + number("depth", 0));
        root.addView(depth);
        ScrollView scroll = new ScrollView(this);
        LinearLayout rows = new LinearLayout(this); rows.setOrientation(LinearLayout.VERTICAL);
        for (int i = 0, count = number("rows", 30); i < count; i++) {
            TextView row = new TextView(this); row.setText("Row " + i); row.setPadding(0, 30, 0, 30); rows.addView(row);
        }
        scroll.addView(rows);
        root.addView(scroll, new LinearLayout.LayoutParams(-1, 0, 1f));
        if (bottom) root.addView(go, size);

        Handler handler = new Handler(Looper.getMainLooper());
        int away = number("away", 0), back = number("ret", 0), slide = number("slide", 0), ime = number("ime", 0);
        if (away > 0) handler.postDelayed(() -> move(300, 1, "away"), away);
        if (back > 0) handler.postDelayed(() -> move(0, 1, "returned"), back);
        if (slide > 0) handler.postDelayed(() -> {
            if (!"frame".equals(text("how"))) { move(300, 300, "slide"); return; }
            note("slide");
            long started = SystemClock.uptimeMillis();
            go.postOnAnimation(new Runnable() {
                @Override public void run() {
                    float part = Math.min(1f, (SystemClock.uptimeMillis() - started) / 300f);
                    go.setTranslationY(300 * part);
                    if (part < 1f) go.postOnAnimation(this);
                }
            });
        }, slide);
        if (ime > 0) handler.postDelayed(() -> {
            note("ime");
            input.requestFocus();
            getSystemService(InputMethodManager.class).showSoftInput(input, 0);
        }, ime);
        setContentView(root);
    }
}
