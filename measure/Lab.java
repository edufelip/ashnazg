package dev.ashnazg.agent;

import android.app.UiAutomation;
import android.graphics.*;
import android.hardware.HardwareBuffer;
import android.os.SystemClock;
import java.io.ByteArrayOutputStream;
import java.util.*;
import org.json.*;

/** Measurement branch only: device checks and encoder variants, run on real Bitmaps. */
final class Lab {
    interface Encoder { byte[] run(Bitmap b) throws Exception; }

    static byte[] android(Bitmap b) { ByteArrayOutputStream o = new ByteArrayOutputStream(); if (!b.compress(Bitmap.CompressFormat.PNG, 100, o)) throw new IllegalStateException(); return o.toByteArray(); }

    static int[] pixels(Bitmap b) {
        int[] p = new int[b.getWidth() * b.getHeight()];
        b.getPixels(p, 0, b.getWidth(), 0, 0, b.getWidth(), b.getHeight());
        return p;
    }

    private static void check(JSONArray out, String name, Bitmap b, boolean expectFast) throws Exception {
        JSONObject row = new JSONObject().put("case", name).put("size", b.getWidth() + "x" + b.getHeight()).put("rowBytes", b.getRowBytes())
                .put("config", String.valueOf(b.getConfig())).put("hasAlpha", b.hasAlpha()).put("space", String.valueOf(b.getColorSpace()));
        boolean fast = UiController.fastPngSupports(b), ok;
        byte[] shipped = UiController.encodePng(b, 0), reference = android(b);
        if (fast) {
            Bitmap x = BitmapFactory.decodeByteArray(shipped, 0, shipped.length), y = BitmapFactory.decodeByteArray(reference, 0, reference.length);
            int[] source = pixels(b), a = pixels(x), c = pixels(y);
            int transparent = 0; for (int p : source) if (p >>> 24 != 255) transparent++;
            ok = Arrays.equals(source, a) && Arrays.equals(a, c) && transparent == 0 && !x.hasAlpha() && !y.hasAlpha();
            row.put("notOpaque", transparent).put("androidBytes", reference.length).put("fastBytes", shipped.length);
            x.recycle(); y.recycle();
        } else ok = Arrays.equals(shipped, reference); // the same file as before
        out.put(row.put("fast", fast).put("ok", ok && fast == expectFast));
    }

    static Bitmap noise(int w, int h, int amplitude, Bitmap.Config config, boolean alpha, ColorSpace space) {
        Bitmap b = Bitmap.createBitmap(w, h, config, alpha, space);
        Random r = new Random(w * 31L + h); int[] p = new int[w * h];
        for (int i = 0; i < p.length; i++) p[i] = (alpha ? r.nextInt(256) << 24 : 0xff000000) | (100 + r.nextInt(amplitude)) << 16 | (100 + r.nextInt(amplitude)) << 8 | (100 + r.nextInt(amplitude));
        b.setPixels(p, 0, w, 0, 0, w, h);
        return b;
    }

