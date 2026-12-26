import XCTest

/// Waits for a condition that proves the effect of an action: the typed value,
/// the changed counter, the revealed target, the keyboard focus.
///
/// `XCTNSPredicateExpectation` looks about once a second, so every such wait
/// cost a second even when the effect was already there. This looks at once.
@MainActor
enum FastCheck {
    static let shortestPause: TimeInterval = 0.05

    /// True once `predicate` holds, false after the deadline. The pause runs
    /// from the end of a check and is at least as long as that check, so slow
    /// queries on a large tree use at most about half of the time.
    static func wait(for predicate: NSPredicate, on object: Any, timeout: TimeInterval) -> Bool {
        let deadline = ProcessInfo.processInfo.systemUptime + timeout
        while true {
            let started = ProcessInfo.processInfo.systemUptime
            if isPresent(object), predicate.evaluate(with: object) { return true }
            let ended = ProcessInfo.processInfo.systemUptime
            let pause = max(shortestPause, ended - started)
            if ended >= deadline { return false }
            // The last look happens at the deadline.
            RunLoop.current.run(until: Date().addingTimeInterval(min(pause, deadline - ended)))
        }
    }

    /// Reading an attribute of an element that is gone records a test failure,
    /// which ends the whole bridge session. `XCTNSPredicateExpectation` only
    /// counts it as "not yet", so this asks for existence first.
    private static func isPresent(_ object: Any) -> Bool {
        guard let element = object as? XCUIElement else { return true }
        return element.exists
    }
}
