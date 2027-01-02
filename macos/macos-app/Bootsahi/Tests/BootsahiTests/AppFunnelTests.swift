import Foundation
import MediaWriterCore
import XCTest
@testable import Bootsahi

/// What the Mac app counts. The transport is injected: nothing reaches the real endpoint.
@MainActor
final class AppFunnelTests: XCTestCase {
    private final class Sink: @unchecked Sendable {
        private let lock = NSLock()
        private var stored: [URLRequest] = []
        func add(_ request: URLRequest) { lock.lock(); stored.append(request); lock.unlock() }
        var names: [String] { lock.lock(); defer { lock.unlock() }; return stored.compactMap { $0.url?.query } }
    }

    private var suiteName = ""
    private var defaults: UserDefaults!

    override func setUp() {
        super.setUp()
        suiteName = "org.tunaos.tests.appfunnel.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suiteName)
    }

    override func tearDown() {
        defaults.removePersistentDomain(forName: suiteName)
        super.tearDown()
    }

    private let listed = SupportedModel(
        model: "MacBookAir10,1", name: "MacBook Air (M1, 2020)",
        product: "J313AP", soc: "T8103", caution: "Read this.")

    private func make(policy: ManagedPolicy = ManagedPolicy(), hasInstallBackend: Bool = true,
                      checked: Bool = true) -> (AppModeModel, Funnel, Sink) {
        let sink = Sink()
        let funnel = Funnel(defaults: defaults, transport: { sink.add($0) })
        let app = AppModeModel(policy: policy, hasInstallBackend: hasInstallBackend,
                               macProfile: checked ? MoveWelcomeTests.generations[2].profile : nil,
                               funnel: funnel)
        return (app, funnel, sink)
    }

    func testTheSwitchFollowsTheFunnelAndSendsNothingOnOptIn() {
        let (app, funnel, sink) = make()
        XCTAssertFalse(app.sharesStepCounts)
        app.setSharesStepCounts(true)
        XCTAssertTrue(app.sharesStepCounts)
        XCTAssertTrue(funnel.enabled)
        funnel.wait()
        XCTAssertTrue(sink.names.isEmpty, "nothing from before the yes, and no app_open on the yes")
        app.setSharesStepCounts(false)
        XCTAssertFalse(app.sharesStepCounts)
        XCTAssertFalse(funnel.enabled)
        app.count(.options)
        funnel.wait()
        XCTAssertTrue(sink.names.isEmpty)
    }

    func testAnUnavailableFunnelStaysOff() {
        let app = AppModeModel(funnel: .unavailable)
        app.setSharesStepCounts(true)
        XCTAssertFalse(app.sharesStepCounts)
    }

    func testInstallStepsMapToTheirCounts() {
        let expected: [(InstallFlowViewModel.Step, String?)] = [
            (.welcome, nil), (.catalog, nil), (.options, "app_image_chosen"), (.diskSlider, nil),
            (.installing, "app_keep_chosen"), (.recoveryWalkthrough, "app_move_finished"),
            (.done, "app_move_finished"), (.failed("x"), "app_move_failed"),
        ]
        for (step, name) in expected {
            XCTAssertEqual(AppModeModel.funnelName(for: step), name)
            if let name { XCTAssertTrue(Funnel.events.contains(name)) }
        }
    }

    func testCountingAStepSendsItOnlyAfterTheYes() {
        let (app, funnel, sink) = make()
        app.count(.options) // before the yes
        app.setSharesStepCounts(true)
        app.count(.installing)
        app.count(.failed("x"))
        funnel.wait()
        XCTAssertEqual(sink.names, ["p=funnel/app_keep_chosen&e=true", "p=funnel/app_move_failed&e=true"])
    }

    func testThePreflightCountPassesOrFails() {
        XCTAssertEqual(make().0.preflightFunnelName(hardware: .supported(listed)), "app_preflight_pass")
        XCTAssertEqual(make(hasInstallBackend: false).0.preflightFunnelName(hardware: .supported(listed)),
                       "app_preflight_fail")
        XCTAssertEqual(make(policy: ManagedPolicy(disableMigrate: true)).0
            .preflightFunnelName(hardware: .supported(listed)), "app_preflight_fail")
        XCTAssertEqual(make().0.preflightFunnelName(hardware: .unsupported(model: "x", reason: "x")),
                       "app_preflight_fail")
    }

    func testNoPreflightCountWhileTheCheckRuns() {
        let (app, funnel, sink) = make(checked: false)
        XCTAssertNil(app.preflightFunnelName(hardware: .supported(listed)))
        app.setSharesStepCounts(true)
        app.countCheck(hardware: .supported(listed))
        funnel.wait()
        XCTAssertTrue(sink.names.isEmpty)
    }

    func testTheCheckIsCountedOnceTheAnswerIsIn() {
        let (app, funnel, sink) = make()
        app.setSharesStepCounts(true)
        app.countCheck(hardware: .supported(listed))
        funnel.wait()
        XCTAssertEqual(sink.names, ["p=funnel/app_preflight_pass&e=true"])
    }
}
