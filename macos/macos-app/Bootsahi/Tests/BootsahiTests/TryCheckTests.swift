import MacMoveCore
import MediaWriterCore
import SwiftUI
import XCTest
@testable import Bootsahi

/// The Try check: each code has words (never pinned here), the host probe
/// decides the result, and the fallback leads out.
@MainActor
final class TryCheckTests: XCTestCase {
    private let gib: Int64 = 1_073_741_824
    private let listed = SupportedModel(
        model: "MacBookAir10,1", name: "MacBook Air (M1, 2020)",
        product: "J313AP", soc: "T8103", caution: "Read this.")

    func testEveryCodeHasWords() {
        let reasons: [TryVMEligibility.Reason] = [.macOSTooOld, .macOSUnknown, .virtualizationUnsupported,
                                                  .memoryTooSmall, .memoryUnknown, .diskTooSmall, .diskUnknown]
        let offers: [TryVMEligibility.Offer] = [.usbStick, .installBesideMacOS, .keepMacOS]
        let refusals: [TryVMPlan.Refusal] = [.noSafeOption, .bareMetalImage]
        let folders: [TryVMFolderCheck.Refusal] = [
            .notAbsolute, .missing, .notADirectory, .homeUnknown, .filesystemRoot, .usersFolder,
            .homeFolder, .volumeRoot, .library, .containsProtected, .overlapsShared]
        let texts = reasons.map(TryVMCopy.reason) + offers.map(TryVMCopy.offer)
            + refusals.map(TryVMCopy.refusal) + folders.map(TryVMCopy.folder)
            + [TryVMCopy.unavailable(.noGuestBuild)]
        for text in texts { XCTAssertFalse(text.isEmpty) }
    }

    private func app(_ host: TryVMHostProbe?, screen: AppModeModel.Screen = .tryCheck) -> AppModeModel {
        AppModeModel(screen: screen, macProfile: MoveWelcomeTests.generations[2].profile, tryHost: host)
    }

    func testEligibilityFollowsTheHostProbe() {
        let big = 200 * gib
        let cases: [(String, TryVMHostProbe?, [TryVMEligibility.Reason]?)] = [
            ("eligible", .init(virtualizationSupported: true, memoryBytes: 16 * gib, freeDiskBytes: big), []),
            ("unsupported", .init(virtualizationSupported: false, memoryBytes: 16 * gib, freeDiskBytes: big),
             [.virtualizationUnsupported]),
            ("memory", .init(virtualizationSupported: true, memoryBytes: 4 * gib, freeDiskBytes: big),
             [.memoryTooSmall]),
            ("disk", .init(virtualizationSupported: true, memoryBytes: 16 * gib, freeDiskBytes: 10 * gib),
             [.diskTooSmall]),
            ("unknown", .init(virtualizationSupported: true, memoryBytes: nil, freeDiskBytes: nil),
             [.memoryUnknown, .diskUnknown]),
            ("not read yet", nil, nil),
        ]
        for (name, host, expected) in cases {
            let result = app(host).tryEligibility(hardware: .supported(listed))
            XCTAssertEqual(result?.reasons, expected, name)
            if let result, !result.canTry { XCTAssertTrue(result.offers.contains(.keepMacOS), name) }
        }
    }

    func testCheckThisMacReadsTheHost() async {
        let host = TryVMHostProbe(virtualizationSupported: true, memoryBytes: 16 * gib, freeDiskBytes: 200 * gib)
        let model = AppModeModel(screen: .installCheck, macProfile: MoveWelcomeTests.generations[2].profile,
                                 collectTryHost: { host })
        XCTAssertNil(model.tryHost)
        await model.checkThisMac()
        XCTAssertEqual(model.tryHost, host)
    }

    func testNavigationAndFallback() {
        let model = app(nil, screen: .installCheck)
        model.openTryCheck()
        XCTAssertEqual(model.screen, .tryCheck)
        model.leaveTryCheck()
        XCTAssertEqual(model.screen, .installCheck)
        model.openTryCheck()
        model.chooseWrite()
        XCTAssertEqual(model.screen, .write)

        let again = app(nil, screen: .tryCheck)
        again.backToStart()
        XCTAssertEqual(again.screen, .chooser)

        let off = AppModeModel(screen: .installCheck, policy: ManagedPolicy(disableMigrate: true))
        off.openTryCheck()
        XCTAssertEqual(off.screen, .chooser)
    }

    func testTryCheckRenders() throws {
        NSApplication.shared.setActivationPolicy(.regular)
        // The checking state is a title and one line of text, so it has far
        // less ink than the result pages; it only has to be not blank.
        let hosts: [(String, TryVMHostProbe?, Double)] = [
            ("checking", nil, 0.001),
            ("eligible", .init(virtualizationSupported: true, memoryBytes: 16 * gib, freeDiskBytes: 200 * gib), 0.01),
            ("fallback", .init(virtualizationSupported: false, memoryBytes: 4 * gib, freeDiskBytes: 10 * gib), 0.01),
        ]
        for (name, host, least) in hosts {
            let view = TryCheckView(hardware: .supported(listed)).environmentObject(app(host))
            let image = try XCTUnwrap(MoveWelcomeTests.render(AnyView(view)))
            XCTAssertGreaterThan(MoveWelcomeTests.ink(image), least, "\(name) rendered blank")
        }
    }
}
