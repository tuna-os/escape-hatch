import Foundation
import MacMoveCore
import MediaWriterCore

/// What the person sets up before a Try VM: which Linux system, which folders
/// of the Mac to share and which Linux apps to install
/// (macos/docs/adr/0004-try-first-vm.md). It ends in a `TryVMPlan.Outcome`.
/// No VM is built or started from it yet, and it keeps nothing on disk: the
/// choices are gone when the screen closes.
@MainActor
final class TrySetupModel: ObservableObject {
    /// A system that the Mac can run in a window.
    struct SystemOption: Identifiable, Equatable {
        let id: String
        let name: String
        let imageRef: String
        let architectures: Set<String>
    }

    /// A system that is listed but that this Mac cannot run in a window.
    struct RefusedSystem: Identifiable, Equatable {
        let id: String
        let name: String
        let refusal: TryVMPlan.Refusal
    }

    private let home: String
    private let volumeRoots: [String]
    private let makeBookmark: (URL) throws -> Data
    private let applicationFolders: [URL]
    private let readCatalog: () -> Data?
    private let noGuestBuild: Set<String>

    private var eligibility: TryVMEligibility?
    private var host: TryVMHostProbe?
    private var profile: MacProfile?
    private var moves: [MoveListing] = []
    private var policy = ManagedPolicy()

    @Published var selectedSystem: String?
    @Published private(set) var shares = TryVMShareList()
    /// Security-scoped bookmarks, keyed by the resolved path of the shared folder.
    @Published private(set) var bookmarks: [String: Data] = [:]
    /// Why the last folder was refused. nil after a folder is added.
    @Published private(set) var folderRefusal: TryVMFolderCheck.Refusal?
    /// The last folder could not be kept for a later start, so it was not added.
    @Published private(set) var bookmarkFailed = false
    @Published private(set) var proposals: TryVMAppProposals?
    /// The apps catalog is missing or cannot be read.
    @Published private(set) var appsUnreadable = false
    @Published private(set) var appChoice: TryVMAppChoice?

    init(home: String = NSHomeDirectory(),
         volumeRoots: [String] = TrySetupModel.liveVolumeRoots(),
         makeBookmark: @escaping (URL) throws -> Data = TrySetupModel.liveBookmark,
         applicationFolders: [URL]? = nil,
         readCatalog: @escaping () -> Data? = TrySetupModel.bundledCatalog,
         noGuestBuild: Set<String> = []) {
        self.home = home
        self.volumeRoots = volumeRoots
        self.makeBookmark = makeBookmark
        self.applicationFolders = applicationFolders ?? [
            URL(fileURLWithPath: "/Applications"),
            URL(fileURLWithPath: home).appendingPathComponent("Applications"),
        ]
        self.readCatalog = readCatalog
        self.noGuestBuild = noGuestBuild
    }

    nonisolated static func liveVolumeRoots() -> [String] {
        FileManager.default.mountedVolumeURLs(includingResourceValuesForKeys: nil)?.map(\.path) ?? []
    }

    nonisolated static func liveBookmark(_ url: URL) throws -> Data {
        try url.bookmarkData(options: .withSecurityScope, includingResourceValuesForKeys: nil, relativeTo: nil)
    }

    nonisolated static func bundledCatalog() -> Data? {
        AppResources.url(forResource: "apps", withExtension: "json").flatMap { try? Data(contentsOf: $0) }
    }

    /// What the screen learned of this Mac and of the systems. Call it again
    /// when either changes.
    func update(eligibility: TryVMEligibility?, host: TryVMHostProbe?, profile: MacProfile?,
                moves: [MoveListing], policy: ManagedPolicy = ManagedPolicy()) {
        objectWillChange.send()
        self.policy = policy
        self.eligibility = eligibility
        self.host = host
        self.profile = profile
        self.moves = moves
        if let selectedSystem, !systems.contains(where: { $0.id == selectedSystem }) {
            self.selectedSystem = nil
        }
    }

    // MARK: Systems

    private func outcome(of move: MoveListing, imageRef: String, shares: TryVMShareList,
                         flatpaks: [String]) -> TryVMPlan.Outcome? {
        guard let eligibility, let host, let profile else { return nil }
        return TryVMPlan.make(eligibility: eligibility, macArchitecture: profile.hardware.arch,
                              imageRef: imageRef,
                              indexArchitectures: Set(move.listed?.architectures ?? []),
                              macMemoryBytes: host.memoryBytes ?? 0, macCores: host.cpuCount,
                              shares: shares, flatpaks: flatpaks)
    }

