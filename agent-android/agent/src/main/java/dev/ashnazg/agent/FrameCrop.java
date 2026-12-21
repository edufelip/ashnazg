package dev.ashnazg.agent;

import android.graphics.Rect;

/** Safe target crop geometry for one captured frame. */
final class FrameCrop {
    private FrameCrop() {}

    static Rect around(Rect target, int paddingPx, int frameWidth, int frameHeight) {
        if (target == null || target.left >= target.right || target.top >= target.bottom)
            throw new IllegalArgumentException("target bounds are empty");
        if (paddingPx < 0) throw new IllegalArgumentException("paddingPx must be nonnegative");
        if (frameWidth <= 0 || frameHeight <= 0) throw new IllegalArgumentException("frame dimensions must be positive");
        int left = Math.max(0, target.left - paddingPx);
        int top = Math.max(0, target.top - paddingPx);
        int right = Math.min(frameWidth, target.right + paddingPx);
        int bottom = Math.min(frameHeight, target.bottom + paddingPx);
        if (left >= right || top >= bottom) throw new IllegalArgumentException("target is outside the captured frame");
        Rect result = new Rect();
        result.left = left; result.top = top; result.right = right; result.bottom = bottom;
        return result;
    }
}
