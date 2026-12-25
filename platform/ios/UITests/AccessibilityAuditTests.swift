import XCTest

/// Runs Apple's accessibility audit over the two audit screens of the fixture
/// and attaches each result as JSON lines, in the shape `scripts/native_audit.py`
/// reads. Only rule names, accessibility identifiers and fixed keys are attached:
/// never screen text, frames or issue descriptions.
final class AccessibilityAuditTests: XCTestCase {
    private static let labelRule = "sufficientElementDescription"
    private static let maxFindings = 100
    /// Apple stops an audit after about 15 seconds and throws this error without a
    /// result. A busy Mac can need longer, so only this error is worth another try.
    private static let unfinished = (domain: "com.apple.xcode.xctest.accessibilityAudit", code: -56)
    private static let maxAttempts = 3
    /// Named one by one, not `.all`: a type added by a later Xcode must not be
    /// covered silently, and the report has to say which rules were requested.
    private static let rules: [(name: String, type: XCUIAccessibilityAuditType)] = [
        ("contrast", .contrast),
        ("dynamicType", .dynamicType),
        ("elementDetection", .elementDetection),
        ("hitRegion", .hitRegion),
        ("sufficientElementDescription", .sufficientElementDescription),
        ("textClipped", .textClipped),
        ("trait", .trait),
    ]

    private struct Finding {
        let rule: String
        let target: String
    }

    private struct UnknownAuditType: Error {
        let rawValue: UInt64
    }

    override func setUp() {
        super.setUp()
        continueAfterFailure = false
    }

    @MainActor
    func testNotesMissingLabelIsReported() throws {
        try assertSeededIssueFound(screen: "notes", target: "audit-notes-save")
    }

    @MainActor
    func testNotesCorrectedLabelIsNotReported() throws {
        try assertLabelRuleQuiet(screen: "notes", target: "audit-notes-save")
    }

    @MainActor
    func testQueueMissingLabelIsReported() throws {
        try assertSeededIssueFound(screen: "queue", target: "audit-queue-retry")
    }

    @MainActor
    func testQueueCorrectedLabelIsNotReported() throws {
        try assertLabelRuleQuiet(screen: "queue", target: "audit-queue-retry")
    }

    /// The audit is expected to find the seeded issue, so finding it passes the
    /// test and missing it fails the test.
    @MainActor
    private func assertSeededIssueFound(screen: String, target: String) throws {
        let findings = try audit(screen: screen, variant: "missing_label", target: target)
        let seeded = findings.filter { $0.rule == Self.labelRule && $0.target == target }
        XCTAssertEqual(seeded.count, 1, "the seeded missing label was not found exactly once")
    }

    @MainActor
    private func assertLabelRuleQuiet(screen: String, target: String) throws {
        let findings = try audit(screen: screen, variant: "corrected", target: target)
        XCTAssertFalse(
            findings.contains { $0.rule == Self.labelRule }, "the corrected label was reported")
    }

    @MainActor
    private func audit(screen: String, variant: String, target: String) throws -> [Finding] {
        let app = XCUIApplication()
        app.launchArguments = ["--audit-screen", screen, "--audit-variant", variant]
        app.launch()
        defer { app.terminate() }
        // Without this an audit of the wrong or an empty screen would look clean.
        XCTAssertTrue(
            app.buttons[target].waitForExistence(timeout: 10), "the audit screen did not appear")

        var findings: [Finding] = []
        let requested = Self.rules.reduce(into: XCUIAccessibilityAuditType()) { $0.formUnion($1.type) }
        for attempt in 1...Self.maxAttempts {
            // An audit that did not finish may already have reported some issues.
            findings = []
            do {
                try app.performAccessibilityAudit(for: requested) { issue in
                    guard let rule = Self.rules.first(where: { $0.type == issue.auditType }) else {
                        throw UnknownAuditType(rawValue: UInt64(issue.auditType.rawValue))
                    }
                    findings.append(Finding(rule: rule.name, target: Self.alias(issue.element)))
                    // True tells XCTest the issue is handled, so it does not fail the test here.
                    return true
                }
                break
            } catch let error as NSError
                where error.domain == Self.unfinished.domain && error.code == Self.unfinished.code
                && attempt < Self.maxAttempts
            {
                XCTContext.runActivity(
                    named: "Audit attempt \(attempt) of \(Self.maxAttempts) did not finish. "
                        + "Issues dropped: \(findings.count)"
                ) { _ in }
            }
        }
        // Reached only if the audit finished: a thrown error leaves no report at all.
        try attach(findings, screen: screen, variant: variant)
        return findings
    }

    @MainActor
    private func attach(_ findings: [Finding], screen: String, variant: String) throws {
        let common: [String: Any] = [
            "source": "apple-xctest", "screen": screen, "state": variant, "scope": "application",
        ]
        let reported = findings.prefix(Self.maxFindings)
        var lines: [[String: Any]] = reported.map { finding in
            common.merging([
                "type": "finding", "rule": finding.rule, "target": finding.target,
                // Apple's audit issues carry no severity.
                "severity": "not_reported",
            ]) { $1 }
        }
        // Always last. Its absence, or a count that differs, marks a cut-off report.
        lines.append(common.merging([
            "type": "scan", "findings": reported.count,
            "truncated": reported.count < findings.count,
            "evaluated_rules": Self.rules.map { $0.name }, "not_run_rules": [String](),
        ]) { $1 })
        let text = try lines.map { line in
            let data = try JSONSerialization.data(withJSONObject: line, options: [.sortedKeys])
            return String(decoding: data, as: UTF8.self) + "\n"
        }.joined()
        let attachment = XCTAttachment(string: text)
        attachment.name = "accessibility-audit-\(screen)-\(variant)"
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    /// The identifier when it is a plain one. Labels are never used as a fallback,
    /// because they can hold user text.
    @MainActor
    private static func alias(_ element: XCUIElement?) -> String {
        guard let element, element.exists else { return "unidentified" }
        let identifier = element.identifier
        let plain = "^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"
        return identifier.range(of: plain, options: .regularExpression) == nil
            ? "unidentified" : identifier
    }
}
