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
        XCTAssertEqual(result.hardware, [.wifi: .mayNeedDriver, .trackpad: .notTested,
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
            XCTAssertEqual(Set(result.hardware.values), [.notTested], name)
            XCTAssertEqual(result.alternatives, [], name)
        }
        // The M1 fixture has FileVault on, the M2 fixture has it off.
        XCTAssertEqual(try check("apple-m1-macbookair10-1").beside.steps, [.fileVaultOn, .recoveryApproval])
        XCTAssertEqual(try check("apple-m2-pro-mac14-9").beside.steps, [.recoveryApproval])
    }

    func testAFailedFileVaultProbeIsSaidBeforeAnyStep() throws {
        var intel = try Fixtures.profile("intel-t2-macbookpro16-1")
        intel.os.fileVault = nil
        XCTAssertEqual(MacCompatibility.evaluate(intel, modelListed: true).usb.steps,
                       [.fileVaultUnknown, .startupSecurityNone, .allowExternalBoot, .optionKeyBoot])

        var apple = try Fixtures.profile("apple-m1-macbookair10-1")
        apple.os.fileVault = nil
        XCTAssertEqual(MacCompatibility.evaluate(apple, modelListed: true).beside.steps,
                       [.fileVaultUnknown, .recoveryApproval])
    }

    func testAModelTheAppDoesNotListIsNoGo() throws {
        let result = try check("apple-m1-macbookair10-1", listed: false)
        XCTAssertEqual(result.beside, .init(.noGo, reasons: [.modelNotListed]))
        XCTAssertEqual(result.alternatives, [.writeForAnotherComputer, .keepMacOS])
    }

    func testAChipThatCouldNotBeReadIsNotCalledUnsupported() throws {
        var profile = try Fixtures.profile("apple-m1-macbookair10-1")
        profile.hardware.cpuBrand = nil
        let result = MacCompatibility.evaluate(profile, modelListed: true)
        XCTAssertEqual(result.beside, .init(.noGo, reasons: [.move(.chipUnknown)]))
    }

    /// The chip was read. It is only not one of the M series.
    func testAChipOutsideTheMSeriesIsCalledUnsupported() throws {
        var profile = try Fixtures.profile("apple-m1-macbookair10-1")
        profile.hardware.cpuBrand = "Apple A18 Pro"
        let result = MacCompatibility.evaluate(profile, modelListed: true)
        XCTAssertEqual(result.beside, .init(.noGo, reasons: [.move(.chipUnsupported)]))
    }

    /// "Apple processor" names no chip.
    func testABrandThatNamesNoChipIsNotCalledUnsupported() throws {
        var profile = try Fixtures.profile("apple-m1-macbookair10-1")
        for brand in ["", "Apple processor"] {
            profile.hardware.cpuBrand = brand
            let result = MacCompatibility.evaluate(profile, modelListed: true)
            XCTAssertEqual(result.beside, .init(.noGo, reasons: [.move(.chipUnknown)]), brand)
        }
    }

    func testAModelThatCouldNotBeReadIsNotCalledUnlisted() throws {
        var profile = try Fixtures.profile("apple-m1-macbookair10-1")
        profile.hardware.model = ""
        let result = MacCompatibility.evaluate(profile, modelListed: false)
        XCTAssertEqual(result.beside, .init(.noGo, reasons: [.modelUnknown]))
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
        let result = try check("apple-m1-macos-12")
        XCTAssertEqual(result.beside, .init(.noGo, reasons: [.move(.macOSTooOld)]))
        XCTAssertEqual(result.alternatives, [.updateMacOS, .writeForAnotherComputer, .keepMacOS])
    }

    func testAnUpdateIsNotOfferedForAModelTheAppDoesNotList() throws {
        let result = try check("apple-m1-macos-12", listed: false)
        XCTAssertEqual(result.beside, .init(.noGo, reasons: [.move(.macOSTooOld), .modelNotListed]))
        XCTAssertEqual(result.alternatives, [.writeForAnotherComputer, .keepMacOS])
    }

    func testAVirtualMacOrAFailedVirtualProbeHasNoRoute() throws {
        var unread = try Fixtures.profile("intel-no-t2-macbookpro14-1")
        unread.hardware.virtualMachine = nil
        let cases: [(MacProfile, MoveRefusal)] = [
            (try Fixtures.profile("virtual-dockur-imacpro1-1"), .virtualMac),
            (try Fixtures.profile("hosted-macos-15-intel"), .virtualMac),
            (unread, .virtualUnknown),
        ]
        for (profile, refusal) in cases {
            let result = MacCompatibility.evaluate(profile, modelListed: true)
            XCTAssertEqual(result.usb, .init(.noGo, reasons: [.move(refusal)]), refusal.rawValue)
            XCTAssertEqual(result.beside, .init(.noGo, reasons: [.move(refusal), .noIntelInstaller]),
                           refusal.rawValue)
            XCTAssertEqual(result.alternatives, [.writeForAnotherComputer, .keepMacOS], refusal.rawValue)
        }
    }

    func testAnotherRefusalAlreadyExplainsAnUnlistedModel() throws {
        for (name, refusal) in [("apple-m3-mac15-3", MoveRefusal.chipNotYet),
                                ("apple-m4-mac16-1", .chipUnsupported),
                                ("virtual-hosted-arm64", .virtualMac)] {
            XCTAssertEqual(try check(name, listed: false).beside.reasons, [.move(refusal)], name)
        }
    }

    func testADiskRefusalStopsTheInstallButNotTheStick() throws {
        let result = try check("intel-imac19-1-fusion")
        XCTAssertEqual(result.usb.verdict, .notTested)
        XCTAssertEqual(result.beside, .init(.noGo, reasons: [.move(.fusionDrive), .noIntelInstaller]))
    }

    func testOnlyABroadcomChipMayNeedADriver() throws {
        XCTAssertEqual(try check("intel-t1-macbookpro13-2").hardware[.wifi], .mayNeedDriver)

        var profile = try Fixtures.profile("intel-no-t2-macbookpro14-1")
        profile.wifi?.vendor = "other"
        XCTAssertEqual(MacCompatibility.evaluate(profile, modelListed: true).hardware[.wifi], .notTested)
        profile.wifi = nil
        XCTAssertEqual(MacCompatibility.evaluate(profile, modelListed: true).hardware[.wifi], .notTested)
    }

    func testAFailedProbeFailsClosed() throws {
        let result = try check("intel-bridge-probe-failed")
        XCTAssertEqual(result.usb, .init(.noGo, reasons: [.move(.generationUnknown)]))
        XCTAssertEqual(result.beside, .init(.noGo, reasons: [.move(.generationUnknown)]))
        XCTAssertEqual(Set(result.hardware.values), [.notTested])
        XCTAssertEqual(result.alternatives, [.writeForAnotherComputer, .keepMacOS])
    }

    // MARK: What the app itself cannot or may not do

    private func mac(arch: String, brand: String) -> MacProfile {
        MacProfile(hardware: .init(arch: arch, model: "fixture", cpuBrand: brand, bridge: .none,
                                   virtualMachine: false),
                   os: .init(productVersion: "15.1", fileVault: true, sip: .enabled),
                   disk: .init(filesystem: "apfs"))
    }

    func testAnAppThatCannotInstallRefusesTheRouteBesideMacOS() {
        let m1 = mac(arch: "arm64", brand: "Apple M1")
        for block: MacCompatibility.Reason in [.appCannotInstall, .installTurnedOff] {
            let result = MacCompatibility.evaluate(m1, modelListed: true, installBlock: block)
            XCTAssertEqual(result.beside.verdict, .noGo)
            XCTAssertEqual(result.beside.reasons.first, block)
            XCTAssertEqual(result.beside.steps, [], "no steps for an install that cannot happen")
            XCTAssertTrue(result.alternatives.contains(.writeForAnotherComputer))
            XCTAssertTrue(result.alternatives.contains(.keepMacOS))
            XCTAssertFalse(result.alternatives.contains(.updateMacOS))
        }
    }

    func testWithWritingOffNoStickIsOffered() {
        for profile in [mac(arch: "x86_64", brand: "Intel(R) Core(TM) i5"), mac(arch: "arm64", brand: "Apple M3")] {
            let result = MacCompatibility.evaluate(profile, modelListed: true, canWrite: false)
            XCTAssertEqual(result.usb.verdict, .noGo)
            XCTAssertTrue(result.usb.reasons.contains(.writeTurnedOff))
            XCTAssertEqual(result.usb.steps, [])
            XCTAssertEqual(result.alternatives, [.keepMacOS])
        }
    }
}
