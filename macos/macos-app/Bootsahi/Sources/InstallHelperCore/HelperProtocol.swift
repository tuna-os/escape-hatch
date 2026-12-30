import Foundation

/// The names the app and its install helper share. The helper is a launch
/// daemon in the app bundle; see docs/adr/0002-elevated-install-backend.md.
public enum InstallHelperNames {
    public static let appIdentifier = "org.tunaos.MediaWriter"
    public static let helperIdentifier = "org.tunaos.MediaWriter.InstallHelper"
    public static let machService = helperIdentifier
    public static let plistName = helperIdentifier + ".plist"
}

/// What the app may ask of the helper. No call takes a path, an argument, an
/// environment variable or a device: the helper decides those itself.
@objc public protocol InstallHelperCalls {
    /// Starts the backend. `authorization` is an AuthorizationExternalForm.
    /// The reply is nil on success, else the reason.
    func start(authorization: Data, reply: @escaping (String?) -> Void)
    /// One JSON answer line for the backend's stdin.
    func send(line: Data)
    /// Writes install-config.json to the EFI partition that the backend
    /// itself reported in its success result.
    func writeInstallConfig(_ config: Data, reply: @escaping (String?) -> Void)
}

/// What the helper tells the app.
@objc public protocol InstallHelperEvents {
    /// One line from the backend's stdout, without the newline.
    func received(line: Data)
    /// The backend ended. Sent after its last line.
    func finished(exitCode: Int32)
}
