import UIKit
import UserNotifications

// Synthetic app for the measurement branch. ashmeasure://n/<count> rebuilds the
// main screen with <count> labelled rows and scrolls it back to the top.
@main
final class AppDelegate: UIResponder, UIApplicationDelegate {
    var window: UIWindow?
    let main = MainScreen()

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]?) -> Bool {
        let window = UIWindow(frame: UIScreen.main.bounds)
        window.rootViewController = UINavigationController(rootViewController: main)
        window.makeKeyAndVisible()
        self.window = window
        return true
    }

    func application(_ app: UIApplication, open url: URL,
                     options: [UIApplication.OpenURLOptionsKey: Any] = [:]) -> Bool {
        main.navigationController?.popToRootViewController(animated: false)
        main.rebuild(rows: Int(url.lastPathComponent) ?? 20)
        return true
    }
}

final class MainScreen: UIViewController {
    private let scroll = UIScrollView()
    private var count = 0
    private var late = 0

    override func viewDidLoad() {
        view.backgroundColor = .white
        scroll.frame = view.bounds
        scroll.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        view.addSubview(scroll)
        rebuild(rows: 20)
    }

    func rebuild(rows: Int) {
        view.endEditing(true)
        scroll.subviews.forEach { $0.removeFromSuperview() }
        count = 0; late = 0
        var y: CGFloat = 10
        func add(_ v: UIView, _ id: String, _ height: CGFloat = 36) {
            v.frame = CGRect(x: 16, y: y, width: 340, height: height)
            v.accessibilityIdentifier = id
            scroll.addSubview(v)
            y += height + 4
        }
        func button(_ title: String, _ id: String, _ action: Selector) {
            let b = UIButton(type: .system)
            b.setTitle(title, for: .normal)
            b.addTarget(self, action: action, for: .touchUpInside)
            add(b, id)
        }
        let counter = UILabel(); counter.text = "Count: 0"; add(counter, "count")
        let lateLabel = UILabel(); lateLabel.text = "Late: 0"; add(lateLabel, "late")
        button("Increment", "inc", #selector(increment))
        button("Increment later", "inc-later", #selector(incrementLater))
        button("Open details", "push", #selector(push))
        let field = UITextField(); field.borderStyle = .roundedRect; field.placeholder = "Name"
        field.autocorrectionType = .no; field.spellCheckingType = .no; add(field, "field")
        button("Ask permission", "ask", #selector(ask))
        // One swipe reveals this target; it starts below the fold.
        let below = y + 620
        for row in 0..<rows {
            if y >= below, scroll.viewWithTag(77) == nil {
                let target = UIButton(type: .system); target.setTitle("Below", for: .normal); target.tag = 77
                add(target, "below")
            }
            let label = UILabel()
            label.text = "Row \(row)"
            add(label, "row-\(row)")
        }
        scroll.contentSize = CGSize(width: view.bounds.width, height: y + 400)
        scroll.setContentOffset(CGPoint(x: 0, y: -scroll.adjustedContentInset.top), animated: false)
    }

    private func label(_ id: String) -> UILabel? {
        scroll.subviews.first { $0.accessibilityIdentifier == id } as? UILabel
    }
    @objc private func increment() { count += 1; label("count")?.text = "Count: \(count)" }
    @objc private func incrementLater() {
        // Stands for a short network answer.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) {
            self.late += 1; self.label("late")?.text = "Late: \(self.late)"
        }
    }
    @objc private func ask() {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { _, _ in }
    }
    @objc private func push() { navigationController?.pushViewController(DetailScreen(), animated: true) }
}

final class DetailScreen: UIViewController {
    override func viewDidLoad() {
        view.backgroundColor = .white
        title = "Details"
        for i in 0..<12 {
            let label = UILabel(frame: CGRect(x: 16, y: 120 + CGFloat(i) * 40, width: 340, height: 36))
            label.text = "Detail \(i)"
            label.accessibilityIdentifier = "detail-\(i)"
            view.addSubview(label)
        }
    }
}
