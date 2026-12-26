package dev.ashnazg.bigtree;

import android.app.Activity;
import android.graphics.drawable.ColorDrawable;
import android.view.View;
import android.view.accessibility.AccessibilityNodeInfo;
import android.widget.*;
import java.util.concurrent.atomic.AtomicInteger;

/** Nested product cards: 11 nodes each, like a shop or social feed. */
final class Cards {
    /** Nodes the system built from views made here. */
    static final AtomicInteger built = new AtomicInteger();
    static final View.AccessibilityDelegate COUNT = new View.AccessibilityDelegate() {
        @Override public void onInitializeAccessibilityNodeInfo(View host, AccessibilityNodeInfo info) {
            built.incrementAndGet();
            super.onInitializeAccessibilityNodeInfo(host, info);
        }
    };

    static View screen(Activity a, String header, int cards, Runnable open) {
        LinearLayout list = new LinearLayout(a); list.setOrientation(LinearLayout.VERTICAL); list.setId(R.id.list);
        TextView head = new TextView(a); head.setText(header); head.setId(R.id.title); list.addView(head); list.addView(Probe.silentView(a));
        for (int i = 0; i < cards; i++) list.addView(card(a, i, open));
        ScrollView s = new ScrollView(a); s.setPadding(0, 150, 0, 0); s.addView(list);
        return s;
    }

    private static View card(Activity a, int i, Runnable open) {
        FrameLayout outer = new FrameLayout(a); outer.setAccessibilityDelegate(COUNT); outer.setClickable(true); outer.setId(R.id.row);
        LinearLayout body = new LinearLayout(a); body.setOrientation(LinearLayout.VERTICAL); body.setAccessibilityDelegate(COUNT);
        LinearLayout top = new LinearLayout(a); top.setAccessibilityDelegate(COUNT);
        ImageView picture = new ImageView(a); picture.setImageDrawable(new ColorDrawable(0xff000000 | i * 7919)); picture.setContentDescription("Picture " + i);
        picture.setAccessibilityDelegate(COUNT); top.addView(picture, new LinearLayout.LayoutParams(120, 120));
        LinearLayout words = new LinearLayout(a); words.setOrientation(LinearLayout.VERTICAL); words.setAccessibilityDelegate(COUNT);
        for (String text : new String[]{"Product " + i, "Short description of product " + i, "$ " + i + ".90"}) {
            TextView t = new TextView(a); t.setText(text); t.setId(R.id.subtitle); t.setAccessibilityDelegate(COUNT); words.addView(t);
        }
        top.addView(words); body.addView(top);
        LinearLayout actions = new LinearLayout(a); actions.setAccessibilityDelegate(COUNT);
        Button go = new Button(a); go.setAllCaps(false); go.setText("Open " + i); go.setAccessibilityDelegate(COUNT); go.setOnClickListener(v -> { if (open != null) open.run(); });
        Button like = new Button(a); like.setAllCaps(false); like.setText("Like " + i); like.setAccessibilityDelegate(COUNT);
        like.setOnClickListener(v -> like.setText(like.getText().toString().startsWith("Like") ? "Unlike " + i : "Like " + i));
        actions.addView(go); actions.addView(like); body.addView(actions); outer.addView(body);
        return outer;
    }
}
