package dev.ashnazg.bigtree;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Bitmap;
import android.os.Bundle;
import android.view.Gravity;
import android.widget.*;
import java.util.Random;

/** Still screens for screenshots: feed (pictures and text), photo (full screen), text (dense list). */
public final class FeedActivity extends Activity {
    @Override protected void onCreate(Bundle b) { super.onCreate(b); render(getIntent()); }
    @Override protected void onNewIntent(Intent i) { super.onNewIntent(i); render(i); }

    /** A generated picture: smooth shapes at several scales plus slight sensor-like noise. */
    private static Bitmap photo(int seed, int w, int h) {
        Random random = new Random(seed);
        float[] value = new float[w * h * 3];
        float strength = 90;
        for (int cell = 256; cell >= 4; cell /= 2, strength *= 0.62f) {
            int gw = w / cell + 2, gh = h / cell + 2;
            float[] grid = new float[gw * gh * 3];
            for (int i = 0; i < gw * gh; i++) {
                float shared = random.nextFloat() - 0.5f;
                for (int c = 0; c < 3; c++) grid[i * 3 + c] = (shared + 0.35f * (random.nextFloat() - 0.5f)) * strength * 2;
            }
            for (int y = 0; y < h; y++) for (int x = 0; x < w; x++) {
                int gx = x / cell, gy = y / cell;
                float fx = (x % cell) / (float) cell, fy = (y % cell) / (float) cell;
                int a = (gy * gw + gx) * 3, b = a + gw * 3, o = (y * w + x) * 3;
                for (int c = 0; c < 3; c++)
                    value[o + c] += (grid[a + c] * (1 - fx) + grid[a + 3 + c] * fx) * (1 - fy) + (grid[b + c] * (1 - fx) + grid[b + 3 + c] * fx) * fy;
            }
        }
        int[] pixels = new int[w * h];
        for (int i = 0; i < pixels.length; i++) {
            int noise = random.nextInt(5) - 2, argb = 0xff;
            for (int c = 0; c < 3; c++) argb = argb << 8 | Math.max(0, Math.min(255, Math.round(128 + value[i * 3 + c]) + noise));
            pixels[i] = argb;
        }
        return Bitmap.createBitmap(pixels, w, h, Bitmap.Config.ARGB_8888);
    }

    private void render(Intent in) {
        String mode = in.getStringExtra("mode");
        FrameLayout root = new FrameLayout(this);
        if ("photo".equals(mode)) {
            ImageView v = new ImageView(this); v.setImageBitmap(photo(3, 1080, 2400)); v.setScaleType(ImageView.ScaleType.CENTER_CROP); root.addView(v);
        } else {
            LinearLayout col = new LinearLayout(this); col.setOrientation(LinearLayout.VERTICAL); col.setPadding(0, 130, 0, 0);
            if ("feed".equals(mode)) for (int r = 0; r < 4; r++) {
                LinearLayout row = new LinearLayout(this);
                for (int c = 0; c < 2; c++) {
                    LinearLayout card = new LinearLayout(this); card.setOrientation(LinearLayout.VERTICAL); card.setPadding(16, 16, 16, 16); card.setClickable(true);
                    ImageView v = new ImageView(this); v.setImageBitmap(photo(10 + r * 2 + c, 500, 390));
                    card.addView(v, new LinearLayout.LayoutParams(500, 390));
                    TextView t = new TextView(this); t.setText("Product " + (r * 2 + c) + " jacket\n$ 1" + r + c + ".90 in stock"); card.addView(t);
                    row.addView(card);
                }
                col.addView(row);
            } else for (int r = 0; r < 45; r++) {
                TextView t = new TextView(this); t.setTextSize(13); t.setClickable(r % 3 == 0);
                t.setText("Order #" + (10437 + r * 91) + "  2026-11-" + (10 + r % 20) + "  shipped to customer " + r * 7 + "  total $ " + r * 13 + ".90"); col.addView(t);
            }
            root.addView(col);
        }
        Button target = new Button(this); target.setAllCaps(false); target.setText("Checkout");
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(400, 140, Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL); lp.bottomMargin = 160;
        root.addView(target, lp);
        setContentView(root);
    }
}
