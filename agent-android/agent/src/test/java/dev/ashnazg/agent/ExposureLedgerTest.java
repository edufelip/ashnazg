package dev.ashnazg.agent;

import static org.junit.Assert.assertEquals;

import java.util.HashMap;
import java.util.List;
import java.util.Map;
import org.junit.Test;

/** Drives the ledger and the tap policy together, the way UiController does. */
public class ExposureLedgerTest {
    private static final StableTargetObservation.Decision WAIT = StableTargetObservation.Decision.WAIT;
    private static final StableTargetObservation.Decision READY = StableTargetObservation.Decision.READY;
    private static final WindowGeometryStability.Bounds FRAME = bounds(0, 0, 1080, 1920);
    private static final WindowGeometryStability.Bounds HERE = bounds(40, 200, 440, 320);
    private static final WindowGeometryStability.Bounds MOVED = bounds(41, 200, 441, 320);
    private static final ExposureLedger.Window APP = window(7, 1, FRAME);
    private static final ExposureLedger.Window IME = window(9, 2, bounds(0, 1200, 1080, 1920));
    private static final List<ExposureLedger.Window> APP_ONLY = List.of(APP);

    private final ExposureLedger ledger = new ExposureLedger();

    @Test public void aTargetWatchedForHalfASecondNeedsOnlyTheSteadyInterval() {
        watch(1000, 1500, HERE);
        assertReadyAfter(120, 1550, HERE);
    }

    @Test public void aRecentlySeenTargetWaitsForTheRestOfTheHalfSecond() {
        watch(1000, 1150, HERE);
        assertReadyAfter(300, 1200, HERE);
    }

    @Test public void withoutAnEarlierObservationTheFullIntervalApplies() {
        assertReadyAfter(500, 90000, HERE);
    }

    @Test public void aTargetThatMovedSinceTheLastSampleRestartsTheFullInterval() {
        watch(1000, 1600, HERE);
        assertReadyAfter(500, 1650, MOVED);
    }

    @Test public void aGapBeforeTheTapEarnsNothingEvenWithoutAnyEvent() {
        // The target may have moved away and back unseen, without any accessibility event.
        watch(1000, 1600, HERE);
        assertReadyAfter(120, 1700, HERE);
        assertReadyAfter(500, 1701, HERE);
        assertReadyAfter(500, 5000, HERE);
    }

    @Test public void aGapBetweenSamplesRestartsTheExposure() {
        watch(1000, 1500, HERE);
        watch(1601, 1701, HERE);
        assertReadyAfter(400, 1701, HERE);
    }

    @Test public void theGapIsMeasuredFromReadToReadNotFromStartToStart() {
        // The samples start 90 ms apart, but their reads of the target can be 130 ms apart.
        ledger.recordFresh(scene(5, APP_ONLY), 1000, 1010, nodes(HERE));
        ledger.recordFresh(scene(5, APP_ONLY), 1090, 1130, nodes(HERE));
        assertReadyAfter(490, 1140, HERE);
        assertEquals(0, ledger.exposedMs(scene(5, APP_ONLY), 1140, 1191, "0/1", node(1, HERE)));
    }

    @Test public void movementBetweenSamplesRestartsTheExposure() {
        see(1000, HERE);
        see(1050, MOVED);
        see(1100, HERE);
        assertReadyAfter(400, 1200, HERE);
    }

    @Test public void aWindowThatOpenedBeforeItsEventArrivedDropsTheCredit() {
        // The keyboard is already listed, but its window event is still queued: generations match.
        see(1000, HERE);
        List<ExposureLedger.Window> withIme = List.of(APP, IME);
        assertEquals(0, ledger.exposedMs(scene(5, withIme), 1050, 1050, "0/1", node(1, HERE)));
    }

    @Test public void aWindowThatOpensWhileStabilizingRestartsTheFullInterval() {
        StableTargetObservation policy = new StableTargetObservation(2000);
        assertEquals(WAIT, tap(policy, HERE, 0, 900, APP_ONLY));
        List<ExposureLedger.Window> withIme = List.of(APP, IME);
        assertEquals(WAIT, tap(policy, HERE, 119, 0, withIme));
        assertEquals(WAIT, tap(policy, HERE, 618, 0, withIme));
        assertEquals(READY, tap(policy, HERE, 619, 0, withIme));
    }

    @Test public void aTargetThatMovesWhileStabilizingRestartsTheFullInterval() {
        StableTargetObservation policy = new StableTargetObservation(2000);
        assertEquals(WAIT, tap(policy, HERE, 0, 900, APP_ONLY));
        assertEquals(WAIT, tap(policy, MOVED, 100, 0, APP_ONLY));
        assertEquals(WAIT, tap(policy, MOVED, 599, 0, APP_ONLY));
        assertEquals(READY, tap(policy, MOVED, 600, 0, APP_ONLY));
    }

