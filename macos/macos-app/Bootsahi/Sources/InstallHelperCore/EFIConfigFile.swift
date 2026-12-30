import Foundation

/// Puts install-config.json on the EFI partition with the given GPT UUID.
/// Device names are deliberately not accepted: `disk0s5` on macOS is not the
/// same identity as `nvme0n1p5` on Linux. PARTUUID is the cross-OS contract.
public enum EFIConfigFile {
    public enum Error: Swift.Error, LocalizedError {
        case invalidPartitionUUID
        case diskutilFailed(String)
        case noMountPoint

        public var errorDescription: String? {
            switch self {
            case .invalidPartitionUUID: return "The backend returned an invalid EFI partition UUID."
            case .diskutilFailed(let detail): return "diskutil could not access the EFI partition: \(detail)"
            case .noMountPoint: return "The EFI partition was found but has no mount point."
            }
        }
    }

    private struct DiskutilInfo: Decodable {
        let MountPoint: String?
    }

    public static func write(_ config: Data, efiPartUUID: String) throws {
        guard efiPartUUID.range(of: "\\A[0-9A-Fa-f][0-9A-Fa-f-]{7,}\\z", options: .regularExpression) != nil else {
            throw Error.invalidPartitionUUID
        }
        var mountPoint = try info(for: efiPartUUID)?.MountPoint ?? ""
        if mountPoint.isEmpty {
            try runDiskutil(["mount", efiPartUUID])
            mountPoint = try info(for: efiPartUUID)?.MountPoint ?? ""
        }
        guard !mountPoint.isEmpty else { throw Error.noMountPoint }
        try write(config, to: URL(fileURLWithPath: mountPoint, isDirectory: true))
    }

    /// Separate filesystem step for unit tests and dry-run callers.
    public static func write(_ config: Data, to mountPoint: URL) throws {
        let directory = mountPoint.appendingPathComponent("asahi", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        try config.write(to: directory.appendingPathComponent("install-config.json"), options: .atomic)
    }

    private static func info(for uuid: String) throws -> DiskutilInfo? {
        try? PropertyListDecoder().decode(DiskutilInfo.self, from: runDiskutil(["info", "-plist", uuid]))
    }

    @discardableResult
    private static func runDiskutil(_ arguments: [String]) throws -> Data {
        let process = Process()
        let output = Pipe()
        let errors = Pipe()
        process.executableURL = URL(fileURLWithPath: "/usr/sbin/diskutil")
        process.arguments = arguments
        process.standardOutput = output
        process.standardError = errors
        try process.run()
        let data = output.fileHandleForReading.readDataToEndOfFile()
        let detail = errors.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard process.terminationStatus == 0 else {
            throw Error.diskutilFailed(String(decoding: detail, as: UTF8.self)
                .trimmingCharacters(in: .whitespacesAndNewlines))
        }
        return data
    }
}
