import XCTest
@testable import MacMoveCore

/// "Can this Mac try?" (macos/docs/adr/0004-try-first-vm.md). The
/// expectations are codes, never sentences.
final class TryVMEligibilityTests: XCTestCase {

    private let gib: Int64 = 1_073_741_824
    private let intel = "intel-t2-macbookpro16-1"
    private let apple = "apple-m1-macbookair10-1"

    /// A Mac that passes every check unless an argument says otherwise.
    private func check(_ name: String? = nil, version: String = "15.1", virtualization: Bool = true,
                       memory: Int64? = 16 * 1_073_741_824, disk: Int64? = 500 * SpacePlanner.gigabyte,
                       canWrite: Bool = true) throws -> TryVMEligibility {
        var profile = try Fixtures.profile(name ?? apple)
        profile.os.productVersion = version
        let compatibility = MacCompatibility.evaluate(profile, modelListed: true, canWrite: canWrite)
        return TryVMEligibility.evaluate(profile, virtualizationSupported: virtualization,
                                         memoryBytes: memory, freeDiskBytes: disk,
                                         compatibility: compatibility)
    }

    func testAMacThatPassesCanTryAndGetsNoOffers() throws {
        for name in [intel, apple] {
            let result = try check(name)
            XCTAssertTrue(result.canTry, name)
            XCTAssertEqual(result.reasons, [], name)
            XCTAssertEqual(result.offers, [], name)
        }
    }

    func testMacOS13IsTheLowestVersion() throws {
        for version in ["13", "13.0", "13.0.1", "14.2", "26.0"] {
            XCTAssertEqual(try check(version: version).reasons, [], version)
        }
        for version in ["12", "12.7.6", "11.0"] {
            XCTAssertEqual(try check(version: version).reasons, [.macOSTooOld], version)
        }
    }

    func testAVersionThatCannotBeReadIsUnknown() throws {
        for version in ["", "unknown", "13.x"] {
            let result = try check(version: version)
            XCTAssertFalse(result.canTry, version)
            XCTAssertEqual(result.reasons, [.macOSUnknown], version)
        }
    }

    func testVirtualizationMustBeSupported() throws {
        XCTAssertEqual(try check(virtualization: false).reasons, [.virtualizationUnsupported])
    }

    func testAReal8GBMacHasEnoughMemory() throws {
        XCTAssertEqual(try check(memory: 8 * gib).reasons, [])
        XCTAssertEqual(try check(memory: 8 * gib - 1).reasons, [.memoryTooSmall])
    }

    func testFreeDiskNeeds110Gigabytes() throws {
        XCTAssertEqual(try check(disk: 110 * SpacePlanner.gigabyte).reasons, [])
        XCTAssertEqual(try check(disk: 110 * SpacePlanner.gigabyte - 1).reasons, [.diskTooSmall])
    }

    func testUnknownMemoryAndDiskAreNotCanTry() throws {
        XCTAssertEqual(try check(memory: nil).reasons, [.memoryUnknown])
        XCTAssertEqual(try check(disk: nil).reasons, [.diskUnknown])
        XCTAssertFalse(try check(memory: nil).canTry)
        XCTAssertFalse(try check(disk: nil).canTry)
    }

    func testEveryFailedCheckIsSaid() throws {
        XCTAssertEqual(try check(version: "12.0", virtualization: false, memory: 4 * gib, disk: 0).reasons,
                       [.macOSTooOld, .virtualizationUnsupported, .memoryTooSmall, .diskTooSmall])
        XCTAssertEqual(try check(version: "", virtualization: false, memory: nil, disk: nil).reasons,
                       [.macOSUnknown, .virtualizationUnsupported, .memoryUnknown, .diskUnknown])
    }

    func testIntelIsOfferedTheStickAndNoInstallBesideMacOS() throws {
        XCTAssertEqual(try check(intel, virtualization: false).offers, [.usbStick, .keepMacOS])
    }

    func testAppleSiliconIsOfferedTheInstallAndNoStick() throws {
        XCTAssertEqual(try check(apple, virtualization: false).offers, [.installBesideMacOS, .keepMacOS])
    }

    func testKeepingMacOSIsOfferedWhenBothRoutesAreRefused() throws {
        XCTAssertEqual(try check(intel, virtualization: false, canWrite: false).offers, [.keepMacOS])
    }
}