    @Test public void creditIsIgnoredAfterAnInterruptedObservation() {
        StableTargetObservation policy = new StableTargetObservation(2000);
        policy.resetAfterMissingWindow();
        assertEquals(WAIT, tap(policy, HERE, 10, 900, APP_ONLY));
        assertEquals(WAIT, tap(policy, HERE, 509, 0, APP_ONLY));
        assertEquals(READY, tap(policy, HERE, 510, 0, APP_ONLY));
    }

    @Test public void aNewWindowGenerationOrAnotherViewAtTheSamePlaceEarnsNoCredit() {
        see(1000, HERE);
        assertEquals(0, ledger.exposedMs(scene(6, APP_ONLY), 1080, 1080, "0/1", node(1, HERE)));
        assertEquals(0, ledger.exposedMs(scene(5, APP_ONLY), 1080, 1080, "0/1", node(2, HERE)));
        assertEquals(0, ledger.exposedMs(scene(5, APP_ONLY), 1080, 1080, "0/2", node(1, HERE)));
        assertEquals(80, ledger.exposedMs(scene(5, APP_ONLY), 1080, 1080, "0/1", node(1, HERE)));
        ledger.clear();
        assertEquals(0, ledger.exposedMs(scene(5, APP_ONLY), 1080, 1080, "0/1", node(1, HERE)));
    }

    @Test public void anUnknownWindowListEarnsNoCredit() {
        ledger.recordFresh(scene(5, List.of()), 1000, 1010, nodes(HERE));
        assertEquals(0, ledger.exposedMs(scene(5, List.of()), 1050, 1050, "0/1", node(1, HERE)));
    }

    @Test public void aCachedReadNeverAddsCredit() {
        // First tap after ordinary snapshots only: nothing fresh was read, so the full interval applies.
        ledger.retainMatching(nodes(HERE));
        ledger.retainMatching(nodes(HERE));
        assertReadyAfter(500, 5000, HERE);
    }

    @Test public void aCachedReadDoesNotBridgeAGapBetweenSamples() {
        watch(1000, 1500, HERE);
        ledger.retainMatching(nodes(HERE));
        // The gap is still measured from the fresh sample at 1500.
        assertReadyAfter(120, 1600, HERE);
        assertReadyAfter(500, 1601, HERE);
    }

    @Test public void aCachedReadThatShowsMovementDropsTheCredit() {
        watch(1000, 1500, HERE);
        ledger.retainMatching(nodes(MOVED));
        ledger.retainMatching(nodes(HERE));
        assertReadyAfter(500, 1550, HERE);
    }

    @Test public void aNodeMissingFromACachedReadLosesItsCredit() {
        watch(1000, 1500, HERE);
        ledger.retainMatching(new HashMap<>());
        assertReadyAfter(500, 1550, HERE);
    }

    /** One earlier fresh sample: a navigation check or a scoped snapshot. */
    private void see(long atMs, WindowGeometryStability.Bounds at) {
        ledger.recordFresh(scene(5, APP_ONLY), atMs, atMs, nodes(at));
    }

    /** Fresh samples every 50 ms, like a navigation check. */
    private void watch(long fromMs, long toMs, WindowGeometryStability.Bounds at) {
        for (long atMs = fromMs; atMs <= toMs; atMs += 50) see(atMs, at);
    }

    /** A tap on a window with no earlier ready observation becomes ready exactly after expectedMs. */
    private void assertReadyAfter(long expectedMs, long tapAtMs, WindowGeometryStability.Bounds at) {
        long exposed = ledger.exposedMs(scene(5, APP_ONLY), tapAtMs, tapAtMs, "0/1", node(1, at));
        StableTargetObservation policy = new StableTargetObservation(2000);
        assertEquals(WAIT, tap(policy, at, 0, exposed, APP_ONLY));
        assertEquals(WAIT, tap(policy, at, expectedMs - 1, 0, APP_ONLY));
        assertEquals(READY, tap(policy, at, expectedMs, 0, APP_ONLY));
    }

    private static StableTargetObservation.Decision tap(StableTargetObservation policy,
            WindowGeometryStability.Bounds at, long elapsedMs, long exposedMs, List<ExposureLedger.Window> windows) {
        return policy.observe(7, 5, 5, at, at, FRAME, true, true, elapsedMs, exposedMs, windows);
    }

    private static ExposureLedger.Scene scene(long generation, List<ExposureLedger.Window> windows) {
        return new ExposureLedger.Scene(7, generation, windows);
    }
    private static Map<String, ExposureLedger.Node> nodes(WindowGeometryStability.Bounds at) {
        Map<String, ExposureLedger.Node> nodes = new HashMap<>();
        nodes.put("0/1", node(1, at));
        return nodes;
    }
    private static ExposureLedger.Node node(int source, WindowGeometryStability.Bounds at) {
        return new ExposureLedger.Node(source, at);
    }
    private static ExposureLedger.Window window(int id, int type, WindowGeometryStability.Bounds at) {
        return new ExposureLedger.Window(id, type, id, type == 1, type == 1, at);
    }
    private static WindowGeometryStability.Bounds bounds(int left, int top, int right, int bottom) {
        return new WindowGeometryStability.Bounds(left, top, right, bottom);
    }
}
