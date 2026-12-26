import XCTest

/// Waits for a condition that proves the effect of an action: the typed value,
/// the changed counter, the revealed target, the keyboard focus.
///
/// `XCTNSPredicateExpectation` looks about once a second, so every such wait
/// cost a second even when the effect was already there. This looks at once.
@MainActor
enum FastCheck {
    static let shortestPause: TimeInterval = 0.05

    /// True once `condition` holds, false after the deadline. With `holding`,
    /// it must hold in every look for that long; a hold that began before the
    /// deadline may finish after it. The pause runs from the end of a look and
    /// is at least as long as that look, so slow queries on a large tree use
    /// at most about half of the time.
    static func wait(timeout: TimeInterval, holding: TimeInterval = 0, until condition: () -> Bool) -> Bool {
        let deadline = ProcessInfo.processInfo.systemUptime + timeout
        var heldSince: TimeInterval?
        while true {
            let started = ProcessInfo.processInfo.systemUptime
            let holds = condition()
            let ended = ProcessInfo.processInfo.systemUptime
            var pause = max(shortestPause, ended - started)
            if holds {
                if holding == 0 { return true }
                if let since = heldSince {
                    if started - since >= holding { return true }
                } else {
                    guard ended < deadline else { return false }
                    heldSince = ended
                }
            } else {
                heldSince = nil
                if ended >= deadline { return false }
                // The last look happens at the deadline.
                pause = min(pause, deadline - ended)
            }
            RunLoop.current.run(until: Date().addingTimeInterval(pause))
        }
    }

    /// The same for `label`, `value`, `enabled` and `hasKeyboardFocus` of an
    /// element. A missing element counts as "not yet".
    static func wait(
        for predicate: NSPredicate,
        on element: XCUIElement,
        timeout: TimeInterval,
        holding: TimeInterval = 0
    ) -> Bool {
        wait(timeout: timeout, holding: holding) {
            guard let current = attributes(of: element) else { return false }
            return predicate.evaluate(with: current as NSDictionary)
        }
    }

    /// The attributes of one native capture, nil for a missing element.
    ///
    /// Reading an attribute from an element that is gone records a test
    /// failure, which ends the whole bridge session. A capture throws instead,
    /// and nothing can disappear between two reads.
    ///
    /// The value of an empty field is empty here, while the element reports
    /// its placeholder. So a placeholder never passes for typed text.
    static func attributes(of element: XCUIElement) -> [String: Any]? {
        guard let capture = try? element.snapshot() else { return nil }
        return [
            "label": capture.label,
            "value": capture.value as? String ?? "",
            "enabled": capture.isEnabled,
            "hasKeyboardFocus": hasKeyboardFocus(capture),
        ]
    }

    static func hasKeyboardFocus(_ capture: any XCUIElementSnapshot) -> Bool {
        let native = capture as AnyObject
        let focus = "hasKeyboardFocus"
        if native.responds(to: NSSelectorFromString(focus)),
           native.value(forKey: focus) as? Bool == true { return true }
        return capture.children.contains { hasKeyboardFocus($0) }
    }
}
