import XCTest

final class FastCheckTests: XCTestCase {
    private final class Probe: NSObject {
        var looks: [(start: TimeInterval, end: TimeInterval)] = []
        var cost: TimeInterval = 0
        var readyAt: TimeInterval = 0
        @objc var ready: Bool {
            let start = ProcessInfo.processInfo.systemUptime
            if cost > 0 { Thread.sleep(forTimeInterval: cost) }
            let end = ProcessInfo.processInfo.systemUptime
            looks.append((start, end))
            return end >= readyAt
        }
    }

    private let ready = NSPredicate(format: "ready == true")

    @MainActor
    func testLooksAtOnceAndAgainUntilTheConditionHolds() {
        let probe = Probe()
        XCTAssertTrue(FastCheck.wait(for: ready, on: probe, timeout: 10))
        XCTAssertEqual(probe.looks.count, 1)

        let later = Probe()
        later.readyAt = ProcessInfo.processInfo.systemUptime + 0.5
        XCTAssertTrue(FastCheck.wait(for: ready, on: later, timeout: 30))
        XCTAssertGreaterThan(later.looks.count, 1)
    }

    @MainActor
    func testSlowLooksNeverRunBackToBack() {
        let probe = Probe()
        probe.cost = 0.3
        probe.readyAt = .infinity
        XCTAssertFalse(FastCheck.wait(for: ready, on: probe, timeout: 3))
        XCTAssertGreaterThan(probe.looks.count, 1)
        // The last look is the one at the deadline.
        for (previous, next) in zip(probe.looks, probe.looks.dropFirst().dropLast()) {
            XCTAssertGreaterThanOrEqual(next.start - previous.end, 0.29)
        }
    }

    @MainActor
    func testKeepsTheWholeDeadline() {
        let probe = Probe()
        probe.readyAt = .infinity
        let started = ProcessInfo.processInfo.systemUptime
        XCTAssertFalse(FastCheck.wait(for: ready, on: probe, timeout: 1))
        XCTAssertGreaterThanOrEqual(ProcessInfo.processInfo.systemUptime - started, 0.99)
        XCTAssertGreaterThanOrEqual((probe.looks.last?.start ?? 0) - started, 0.99)
    }

    /// An `--ios-app` tap and deep link have no effect to check, only the
    /// foreground state, which already holds. If this wait gets fast, their
    /// snapshots show the screen from before the update.
    @MainActor
    func testTheForegroundWaitStillLeavesTimeForTheScreenToUpdate() {
        let app = XCUIApplication()
        app.launch()
        defer { app.terminate() }
        XCTAssertTrue(app.staticTexts["fixture-count"].waitForExistence(timeout: 60))
        XCTAssertEqual(app.state, .runningForeground)
        let started = ProcessInfo.processInfo.systemUptime
        XCTAssertTrue(McpBridgeTests.waitAppForeground(app))
        XCTAssertGreaterThanOrEqual(ProcessInfo.processInfo.systemUptime - started, 0.8)
    }

    /// An element can disappear during an action. Both waits must then report
    /// a timeout, not end the whole bridge session with a test failure.
    @MainActor
    func testAMissingElementIsATimeoutLikeBefore() {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launch()
        defer { app.terminate() }
        let missing = app.textFields["fixture-does-not-exist"]
        let value = NSPredicate(format: "value == %@", "x")
        let old = XCTNSPredicateExpectation(predicate: value, object: missing)
        XCTAssertEqual(XCTWaiter().wait(for: [old], timeout: 3), .timedOut)
        XCTAssertFalse(FastCheck.wait(for: value, on: missing, timeout: 3))
    }
}
