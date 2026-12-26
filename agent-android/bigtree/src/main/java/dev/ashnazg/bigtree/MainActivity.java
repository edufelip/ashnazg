package dev.ashnazg.bigtree;

import android.app.Activity;
import android.os.Bundle;
import android.view.View;
import android.widget.*;
import java.io.*;
import java.net.*;
import java.util.*;
import java.util.concurrent.CountDownLatch;

/** Control port 7801. "build scroll|grid|cards ROWS" (add "noid" for views without IDs), "text ROWS CHARS", "tick K" changes K row titles,
 *  "storm MS K" repeats that and adds and removes a row, "calm" ends it. Each replies "ok" and the nodes built since the last reply. */
public final class MainActivity extends Activity {
    private final List<TextView> titles = new ArrayList<>();
    static int cards = 10;
    private int tick;
    private Runnable storm;
    private LinearLayout rowsView;
    private final android.os.Handler handler = new android.os.Handler(android.os.Looper.getMainLooper());
    private ServerSocket server;

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        build("scroll", 20);
        Thread t = new Thread(this::serve); t.setDaemon(true); t.start();
    }
    @Override protected void onDestroy() { super.onDestroy(); try { server.close(); } catch (Exception e) { } }

    /** scroll: list row = clickable row + title + subtitle + button (4 nodes), mostly off screen.
     *  grid: the same rows, shrunk so that all of them are on screen. */
    private void build(String mode, int rows) {
        titles.clear();
        if (mode.equals("cards")) {
            cards = rows;
            setContentView(Cards.screen(this, "Main header", rows, () -> startActivity(new android.content.Intent(this, DetailActivity.class))));
            return;
        }
        boolean grid = mode.startsWith("grid"), ids = !mode.endsWith("noid");
        LinearLayout list = new LinearLayout(this); list.setOrientation(LinearLayout.VERTICAL); list.setId(R.id.list);
        int cols = grid ? Math.max(1, rows / 100) : 1;
        LinearLayout line = null; rowsView = list;
        for (int i = 0; i < rows; i++) {
            LinearLayout row = new LinearLayout(this); row.setId(R.id.row); row.setClickable(true);
            TextView title = new TextView(this); title.setId(R.id.title); title.setText("Item number " + i);
            TextView sub = new TextView(this); sub.setId(R.id.subtitle); sub.setText("Secondary description for item " + i);
            Button go = new Button(this); go.setId(R.id.action); go.setText("Open " + i); go.setOnClickListener(v -> { });
            titles.add(title);
            if (!ids) for (View v : new View[]{row, title, sub, go}) v.setId(View.NO_ID);
            for (View v : new View[]{row, title, sub, go}) v.setAccessibilityDelegate(Cards.COUNT);
            if (grid) {
                for (TextView v : new TextView[]{title, sub, go}) {
                    v.setTextSize(2); v.setSingleLine(); v.setPadding(0, 0, 0, 0); v.setMinWidth(0); v.setMinHeight(0); v.setMinimumWidth(0); v.setMinimumHeight(0);
                    row.addView(v, new LinearLayout.LayoutParams(0, -1, 1));
                }
                if (i % cols == 0) { line = new LinearLayout(this); list.addView(line, new LinearLayout.LayoutParams(-1, 0, 1)); }
                line.addView(row, new LinearLayout.LayoutParams(0, -1, 1));
            } else {
                row.addView(title); row.addView(sub); row.addView(go);
                list.addView(row);
            }
        }
        if (grid) { list.setPadding(0, 150, 0, 150); setContentView(list); }
        else { ScrollView s = new ScrollView(this); s.setPadding(0, 150, 0, 0); s.addView(list); setContentView(s); }
    }

    private void text(int rows, int chars) {
        titles.clear();
        LinearLayout list = new LinearLayout(this); list.setOrientation(LinearLayout.VERTICAL); list.setPadding(0, 150, 0, 0);
        for (int i = 0; i < rows; i++) {
            TextView t = new TextView(this); t.setMaxLines(2);
            t.setText("Row " + i + " " + "words ".repeat(chars / 6)); list.addView(t);
        }
        ScrollView s = new ScrollView(this); s.addView(list); setContentView(s);
    }

    private void change(int count) {
        tick++;
        for (int i = 0; i < Math.min(titles.size(), count); i++) titles.get(i).setText("Changed " + tick + " item " + i);
    }

    private void storm(int every, int count) {
        storm = () -> {
            change(count);
            if (tick % 3 == 0) {
                View last = rowsView.getChildAt(rowsView.getChildCount() - 1);
                rowsView.removeView(last); rowsView.addView(last, tick % 2 == 0 ? 0 : rowsView.getChildCount());
            }
            handler.postDelayed(storm, every);
        };
        storm.run();
    }

    @Override public void onWindowFocusChanged(boolean has) { super.onWindowFocusChanged(has); Probe.mark("main.focus." + has); }
    private boolean routed;
    @Override public void onBackPressed() {
        if (!routed) { super.onBackPressed(); return; }
        routed = false; build("cards", cards); Probe.mark("route.back");
    }

    private void command(String[] p) {
        switch (p[0]) {
            case "plan": Probe.changeAt = Integer.parseInt(p[1]); Probe.backAfter = Integer.parseInt(p[2]); Probe.loadAt = Integer.parseInt(p[3]); break;
            case "log": break;
            case "route": routed = true; setContentView(Cards.screen(this, "Route header", cards, null)); break;
            case "dialog": {
                android.app.AlertDialog d = new android.app.AlertDialog.Builder(this).setTitle("Dialog header").setMessage("Words").setPositiveButton("Fine", null).create();
                d.setOnDismissListener(x -> Probe.mark("dialog.gone")); d.show(); break;
            }
            case "ime": {
                android.widget.EditText e = new android.widget.EditText(this); e.setHint("Write here");
                LinearLayout box = new LinearLayout(this); box.setOrientation(LinearLayout.VERTICAL); box.setPadding(0, 150, 0, 0);
                box.addView(e); box.addView(Cards.screen(this, "Input header", cards, null)); setContentView(box);
                e.requestFocus(); e.post(() -> getSystemService(android.view.inputmethod.InputMethodManager.class).showSoftInput(e, 0)); break;
            }
            case "build": build(p[1], Integer.parseInt(p[2])); break;
            case "text": text(Integer.parseInt(p[1]), Integer.parseInt(p[2])); break;
            case "storm": storm(Integer.parseInt(p[1]), Integer.parseInt(p[2])); break;
            case "calm": handler.removeCallbacks(storm); break;
            default: change(Integer.parseInt(p[1]));
        }
    }

    private void serve() {
        try {
            server = new ServerSocket(7801, 2, InetAddress.getByName("127.0.0.1"));
            while (true) try (Socket s = server.accept()) {
                BufferedReader in = new BufferedReader(new InputStreamReader(s.getInputStream()));
                String line;
                while ((line = in.readLine()) != null) {
                    String[] p = line.split(" ");
                    CountDownLatch done = new CountDownLatch(1);
                    runOnUiThread(() -> {
                        command(p);
                        getWindow().getDecorView().post(done::countDown);
                    });
                    done.await();
                    s.getOutputStream().write(("ok " + (p[0].equals("log") ? Probe.drain() : Cards.built.getAndSet(0)) + "\n").getBytes()); s.getOutputStream().flush();
                }
            }
        } catch (Exception e) { android.util.Log.w("Bigtree", e); }
    }
}
