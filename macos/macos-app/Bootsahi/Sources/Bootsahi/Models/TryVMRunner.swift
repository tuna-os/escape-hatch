import CryptoKit
import Foundation
import MacMoveCore
@preconcurrency import Virtualization

/// What the Try window needs to start: the plan and the bookmarks of the
/// shared folders, keyed by the path that `TryVMPlan.Share` names.
struct TryVMSession: Equatable {
    let plan: TryVMPlan
    let bookmarks: [String: Data]
}

/// The private folder of one Try VM: the guest disk, the EFI variables and the
/// mark that a guest has been put on the disk.
struct TryVMStorage: Equatable {
    let directory: URL
    var disk: URL { directory.appendingPathComponent("guest.img") }
    var efiVariables: URL { directory.appendingPathComponent("efi-vars.fd") }
    /// Written by whatever fills the disk with a system. Nothing in this app
    /// does that yet, so the VM does not start without it.
    var guestReadyMark: URL { directory.appendingPathComponent("guest-ready") }

    /// One folder per image, under Application Support.
    static func location(for imageRef: String, base: URL? = nil) -> TryVMStorage {
        let root = base ?? FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        let digest = SHA256.hash(data: Data(imageRef.utf8)).prefix(8).map { String(format: "%02x", $0) }.joined()
        return TryVMStorage(directory: root
            .appendingPathComponent("org.tunaos.MediaWriter", isDirectory: true)
            .appendingPathComponent("TryVM", isDirectory: true)
            .appendingPathComponent(digest, isDirectory: true))
    }

    var guestReady: Bool {
        FileManager.default.fileExists(atPath: guestReadyMark.path)
    }

    /// Makes the folder (owner only), a sparse raw disk of `diskBytes` and the
    /// EFI variable store. What exists is left as it is.
    func prepare(diskBytes: Int64) throws {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        try Self.createSparseFile(at: disk, bytes: diskBytes)
        if !FileManager.default.fileExists(atPath: efiVariables.path) {
            _ = try VZEFIVariableStore(creatingVariableStoreAt: efiVariables, options: [])
        }
    }

    /// Sets the length without writing blocks, so the file takes no space until
    /// the guest writes. Does nothing when the file exists.
    static func createSparseFile(at url: URL, bytes: Int64) throws {
        let descriptor = open(url.path, O_WRONLY | O_CREAT | O_EXCL, 0o600)
        if descriptor < 0 {
            if errno == EEXIST { return }
            throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
        }
        defer { close(descriptor) }
        guard ftruncate(descriptor, off_t(bytes)) == 0 else {
            let code = errno
            unlink(url.path)
            throw POSIXError(POSIXErrorCode(rawValue: code) ?? .EIO)
        }
    }
}

enum TryVMConfiguration {
    /// The VM that the plan describes. Nothing is validated or started here.
    /// - Parameter shareURLs: the folder of each `plan.shares` entry, in order.
    static func make(plan: TryVMPlan, storage: TryVMStorage, shareURLs: [URL]) throws -> VZVirtualMachineConfiguration {
        precondition(shareURLs.count == plan.shares.count, "one folder for each share")
        let configuration = VZVirtualMachineConfiguration()
        configuration.platform = VZGenericPlatformConfiguration()
        let loader = VZEFIBootLoader()
        loader.variableStore = VZEFIVariableStore(url: storage.efiVariables)
        configuration.bootLoader = loader
        configuration.cpuCount = plan.cpuCount
        configuration.memorySize = UInt64(plan.memoryBytes)

        let attachment = try VZDiskImageStorageDeviceAttachment(url: storage.disk, readOnly: false)
        configuration.storageDevices = [VZVirtioBlockDeviceConfiguration(attachment: attachment)]

        let network = VZVirtioNetworkDeviceConfiguration()
        network.attachment = VZNATNetworkDeviceAttachment()
        configuration.networkDevices = [network]

        let graphics = VZVirtioGraphicsDeviceConfiguration()
        graphics.scanouts = [VZVirtioGraphicsScanoutConfiguration(widthInPixels: 1920, heightInPixels: 1200)]
        configuration.graphicsDevices = [graphics]
        configuration.keyboards = [VZUSBKeyboardConfiguration()]
        configuration.pointingDevices = [VZUSBScreenCoordinatePointingDeviceConfiguration()]
        configuration.entropyDevices = [VZVirtioEntropyDeviceConfiguration()]

        var directories: [VZDirectorySharingDeviceConfiguration] = []
        for (share, url) in zip(plan.shares, shareURLs) {
            try VZVirtioFileSystemDeviceConfiguration.validateTag(share.tag)
            let device = VZVirtioFileSystemDeviceConfiguration(tag: share.tag)
            device.share = VZSingleDirectoryShare(
                directory: VZSharedDirectory(url: url, readOnly: share.readOnly))
            directories.append(device)
        }
        configuration.directorySharingDevices = directories
        return configuration
    }
}

