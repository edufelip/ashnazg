package dev.ashnazg.agent;

import dev.ashnazg.agent.WindowGeometryStability.Bounds;
import java.util.List;

/** Picks where to touch a target whose reported bounds may reach past the part that a finger can hit. */
final class TapPoint {
    final int x, y;

    private TapPoint(Bounds bounds) {
        // The same rounding as Rect.centerX() and centerY().
        x = (bounds.left + bounds.right) >> 1;
        y = (bounds.top + bounds.bottom) >> 1;
    }

    /**
     * The middle of the target if it can be touched, else the middle of the largest part that can.
     *
     * @param clips the scrolling containers around the target
     * @param touchable the parts of the target's window that no other window covers
     */
    static TapPoint choose(Bounds target, List<Bounds> clips, List<Bounds> touchable) {
        TapPoint middle = new TapPoint(target);
        Bounds clipped = target;
        for (Bounds clip : clips) clipped = intersect(clipped, clip);
        Bounds best = null;
        for (Bounds part : touchable) {
            Bounds visible = intersect(clipped, part);
            if (area(visible) == 0) continue;
            if (middle.inside(visible)) return middle;
            if (best == null || area(visible) > area(best)) best = visible;
        }
        // Nothing left means that the inputs disagree. Then they are no reason to move the touch.
        return best == null ? middle : new TapPoint(best);
    }

    private boolean inside(Bounds b) { return x >= b.left && x < b.right && y >= b.top && y < b.bottom; }

    private static Bounds intersect(Bounds a, Bounds b) {
        return new Bounds(Math.max(a.left, b.left), Math.max(a.top, b.top),
                Math.min(a.right, b.right), Math.min(a.bottom, b.bottom));
    }

    private static long area(Bounds b) {
        return (long) Math.max(0, b.right - b.left) * Math.max(0, b.bottom - b.top);
    }
}
