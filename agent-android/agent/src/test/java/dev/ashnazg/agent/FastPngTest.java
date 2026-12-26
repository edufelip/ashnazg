package dev.ashnazg.agent;

import static org.junit.Assert.*;
import java.io.ByteArrayInputStream;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Random;
import java.util.zip.CRC32;
import org.junit.Test;

public final class FastPngTest {
    private static byte[] encode(int width, int height, int[] pixels, int maxBytes) {
        ImageResponse.Image png = FastPng.encode(width, height, maxBytes, (argb, offset, y, rows) ->
                System.arraycopy(pixels, y * width, argb, offset, rows * width));
        return png == null ? null : Base64.getDecoder().decode(png.toString());
    }

    private static int[] noise(int count, long seed) {
        int[] pixels = new Random(seed).ints(count).toArray();
        for (int i = 0; i < count; i++) pixels[i] |= 0xff000000;
        return pixels;
    }

    private static void assertSamePixels(int width, int height, int[] pixels) throws Exception {
        byte[] png = encode(width, height, pixels, Integer.MAX_VALUE);
        // The JDK's own decoder. Android's compile classpath hides it, so it is reached by name.
        Object read = Class.forName("javax.imageio.ImageIO").getMethod("read", InputStream.class).invoke(null, new ByteArrayInputStream(png));
        Class<?> image = Class.forName("java.awt.image.BufferedImage");
        assertEquals(width, image.getMethod("getWidth").invoke(read));
        assertEquals(height, image.getMethod("getHeight").invoke(read));
        Object rgb = image.getMethod("getRGB", int.class, int.class, int.class, int.class, int[].class, int.class, int.class)
                .invoke(read, 0, 0, width, height, null, 0, width);
        assertArrayEquals(width + "x" + height, pixels, (int[]) rgb);
        assertEquals("sRGB", chunks(png).get(1));
    }

    /** Names of all chunks, after checking each length and checksum and that nothing follows IEND. */
    private static List<String> chunks(byte[] png) {
        List<String> names = new ArrayList<>();
        ByteBuffer in = ByteBuffer.wrap(png);
        assertEquals(0x89504e470d0a1a0aL, in.getLong());
        while (in.hasRemaining()) {
            byte[] body = new byte[4 + in.getInt()];
            in.get(body);
            CRC32 crc = new CRC32();
            crc.update(body);
            assertEquals((int) crc.getValue(), in.getInt());
            names.add(new String(body, 0, 4, java.nio.charset.StandardCharsets.US_ASCII));
        }
        assertEquals("IHDR", names.get(0));
        assertEquals("IEND", names.get(names.size() - 1));
        assertEquals(names.size() - 1, names.indexOf("IEND"));
        return names;
    }

    @Test public void keepsEveryPixelAtOddAndTinySizes() throws Exception {
        int[][] sizes = {{1, 1}, {1, 2}, {2, 1}, {3, 1}, {1, 977}, {977, 1}, {7, 5}, {449, 189}, {1079, 61}, {1080, 60}, {1080, 121}};
        for (int[] size : sizes) assertSamePixels(size[0], size[1], noise(size[0] * size[1], size[0]));
    }

    @Test public void keepsEveryPixelWhenARowIsWiderThanABand() throws Exception {
        assertSamePixels(70001, 3, noise(70001 * 3, 1));
    }

    @Test public void keepsFlatAndSmoothPictures() throws Exception {
        int width = 1081, height = 700;
        int[] flat = new int[width * height], smooth = new int[width * height];
        for (int i = 0; i < flat.length; i++) {
            int x = i % width, y = i / width;
            flat[i] = 0xffffffff;
            smooth[i] = 0xff000000 | (x * 255 / width) << 16 | (y * 255 / height) << 8 | ((x + y) & 255);
        }
        assertSamePixels(width, height, flat);
        assertSamePixels(width, height, smooth);
        assertTrue(encode(width, height, flat, Integer.MAX_VALUE).length < 20_000);
    }

    @Test public void readsTheSourceOnceAndInOrder() {
        int[] next = {0};
        FastPng.encode(1080, 333, Integer.MAX_VALUE, (argb, offset, y, rows) -> {
            assertEquals(next[0], y);
            assertTrue(rows > 0 && offset + rows * 1080 <= argb.length);
            // A whole-screen buffer would defeat working in bands.
            assertTrue(argb.length <= 80 * 1024);
            next[0] = y + rows;
        });
        assertEquals(333, next[0]);
    }

    @Test public void stopsAtTheSizeLimitInsteadOfKeepingTheRest() {
        int[] pixels = noise(1080 * 600, 2);
        int size = encode(1080, 600, pixels, Integer.MAX_VALUE).length;
        assertNotNull(encode(1080, 600, pixels, size));
        assertNull(encode(1080, 600, pixels, size - 1));
        int[] rowsRead = {0};
        assertNull(FastPng.encode(1080, 600, 100_000, (argb, offset, y, rows) -> {
            System.arraycopy(pixels, y * 1080, argb, offset, rows * 1080);
            rowsRead[0] += rows;
        }));
        assertTrue("read " + rowsRead[0] + " rows", rowsRead[0] < 200);
        assertNull(encode(1, 1, new int[] {0xff000000}, 0));
    }

    @Test public void aFailureAsksForTheOtherEncoderButLackOfMemoryIsNotHidden() {
        for (int failAt : new int[] {0, 60, 540}) {
            assertNull(FastPng.encode(1080, 600, Integer.MAX_VALUE, (argb, offset, y, rows) -> {
                if (y >= failAt) throw new IllegalStateException("bitmap went away");
            }));
        }
        assertNull(FastPng.encode(0, 5, Integer.MAX_VALUE, (argb, offset, y, rows) -> { }));
        assertThrows(OutOfMemoryError.class, () -> FastPng.encode(10, 10, Integer.MAX_VALUE,
                (argb, offset, y, rows) -> { throw new OutOfMemoryError(); }));
    }
}
