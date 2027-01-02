import MacMoveCore
import MediaWriterCore
import SwiftUI
import Virtualization
import XCTest
@testable import Bootsahi

/// The Try VM's disk, configuration, folder access and window. No test starts
/// a VM or needs `VZVirtualMachine.isSupported`. Words are never pinned here.
@MainActor
final class TryVMRunnerTests: XCTestCase {
    private let gib: Int64 = 1_073_741_824
    private let listed = SupportedModel(
        model: "MacBookAir10,1", name: "MacBook Air (M1, 2020)",
        product: "J313AP", soc: "T8103", caution: "Read this.")
    private var scratch: URL!

    override func setUpWithError() throws {
        scratch = FileManager.default.temporaryDirectory.appendingPathComponent("try-vm-\(UUID().uuidString)")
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

    private var profile: MacProfile {
        var profile = MoveWelcomeTests.generations[2].profile
        profile.hardware.arch = "arm64"
        return profile
    }

    private var host: TryVMHostProbe {
        TryVMHostProbe(virtualizationSupported: true, memoryBytes: 16 * gib, freeDiskBytes: 200 * gib, cpuCount: 8)
    }

    /// A plan with a read-only and a writable folder.
    private func session() throws -> TryVMSession {
        let home = try directory("home")
        var shares = TryVMShareList()
        XCTAssertNil(shares.add(try directory("home/Documents").path, home: home.path, volumeRoots: []))
        XCTAssertNil(shares.add(try directory("home/Projects").path, home: home.path, volumeRoots: [], writable: true))
        let eligibility = try XCTUnwrap(AppModeModel(screen: .tryCheck, macProfile: profile, tryHost: host)
            .tryEligibility(hardware: .supported(listed)))
        let outcome = TryVMPlan.make(eligibility: eligibility, macArchitecture: "arm64", imageRef: "ghcr.io/x/a:stable",
                                     indexArchitectures: ["arm64"], macMemoryBytes: 16 * gib, macCores: 8,
                                     shares: shares, flatpaks: [])
        guard case .plan(let plan) = outcome else { throw XCTSkip("no plan") }
        return TryVMSession(plan: plan, bookmarks: Dictionary(uniqueKeysWithValues: plan.shares.map { ($0.path, Data($0.path.utf8)) }))
    }

    private func storage() -> TryVMStorage {
        TryVMStorage(directory: scratch.appendingPathComponent("vm"))
    }

    private func resolver(starts: Counter, stops: Counter) -> TryVMShareResolver {
        TryVMShareResolver(resolve: { URL(fileURLWithPath: String(decoding: $0, as: UTF8.self)) },
                           start: { _ in starts.count += 1; return true },
                           stop: { _ in stops.count += 1 })
    }

    final class Counter { var count = 0 }

    func testSparseDiskHasThePlannedSizeOwnerOnlyAndIsKept() throws {
        let plan = try session().plan
        let store = storage()
        try store.prepare(diskBytes: plan.diskBytes)

        var info = stat()
        XCTAssertEqual(stat(store.disk.path, &info), 0)
        XCTAssertEqual(Int64(info.st_size), plan.diskBytes)
        XCTAssertEqual(info.st_mode & 0o777, 0o600)
        // No blocks are allocated up front.
        XCTAssertLessThan(Int64(info.st_blocks) * 512, 16 * 1_048_576)
        XCTAssertTrue(FileManager.default.fileExists(atPath: store.efiVariables.path))

        let handle = try FileHandle(forWritingTo: store.disk)
        try handle.write(contentsOf: Data([7, 7, 7]))
        try handle.close()
        try store.prepare(diskBytes: plan.diskBytes / 2)
        let kept = try FileHandle(forReadingFrom: store.disk)
        XCTAssertEqual(try kept.read(upToCount: 3), Data([7, 7, 7]))
        XCTAssertEqual(stat(store.disk.path, &info), 0)
        XCTAssertEqual(Int64(info.st_size), plan.diskBytes)
    }

    func testConfigurationFollowsThePlan() throws {
        let plan = try session().plan
        let store = storage()
        try store.prepare(diskBytes: plan.diskBytes)
        let urls = plan.shares.map { URL(fileURLWithPath: $0.path) }
        let configuration = try TryVMConfiguration.make(plan: plan, storage: store, shareURLs: urls)

        XCTAssertEqual(configuration.cpuCount, plan.cpuCount)
        XCTAssertEqual(configuration.memorySize, UInt64(plan.memoryBytes))
        XCTAssertTrue(configuration.platform is VZGenericPlatformConfiguration)
        XCTAssertTrue(configuration.bootLoader is VZEFIBootLoader)
        let block = try XCTUnwrap(configuration.storageDevices.first as? VZVirtioBlockDeviceConfiguration)
        let disk = try XCTUnwrap(block.attachment as? VZDiskImageStorageDeviceAttachment)
        XCTAssertFalse(disk.isReadOnly)
        XCTAssertTrue(configuration.networkDevices.first?.attachment is VZNATNetworkDeviceAttachment)
        XCTAssertEqual(configuration.graphicsDevices.count, 1)
        XCTAssertEqual(configuration.keyboards.count, 1)
        XCTAssertEqual(configuration.pointingDevices.count, 1)
        XCTAssertEqual(configuration.entropyDevices.count, 1)

        let devices = configuration.directorySharingDevices.compactMap { $0 as? VZVirtioFileSystemDeviceConfiguration }
        XCTAssertEqual(devices.map(\.tag), plan.shares.map(\.tag))
        let shared = devices.compactMap { ($0.share as? VZSingleDirectoryShare)?.directory }
        XCTAssertEqual(shared.map(\.isReadOnly), plan.shares.map(\.readOnly))
        XCTAssertEqual(shared.map(\.url.path), plan.shares.map(\.path))
        XCTAssertEqual(plan.shares.map(\.readOnly), [true, false])
    }

    func testFolderAccessIsBalanced() throws {
        let value = try session()
        let starts = Counter(), stops = Counter()
        let access = TryVMShareAccess(resolver: resolver(starts: starts, stops: stops))
        let urls = try access.open(value.plan.shares, bookmarks: value.bookmarks)
        XCTAssertEqual(urls.count, 2)
        XCTAssertEqual(starts.count, 2)
        XCTAssertEqual(stops.count, 0)
        access.close()
        access.close()
        XCTAssertEqual(stops.count, 2)

        // A share with no bookmark closes what was opened before it.
        var partial = value.bookmarks
        partial[value.plan.shares[1].path] = nil
        XCTAssertThrowsError(try access.open(value.plan.shares, bookmarks: partial))
        XCTAssertEqual(starts.count, 3)
        XCTAssertEqual(stops.count, 3)
        XCTAssertEqual(access.openCount, 0)
    }

    func testStartWaitsForAGuestDiskAndHoldsNoFolder() async throws {
        let value = try session()
        let starts = Counter(), stops = Counter()
        let runner = TryVMRunner(session: value, storage: storage(), resolver: resolver(starts: starts, stops: stops))
        await runner.start()
        XCTAssertEqual(runner.status, .guestMissing)
        XCTAssertNil(runner.machine)
        XCTAssertEqual(starts.count, 0)
        XCTAssertFalse(runner.status.isActive)
        XCTAssertTrue(runner.canStart)
    }

    func testNavigationBetweenTheSetupAndTheWindow() throws {
        let value = try session()
        let app = AppModeModel(screen: .trySetup)
        app.openTryVM(plan: value.plan, bookmarks: value.bookmarks)
        XCTAssertEqual(app.screen, .tryVM)
        XCTAssertEqual(app.tryVM, value)
        app.leaveTryVM()
        XCTAssertEqual(app.screen, .trySetup)
        XCTAssertNil(app.tryVM)

        let elsewhere = AppModeModel(screen: .tryCheck)
        elsewhere.openTryVM(plan: value.plan, bookmarks: [:])
        XCTAssertEqual(elsewhere.screen, .tryCheck)

        let off = AppModeModel(screen: .trySetup, policy: ManagedPolicy(disableMigrate: true))
        off.openTryVM(plan: value.plan, bookmarks: [:])
        XCTAssertEqual(off.screen, .chooser)
        XCTAssertEqual(AppModeModel(screen: .tryVM).screen, .chooser)
    }

    func testTryVMViewRenders() throws {
        NSApplication.shared.setActivationPolicy(.regular)
        let value = try session()
        let app = AppModeModel(screen: .tryVM, tryVM: value)
        let view = TryVMView(session: value).environmentObject(app)
        let image = try XCTUnwrap(MoveWelcomeTests.render(AnyView(view)))
        XCTAssertGreaterThan(MoveWelcomeTests.ink(image), 0.01)
    }
}
