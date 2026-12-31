import XCTest
@testable import MacMoveCore

/// The compatibility check over one fixture profile for each generation.
/// The expectations are codes, never sentences.
final class MacCompatibilityTests: XCTestCase {

    private func check(_ name: String, listed: Bool = true) throws -> MacCompatibility {
        MacCompatibility.evaluate(try Fixtures.profile(name), modelListed: listed)
    }

    func testIntelNoT2() throws {
        let result = try check("intel-no-t2-macbookpro14-1")
        XCTAssertEqual(result.usb, .init(.notTested, steps: [.optionKeyBoot]))
        XCTAssertEqual(result.beside, .init(.noGo, reasons: [.noIntelInstaller]))
        XCTAssertEqual(result.hardware, [.wifi: .needsDriver, .trackpad: .notTested,
                                         .audio: .notTested, .gpu: .notTested])
        XCTAssertEqual(result.alternatives, [.usbStickOnThisMac, .writeForAnotherComputer, .keepMacOS])
    }

    func testIntelT2() throws {
        let result = try check("intel-t2-macbookpro16-1")
        XCTAssertEqual(result.usb.verdict, .notTested)
        XCTAssertEqual(result.usb.steps, [.fileVaultOn, .startupSecurityNone, .allowExternalBoot, .optionKeyBoot])
        XCTAssertEqual(result.beside, .init(.noGo, reasons: [.noIntelInstaller]))
        XCTAssertEqual(result.hardware, [.wifi: .needsFirmware, .trackpad: .needsDriver,
                                         .audio: .needsDriver, .gpu: .notTested])
    }

    func testAppleM1AndM2GoBesideMacOSButNotFromAStick() throws {
        for name in ["apple-m1-macbookair10-1", "apple-m2-pro-mac14-9"] {
            let result = try check(name)
            XCTAssertEqual(result.usb, .init(.noGo, reasons: [.noUSBBoot]), name)
            XCTAssertEqual(result.beside.verdict, .go, name)
            XCTAssertTrue(result.beside.steps.contains(.recoveryApproval), name)
            XCTAssertEqual(Set(result.hardware.values), [.notTested], name)
            XCTAssertEqual(result.alternatives, [], name)
        }
    }

    func testAModelTheAppDoesNotListIsNoGo() throws {
        let result = try check("apple-m1-macbookair10-1", listed: false)
        XCTAssertEqual(result.beside, .init(.noGo, reasons: [.modelNotListed]))
        XCTAssertEqual(result.alternatives, [.writeForAnotherComputer, .keepMacOS])
    }

    func testAppleM3AndM4HaveNoRoute() throws {
        for (name, refusal, gpu) in [("apple-m3-mac15-3", MoveRefusal.chipNotYet, MacCompatibility.HardwareSupport.unfinished),
                                     ("apple-m4-mac16-1", .chipUnsupported, .notTested)] {
            let result = try check(name)
            XCTAssertEqual(result.usb, .init(.noGo, reasons: [.noUSBBoot]), name)
            XCTAssertEqual(result.beside, .init(.noGo, reasons: [.move(refusal)]), name)
            XCTAssertEqual(result.hardware[.gpu], gpu, name)
            XCTAssertEqual(result.alternatives, [.writeForAnotherComputer, .keepMacOS], name)
        }
    }

    func testOldMacOSOffersAnUpdate() throws {
        XCTAssertEqual(try check("apple-m1-macos-12").alternatives.first, .updateMacOS)
    }

    func testAFailedProbeFailsClosed() throws {
        let result = try check("intel-bridge-probe-failed")
        XCTAssertEqual(result.usb, .init(.noGo, reasons: [.move(.generationUnknown)]))
        XCTAssertEqual(result.beside.verdict, .noGo)
        XCTAssertEqual(Set(result.hardware.values), [.notTested])
    }
}
