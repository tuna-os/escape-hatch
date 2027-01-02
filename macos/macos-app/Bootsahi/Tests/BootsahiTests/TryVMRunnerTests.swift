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

    private var homePath: String { scratch.appendingPathComponent("home").path }

    private func storage() -> TryVMStorage {
        TryVMStorage(directory: scratch.appendingPathComponent("vm"))
    }

    private func resolver(starts: Counter, stops: Counter) -> TryVMShareResolver {
        TryVMShareResolver(resolve: { URL(fileURLWithPath: String(decoding: $0, as: UTF8.self)) },
                           start: { _ in starts.count += 1; return true },
                           stop: { _ in stops.count += 1 })
    }

    final class Counter { var count = 0 }

    /// A VM that the framework is not needed for. Each call can be made to fail.
    @MainActor final class FakeMachine: TryVMMachine {
        var screen: VZVirtualMachine? { nil }
        var onStop: (@MainActor (String?) -> Void)?
        var requestStopFails = false
        var stopFails = false
        var stopCalls = 0
        /// Runs while `stop()` waits, as the framework's queue would.
        var whileStopping: (@MainActor () async -> Void)?

        struct Refused: Error {}

        func start() async throws {}
        func requestStop() throws { if requestStopFails { throw Refused() } }
        func stop() async throws {
            stopCalls += 1
            await whileStopping?()
            if stopFails { throw Refused() }
        }
    }

    /// A runner with a guest disk that starts `machine` and opens two folders.
    private func makeRunner(starts: Counter, stops: Counter,
                            machine: @escaping @MainActor () -> FakeMachine) throws -> TryVMRunner {
        let store = storage()
        try FileManager.default.createDirectory(at: store.directory, withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: store.guestReadyMark.path, contents: Data())
        return TryVMRunner(session: try session(), storage: store,
                           resolver: resolver(starts: starts, stops: stops),
                           home: homePath, volumeRoots: [],
                           makeMachine: { _, _, _ in machine() })
    }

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
        let access = TryVMShareAccess(resolver: resolver(starts: starts, stops: stops), home: homePath, volumeRoots: [])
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

        // A folder that the system would not open is never shared, and the
        // ones opened before it are closed.
        let refusing = Counter()
        let denied = TryVMShareResolver(
            resolve: { URL(fileURLWithPath: String(decoding: $0, as: UTF8.self)) },
            start: { _ in refusing.count += 1; return refusing.count == 1 },
            stop: { _ in stops.count += 1 })
        let strict = TryVMShareAccess(resolver: denied, home: homePath, volumeRoots: [])
        let before = stops.count
        XCTAssertThrowsError(try strict.open(value.plan.shares, bookmarks: value.bookmarks)) {
            XCTAssertEqual($0 as? TryVMRunnerError, .accessDenied(value.plan.shares[1].path))
        }
        XCTAssertEqual(stops.count - before, 1)
        XCTAssertEqual(strict.openCount, 0)
    }

    func testAFolderThatNowFailsTheCheckIsNeverStarted() throws {
        let value = try session()
        let library = try directory("home/Library")
        let starts = Counter(), stops = Counter()
        let first = value.plan.shares[0].path, second = value.plan.shares[1].path
        let moved = TryVMShareResolver(
            resolve: { data in
                let path = String(decoding: data, as: UTF8.self)
                return URL(fileURLWithPath: path == second ? library.path : path)
            },
            start: { _ in starts.count += 1; return true },
            stop: { _ in stops.count += 1 })
        let access = TryVMShareAccess(resolver: moved, home: homePath, volumeRoots: [])
        XCTAssertThrowsError(try access.open(value.plan.shares, bookmarks: value.bookmarks)) {
            XCTAssertEqual($0 as? TryVMRunnerError, .folderRefused(second, .library))
        }
        XCTAssertEqual(starts.count, 1)
        XCTAssertEqual(starts.count, stops.count)
        XCTAssertEqual(access.openCount, 0)
        XCTAssertNotEqual(first, second)
    }

    func testTwoBookmarksThatNameOneFolderAreRefused() throws {
        let value = try session()
        let starts = Counter(), stops = Counter()
        let same = URL(fileURLWithPath: value.plan.shares[0].path)
        let merged = TryVMShareResolver(
            resolve: { _ in same },
            start: { _ in starts.count += 1; return true },
            stop: { _ in stops.count += 1 })
        let access = TryVMShareAccess(resolver: merged, home: homePath, volumeRoots: [])
        XCTAssertThrowsError(try access.open(value.plan.shares, bookmarks: value.bookmarks)) {
            XCTAssertEqual($0 as? TryVMRunnerError, .folderRefused(value.plan.shares[1].path, .overlapsShared))
        }
        XCTAssertEqual(starts.count, 1)
        XCTAssertEqual(starts.count, stops.count)
        XCTAssertEqual(access.openCount, 0)
    }

    func testStartWaitsForAGuestDiskAndHoldsNoFolder() async throws {
        let value = try session()
        let starts = Counter(), stops = Counter()
        let runner = TryVMRunner(session: value, storage: storage(), resolver: resolver(starts: starts, stops: stops),
                                 home: homePath, volumeRoots: [],
                                 makeMachine: { _, _, _ in
                                     XCTFail("no machine without a guest disk")
                                     return FakeMachine()
                                 })
        await runner.start()
        XCTAssertEqual(runner.status, .guestMissing)
        XCTAssertNil(runner.machine)
        XCTAssertEqual(starts.count, 0)
        XCTAssertFalse(runner.status.isActive)
        XCTAssertTrue(runner.canStart)
    }

    func testAFailedStopRequestKeepsTheVMAndItsFolders() async throws {
        let machine = FakeMachine()
        let starts = Counter(), stops = Counter()
        let runner = try makeRunner(starts: starts, stops: stops) { machine }
        await runner.start()
        XCTAssertEqual(runner.status, .running)
        XCTAssertEqual(starts.count, 2)

        machine.requestStopFails = true
        runner.requestStop()
        XCTAssertEqual(runner.status, .running)
        XCTAssertTrue(runner.status.isActive)
        XCTAssertFalse(runner.canStart)
        XCTAssertNotNil(runner.stopProblem)
        XCTAssertEqual(stops.count, 0)

        machine.requestStopFails = false
        runner.requestStop()
        XCTAssertEqual(runner.status, .stopping)
        XCTAssertNil(runner.stopProblem)
        machine.onStop?(nil)
        XCTAssertEqual(runner.status, .stopped)
        XCTAssertEqual(stops.count, 2)
    }

    func testAFailedForceStopKeepsTheVMAndItsFolders() async throws {
        let machine = FakeMachine()
        let starts = Counter(), stops = Counter()
        let runner = try makeRunner(starts: starts, stops: stops) { machine }
        await runner.start()

        machine.stopFails = true
        await runner.forceStop()
        XCTAssertEqual(machine.stopCalls, 1)
        XCTAssertEqual(runner.status, .running)
        XCTAssertTrue(runner.status.isActive)
        XCTAssertNotNil(runner.stopProblem)
        XCTAssertEqual(stops.count, 0)

        machine.stopFails = false
        await runner.forceStop()
        XCTAssertEqual(runner.status, .stopped)
        XCTAssertNil(runner.stopProblem)
        XCTAssertEqual(stops.count, 2)
    }

    func testAForceStopThatFailsAfterTheGuestEndedReportsNothing() async throws {
        let machine = FakeMachine()
        let starts = Counter(), stops = Counter()
        let runner = try makeRunner(starts: starts, stops: stops) { machine }
        await runner.start()

        machine.stopFails = true
        machine.whileStopping = { machine.onStop?(nil) }
        await runner.forceStop()
        XCTAssertEqual(runner.status, .stopped)
        XCTAssertNil(runner.stopProblem)
        XCTAssertFalse(runner.isForceStopping)
        XCTAssertEqual(stops.count, 2)
    }

    func testOverlappingForceStopsAskTheMachineOnce() async throws {
        let machine = FakeMachine()
        let starts = Counter(), stops = Counter()
        let runner = try makeRunner(starts: starts, stops: stops) { machine }
        await runner.start()

        machine.stopFails = true
        machine.whileStopping = { await runner.forceStop() }
        await runner.forceStop()
        XCTAssertEqual(machine.stopCalls, 1)
        XCTAssertEqual(runner.status, .running)
        XCTAssertNotNil(runner.stopProblem)
        XCTAssertFalse(runner.isForceStopping)

        // A later attempt clears the old problem before it waits.
        machine.stopFails = false
        machine.whileStopping = { XCTAssertNil(runner.stopProblem) }
        await runner.forceStop()
        XCTAssertEqual(runner.status, .stopped)
        XCTAssertEqual(stops.count, 2)
    }

    func testAnEndedMachineDoesNotEndTheNextOne() async throws {
        var made: [FakeMachine] = []
        let starts = Counter(), stops = Counter()
        let runner = try makeRunner(starts: starts, stops: stops) {
            made.append(FakeMachine())
            return made[made.count - 1]
        }
        await runner.start()
        await runner.forceStop()
        XCTAssertEqual(runner.status, .stopped)
        await runner.start()
        XCTAssertEqual(runner.status, .running)
        XCTAssertEqual(made.count, 2)
        made[0].onStop?("late")
        XCTAssertEqual(runner.status, .running)
    }

    func testNavigationBetweenTheSetupAndTheWindow() throws {
        let value = try session()
        let app = AppModeModel(screen: .trySetup)
        app.openTryVM(plan: value.plan, bookmarks: value.bookmarks)
        XCTAssertEqual(app.screen, .tryVM)
        XCTAssertEqual(app.tryVM, value)
        XCTAssertNotNil(app.tryVMRunner)
        app.leaveTryVM()
        XCTAssertEqual(app.screen, .trySetup)
        XCTAssertNil(app.tryVM)
        XCTAssertNil(app.tryVMRunner)

        let elsewhere = AppModeModel(screen: .tryCheck)
        elsewhere.openTryVM(plan: value.plan, bookmarks: [:])
        XCTAssertEqual(elsewhere.screen, .tryCheck)

        let off = AppModeModel(screen: .trySetup, policy: ManagedPolicy(disableMigrate: true))
        off.openTryVM(plan: value.plan, bookmarks: [:])
        XCTAssertEqual(off.screen, .chooser)
        XCTAssertEqual(AppModeModel(screen: .tryVM).screen, .chooser)
    }

    func testALinkCannotLeaveTheWindowWhileAVMIsOn() async throws {
        let value = try session()
        let machine = FakeMachine()
        let starts = Counter(), stops = Counter()
        let app = AppModeModel(screen: .trySetup)
        let store = storage()
        try FileManager.default.createDirectory(at: store.directory, withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: store.guestReadyMark.path, contents: Data())
        app.openTryVM(plan: value.plan, bookmarks: value.bookmarks) {
            TryVMRunner(session: $0, storage: store, resolver: self.resolver(starts: starts, stops: stops),
                        home: self.homePath, volumeRoots: [],
                        makeMachine: { _, _, _ in machine })
        }
        let runner = try XCTUnwrap(app.tryVMRunner)
        await runner.start()
        XCTAssertTrue(app.tryVMIsOn)

        let writer = FlowController(client: Fixture.client(), writeMode: .eventsFile, stagingDirectory: scratch)
        let install = InstallFlowViewModel()
        app.open(link: try XCTUnwrap(URL(string: "tunaos-media-writer://build?target=yellowfin%3Akde%3Alinux%2Famd64")),
                 writer: writer, install: install, installStep: install.step)
        XCTAssertEqual(app.screen, .tryVM)
        XCTAssertEqual(app.linkRefusal, AppModeModel.tryVMIsOnText)
        app.leaveTryVM()
        XCTAssertEqual(app.screen, .tryVM)
        XCTAssertEqual(stops.count, 0)

        await runner.forceStop()
        XCTAssertFalse(app.tryVMIsOn)
        XCTAssertEqual(stops.count, 2)
        app.leaveTryVM()
        XCTAssertEqual(app.screen, .trySetup)
    }

    func testTryVMViewRenders() throws {
        NSApplication.shared.setActivationPolicy(.regular)
        let value = try session()
        let app = AppModeModel(screen: .tryVM, tryVM: value)
        let view = TryVMView(runner: try XCTUnwrap(app.tryVMRunner)).environmentObject(app)
        let image = try XCTUnwrap(MoveWelcomeTests.render(AnyView(view)))
        XCTAssertGreaterThan(MoveWelcomeTests.ink(image), 0.01)
    }
}
