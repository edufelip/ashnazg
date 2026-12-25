package dev.ashnazg.bigtree;

import android.app.Activity;
import android.os.Bundle;
import android.view.View;
import android.widget.*;
import java.io.*;
import java.net.*;
import java.util.*;
import java.util.concurrent.CountDownLatch;

/** Control port 7801. "build scroll|grid ROWS" / "tick K" change K row titles; each replies "ok". */
public final class MainActivity extends Activity {
    private final List<TextView> titles = new ArrayList<>();
    private int tick;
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
        boolean grid = mode.equals("grid");
        LinearLayout list = new LinearLayout(this); list.setOrientation(LinearLayout.VERTICAL); list.setId(R.id.list);
        int cols = grid ? Math.max(1, rows / 100) : 1;
        LinearLayout line = null;
        for (int i = 0; i < rows; i++) {
            LinearLayout row = new LinearLayout(this); row.setId(R.id.row); row.setClickable(true);
            TextView title = new TextView(this); title.setId(R.id.title); title.setText("Item number " + i);
            TextView sub = new TextView(this); sub.setId(R.id.subtitle); sub.setText("Secondary description for item " + i);
            Button go = new Button(this); go.setId(R.id.action); go.setText("Open " + i); go.setOnClickListener(v -> { });
            titles.add(title);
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
                        if (p[0].equals("build")) build(p[1], Integer.parseInt(p[2]));
                        else { tick++; for (int i = 0; i < Math.min(titles.size(), Integer.parseInt(p[1])); i++) titles.get(i).setText("Changed " + tick + " item " + i); }
                        getWindow().getDecorView().post(done::countDown);
                    });
                    done.await();
                    s.getOutputStream().write("ok\n".getBytes()); s.getOutputStream().flush();
                }
            }
        } catch (Exception e) { android.util.Log.w("Bigtree", e); }
    }
}
