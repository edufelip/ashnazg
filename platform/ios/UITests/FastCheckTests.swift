import XCTest

final class FastCheckTests: XCTestCase {
    private final class Probe {
        var looks: [(start: TimeInterval, end: TimeInterval)] = []
        var cost: TimeInterval = 0
        var readyAt: TimeInterval = 0
        var ready: Bool {
            let start = ProcessInfo.processInfo.systemUptime
            if cost > 0 { Thread.sleep(forTimeInterval: cost) }
            let end = ProcessInfo.processInfo.systemUptime
            looks.append((start, end))
            return end >= readyAt
        }
    }

    @MainActor
    func testLooksAtOnceAndAgainUntilTheConditionHolds() {
        let probe = Probe()
        XCTAssertTrue(FastCheck.wait(timeout: 10) { probe.ready })
        XCTAssertEqual(probe.looks.count, 1)

        let later = Probe()
        later.readyAt = ProcessInfo.processInfo.systemUptime + 0.5
        XCTAssertTrue(FastCheck.wait(timeout: 30) { later.ready })
        XCTAssertGreaterThan(later.looks.count, 1)
    }

    @MainActor
    func testSlowLooksNeverRunBackToBack() {
        let probe = Probe()
        probe.cost = 0.3
        probe.readyAt = .infinity
        XCTAssertFalse(FastCheck.wait(timeout: 3) { probe.ready })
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
        XCTAssertFalse(FastCheck.wait(timeout: 1) { probe.ready })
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

    /// Text that the app changes a moment after typing must not pass.
    @MainActor
    func testAHoldRejectsAConditionThatStopsHolding() {
        let started = ProcessInfo.processInfo.systemUptime
        let elapsed = { ProcessInfo.processInfo.systemUptime - started }
        XCTAssertFalse(FastCheck.wait(timeout: 2, holding: McpBridgeTests.typedTextHold) {
            elapsed() < 1.45
        })
        XCTAssertGreaterThanOrEqual(elapsed(), 2)
    }

    @MainActor
    func testCannotStartAHoldAfterTheDeadline() {
        XCTAssertFalse(FastCheck.wait(timeout: 0, holding: 0.1) { true })
        XCTAssertTrue(FastCheck.wait(timeout: 0) { true })
    }

    @MainActor
    func testAReplacementMustHoldForTheFullInterval() {
        var looks = 0
        var replacement: TimeInterval = 0
        XCTAssertTrue(FastCheck.wait(timeout: 3, holding: 0.3) {
            looks += 1
            if looks == 3 { replacement = ProcessInfo.processInfo.systemUptime }
            return looks != 2
        })
        XCTAssertGreaterThan(replacement, 0)
        XCTAssertGreaterThanOrEqual(ProcessInfo.processInfo.systemUptime - replacement, 0.3)
    }

    @MainActor
    func testAHoldLastsAndMayFinishAfterTheDeadline() {
        let started = ProcessInfo.processInfo.systemUptime
        let elapsed = { ProcessInfo.processInfo.systemUptime - started }
        XCTAssertTrue(FastCheck.wait(timeout: 1, holding: 0.8) { elapsed() >= 0.6 })
        XCTAssertGreaterThanOrEqual(elapsed(), 1.4)
    }

    /// An element can disappear during an action. That must be a timeout, not
    /// a test failure that ends the whole bridge session.
    @MainActor
    func testAMissingElementIsATimeout() {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launch()
        defer { app.terminate() }
        let missing = app.textFields["fixture-does-not-exist"]
        for format in ["value == 'x'", "label != 'x'", "hasKeyboardFocus == true"] {
            XCTAssertFalse(FastCheck.wait(for: NSPredicate(format: format), on: missing, timeout: 1), format)
        }
        XCTAssertNil(FastCheck.attributes(of: missing))
        XCTAssertFalse(McpBridgeTests.awaitKeyboardFocus(missing, timeout: 1))
        XCTAssertFalse(missing.isHittable)
        XCTAssertTrue(app.textFields["fixture-input"].waitForExistence(timeout: 10))
    }

    /// One capture must agree with the separate reads, except that an empty
    /// field has an empty value and not its placeholder.
    @MainActor
    func testOneCaptureAgreesWithTheElement() throws {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launch()
        defer { app.terminate() }
        let plain = app.textFields["fixture-input"]
        let secure = app.secureTextFields["fixture-secret"]
        XCTAssertTrue(plain.waitForExistence(timeout: 60))

        @MainActor func check(_ element: XCUIElement, value: String, focused: Bool, line: UInt = #line) throws {
            let capture = try XCTUnwrap(FastCheck.attributes(of: element), line: line)
            XCTAssertEqual(capture["value"] as? String, value, line: line)
            XCTAssertEqual(element.value as? String, value.isEmpty ? element.placeholderValue : value, line: line)
            XCTAssertEqual(capture["label"] as? String, element.label, line: line)
            XCTAssertEqual(capture["enabled"] as? Bool, element.isEnabled, line: line)
            XCTAssertEqual(capture["hasKeyboardFocus"] as? Bool, focused, line: line)
            XCTAssertEqual(element.value(forKey: "hasKeyboardFocus") as? Bool, focused, line: line)
        }

        for (field, typed, shown) in [(plain, "Probe text", "Probe text"), (secure, "abc", "•••")] {
            try check(field, value: "", focused: false)
            field.tap()
            XCTAssertTrue(McpBridgeTests.awaitKeyboardFocus(field, timeout: 30))
            try check(field, value: "", focused: true)
            field.typeText(typed)
            XCTAssertTrue(FastCheck.wait(for: NSPredicate(format: "value == %@", shown), on: field, timeout: 30))
            try check(field, value: shown, focused: true)
        }
    }
}
