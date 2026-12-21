package dev.ashnazg.agent;

import android.graphics.Rect;
import org.junit.Test;
import static org.junit.Assert.*;

public class FrameCropTest {
    @Test public void clampsPaddedTargetToTheCapturedFrame() {
        Rect target = new Rect(); target.left = 90; target.top = 80; target.right = 180; target.bottom = 160;
        Rect expected = new Rect(); expected.left = 70; expected.top = 60; expected.right = 120; expected.bottom = 120;
        Rect actual = FrameCrop.around(target, 20, 120, 120);
        assertEquals(expected.left, actual.left); assertEquals(expected.top, actual.top);
        assertEquals(expected.right, actual.right); assertEquals(expected.bottom, actual.bottom);
    }
    @Test public void rejectsEmptyTargetAndNegativePadding() {
        Rect empty = new Rect();
        try { FrameCrop.around(empty, 4, 200, 120); fail("empty target"); } catch (IllegalArgumentException expected) { }
        Rect target = new Rect(); target.left = 1; target.top = 1; target.right = 2; target.bottom = 2;
        try { FrameCrop.around(target, -1, 200, 120); fail("negative padding"); } catch (IllegalArgumentException expected) { }
    }
}