/// How the bookmark of a shared folder becomes a folder the VM may read. Tests
/// inject their own.
struct TryVMShareResolver {
    var resolve: (Data) throws -> URL
    var start: (URL) -> Bool
    var stop: (URL) -> Void

    static var live: TryVMShareResolver {
        TryVMShareResolver(
            resolve: { data in
                var stale = false
                return try URL(resolvingBookmarkData: data, options: .withSecurityScope,
                               relativeTo: nil, bookmarkDataIsStale: &stale)
            },
            start: { $0.startAccessingSecurityScopedResource() },
            stop: { $0.stopAccessingSecurityScopedResource() })
    }
}


enum TryVMRunnerError: Error, Equatable, LocalizedError {
    case noBookmark(String)
    /// The system did not grant access to a folder, so it is not shared.
    case accessDenied(String)
    /// The folder that the bookmark names now fails the check, or overlaps
    /// another share.
    case folderRefused(String, TryVMFolderCheck.Refusal)

    var errorDescription: String? {
        switch self {
        case .noBookmark: return String(localized: "A shared folder can't be found.")
        case .accessDenied: return String(localized: "The system did not let the app open a shared folder.")
        case .folderRefused(_, let refusal): return TryVMCopy.folder(refusal)
        }
    }
}

/// The folders that the VM session has opened. Every `startAccessing` that
/// succeeds is answered by one `stopAccessing`.
@MainActor
final class TryVMShareAccess {
    private let resolver: TryVMShareResolver
    private let home: String
    private let volumeRoots: [String]
    private var opened: [URL] = []

    init(resolver: TryVMShareResolver = .live, home: String = NSHomeDirectory(),
         volumeRoots: [String] = TrySetupModel.liveVolumeRoots()) {
        self.resolver = resolver
        self.home = home
        self.volumeRoots = volumeRoots
    }

    var openCount: Int { opened.count }

    /// The folder of each share, in order. A failure closes what was opened.
    func open(_ shares: [TryVMPlan.Share], bookmarks: [String: Data]) throws -> [URL] {
        close()
        var urls: [URL] = []
        // A bookmark follows a folder when it moves, so check what it names now.
        var verified = TryVMShareList()
        do {
            for share in shares {
                guard let bookmark = bookmarks[share.path] else { throw TryVMRunnerError.noBookmark(share.path) }
                let url = try resolver.resolve(bookmark)
                let before = verified.folders.count
                if let refusal = verified.add(url.path, home: home, volumeRoots: volumeRoots,
                                              writable: !share.readOnly) {
                    throw TryVMRunnerError.folderRefused(share.path, refusal)
                }
                if verified.folders.count != before + 1 {
                    throw TryVMRunnerError.folderRefused(share.path, .overlapsShared)
                }
                guard resolver.start(url) else { throw TryVMRunnerError.accessDenied(share.path) }
                opened.append(url)
                urls.append(url)
            }
        } catch {
            close()
            throw error
        }
        return urls
    }

    func close() {
        for url in opened { resolver.stop(url) }
        opened = []
    }
}

/// What the runner needs of a VM. Tests stand in for the framework's.
@MainActor
protocol TryVMMachine: AnyObject {
    /// What `VZVirtualMachineView` shows. nil for a stand-in.
    var screen: VZVirtualMachine? { get }
    /// Called when the guest ends: nil for a clean stop, else the reason.
    var onStop: (@MainActor (String?) -> Void)? { get set }
    func start() async throws
    func requestStop() throws
    func stop() async throws
}

typealias TryVMMachineFactory = @MainActor (TryVMPlan, TryVMStorage, [URL]) throws -> TryVMMachine

@MainActor
final class SystemTryVMMachine: NSObject, TryVMMachine, VZVirtualMachineDelegate {
    private let machine: VZVirtualMachine
    var onStop: (@MainActor (String?) -> Void)?
    var screen: VZVirtualMachine? { machine }

    private init(configuration: VZVirtualMachineConfiguration) {
        machine = VZVirtualMachine(configuration: configuration)
        super.init()
        machine.delegate = self
    }

