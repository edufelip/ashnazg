import SwiftUI
import UIKit

@main
struct ProbeApp: App {
    private let audit = AccessibilityAuditScreen(arguments: ProcessInfo.processInfo.arguments)

    var body: some Scene {
        WindowGroup {
            if let audit {
                AccessibilityAuditView(screen: audit)
            } else {
                ProbeView()
            }
        }
    }
}

private struct ProbeView: View {
    @State private var count = 0
    @State private var input = ""
    @State private var secret = ""

    var body: some View {
        VStack(spacing: 24) {
            Text("Count: \(count)")
                .font(.title)
                .accessibilityIdentifier("fixture-count")
            Button("Increment") { count += 1 }
                .accessibilityIdentifier("fixture-increment")
            TextField("Probe text", text: $input)
                .textFieldStyle(.roundedBorder)
                .accessibilityIdentifier("fixture-input")
            // Synthetic secure field: its value must never be serialized into
            // any snapshot; the bridge types into it but only redaction is
            // observable.
            SecureField("Fixture secret", text: $secret)
                .textFieldStyle(.roundedBorder)
                .accessibilityIdentifier("fixture-secret")
        }
        .padding(24)
    }
}

/// Two controlled screens for the native accessibility audit, shown only when
/// the audit test asks for one. They share no text or identifiers, so a rule
/// that fires on both cannot depend on either name.
private struct AccessibilityAuditScreen {
    let title: String
    let titleIdentifier: String
    let buttonIdentifier: String
    let buttonLabel: String?

    /// Nil without `--audit-screen`. A misspelled value stops the app instead
    /// of picking a screen or variant for the audit.
    init?(arguments: [String]) {
        func value(after flag: String) -> String? {
            guard let index = arguments.firstIndex(of: flag) else { return nil }
            precondition(index + 1 < arguments.count, "\(flag) needs a value")
            return arguments[index + 1]
        }
        guard let name = value(after: "--audit-screen") else { return nil }
        let label: String
        switch name {
        case "notes":
            title = "Meeting notes"
            titleIdentifier = "audit-notes-title"
            buttonIdentifier = "audit-notes-save"
            label = "Save note"
        case "queue":
            title = "Upload queue"
            titleIdentifier = "audit-queue-title"
            buttonIdentifier = "audit-queue-retry"
            label = "Retry upload"
        default:
            preconditionFailure("unknown --audit-screen")
        }
        switch value(after: "--audit-variant") {
        case "missing_label": buttonLabel = nil
        case "corrected": buttonLabel = label
        default: preconditionFailure("unknown or missing --audit-variant")
        }
    }
}

private struct AccessibilityAuditView: View {
    let screen: AccessibilityAuditScreen

    var body: some View {
        VStack(spacing: 24) {
            Text(screen.title)
                .font(.title)
                .accessibilityIdentifier(screen.titleIdentifier)
            IconButton(identifier: screen.buttonIdentifier, label: screen.buttonLabel)
                .frame(width: 64, height: 64)
        }
        .padding(24)
    }
}

/// A UIKit button with a drawn icon. SwiftUI and SF Symbols both supply a label
/// of their own, which would hide the missing one.
private struct IconButton: UIViewRepresentable {
    let identifier: String
    let label: String?

    func makeUIView(context: Context) -> UIButton {
        let button = UIButton(type: .custom)
        let icon = UIGraphicsImageRenderer(size: CGSize(width: 32, height: 32)).image { context in
            UIColor.black.setFill()
            context.fill(CGRect(x: 0, y: 0, width: 32, height: 32))
        }
        button.setImage(icon, for: .normal)
        button.backgroundColor = .white
        button.accessibilityIdentifier = identifier
        button.accessibilityLabel = label
        return button
    }

    func updateUIView(_ button: UIButton, context: Context) {}
}
