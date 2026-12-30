import Foundation
import InstallHelperCore

/// Encodes the app's intent for the EFI partition (EFIConfigFile). The install
/// helper writes the same bytes when it runs the backend.
enum InstallConfigWriter {
    static func encode(_ config: InstallConfig) throws -> Data {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        return try encoder.encode(config)
    }

    static func write(_ config: InstallConfig, efiPartUUID: String) throws {
        try EFIConfigFile.write(encode(config), efiPartUUID: efiPartUUID)
    }

    static func write(_ config: InstallConfig, to mountPoint: URL) throws {
        try EFIConfigFile.write(encode(config), to: mountPoint)
    }
}