    static func make(plan: TryVMPlan, storage: TryVMStorage, shareURLs: [URL]) throws -> TryVMMachine {
        let configuration = try TryVMConfiguration.make(plan: plan, storage: storage, shareURLs: shareURLs)
        try configuration.validate()
        return SystemTryVMMachine(configuration: configuration)
    }

    func start() async throws { try await machine.start() }
    func requestStop() throws { try machine.requestStop() }
    func stop() async throws { try await machine.stop() }

    // The framework calls these from its own queue.
    nonisolated func guestDidStop(_ virtualMachine: VZVirtualMachine) {
        Task { @MainActor in self.onStop?(nil) }
    }

    nonisolated func virtualMachine(_ virtualMachine: VZVirtualMachine, didStopWithError error: Error) {
        let message = error.localizedDescription
        Task { @MainActor in self.onStop?(message) }
    }
}

/// Starts and stops the Try VM and tells the window what state it is in.
@MainActor
final class TryVMRunner: ObservableObject {
    enum Status: Equatable {
        case idle
        /// No system has been put on the guest disk yet. The builder VM that does
        /// that is not built.
        case guestMissing
        case starting
        case running
        case stopping
        case stopped
        case failed(String)

        /// A VM exists, so the folders stay open and the window stays put.
        var isActive: Bool {
            switch self {
            case .starting, .running, .stopping: return true
            case .idle, .guestMissing, .stopped, .failed: return false
            }
        }
    }

    @Published private(set) var status: Status = .idle
    /// The VM that `VZVirtualMachineView` shows. nil when none runs.
    @Published private(set) var machine: VZVirtualMachine?
    /// Why the last request to stop did not work. The VM and its folders stay
    /// as they are until it has ended.
    @Published private(set) var stopProblem: String?
    /// A force stop is waiting on the framework. A second one is not started.
    @Published private(set) var isForceStopping = false

    let session: TryVMSession
    let storage: TryVMStorage
    private let access: TryVMShareAccess
    private let makeMachine: TryVMMachineFactory
    private var current: TryVMMachine?

    init(session: TryVMSession, storage: TryVMStorage? = nil, resolver: TryVMShareResolver = .live,
         home: String = NSHomeDirectory(), volumeRoots: [String] = TrySetupModel.liveVolumeRoots(),
         makeMachine: TryVMMachineFactory? = nil) {
        self.session = session
        self.storage = storage ?? TryVMStorage.location(for: session.plan.imageRef)
        access = TryVMShareAccess(resolver: resolver, home: home, volumeRoots: volumeRoots)
        self.makeMachine = makeMachine ?? SystemTryVMMachine.make
    }

    var canStart: Bool {
        switch status {
        case .idle, .guestMissing, .stopped, .failed: return true
        case .starting, .running, .stopping: return false
        }
    }

    func start() async {
        guard canStart else { return }
        stopProblem = nil
        do {
            try storage.prepare(diskBytes: session.plan.diskBytes)
        } catch {
            status = .failed(error.localizedDescription)
            return
        }
        guard storage.guestReady else {
            status = .guestMissing
            return
        }
        status = .starting
        do {
            let urls = try access.open(session.plan.shares, bookmarks: session.bookmarks)
            let virtualMachine = try makeMachine(session.plan, storage, urls)
            virtualMachine.onStop = { [weak self, weak virtualMachine] message in
                guard let self, let virtualMachine, self.current === virtualMachine else { return }
                self.finish(message.map(Status.failed) ?? .stopped)
            }
            current = virtualMachine
            machine = virtualMachine.screen
            try await virtualMachine.start()
            if status == .starting { status = .running }
        } catch {
            finish(.failed(error.localizedDescription))
        }
    }

    /// Asks the guest to shut down, as the power button does.
    func requestStop() {
        guard status == .running, let current else { return }
        do {
            try current.requestStop()
            stopProblem = nil
            status = .stopping
        } catch {
            stopProblem = error.localizedDescription
        }
    }

    /// Ends the VM at once, for a guest that does not answer.
    func forceStop() async {
        guard !isForceStopping, let stopping = current, status == .running || status == .stopping else { return }
        isForceStopping = true
        stopProblem = nil
        defer { isForceStopping = false }
        do {
            try await stopping.stop()
        } catch {
            // The guest may have ended on its own while this waited.
            if current === stopping { stopProblem = error.localizedDescription }
            return
        }
        if current === stopping { finish(.stopped) }
    }

    private func finish(_ final: Status) {
        current = nil
        machine = nil
        stopProblem = nil
        access.close()
        status = final
    }
}
