import XCTest
@testable import MacMoveCore

/// The Try VM plan (macos/docs/adr/0004-try-first-vm.md). The expectations are
/// codes and data, never sentences.
final class TryVMPlanTests: XCTestCase {

    private let gib: Int64 = 1_073_741_824
    private let image = "ghcr.io/tuna-os/yellowfin:latest"

    private func eligibility(_ reasons: [TryVMEligibility.Reason] = []) -> TryVMEligibility {
        TryVMEligibility(reasons: reasons, offers: reasons.isEmpty ? [] : [.keepMacOS])
    }

    private func make(arch: String = "arm64", ref: String? = nil, index: Set<String> = ["arm64", "amd64"],
                      memory: Int64 = 16 * 1_073_741_824, cores: Int = 8,
                      eligible: TryVMEligibility? = nil, shares: TryVMShareList = TryVMShareList(),
                      flatpaks: [String] = []) -> TryVMPlan.Outcome {
        TryVMPlan.make(eligibility: eligible ?? eligibility(), macArchitecture: arch,
                       imageRef: ref ?? image, indexArchitectures: index, macMemoryBytes: memory,
                       macCores: cores, shares: shares, flatpaks: flatpaks)
    }

    private func plan(_ outcome: TryVMPlan.Outcome, line: UInt = #line) throws -> TryVMPlan {
        guard case .plan(let plan) = outcome else {
            XCTFail("expected a plan, got \(outcome)", line: line)
            throw XCTSkip("no plan")
        }
        return plan
    }

    func testArm64MacGetsAnArm64GuestWhenTheIndexListsIt() throws {
        let result = try plan(make(arch: "arm64", index: ["arm64"]))
        XCTAssertEqual(result.guestArchitecture, "arm64")
        XCTAssertEqual(result.imageRef, image)
        XCTAssertEqual(result.diskBytes, 40 * SpacePlanner.gigabyte)
        XCTAssertEqual(result.shares, [])
    }

    func testArm64MacWithoutAnArm64ImageHasNoSafeOption() {
        XCTAssertEqual(make(arch: "arm64", index: ["amd64"]), .refused(.noSafeOption))
        XCTAssertEqual(make(arch: "arm64", index: []), .refused(.noSafeOption))
    }

    func testIntelMacMapsToAmd64AndNeverFallsBack() throws {
        XCTAssertEqual(try plan(make(arch: "x86_64", index: ["amd64"])).guestArchitecture, "amd64")
        XCTAssertEqual(make(arch: "x86_64", index: ["arm64"]), .refused(.noSafeOption))
        XCTAssertEqual(make(arch: "ppc", index: ["arm64", "amd64"]), .refused(.noSafeOption))
    }

    func testAsahiImagesAreRefused() {
        for ref in ["ghcr.io/tuna-os/yellowfin:latest-asahi", "ghcr.io/tuna-os/yellowfin-asahi:42",
                    "ghcr.io/tuna-os/yellowfin:42-asahi-20270101"] {
            XCTAssertEqual(make(ref: ref), .refused(.bareMetalImage), ref)
        }
        XCTAssertNotEqual(make(ref: "ghcr.io/tuna-os/asahina:latest"), .refused(.bareMetalImage))
    }

    func testIneligibleProfilePassesItsReasonsThrough() {
        let reasons: [TryVMEligibility.Reason] = [.memoryTooSmall, .diskTooSmall]
        XCTAssertEqual(make(index: [], eligible: eligibility(reasons)), .ineligible(reasons))
    }

    func testMemoryIsHalfRoundedDownToAMiB() throws {
        XCTAssertEqual(try plan(make(memory: 16 * gib)).memoryBytes, 8 * gib)
        let odd = 8 * gib + 3 * 1_048_576 + 12_345
        XCTAssertEqual(try plan(make(memory: odd)).memoryBytes, 4 * gib + 1_048_576)
    }

    func testCPUCountIsCoresMinusOneWithAFloorOfOne() throws {
        XCTAssertEqual(try plan(make(cores: 8)).cpuCount, 7)
        XCTAssertEqual(try plan(make(cores: 2)).cpuCount, 1)
        XCTAssertEqual(try plan(make(cores: 1)).cpuCount, 1)
        XCTAssertEqual(try plan(make(cores: 0)).cpuCount, 1)
    }

    func testSharesKeepTheListOrderAndAccess() throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("tryvmplan-\(UUID().uuidString)")
        let first = root.appendingPathComponent("a"), second = root.appendingPathComponent("b")
        for folder in [first, second] {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        }
        defer { try? FileManager.default.removeItem(at: root) }

        var list = TryVMShareList()
        XCTAssertNil(list.add(first.path, home: "/Users/test", volumeRoots: ["/"]))
        XCTAssertNil(list.add(second.path, home: "/Users/test", volumeRoots: ["/"], writable: true))

        let shares = try plan(make(shares: list)).shares
        XCTAssertEqual(shares.map(\.path), list.folders.map(\.path))
        XCTAssertEqual(shares.map(\.readOnly), [true, false])
        XCTAssertEqual(Set(shares.map(\.tag)).count, 2)
    }

    func testChosenAppsAreCarriedInOrderAndMayBeEmpty() throws {
        XCTAssertEqual(try plan(make(flatpaks: ["org.b.B", "org.a.A"])).flatpaks, ["org.b.B", "org.a.A"])
        XCTAssertEqual(try plan(make()).flatpaks, [])
    }
}
