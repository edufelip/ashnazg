import XCTest

/// MEASUREMENT ONLY: what one element.snapshot() gives compared with separate reads.
final class SnapshotProbeTests: XCTestCase {
    @MainActor private func recorded(_ name: String, _ body: () -> String) {
        var failures: [String] = []
        let options = XCTExpectedFailure.Options()
        options.isStrict = false
        options.issueMatcher = { failures.append($0.compactDescription); return true }
        let t = ProcessInfo.processInfo.systemUptime
        var result = ""
        XCTExpectFailure("probe", options: options) { result = body() }
        print("PROBE \(name) result=\(result) recorded=\(failures.count) s=\(String(format: "%.2f", ProcessInfo.processInfo.systemUptime - t))")
    }

    @MainActor private func compare(_ name: String, _ e: XCUIElement) {
        let direct = e.value as? String
        guard let c = try? e.snapshot() else { print("PROBE \(name) snapshot threw"); return }
        let o = c as AnyObject
        print("PROBE \(name) value direct=\(String(describing: direct)) snap=\(String(describing: c.value)) placeholder=\(String(describing: c.placeholderValue)) labelSame=\(e.label == c.label) enabledSame=\(e.isEnabled == c.isEnabled)")
        for key in ["hasKeyboardFocus", "hittable", "isHittable"] {
            let has = o.responds(to: NSSelectorFromString(key))
            print("PROBE \(name) \(key) snapshotResponds=\(has) direct=\(key == "hasKeyboardFocus" ? String(describing: e.value(forKey: key)) : String(e.isHittable)) snap=\(has && key == "hasKeyboardFocus" ? String(describing: o.value(forKey: key)) : "-")")
        }
    }

    @MainActor func testProbe() {
        let app = XCUIApplication()
        app.launch()
        let plain = app.textFields["fixture-input"], secret = app.secureTextFields["fixture-secret"], count = app.staticTexts["fixture-count"]
        XCTAssertTrue(plain.waitForExistence(timeout: 60))
        compare("count", count)
        compare("plain-empty", plain)
        compare("secure-empty", secret)
        plain.tap()
        sleep(3)
        compare("plain-focused-empty", plain)
        plain.typeText("Probe tex")
        compare("plain-almost-placeholder", plain)
        plain.typeText("t")
        compare("plain-equals-placeholder", plain)
        secret.tap()
        sleep(3)
        compare("secure-focused-empty", secret)
        secret.typeText("s")
        compare("secure-1", secret)
        secret.typeText("ynthetic")
        compare("secure-9", secret)
        for i in 0..<5 {
            for (n, body) in [("snapshot", { _ = try? plain.snapshot() }), ("exists", { _ = plain.exists }), ("value", { _ = plain.value })] as [(String, () -> Void)] {
                let t = ProcessInfo.processInfo.systemUptime
                body()
                print("PROBE cost \(i) \(n) ms=\(Int((ProcessInfo.processInfo.systemUptime - t) * 1000))")
            }
        }
        let missing = app.textFields["does-not-exist"]
        recorded("missing snapshot") { (try? missing.snapshot()) == nil ? "threw" : "value" }
        recorded("missing isHittable") { "\(missing.isHittable)" }
        recorded("missing hittable-predicate") { "\(NSPredicate(format: "hittable == true AND enabled == true").evaluate(with: missing))" }
        recorded("missing enabled-predicate") { "\(NSPredicate(format: "enabled == true").evaluate(with: missing))" }
        recorded("missing focus-predicate") { "\(NSPredicate(format: "hasKeyboardFocus == true").evaluate(with: missing))" }
        recorded("missing focus-query") { "\(app.textFields.matching(identifier: "does-not-exist").matching(NSPredicate(format: "hasKeyboardFocus == true")).firstMatch.exists)" }
        recorded("missing value-predicate") { "\(NSPredicate(format: "value == %@", "x").evaluate(with: missing))" }
    }
}
