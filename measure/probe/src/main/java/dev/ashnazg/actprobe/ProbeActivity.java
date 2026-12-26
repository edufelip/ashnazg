package dev.ashnazg.actprobe;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.util.Log;
import android.view.GestureDetector;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

/** Measurement only: counts every kind of touch result and logs when touches arrive and are handled. */
public final class ProbeActivity extends Activity {
    private static int plain, single, doubles, longs, row = -1, slow, late;
    private TextView status, lateText;

    private int number(String key, int fallback) {
        Uri u = getIntent().getData(); String v = u == null ? null : u.getQueryParameter(key);
        return v == null ? fallback : Integer.parseInt(v);
    }
    static void note(String what) { Log.i("ACT", "t=" + System.nanoTime() / 10000 / 100.0 + " " + what); }
    private void show() { status.setText("p=" + plain + " s=" + single + " d=" + doubles + " l=" + longs + " row=" + row + " depth=" + number("depth", 0)); }
    private static void busy() { long end = SystemClock.uptimeMillis() + slow; while (SystemClock.uptimeMillis() < end) { } }

    @Override public boolean dispatchTouchEvent(MotionEvent e) {
        int a = e.getActionMasked();
        if (a == MotionEvent.ACTION_DOWN) note("down down=" + e.getDownTime());
        if (a == MotionEvent.ACTION_UP) note("up down=" + e.getDownTime() + " ev=" + e.getEventTime());
        boolean r = super.dispatchTouchEvent(e);
        if (a == MotionEvent.ACTION_UP) note("updone down=" + e.getDownTime());
        return r;
    }
    @Override public void onWindowFocusChanged(boolean focused) { super.onWindowFocusChanged(focused); note("focus " + focused); }
    @Override protected void onResume() { super.onResume(); show(); note("resume"); }

    private Button button(int id, String text) { Button b = new Button(this); b.setId(id); b.setAllCaps(false); b.setText(text); return b; }

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        if (number("reset", 0) == 1) { plain = single = doubles = longs = 0; row = -1; }
        slow = number("slow", 0); late = number("late", 200);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(20, 180, 20, 140);
        status = new TextView(this); status.setId(R.id.status); root.addView(status);
        Button p = button(R.id.plain, "Plain");
        p.setOnClickListener(v -> { note("click"); busy(); plain++; show(); }); root.addView(p);
        TextView m = new TextView(this); m.setId(R.id.multi); m.setText("Multi"); m.setGravity(Gravity.CENTER); m.setClickable(true);
        GestureDetector g = new GestureDetector(this, new GestureDetector.SimpleOnGestureListener() {
            @Override public boolean onDown(MotionEvent e) { return true; }
            @Override public boolean onSingleTapConfirmed(MotionEvent e) { note("single"); single++; show(); return true; }
            @Override public boolean onDoubleTap(MotionEvent e) { note("double"); doubles++; show(); return true; }
            @Override public void onLongPress(MotionEvent e) { note("long"); longs++; show(); }
        });
        m.setOnTouchListener((v, e) -> g.onTouchEvent(e));
        root.addView(m, new LinearLayout.LayoutParams(-1, 130));
        EditText input = new EditText(this); input.setId(R.id.input); input.setHint("Input"); root.addView(input);
        Button next = button(R.id.next, "Open next");
        next.setOnClickListener(v -> startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse("actnative://home?depth=" + (number("depth", 0) + 1)), this, ProbeActivity.class)));
        root.addView(next);
        Button l = button(R.id.late, "Late"); root.addView(l);
        lateText = new TextView(this); lateText.setId(R.id.lateText); root.addView(lateText);
        l.setOnClickListener(v -> { lateText.setText("waiting"); new Handler(Looper.getMainLooper()).postDelayed(() -> { note("late"); lateText.setText("arrived"); }, late); });
        ScrollView scroll = new ScrollView(this); scroll.setId(R.id.list);
        LinearLayout rows = new LinearLayout(this); rows.setOrientation(LinearLayout.VERTICAL);
        for (int i = 0; i < 60; i++) {
            final int n = i; TextView t = new TextView(this); t.setText("Row " + i); t.setPadding(0, 35, 0, 35);
            t.setOnClickListener(v -> { note("row " + n); row = n; show(); }); rows.addView(t);
        }
        scroll.addView(rows);
        root.addView(scroll, new LinearLayout.LayoutParams(-1, 0, 1f));
        setContentView(root);
        root.getViewTreeObserver().registerFrameCommitCallback(() -> note("drawn"));
        show();
    }
}
