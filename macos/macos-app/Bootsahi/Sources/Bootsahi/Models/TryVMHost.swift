import Foundation
import Virtualization

/// What this Mac offers a Try VM. A value that the model passes to
/// `TryVMEligibility.evaluate`.
struct TryVMHostProbe: Equatable, Sendable {
    var virtualizationSupported: Bool
    /// nil when it cannot be read.
    var memoryBytes: Int64?
    var freeDiskBytes: Int64?
    var cpuCount: Int = 1

    static func live() -> TryVMHostProbe {
        TryVMHostProbe(
            virtualizationSupported: VZVirtualMachine.isSupported,
            memoryBytes: Int64(exactly: ProcessInfo.processInfo.physicalMemory),
            freeDiskBytes: freeDiskBytes(),
            cpuCount: ProcessInfo.processInfo.processorCount)
    }

    private static func freeDiskBytes() -> Int64? {
        let keys: Set<URLResourceKey> = [.volumeAvailableCapacityForImportantUsageKey, .volumeAvailableCapacityKey]
        guard let values = try? URL(fileURLWithPath: "/").resourceValues(forKeys: keys) else { return nil }
        if let important = values.volumeAvailableCapacityForImportantUsage { return important }
        return values.volumeAvailableCapacity.map(Int64.init)
    }
}