    static JSONObject selftest(UiAutomation automation) throws Exception {
        JSONArray out = new JSONArray();
        ColorSpace srgb = ColorSpace.get(ColorSpace.Named.SRGB), p3 = ColorSpace.get(ColorSpace.Named.DISPLAY_P3), linear = ColorSpace.get(ColorSpace.Named.LINEAR_EXTENDED_SRGB);
        Bitmap shot = automation.takeScreenshot();
        check(out, "real screenshot", shot, true);
        Bitmap marked = shot.copy(Bitmap.Config.ARGB_8888, true);
        Canvas canvas = new Canvas(marked); Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG); paint.setTextSize(24);
        for (int i = 0; i < 40; i++) { paint.setColor(0xCCAA00AA); canvas.drawRect(i * 20.5f, i * 50, i * 20.5f + 300, i * 50 + 28, paint); paint.setColor(Color.WHITE); canvas.drawText("" + i, i * 20.5f + 8, i * 50 + 20, paint); }
        check(out, "screenshot with translucent marks", marked, true);
        paint.setXfermode(new PorterDuffXfermode(PorterDuff.Mode.CLEAR));
        Bitmap cleared = shot.copy(Bitmap.Config.ARGB_8888, true); new Canvas(cleared).drawRect(10, 10, 200, 200, paint);
        // Android drops alpha here too. Only compare what the decoders see.
        byte[] a = UiController.encodePng(cleared, 0), c = android(cleared);
        out.put(new JSONObject().put("case", "opaque bitmap with an erased area").put("hasAlpha", cleared.hasAlpha()).put("fast", UiController.fastPngSupports(cleared))
                .put("ok", Arrays.equals(pixels(BitmapFactory.decodeByteArray(a, 0, a.length)), pixels(BitmapFactory.decodeByteArray(c, 0, c.length)))));
        int[][] crops = {{0, 0, 1, 1}, {1079, 1500, 1, 1}, {3, 5, 1, 977}, {7, 1200, 977, 1}, {101, 303, 449, 189}, {1, 1, 1079, 2001}, {500, 900, 3, 2}};
        for (int[] r : crops) for (Bitmap from : new Bitmap[] {shot, marked}) check(out, "crop", Bitmap.createBitmap(from, r[0], r[1], r[2], r[3]), true);
        for (int[] s : new int[][] {{1, 1}, {1, 3}, {5, 1}, {1079, 7}, {1081, 1000}}) {
            check(out, "noise", noise(s[0], s[1], 156, Bitmap.Config.ARGB_8888, false, srgb), true);
            check(out, "noise, transparent", noise(s[0], s[1], 156, Bitmap.Config.ARGB_8888, true, srgb), false);
        }
        Bitmap opaqueLooking = noise(300, 200, 156, Bitmap.Config.ARGB_8888, false, srgb); opaqueLooking.setHasAlpha(true);
        check(out, "opaque pixels, marked as transparent", opaqueLooking, false);
        check(out, "Display P3", noise(301, 200, 156, Bitmap.Config.ARGB_8888, false, p3), false);
        check(out, "linear 8888", noise(301, 200, 156, Bitmap.Config.ARGB_8888, false, ColorSpace.get(ColorSpace.Named.LINEAR_SRGB)), false);
        check(out, "F16 sRGB", noise(301, 200, 156, Bitmap.Config.RGBA_F16, false, srgb), false);
        check(out, "F16 linear extended", noise(301, 200, 156, Bitmap.Config.RGBA_F16, false, linear), false);
        check(out, "RGB 565", noise(301, 200, 156, Bitmap.Config.RGB_565, false, srgb), false);
        check(out, "RGBA 1010102", noise(301, 200, 156, Bitmap.Config.RGBA_1010102, false, srgb), false);
        for (int w : new int[] {1079, 333, 17}) {
            Bitmap hard = noise(w, 211, 156, Bitmap.Config.ARGB_8888, false, srgb).copy(Bitmap.Config.HARDWARE, false);
            check(out, "hardware", hard, false);
            // How UiAutomation makes its bitmap: a copy of a hardware buffer whose rows may be padded.
            Bitmap soft = hard.copy(Bitmap.Config.ARGB_8888, false);
            check(out, "copy of hardware", soft, !soft.hasAlpha());
        }
        // Files near the 8 MiB response limit.
        JSONArray limits = new JSONArray(); boolean slowerRescues = false;
        for (int amplitude : new int[] {3, 5, 6, 7, 8, 10, 12, 16, 40, 156}) {
            Bitmap b = noise(1440, 3120, amplitude, Bitmap.Config.ARGB_8888, false, srgb);
            byte[] reference = android(b); String result;
            try { byte[] got = UiController.encodePng(b, 0); result = Arrays.equals(got, reference) ? "Android file" : "fast file"; if (got.length > RpcServer.largestImageBytes()) result = "TOO LARGE"; }
            catch (IllegalStateException e) { result = e.getMessage(); }
            boolean possible = reference.length <= RpcServer.largestImageBytes(); slowerRescues |= result.equals("Android file");
            limits.put(new JSONObject().put("amplitude", amplitude).put("androidBytes", reference.length).put("result", result)
                    .put("ok", possible ? result.endsWith("file") : result.equals(RpcServer.RESPONSE_TOO_LARGE) || result.equals("fast file")));
            b.recycle();
        }
        return new JSONObject().put("checks", out).put("limits", limits).put("slowerRescues", slowerRescues);
    }

    /** Time each encoder on the current screen, in a new random order each round. */
    static JSONObject variants(UiAutomation automation, int rounds) throws Exception {
        Bitmap b = automation.takeScreenshot(); int w = b.getWidth(), h = b.getHeight();
        Map<String, Encoder> all = new LinkedHashMap<>();
        all.put("Android encoder", Lab::android);
        all.put("shipped (level 1, up, 1 thread, bands)", x -> UiController.encodePng(x, 0));
        for (int level : new int[] {1, 3}) for (int filter : new int[] {0, 1, 2}) for (int threads : new int[] {1, 2, 4})
            if (threads == 1 || (level == 1 && filter == 2)) all.put("level " + level + ", " + new String[] {"no filter", "sub", "up"}[filter] + ", " + threads + " thread(s), whole image", x -> ProtoPng.encode(x, level, filter, threads));
        JSONObject out = new JSONObject(); List<String> names = new ArrayList<>(all.keySet()); Random random = new Random(7);
        for (String n : names) out.put(n, new JSONObject().put("ms", new JSONArray()));
        for (int i = 0; i < rounds; i++) { Collections.shuffle(names, random); for (String n : names) {
            long t = SystemClock.elapsedRealtimeNanos(); int size = all.get(n).run(b).length; double ms = (SystemClock.elapsedRealtimeNanos() - t) / 1e6;
            out.getJSONObject(n).put("bytes", size).getJSONArray("ms").put(ms);
        } }
        return out;
    }
}
