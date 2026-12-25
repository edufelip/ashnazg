package dev.ashnazg.agent;
import android.graphics.Bitmap;
import java.io.ByteArrayOutputStream;
import java.nio.ByteBuffer;
import java.util.*;
import java.util.concurrent.*;
import java.util.zip.*;
/** Prototype: RGB8 PNG, one filter per image, Deflater level/strategy, optional parallel strips. */
final class ProtoPng {
    static byte[] encode(Bitmap bm, int level, int filter, int threads) throws Exception {
        int w = bm.getWidth(), h = bm.getHeight(), stride = bm.getRowBytes();
        ByteBuffer buf = ByteBuffer.allocate(bm.getByteCount()); bm.copyPixelsToBuffer(buf);
        byte[] px = buf.array();
        int n = Math.max(1, Math.min(threads, h / 64));
        byte[][] out = new byte[n][]; long[] adler = new long[n]; long[] len = new long[n];
        Callable<?>[] jobs = new Callable<?>[n];
        for (int k = 0; k < n; k++) {
            final int part = k, y0 = h * k / n, y1 = h * (k + 1) / n;
            jobs[k] = () -> { strip(px, stride, w, y0, y1, level, filter, part == n - 1, out, adler, len, part); return null; };
        }
        if (n == 1) jobs[0].call();
        else {
            ExecutorService ex = Executors.newFixedThreadPool(n);
            try { List<Future<?>> fs = new ArrayList<>(); for (Callable<?> j : jobs) fs.add(ex.submit(j)); for (Future<?> f : fs) f.get(); }
            finally { ex.shutdown(); }
        }
        long a = adler[0]; for (int k = 1; k < n; k++) a = combine(a, adler[k], len[k]);
        int total = 6; for (byte[] o : out) total += o.length;
        byte[] idat = new byte[total]; idat[0] = 0x78; idat[1] = 0x01; int p = 2;
        for (byte[] o : out) { System.arraycopy(o, 0, idat, p, o.length); p += o.length; }
        put(idat, p, (int) a);
        ByteArrayOutputStream png = new ByteArrayOutputStream(total + 64);
        png.write(new byte[]{(byte) 0x89, 'P', 'N', 'G', 13, 10, 26, 10});
        byte[] ihdr = new byte[13]; put(ihdr, 0, w); put(ihdr, 4, h); ihdr[8] = 8; ihdr[9] = 2;
        chunk(png, "IHDR", ihdr); chunk(png, "IDAT", idat); chunk(png, "IEND", new byte[0]);
        return png.toByteArray();
    }
    private static void strip(byte[] px, int stride, int w, int y0, int y1, int level, int filter, boolean last,
                              byte[][] out, long[] adler, long[] len, int k) {
        int row = w * 3 + 1; byte[] raw = new byte[row * (y1 - y0)]; int o = 0;
        for (int y = y0; y < y1; y++) {
            int s = y * stride; raw[o++] = (byte) filter;
            if (filter == 2 && y > 0) {
                int u = s - stride;
                for (int x = 0; x < w; x++, s += 4, u += 4, o += 3) {
                    raw[o] = (byte) (px[s] - px[u]); raw[o + 1] = (byte) (px[s + 1] - px[u + 1]); raw[o + 2] = (byte) (px[s + 2] - px[u + 2]);
                }
            } else if (filter == 1) {
                raw[o] = px[s]; raw[o + 1] = px[s + 1]; raw[o + 2] = px[s + 2]; s += 4; o += 3;
                for (int x = 1; x < w; x++, s += 4, o += 3) {
                    raw[o] = (byte) (px[s] - px[s - 4]); raw[o + 1] = (byte) (px[s + 1] - px[s - 3]); raw[o + 2] = (byte) (px[s + 2] - px[s - 2]);
                }
            } else for (int x = 0; x < w; x++, s += 4, o += 3) { raw[o] = px[s]; raw[o + 1] = px[s + 1]; raw[o + 2] = px[s + 2]; }
        }
        Adler32 ad = new Adler32(); ad.update(raw); adler[k] = ad.getValue(); len[k] = raw.length;
        Deflater d = new Deflater(level, true);
        try {
            d.setInput(raw); if (last) d.finish();
            byte[] b = new byte[raw.length + raw.length / 100 + 1024]; int c = 0, r;
            while ((r = d.deflate(b, c, b.length - c, last ? Deflater.NO_FLUSH : Deflater.SYNC_FLUSH)) > 0) c += r;
            out[k] = Arrays.copyOf(b, c);
        } finally { d.end(); }
    }
    static long combine(long a, long b, long len2) {
        final long M = 65521; long rem = len2 % M; long a1 = a & 0xffff, b1 = a >>> 16, a2 = b & 0xffff, b2 = b >>> 16;
        long s = (a1 + a2 + M - 1) % M; long t = (rem * a1 % M + b1 + b2 + M - rem) % M;
        return (t << 16) | s;
    }
    private static void put(byte[] b, int o, int v) { b[o] = (byte) (v >>> 24); b[o + 1] = (byte) (v >>> 16); b[o + 2] = (byte) (v >>> 8); b[o + 3] = (byte) v; }
    private static void chunk(ByteArrayOutputStream out, String type, byte[] data) {
        byte[] l = new byte[4]; put(l, 0, data.length); out.write(l, 0, 4);
        byte[] t = type.getBytes(java.nio.charset.StandardCharsets.US_ASCII); CRC32 c = new CRC32(); c.update(t); c.update(data);
        out.write(t, 0, 4); out.write(data, 0, data.length); put(l, 0, (int) c.getValue()); out.write(l, 0, 4);
    }
}
