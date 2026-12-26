package dev.ashnazg.agent;

import android.util.Log;
import java.nio.charset.StandardCharsets;
import java.util.zip.CRC32;
import java.util.zip.Deflater;

/**
 * Lossless 8-bit RGB PNG writer for opaque sRGB screenshots. Android's encoder tries every row filter
 * and compresses harder; this one always subtracts the row above and uses the fastest Deflate level.
 * It works through a few rows at a time, so it never holds a second copy of the picture.
 */
final class FastPng {
    /** Fills {@code argb} from {@code offset} with {@code rows} full rows starting at row {@code y}. */
    interface Rows { void read(int[] argb, int offset, int y, int rows); }

    private static final int BAND_PIXELS = 64 * 1024;

    private FastPng() { }

    /**
     * Returns null when the file would be larger than {@code maxBytes} or when anything goes wrong, so that
     * the caller uses Android's encoder. Errors such as OutOfMemoryError are passed on: a second try with
     * another encoder would only need more memory.
     */
    static ImageResponse.Image encode(int width, int height, int maxBytes, Rows source) {
        try { return write(width, height, maxBytes, source); }
        catch (RuntimeException e) {
            Log.w("AshnazgAgent", "fast PNG encoder failed, using Android's", e);
            return null;
        }
    }

    private static ImageResponse.Image write(int width, int height, int maxBytes, Rows source) {
        int band = Math.max(1, Math.min(height, BAND_PIXELS / width));
        // The first row holds the last row of the band before. It starts as zeros, as PNG requires.
        int[] argb = new int[Math.multiplyExact(width, band + 1)];
        byte[] raw = new byte[Math.multiplyExact(width * 3 + 1, band)];
        byte[] packed = new byte[32 * 1024];
        ImageResponse.Image png = new ImageResponse.Image();
        png.append(new byte[] {(byte) 0x89, 'P', 'N', 'G', 13, 10, 26, 10}, 8);
        byte[] header = new byte[13];
        putInt(header, 0, width);
        putInt(header, 4, height);
        header[8] = 8; // bits per channel
        header[9] = 2; // RGB
        chunk(png, "IHDR", header, header.length);
        chunk(png, "sRGB", new byte[1], 1);
        Deflater deflater = new Deflater(Deflater.BEST_SPEED);
        try {
            for (int y = 0; y < height; y += band) {
                int rows = Math.min(band, height - y);
                source.read(argb, width, y, rows);
                deflater.setInput(raw, 0, subtractRowAbove(argb, width, rows, raw));
                System.arraycopy(argb, rows * width, argb, 0, width);
                if (y + rows == height) deflater.finish();
                int count;
                while ((count = deflater.deflate(packed)) > 0) {
                    if (png.size() + count + 24 > maxBytes) return null;
                    chunk(png, "IDAT", packed, count);
                }
            }
        } finally { deflater.end(); }
        chunk(png, "IEND", packed, 0);
        return png;
    }

    private static int subtractRowAbove(int[] argb, int width, int rows, byte[] raw) {
        int out = 0, at = width;
        for (int row = 0; row < rows; row++) {
            raw[out++] = 2; // filter type "Up"
            for (int end = at + width; at < end; at++, out += 3) {
                int pixel = argb[at], above = argb[at - width];
                raw[out] = (byte) ((pixel >> 16) - (above >> 16));
                raw[out + 1] = (byte) ((pixel >> 8) - (above >> 8));
                raw[out + 2] = (byte) (pixel - above);
            }
        }
        return out;
    }

    private static void chunk(ImageResponse.Image png, String type, byte[] data, int length) {
        byte[] number = new byte[4], name = type.getBytes(StandardCharsets.US_ASCII);
        CRC32 crc = new CRC32();
        crc.update(name, 0, 4);
        crc.update(data, 0, length);
        putInt(number, 0, length);
        png.append(number, 4);
        png.append(name, 4);
        png.append(data, length);
        putInt(number, 0, (int) crc.getValue());
        png.append(number, 4);
    }

    private static void putInt(byte[] out, int at, int value) {
        out[at] = (byte) (value >>> 24);
        out[at + 1] = (byte) (value >>> 16);
        out[at + 2] = (byte) (value >>> 8);
        out[at + 3] = (byte) value;
    }
}
