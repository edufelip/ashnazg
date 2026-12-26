import XCTest

final class BridgeIdleWatchTests: XCTestCase {
    /// A session in use must outlive the limit; an abandoned one must end.
    @MainActor
    func testOnlyIdleTimeEndsTheSession() {
        let ended = expectation(description: "idle")
        var endedAt: Date?
        let watch = BridgeIdleWatch(limit: 6) {
            endedAt = Date()
            ended.fulfill()
        }
        let started = Date()
        while Date().timeIntervalSince(started) < 9 {
            RunLoop.current.run(until: Date().addingTimeInterval(0.2))
            watch.requestEnded()
        }
        XCTAssertNil(endedAt, "a session with steady requests was ended")

        let lastRequest = Date()
        watch.requestEnded()
        wait(for: [ended], timeout: 30)
        XCTAssertGreaterThanOrEqual(endedAt?.timeIntervalSince(lastRequest) ?? 0, 5.9)
    }
}
