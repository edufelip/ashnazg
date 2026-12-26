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

/// MEASUREMENT ONLY. Arms, one per call: base | exists | snap, plus hold=<ms>.
@MainActor enum M {
    static var mode = "exists"
    static var hold: TimeInterval = 0
    static func begin() {
        let text = (try? String(contentsOfFile: "/tmp/ashnazg-m-arm", encoding: .utf8)) ?? ""
        mode = "exists"; hold = 0
        for part in text.split(whereSeparator: { ", \n".contains($0) }) {
            if part.hasPrefix("hold=") { hold = (Double(part.dropFirst(5)) ?? 0) / 1000 } else { mode = String(part) }
        }
    }
    static func wait(for predicate: NSPredicate, on element: XCUIElement, timeout: TimeInterval,
                     attribute: Bool = false, hold: TimeInterval = 0) -> Bool {
        if mode == "base" {
            let e = XCTNSPredicateExpectation(predicate: predicate, object: element)
            return XCTWaiter().wait(for: [e], timeout: timeout) == .completed
        }
        let now = { ProcessInfo.processInfo.systemUptime }
        let deadline = now() + timeout
        var since: TimeInterval?
        while true {
            let started = now()
            let holds: Bool
            if mode == "snap", attribute {
                holds = (try? element.snapshot()).map {
                    predicate.evaluate(with: ["label": $0.label, "value": $0.value as? String ?? ""] as NSDictionary)
                } ?? false
            } else {
                holds = element.exists && predicate.evaluate(with: element)
            }
            let ended = now()
            // The hold runs from the end of the first good look to the start of the last.
            if holds {
                if since == nil { since = ended }
                if hold == 0 || started - since! >= hold { return true }
            } else { since = nil }
            if ended >= deadline { return false }
            RunLoop.current.run(until: Date().addingTimeInterval(min(max(0.05, ended - started), max(0, deadline - ended))))
        }
    }
}
