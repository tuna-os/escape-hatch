import Combine
import MacMoveCore
import MediaWriterCore
import SwiftUI
import XCTest
@testable import Bootsahi

/// The Try setup: which systems a Mac is offered, the shared folders, the app
/// equivalents and the plan they make. Words are never pinned here.
@MainActor
final class TrySetupTests: XCTestCase {
    private let gib: Int64 = 1_073_741_824
    private let listed = SupportedModel(
        model: "MacBookAir10,1", name: "MacBook Air (M1, 2020)",
        product: "J313AP", soc: "T8103", caution: "Read this.")
    private var scratch: URL!

    override func setUpWithError() throws {
        scratch = FileManager.default.temporaryDirectory.appendingPathComponent("try-setup-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: scratch, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: scratch)
    }

    private func directory(_ path: String) throws -> URL {
        let url = scratch.appendingPathComponent(path)
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }

    private func move(_ id: String, image: String?, architectures: [String]) -> MoveListing {
        MoveListing(id: id, listing: "", macImageRef: nil, linuxImageRef: image,
                    listed: .init(displayName: id.uppercased(), logo: "", logoDark: "", color: "",
                                  preview: false, architectures: architectures))
    }

    private var moves: [MoveListing] {
        [move("a", image: "ghcr.io/x/a:stable", architectures: ["amd64", "arm64"]),
         move("b", image: "ghcr.io/x/b:stable", architectures: ["amd64"]),
         move("c", image: "ghcr.io/x/c:gnome-asahi", architectures: ["arm64"]),
         move("d", image: nil, architectures: [])]
    }

    private func profile(arch: String) -> MacProfile {
        var profile = MoveWelcomeTests.generations[2].profile
        profile.hardware.arch = arch
        return profile
    }

    private func host(memory: Int64 = 16) -> TryVMHostProbe {
        TryVMHostProbe(virtualizationSupported: true, memoryBytes: memory * gib,
                       freeDiskBytes: 200 * gib, cpuCount: 8)
    }

    private func model(arch: String = "arm64", host: TryVMHostProbe? = nil,
                       bookmark: @escaping (URL) throws -> Data = { _ in Data([1]) },
                       catalog: @escaping () -> Data? = TrySetupModel.bundledCatalog,
                       applications: [URL] = []) throws -> TrySetupModel {
        let home = try directory("home")
        let profile = profile(arch: arch)
        let host = host ?? self.host()
        let eligibility = AppModeModel(screen: .tryCheck, macProfile: profile, tryHost: host)
            .tryEligibility(hardware: .supported(listed))
        let setup = TrySetupModel(home: home.path, volumeRoots: [], makeBookmark: bookmark,
                                  applicationFolders: applications, readCatalog: catalog)
        setup.update(eligibility: eligibility, host: host, profile: profile, moves: moves)
        return setup
    }

    func testBundledAppsCatalogIsTheMigrationCatalog() throws {
        var repo = URL(fileURLWithPath: #filePath)
        for _ in 0..<6 { repo.deleteLastPathComponent() }
        let source = try Data(contentsOf: repo.appendingPathComponent("bootc-migrate/catalog/apps.json"))
        XCTAssertEqual(TrySetupModel.bundledCatalog(), source)
    }

    func testSystemsFollowTheArchitectureOfTheMac() throws {
        let arm = try model(arch: "arm64")
        XCTAssertEqual(arm.systems.map(\.id), ["a"])
        XCTAssertEqual(arm.refusedSystems.map(\.id), ["b", "c"])
        XCTAssertEqual(arm.refusedSystems.map(\.refusal), [.noSafeOption, .bareMetalImage])

        let intel = try model(arch: "x86_64")
        XCTAssertEqual(intel.systems.map(\.id), ["a", "b"])
        XCTAssertEqual(intel.refusedSystems.map(\.id), ["c"])
        XCTAssertEqual(intel.refusedSystems.map(\.refusal), [.bareMetalImage])
    }

    func testAMacThatCannotTryOffersNothing() throws {
        let setup = try model(host: TryVMHostProbe(virtualizationSupported: false, memoryBytes: 16 * gib,
                                                    freeDiskBytes: 200 * gib))
        XCTAssertTrue(setup.systems.isEmpty)
        XCTAssertTrue(setup.refusedSystems.isEmpty)
    }

    func testFoldersStartEmptyReadOnlyAndCanChangeAndGo() throws {
        let setup = try model()
        XCTAssertTrue(setup.shares.folders.isEmpty)
        let folder = try directory("home/Documents")
        setup.addFolder(folder)
        let path = try XCTUnwrap(setup.shares.folders.first?.path)
        XCTAssertEqual(setup.shares.folders.map(\.writable), [false])
        XCTAssertNotNil(setup.bookmarks[path])

        setup.setWritable(true, for: path)
        XCTAssertEqual(setup.shares.folders.map(\.writable), [true])
        setup.removeFolder(path)
        XCTAssertTrue(setup.shares.folders.isEmpty)
        XCTAssertTrue(setup.bookmarks.isEmpty)
    }

    func testRefusedFoldersAreNotAdded() throws {
        let setup = try model()
        setup.addFolder(scratch.appendingPathComponent("home"))
        XCTAssertEqual(setup.folderRefusal, .homeFolder)
        setup.addFolder(scratch.appendingPathComponent("missing"))
        XCTAssertEqual(setup.folderRefusal, .missing)
        XCTAssertTrue(setup.shares.folders.isEmpty)
        XCTAssertTrue(setup.bookmarks.isEmpty)

        setup.addFolder(try directory("home/Documents"))
        XCTAssertNil(setup.folderRefusal)
        setup.addFolder(try directory("home/Documents/inner"))
        XCTAssertEqual(setup.folderRefusal, .overlapsShared)
        XCTAssertEqual(setup.shares.folders.count, 1)
    }

    func testAFolderWithoutABookmarkIsNotKept() throws {
        struct Failure: Error {}
        let setup = try model(bookmark: { _ in throw Failure() })
        setup.addFolder(try directory("home/Documents"))
        XCTAssertTrue(setup.bookmarkFailed)
        XCTAssertTrue(setup.shares.folders.isEmpty)
    }

    func testARepickedFolderKeepsItsWritingAndItsShare() throws {
        struct Failure: Error {}
        var fail = false
        let setup = try model(bookmark: { _ in if fail { throw Failure() }; return Data([1]) })
        let folder = try directory("home/Documents")
        setup.addFolder(folder)
        let path = try XCTUnwrap(setup.shares.folders.first?.path)
        setup.setWritable(true, for: path)

        setup.addFolder(folder)
        XCTAssertEqual(setup.shares.folders.map(\.writable), [true])
        XCTAssertEqual(Array(setup.bookmarks.keys), [path])

        fail = true
        setup.addFolder(folder)
        XCTAssertTrue(setup.bookmarkFailed)
        XCTAssertEqual(setup.shares.folders.map(\.writable), [true])
        XCTAssertNotNil(setup.bookmarks[path])
    }

    func testThePolicyLimitsTheSystems() throws {
        let setup = try model(arch: "x86_64")
        let host = self.host()
        let profile = profile(arch: "x86_64")
        let eligibility = AppModeModel(screen: .tryCheck, macProfile: profile, tryHost: host)
            .tryEligibility(hardware: .supported(listed))
        setup.update(eligibility: eligibility, host: host, profile: profile, moves: moves,
                     policy: ManagedPolicy(allowedImages: ["b"]))
        XCTAssertEqual(setup.systems.map(\.id), ["b"])
        XCTAssertEqual(setup.refusedSystems.map(\.id), [])
        setup.selectedSystem = "a"
        XCTAssertNil(setup.plan)
    }

    func testMovesThatArriveLateReachTheObservers() throws {
        let setup = try model()
        let host = self.host()
        let profile = profile(arch: "arm64")
        let eligibility = AppModeModel(screen: .tryCheck, macProfile: profile, tryHost: host)
            .tryEligibility(hardware: .supported(listed))
        setup.update(eligibility: eligibility, host: host, profile: profile, moves: [])
        XCTAssertTrue(setup.systems.isEmpty)
        var changes = 0
        let watch = setup.objectWillChange.sink { changes += 1 }
        setup.update(eligibility: eligibility, host: host, profile: profile, moves: moves)
        XCTAssertGreaterThan(changes, 0)
        XCTAssertEqual(setup.systems.map(\.id), ["a"])
        watch.cancel()
    }

    private func installApp(_ name: String, bundleID: String) throws -> URL {
        let folder = try directory("Applications")
        let contents = folder.appendingPathComponent("\(name).app/Contents")
        try FileManager.default.createDirectory(at: contents, withIntermediateDirectories: true)
        let plist: [String: Any] = ["CFBundleIdentifier": bundleID]
        try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            .write(to: contents.appendingPathComponent("Info.plist"))
        return folder
    }

    func testAppEquivalentsAreProposedAndChosen() throws {
        _ = try installApp("Other", bundleID: "com.example.nothing")
        let folder = try installApp("Firefox", bundleID: "org.mozilla.firefox")
        let setup = try model(applications: [folder])
        setup.loadApps()
        XCTAssertFalse(setup.appsUnreadable)
        XCTAssertEqual(setup.proposals?.proposed.map(\.flatpak), ["org.mozilla.firefox"])
        XCTAssertEqual(setup.staysOnMac.map(\.bundleId), ["com.example.nothing"])
        XCTAssertFalse(setup.isChosen("org.mozilla.firefox"))

        setup.setChosen(true, flatpak: "org.mozilla.firefox")
        setup.setChosen(true, flatpak: "not.proposed")
        XCTAssertTrue(setup.isChosen("org.mozilla.firefox"))
        XCTAssertFalse(setup.isChosen("not.proposed"))
        setup.setChosen(false, flatpak: "org.mozilla.firefox")
        XCTAssertFalse(setup.isChosen("org.mozilla.firefox"))
    }

    func testAnUnreadableCatalogIsSaid() throws {
        let setup = try model(catalog: { nil })
        setup.loadApps()
        XCTAssertTrue(setup.appsUnreadable)
        XCTAssertNil(setup.proposals)
    }

    func testThePlanHoldsTheChoices() throws {
        let folder = try installApp("Firefox", bundleID: "org.mozilla.firefox")
        let setup = try model(applications: [folder])
        XCTAssertNil(setup.plan)
        setup.loadApps()
        setup.selectedSystem = "a"
        setup.setChosen(true, flatpak: "org.mozilla.firefox")
        setup.addFolder(try directory("home/Documents"))
        let path = try XCTUnwrap(setup.shares.folders.first?.path)
        setup.setWritable(true, for: path)

        guard case .plan(let plan)? = setup.plan else { return XCTFail("no plan") }
        XCTAssertEqual(plan.guestArchitecture, "arm64")
        XCTAssertEqual(plan.imageRef, "ghcr.io/x/a:stable")
        XCTAssertEqual(plan.memoryBytes, 8 * gib)
        XCTAssertEqual(plan.cpuCount, 7)
        XCTAssertEqual(plan.flatpaks, ["org.mozilla.firefox"])
        XCTAssertEqual(plan.shares.map(\.readOnly), [false])
    }

    func testAnUnfitSystemLeavesNoPlan() throws {
        let setup = try model(arch: "x86_64")
        setup.selectedSystem = "c"
        guard case .refused(.bareMetalImage)? = setup.plan else { return XCTFail("not refused") }
        setup.update(eligibility: nil, host: nil, profile: nil, moves: moves)
        XCTAssertNil(setup.plan)
        XCTAssertNil(setup.selectedSystem)
    }

    func testNavigationBetweenTheCheckAndTheSetup() {
        let profile = MoveWelcomeTests.generations[2].profile
        let eligible = AppModeModel(screen: .tryCheck, macProfile: profile, tryHost: host())
        eligible.openTrySetup(hardware: .supported(listed))
        XCTAssertEqual(eligible.screen, .trySetup)
        eligible.leaveTrySetup()
        XCTAssertEqual(eligible.screen, .tryCheck)

        let small = TryVMHostProbe(virtualizationSupported: false, memoryBytes: 4 * gib, freeDiskBytes: 10 * gib)
        let ineligible = AppModeModel(screen: .tryCheck, macProfile: profile, tryHost: small)
        ineligible.openTrySetup(hardware: .supported(listed))
        XCTAssertEqual(ineligible.screen, .tryCheck)

        let off = AppModeModel(screen: .trySetup, policy: ManagedPolicy(disableMigrate: true))
        XCTAssertEqual(off.screen, .chooser)
    }

    func testTrySetupRenders() throws {
        NSApplication.shared.setActivationPolicy(.regular)
        let app = AppModeModel(screen: .trySetup, macProfile: profile(arch: "arm64"), tryHost: host())
        let view = TrySetupView(hardware: .supported(listed))
            .environmentObject(app)
            .environmentObject(FlowController(client: Fixture.client(), writeMode: .eventsFile,
                                               stagingDirectory: scratch))
        let image = try XCTUnwrap(MoveWelcomeTests.render(AnyView(view)))
        XCTAssertGreaterThan(MoveWelcomeTests.ink(image), 0.01)
    }
}
