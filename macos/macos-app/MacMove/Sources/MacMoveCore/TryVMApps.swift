import Foundation

/// The Linux apps to propose for the apps on this Mac, and what the person
/// chose (macos/docs/adr/0004-try-first-vm.md, "Apps"). Like the rest of the
/// core it returns data and codes only. No VM installs anything yet.
public struct TryVMAppProposals: Equatable {
    /// One Flatpak and the Mac apps that led to it.
    public struct Proposal: Equatable {
        public var flatpak: String
        public var macApps: [InstalledMacApp]
    }

    /// A catalog match that is not offered.
    public struct Unavailable: Equatable {
        public enum Code: String, Equatable {
            case noGuestBuild = "no-guest-build"
        }

        public var code: Code = .noGuestBuild
        public var flatpak: String
        public var macApps: [InstalledMacApp]
    }

    public enum CatalogError: Error, Equatable {
        case unsupportedVersion(Int)
    }

    /// Sorted by Flatpak ID.
    public var proposed: [Proposal]
    /// Sorted by Flatpak ID.
    public var unavailable: [Unavailable]
    /// The apps with no match, sorted by bundle ID.
    public var staysOnMac: [InstalledMacApp]

    /// - Parameters:
    ///   - applicationFolders: the folders whose `.app`s are read.
    ///   - catalog: the contents of `bootc-migrate/catalog/apps.json`.
    ///   - noGuestBuild: the Flatpak IDs with no build for the guest
    ///     architecture. The catalog does not hold this, so the caller does.
    public static func make(applicationFolders: [URL], catalog: Data,
                            noGuestBuild: Set<String>) throws -> TryVMAppProposals {
        try make(installed: BoxExporter.installedApplications(applicationFolders),
                 catalog: catalog, noGuestBuild: noGuestBuild)
    }

    static func make(installed: [InstalledMacApp], catalog: Data,
                     noGuestBuild: Set<String>) throws -> TryVMAppProposals {
        let flatpaks = try flatpaksByBundleID(catalog)
        var matches: [String: [InstalledMacApp]] = [:]
        var staysOnMac: [InstalledMacApp] = []
        let sorted = installed.sorted {
            ($0.bundleId, $0.name, $0.version ?? "") < ($1.bundleId, $1.name, $1.version ?? "")
        }
        for app in sorted {
            if let flatpak = flatpaks[asciiLowercased(app.bundleId)] {
                matches[flatpak, default: []].append(app)
            } else {
                staysOnMac.append(app)
            }
        }

        var proposed: [Proposal] = []
        var unavailable: [Unavailable] = []
        for (flatpak, macApps) in matches.sorted(by: { $0.key < $1.key }) {
            if noGuestBuild.contains(flatpak) {
                unavailable.append(Unavailable(flatpak: flatpak, macApps: macApps))
            } else {
                proposed.append(Proposal(flatpak: flatpak, macApps: macApps))
            }
        }
        return TryVMAppProposals(proposed: proposed, unavailable: unavailable, staysOnMac: staysOnMac)
    }

    /// Only what the proposal needs. The Rust reader
    /// (`bootc-migrate-core`, `app_mapping.rs`) validates the whole catalog.
    private static func flatpaksByBundleID(_ data: Data) throws -> [[UInt8]: String] {
        struct Header: Decodable { var version: Int }
        struct Match: Decodable { var macosBundleId: [String]? }
        struct Application: Decodable { var flatpak: String; var match: Match }
        struct Catalog: Decodable { var applications: [Application] }

        let decoder = JSONDecoder()
        let version = try decoder.decode(Header.self, from: data).version
        guard version == 1 else { throw CatalogError.unsupportedVersion(version) }

        var flatpaks: [[UInt8]: String] = [:]
        for application in try decoder.decode(Catalog.self, from: data).applications {
            for bundleID in application.match.macosBundleId ?? [] {
                flatpaks[asciiLowercased(bundleID)] = application.flatpak
            }
        }
        return flatpaks
    }

    /// The bytes with ASCII letters in lower case, like Rust's
    /// `eq_ignore_ascii_case`.
    private static func asciiLowercased(_ text: String) -> [UInt8] {
        text.utf8.map { (UInt8(ascii: "A")...UInt8(ascii: "Z")).contains($0) ? $0 + 32 : $0 }
    }
}

/// The Flatpaks that the person chose. Nothing is chosen at the start.
public struct TryVMAppChoice: Equatable {
    private let proposed: Set<String>
    private var chosen: Set<String> = []

    public init(_ proposals: TryVMAppProposals) {
        proposed = Set(proposals.proposed.map(\.flatpak))
    }

    /// False, and no change, when `flatpak` was not proposed.
    @discardableResult
    public mutating func choose(_ flatpak: String) -> Bool {
        guard proposed.contains(flatpak) else { return false }
        chosen.insert(flatpak)
        return true
    }

    public mutating func remove(_ flatpak: String) {
        chosen.remove(flatpak)
    }

    /// The chosen Flatpak IDs, sorted.
    public var flatpaks: [String] { chosen.sorted() }
}
