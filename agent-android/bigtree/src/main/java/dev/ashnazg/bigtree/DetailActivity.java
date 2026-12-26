package dev.ashnazg.bigtree;

import android.app.Activity;
import android.os.Bundle;

public final class DetailActivity extends Activity {
    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        setContentView(Cards.screen(this, "Detail header", MainActivity.cards, null));
    }
}
