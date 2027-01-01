import Foundation

/// Whether this Mac can try Linux in a window, and what to offer when it
/// cannot (macos/docs/adr/0004-try-first-vm.md, "Can this Mac try?"). Like
/// the rest of the core it returns codes only. The limits are estimates, and
/// no real Mac has proven them.
///
/// It does not say whether an image exists for the Mac's architecture. No VM
/// is built yet.
public struct TryVMEligibility: Equatable {
    public enum Reason: String, Equatable {
        case macOSTooOld = "macos-too-old"
        case macOSUnknown = "macos-unknown"
        case virtualizationUnsupported = "virtualization-unsupported"
        case memoryTooSmall = "memory-too-small"
        case memoryUnknown = "memory-unknown"
        case diskTooSmall = "disk-too-small"
        case diskUnknown = "disk-unknown"
    }

    /// What to offer instead of Try. Replacing macOS is never one of them.
    public enum Offer: String, Equatable {
        case usbStick = "usb-stick"
        case installBesideMacOS = "install-beside-macos"
        case keepMacOS = "keep-macos"
    }

    public static let minimumMacOS = [13, 0]
    /// RAM is sold in binary units: an "8 GB" Mac has 8 GiB.
    public static let minimumMemoryBytes: Int64 = 8 * 1_073_741_824
    public static let minimumFreeDiskBytes: Int64 = 110 * SpacePlanner.gigabyte

    /// Every check that failed.
    public var reasons: [Reason]
    /// Empty when the Mac can try.
    public var offers: [Offer]

    public var canTry: Bool { reasons.isEmpty }

    /// - Parameters:
    ///   - virtualizationSupported: `VZVirtualMachine.isSupported`.
    ///   - memoryBytes: physical memory. nil when it cannot be read.
    ///   - freeDiskBytes: free disk space. nil when it cannot be read.
    ///   - compatibility: the check of the same Mac, which decides the offers.
    public static func evaluate(_ profile: MacProfile, virtualizationSupported: Bool,
                                memoryBytes: Int64?, freeDiskBytes: Int64?,
                                compatibility: MacCompatibility) -> TryVMEligibility {
        var reasons: [Reason] = []

        let version = profile.os.productVersion
        if MoveEligibility.versionNumbers(version) == nil {
            reasons.append(.macOSUnknown)
        } else if !MoveEligibility.versionAtLeast(version, minimumMacOS) {
            reasons.append(.macOSTooOld)
        }

        if !virtualizationSupported { reasons.append(.virtualizationUnsupported) }

        if let memoryBytes {
            if memoryBytes < minimumMemoryBytes { reasons.append(.memoryTooSmall) }
        } else {
            reasons.append(.memoryUnknown)
        }

        if let freeDiskBytes {
            if freeDiskBytes < minimumFreeDiskBytes { reasons.append(.diskTooSmall) }
        } else {
            reasons.append(.diskUnknown)
        }

        var offers: [Offer] = []
        if !reasons.isEmpty {
            if compatibility.usb.verdict != .noGo { offers.append(.usbStick) }
            if compatibility.beside.verdict != .noGo { offers.append(.installBesideMacOS) }
            offers.append(.keepMacOS)
        }
        return TryVMEligibility(reasons: reasons, offers: offers)
    }
}
