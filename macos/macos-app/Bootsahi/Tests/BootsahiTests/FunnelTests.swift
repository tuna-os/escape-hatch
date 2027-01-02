import Foundation
@testable import MediaWriterCore
import XCTest

/// The transport is injected: no test reaches the real endpoint.
final class FunnelTests: XCTestCase {
    private final class Sink: @unchecked Sendable {
        private let lock = NSLock()
        private var stored: [URLRequest] = []
        func add(_ request: URLRequest) { lock.lock(); stored.append(request); lock.unlock() }
        var requests: [URLRequest] { lock.lock(); defer { lock.unlock() }; return stored }
    }

    private var suiteName = ""
    private var defaults: UserDefaults!

    override func setUp() {
        super.setUp()
        suiteName = "org.tunaos.tests.funnel.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suiteName)
    }

    override func tearDown() {
        defaults.removePersistentDomain(forName: suiteName)
        super.tearDown()
    }

    private func make() -> (Funnel, Sink) {
        let sink = Sink()
        return (Funnel(defaults: defaults, transport: { sink.add($0) }), sink)
    }

    func testOffByDefaultAndAsksOnce() {
        let (funnel, sink) = make()
        XCTAssertFalse(funnel.enabled)
        XCTAssertTrue(funnel.shouldAsk)
        funnel.send(name: "app_open")
        funnel.wait()
        XCTAssertTrue(sink.requests.isEmpty)
        funnel.setEnabled(false)
        XCTAssertFalse(funnel.shouldAsk)
    }

    func testDismissingTheQuestionMeansNo() {
        let (funnel, sink) = make()
        funnel.setEnabled(false)
        funnel.send(name: "app_open")
        funnel.wait()
        XCTAssertTrue(sink.requests.isEmpty)
        XCTAssertFalse(make().0.enabled)
    }

    func testUnreadableValueIsOff() {
        defaults.set(42, forKey: "shareStepCounts")
        XCTAssertFalse(make().0.enabled)
        defaults.set("maybe", forKey: "shareStepCounts")
        XCTAssertFalse(make().0.enabled)
    }

    func testUnknownNameIsRefused() {
        let (funnel, sink) = make()
        funnel.setEnabled(true)
        funnel.send(name: "funnel/../x")
        funnel.send(name: "open")
        funnel.wait()
        XCTAssertTrue(sink.requests.isEmpty)
    }

    func testNameGoesOncePerRun() {
        let (funnel, sink) = make()
        funnel.setEnabled(true)
        funnel.send(name: "app_open")
        funnel.send(name: "app_open")
        funnel.wait()
        XCTAssertEqual(sink.requests.count, 1)
    }

    func testTurningOffStopsSendingAndNothingEarlierIsSentLater() {
        let (funnel, sink) = make()
        funnel.send(name: "app_image_chosen") // before the yes
        funnel.setEnabled(true)
        funnel.send(name: "app_open")
        funnel.wait()
        funnel.setEnabled(false)
        funnel.send(name: "app_download_started")
        funnel.wait()
        funnel.setEnabled(true)
        funnel.wait()
        XCTAssertEqual(sink.requests.compactMap { $0.url?.query }, ["p=funnel/app_open&e=true"])
    }

    func testRequestIsExactlyTheDocumentedOne() throws {
        let (funnel, sink) = make()
        funnel.setEnabled(true)
        funnel.send(name: "app_preflight_pass")
        funnel.wait()
        let request = try XCTUnwrap(sink.requests.first)
        XCTAssertEqual(request.url?.absoluteString,
                       "https://bootables.goatcounter.com/count?p=funnel/app_preflight_pass&e=true")
        XCTAssertEqual(request.httpMethod, "GET")
        XCTAssertEqual(request.allHTTPHeaderFields ?? [:], ["User-Agent": "Escape Hatch/app"])
        XCTAssertNil(request.httpBody)
        XCTAssertFalse(request.httpShouldHandleCookies)
    }

    func testUnavailableFunnelNeverSendsNorAsks() {
        let funnel = Funnel.unavailable
        funnel.setEnabled(true)
        XCTAssertFalse(funnel.enabled)
        XCTAssertFalse(funnel.shouldAsk)
    }

    func testWriterWatchCountsChangesOnly() {
        let (funnel, sink) = make()
        var state = FlowState()
        let watch = FunnelWatch(funnel, state: state)
        state.step = .destination
        watch.written(state) // before the yes
        funnel.setEnabled(true)
        watch.written(state)
        state.step = .progress
        state.stage = .downloading
        watch.written(state)
        state.stage = .writing
        watch.written(state)
        funnel.wait()
        XCTAssertEqual(sink.requests.compactMap { $0.url?.query },
                       ["p=funnel/app_download_started&e=true", "p=funnel/app_download_finished&e=true"])
    }

    func testWriterWatchCountsImageChosenOnce() {
        let (funnel, sink) = make()
        funnel.setEnabled(true)
        var state = FlowState()
        let watch = FunnelWatch(funnel, state: state)
        state.step = .destination
        watch.written(state)
        state.step = .choose
        watch.written(state)
        state.step = .destination
        watch.written(state)
        funnel.wait()
        XCTAssertEqual(sink.requests.compactMap { $0.url?.query }, ["p=funnel/app_image_chosen&e=true"])
    }

    func testWriterWatchCountsASavedISOAsFinished() {
        let (funnel, sink) = make()
        funnel.setEnabled(true)
        var state = FlowState()
        let watch = FunnelWatch(funnel, state: state)
        state.step = .progress
        state.stage = .downloading
        watch.written(state)
        state.step = .done
        state.outcome = .savedISO(URL(fileURLWithPath: "/tmp/x.iso"))
        watch.written(state)
        funnel.wait()
        XCTAssertEqual(sink.requests.compactMap { $0.url?.query },
                       ["p=funnel/app_download_started&e=true", "p=funnel/app_download_finished&e=true"])
    }

    func testWriterWatchDoesNotCountAFailedDownloadAsFinished() {
        let (funnel, sink) = make()
        funnel.setEnabled(true)
        var state = FlowState()
        let watch = FunnelWatch(funnel, state: state)
        state.step = .progress
        state.stage = .downloading
        watch.written(state)
        state.step = .done
        state.outcome = .failed(message: "no network")
        watch.written(state)
        funnel.wait()
        XCTAssertEqual(sink.requests.compactMap { $0.url?.query }, ["p=funnel/app_download_started&e=true"])
    }

    func testAFunnelThatCannotSendIsOffEvenWithAStoredYes() {
        defaults.set("yes", forKey: "shareStepCounts")
        let funnel = Funnel(defaults: defaults, transport: nil)
        XCTAssertFalse(funnel.available)
        XCTAssertFalse(funnel.enabled)
        XCTAssertTrue(make().0.enabled, "with a transport the stored yes holds")
    }
}