    private func name(of move: MoveListing) -> String { move.listed?.displayName ?? move.id }

    /// The systems that have a Linux image that runs on this Mac, in the
    /// helper's order.
    var systems: [SystemOption] {
        moves.compactMap { move in
            guard let imageRef = move.linuxImageRef, policy.allows(id: move.id, imageRef: imageRef),
                  case .plan? = outcome(of: move, imageRef: imageRef, shares: TryVMShareList(), flatpaks: [])
            else { return nil }
            return SystemOption(id: move.id, name: name(of: move), imageRef: imageRef,
                                architectures: Set(move.listed?.architectures ?? []))
        }
    }

    /// The systems with a Linux image that this Mac cannot run in a window.
    var refusedSystems: [RefusedSystem] {
        moves.compactMap { move in
            guard let imageRef = move.linuxImageRef, policy.allows(id: move.id, imageRef: imageRef),
                  case .refused(let refusal)? = outcome(of: move, imageRef: imageRef,
                                                        shares: TryVMShareList(), flatpaks: [])
            else { return nil }
            return RefusedSystem(id: move.id, name: name(of: move), refusal: refusal)
        }
    }

    // MARK: Shared folders

    /// Adds a folder, read-only. A folder that is shared already keeps its
    /// write setting. The person can allow writing afterwards.
    func addFolder(_ url: URL) {
        // An empty list names the folder the way the list keeps it.
        var probe = TryVMShareList()
        if let refusal = probe.add(url.path, home: home, volumeRoots: volumeRoots, writable: false) {
            folderRefusal = refusal
            bookmarkFailed = false
            return
        }
        let key = probe.folders[0].path
        var updated = shares
        let writable = updated.folders.first { $0.path == key }?.writable ?? false
        if let refusal = updated.add(url.path, home: home, volumeRoots: volumeRoots, writable: writable) {
            folderRefusal = refusal
            bookmarkFailed = false
            return
        }
        folderRefusal = nil
        do {
            let bookmark = try makeBookmark(url)
            shares = updated
            bookmarks[key] = bookmark
            bookmarkFailed = false
        } catch {
            bookmarkFailed = true
        }
    }

    func setWritable(_ writable: Bool, for path: String) {
        _ = shares.setWritable(writable, for: path)
    }

    func removeFolder(_ path: String) {
        if shares.remove(path, vmRunning: false, canDetach: true) == .removed {
            bookmarks[path] = nil
        }
    }

    // MARK: App equivalents

    /// Reads the apps on this Mac and proposes Linux equivalents. Nothing is
    /// chosen at the start.
    func loadApps() {
        guard let catalog = readCatalog(),
              let found = try? TryVMAppProposals.make(applicationFolders: applicationFolders, catalog: catalog,
                                                      noGuestBuild: noGuestBuild) else {
            proposals = nil
            appChoice = nil
            appsUnreadable = true
            return
        }
        appsUnreadable = false
        proposals = found
        appChoice = TryVMAppChoice(found)
    }

    func isChosen(_ flatpak: String) -> Bool {
        appChoice?.flatpaks.contains(flatpak) ?? false
    }

    func setChosen(_ chosen: Bool, flatpak: String) {
        if chosen {
            appChoice?.choose(flatpak)
        } else {
            appChoice?.remove(flatpak)
        }
    }

    /// The Mac apps with a Linux equivalent that this kind of Linux lacks.
    var unavailable: [TryVMAppProposals.Unavailable] { proposals?.unavailable ?? [] }
    /// The Mac apps with no Linux equivalent.
    var staysOnMac: [InstalledMacApp] { proposals?.staysOnMac ?? [] }

    // MARK: Plan

    /// What the Try VM will be made of. nil until a system is chosen.
    var plan: TryVMPlan.Outcome? {
        guard let selectedSystem, let move = moves.first(where: { $0.id == selectedSystem }),
              let imageRef = move.linuxImageRef, policy.allows(id: move.id, imageRef: imageRef)
        else { return nil }
        return outcome(of: move, imageRef: imageRef, shares: shares, flatpaks: appChoice?.flatpaks ?? [])
    }
}
