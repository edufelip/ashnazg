package dev.ashnazg.agent;

import dev.ashnazg.agent.WindowGeometryStability.Bounds;
import java.util.List;
import org.junit.Test;
import static org.junit.Assert.*;

public class TapPointTest {
    private static final Bounds SCREEN = new Bounds(0, 0, 1080, 2400);
    private static final Bounds ABOVE_BAR = new Bounds(0, 0, 1080, 2274);

    private static void check(int x, int y, Bounds target, List<Bounds> clips, List<Bounds> touchable) {
        TapPoint point = TapPoint.choose(target, clips, touchable);
        assertEquals(x, point.x);
        assertEquals(y, point.y);
    }

    @Test public void touchesTheMiddle() {
        check(540, 1050, new Bounds(20, 1000, 1060, 1100), List.of(), List.of(SCREEN));
    }

    @Test public void keepsAMiddleThatCanBeTouchedEvenIfAPartIsHidden() {
        check(540, 2215, new Bounds(21, 2147, 1059, 2284), List.of(new Bounds(21, 889, 1059, 2253)), List.of(ABOVE_BAR));
    }

    @Test public void staysInsideTheListThatClipsTheTarget() {
        check(540, 2224, new Bounds(21, 2196, 1059, 2316), List.of(new Bounds(21, 889, 1059, 2253)), List.of(SCREEN));
    }

    @Test public void appliesEveryClip() {
        check(250, 2224, new Bounds(200, 2196, 900, 2316),
                List.of(new Bounds(100, 0, 300, 2400), new Bounds(0, 0, 1080, 2253)), List.of(SCREEN));
    }

    @Test public void staysClearOfAWindowOnTop() {
        check(540, 2256, new Bounds(20, 2239, 1060, 2360), List.of(), List.of(ABOVE_BAR));
    }

    @Test public void takesTheLargestPart() {
        check(800, 150, new Bounds(0, 100, 1000, 200), List.of(),
                List.of(new Bounds(0, 0, 400, 300), new Bounds(600, 0, 1080, 300)));
    }

    @Test public void doesNotMoveWithoutAPartToTouch() {
        check(540, 1050, new Bounds(20, 1000, 1060, 1100), List.of(new Bounds(0, 0, 10, 10)), List.of(SCREEN));
        check(540, 1050, new Bounds(20, 1000, 1060, 1100), List.of(), List.of());
    }
}
