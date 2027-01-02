import Foundation

/// What the Try VM is made of (macos/docs/adr/0004-try-first-vm.md), joined
/// from the pieces of the core. It is data only: no `Virtualization` code, no
/// screen and no VM uses it yet, and nothing has run on a real Mac. It holds
/// no private carry-over share.
public struct TryVMPlan: Equatable {
    public struct Share: Equatable {
        /// The tag that the guest mounts the share by. It follows the list order.
        public let tag: String
        public let path: String
        public let readOnly: Bool
    }

    public enum Refusal: String, Equatable {
        /// The index lists no image for the guest architecture. There is no
        /// fallback to emulation or to another architecture.
        case noSafeOption = "no-safe-option"
        /// An `-asahi` image boots on bare metal only.
        case bareMetalImage = "bare-metal-image"
    }

    public enum Outcome: Equatable {
        case plan(TryVMPlan)
        /// The Mac cannot try. The reasons are those of the eligibility result.
        case ineligible([TryVMEligibility.Reason])
        case refused(Refusal)
    }

    /// Guest disk, sparse, at its largest. The ADR lists it as 40 GB.
    public static let guestDiskBytes: Int64 = 40 * SpacePlanner.gigabyte
    static let mebibyte: Int64 = 1_048_576

    /// "arm64" or "amd64", as an image index names it.
    public let guestArchitecture: String
    public let imageRef: String
    public let memoryBytes: Int64
    public let cpuCount: Int
    public let diskBytes: Int64
    public let shares: [Share]
    /// The Flatpaks to install at the first start, in the order chosen.
    public let flatpaks: [String]

    /// - Parameters:
    ///   - macArchitecture: "arm64" or "x86_64".
    ///   - imageRef: the image that the person chose.
    ///   - indexArchitectures: the architectures that the image's index lists.
    ///   - macMemoryBytes: physical memory of the Mac.
    ///   - macCores: the CPU cores of the Mac.
    ///   - flatpaks: the chosen Flatpak IDs, in order.
    public static func make(eligibility: TryVMEligibility, macArchitecture: String, imageRef: String,
                            indexArchitectures: Set<String>, macMemoryBytes: Int64, macCores: Int,
                            shares: TryVMShareList, flatpaks: [String]) -> Outcome {
        guard eligibility.canTry else { return .ineligible(eligibility.reasons) }

        let guest: String
        switch macArchitecture {
        case "arm64": guest = "arm64"
        case "x86_64": guest = "amd64"
        default: return .refused(.noSafeOption)
        }
        if isBareMetal(imageRef) { return .refused(.bareMetalImage) }
        guard indexArchitectures.contains(guest) else { return .refused(.noSafeOption) }

        let memory = macMemoryBytes / 2 / mebibyte * mebibyte
        let entries = shares.folders.enumerated().map { offset, folder in
            Share(tag: "share\(offset + 1)", path: folder.path, readOnly: !folder.writable)
        }
        return .plan(TryVMPlan(guestArchitecture: guest, imageRef: imageRef, memoryBytes: memory,
                               cpuCount: max(1, macCores - 1), diskBytes: guestDiskBytes,
                               shares: entries, flatpaks: flatpaks))
    }

    /// Whether the tag of the ref ends in `-asahi` (or `-asahi-<build>`).
    private static func isBareMetal(_ ref: String) -> Bool {
        let withoutDigest = ref.split(separator: "@", maxSplits: 1).first.map(String.init) ?? ref
        let name = withoutDigest.split(separator: "/").last.map(String.init) ?? withoutDigest
        return name.lowercased().split(whereSeparator: { ":-_.".contains($0) }).contains("asahi")
    }
}
