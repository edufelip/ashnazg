package dev.ashnazg.agent;

import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.ColorSpace;
import android.graphics.Paint;
import android.test.InstrumentationTestCase;
import java.io.ByteArrayOutputStream;
import java.util.Arrays;
import java.util.Base64;
import java.util.Random;

/** Compares the fast encoder with Android's own PNG on real bitmaps. scripts/ci_emulator.py runs it. */
@SuppressWarnings("deprecation") // The platform's own test runner needs no extra libraries.
public final class FastPngDeviceTest extends InstrumentationTestCase {
    private static final ColorSpace SRGB = ColorSpace.get(ColorSpace.Named.SRGB), P3 = ColorSpace.get(ColorSpace.Named.DISPLAY_P3);

    private static int[] pixels(Bitmap bitmap) {
        int width = bitmap.getWidth(), height = bitmap.getHeight();
        int[] pixels = new int[width * height];
        bitmap.getPixels(pixels, 0, width, 0, 0, width, height);
        return pixels;
    }

    private static Bitmap noise(int width, int height, Bitmap.Config config, boolean alpha, ColorSpace space) {
        int[] pixels = new Random(width).ints((long) width * height).toArray();
        if (!alpha) for (int i = 0; i < pixels.length; i++) pixels[i] |= 0xff000000;
        Bitmap bitmap = Bitmap.createBitmap(width, height, config, alpha, space);
        bitmap.setPixels(pixels, 0, width, 0, 0, width, height);
        return bitmap;
    }

    private static void assertSameAsAndroid(String name, Bitmap bitmap) {
        ImageResponse.Image fast = UiController.fastPng(bitmap, Integer.MAX_VALUE);
        assertNotNull(name + " did not use the fast encoder", fast);
        byte[] png = Base64.getDecoder().decode(fast.toString());
        ByteArrayOutputStream android = new ByteArrayOutputStream();
        assertTrue(bitmap.compress(Bitmap.CompressFormat.PNG, 100, android));
        Bitmap ours = BitmapFactory.decodeByteArray(png, 0, png.length), theirs = BitmapFactory.decodeByteArray(android.toByteArray(), 0, android.size());
        assertNotNull(name + " does not decode", ours);
        assertEquals(name, theirs.getWidth(), ours.getWidth());
        assertEquals(name, theirs.getColorSpace(), ours.getColorSpace());
        assertEquals(name, theirs.hasAlpha(), ours.hasAlpha());
        assertTrue(name + " differs from Android's PNG", Arrays.equals(pixels(theirs), pixels(ours)));
        assertTrue(name + " differs from the bitmap", Arrays.equals(pixels(bitmap), pixels(ours)));
    }

    public void testScreenshotMarksAndCropsMatchAndroid() {
        Bitmap screen = getInstrumentation().getUiAutomation().takeScreenshot();
        assertNotNull(screen);
        assertSameAsAndroid("screenshot", screen);
        Bitmap marked = screen.copy(Bitmap.Config.ARGB_8888, true);
        Canvas canvas = new Canvas(marked);
        Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        paint.setTextSize(24);
        for (int i = 0; i < 20; i++) {
            paint.setColor(0xCCAA00AA);
            canvas.drawRect(i * 9.5f, i * 40, i * 9.5f + 200, i * 40 + 28, paint);
            paint.setColor(Color.WHITE);
            canvas.drawText("" + i, i * 9.5f + 8, i * 40 + 20, paint);
        }
        assertSameAsAndroid("marks", marked);
        assertSameAsAndroid("odd crop", Bitmap.createBitmap(marked, 1, 3, 149, 377));
        assertSameAsAndroid("one pixel", Bitmap.createBitmap(marked, 11, 12, 1, 1));
    }

    public void testOddSizesAndCopiesOfHardwareBitmapsMatchAndroid() {
        for (int[] size : new int[][] {{1, 1}, {1, 301}, {301, 1}, {333, 211}, {1079, 613}}) {
            Bitmap bitmap = noise(size[0], size[1], Bitmap.Config.ARGB_8888, false, SRGB);
            assertSameAsAndroid(size[0] + "x" + size[1], bitmap);
            // UiAutomation also makes its bitmap by copying a hardware one.
            assertSameAsAndroid("copy of hardware " + size[0] + "x" + size[1],
                    bitmap.copy(Bitmap.Config.HARDWARE, false).copy(Bitmap.Config.ARGB_8888, false));
        }
    }

    public void testEveryOtherBitmapIsLeftToAndroid() {
        Bitmap plain = noise(31, 17, Bitmap.Config.ARGB_8888, false, SRGB);
        assertNotNull(UiController.fastPng(plain, Integer.MAX_VALUE));
        assertNull("too large", UiController.fastPng(plain, 500));
        assertNull("hardware", UiController.fastPng(plain.copy(Bitmap.Config.HARDWARE, false), Integer.MAX_VALUE));
        assertNull("alpha", UiController.fastPng(noise(31, 17, Bitmap.Config.ARGB_8888, true, SRGB), Integer.MAX_VALUE));
        assertNull("Display P3", UiController.fastPng(noise(31, 17, Bitmap.Config.ARGB_8888, false, P3), Integer.MAX_VALUE));
        for (Bitmap.Config config : new Bitmap.Config[] {Bitmap.Config.RGBA_F16, Bitmap.Config.RGB_565, Bitmap.Config.RGBA_1010102})
            assertNull(config.name(), UiController.fastPng(noise(31, 17, config, false, SRGB), Integer.MAX_VALUE));
        plain.setHasAlpha(true);
        assertNull("marked as transparent", UiController.fastPng(plain, Integer.MAX_VALUE));
    }

    public void testAFailureInsideTheEncoderIsLeftToAndroid() {
        Bitmap plain = noise(31, 17, Bitmap.Config.ARGB_8888, false, SRGB);
        // Asking for a row that does not exist makes the real getPixels throw.
        assertNull(FastPng.encode(31, 17, Integer.MAX_VALUE, (argb, offset, y, rows) -> plain.getPixels(argb, offset, 31, 0, y + 1, 31, rows)));
    }
}
