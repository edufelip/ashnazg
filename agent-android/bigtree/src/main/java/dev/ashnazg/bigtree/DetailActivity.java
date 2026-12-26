package dev.ashnazg.bigtree;

import android.app.Activity;
import android.os.Bundle;
import android.view.View;
import android.widget.TextView;

public final class DetailActivity extends Activity {
    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        Probe.silent = "calm";
        View full = Cards.screen(this, "Detail header", MainActivity.cards, null), first = full;
        if (Probe.loadAt >= 0) { TextView wait = new TextView(this); wait.setText("Loading"); wait.setPadding(0, 200, 0, 0); first = wait; }
        setContentView(first);
        Probe.onDrawn(first, "detail", () -> setContentView(full));
    }
    @Override public void onWindowFocusChanged(boolean has) { super.onWindowFocusChanged(has); Probe.mark("detail.focus." + has); }
    @Override protected void onDestroy() { super.onDestroy(); }
}
