import Foundation
import InstallHelperCore
import ServiceManagement

/// A running backend, as the install flow sees it: a child process of the app
/// (InstallerProcess, for development), or one that the install helper runs
/// as root (HelperSession). All callbacks come on the main thread.
protocol BackendSession: AnyObject {
    var onEvent: ((BackendEvent) -> Void)? { get set }
    var onLog: ((String) -> Void)? { get set }
    var onTerminate: ((Int32) -> Void)? { get set }
    func send(answerId id: String, value: JSONValue?)
    /// Puts the settings on the new EFI partition. Called after success.
    func writeConfig(_ config: InstallConfig, efiPartUUID: String, completion: @escaping (Error?) -> Void)
}

extension BackendSession {
    /// Blank lines are expected noise: several TTY code paths in main.py do a
    /// bare print() that JSON mode doesn't suppress (see json-mode.md).
    func deliver(line: Data) {
        guard !line.isEmpty else { return }
        if let event = try? JSONDecoder().decode(BackendEvent.self, from: line) {
            onEvent?(event)
        } else {
            onLog?(String(decoding: line, as: UTF8.self))
        }
    }
}

/// The install helper in this copy of the app.
enum InstallHelper {
    enum Readiness: Equatable {
        case ready
        /// macOS waits for the person to allow it in System Settings.
        case needsApproval
        case failed(String)
    }

    /// A build without a Developer ID signature has no usable helper: neither
    /// end could tell the other from an impostor.
    static func requirement(bundle: Bundle = .main, teamID: String? = CodeIdentity.ownTeamID()) -> String? {
        let plist = bundle.bundleURL.appendingPathComponent("Contents/Library/LaunchDaemons/\(InstallHelperNames.plistName)")
        guard let teamID, FileManager.default.fileExists(atPath: plist.path) else { return nil }
        return CodeIdentity.requirement(identifier: InstallHelperNames.helperIdentifier, teamID: teamID)
    }

    /// Registers the helper with macOS if that is still to do.
    static func prepare() -> Readiness {
        let service = SMAppService.daemon(plistName: InstallHelperNames.plistName)
        var problem = "macOS did not register the install helper."
        if service.status != .enabled {
            // This also throws when it only waits for approval: go by status.
            do { try service.register() } catch { problem = error.localizedDescription }
        }
        switch service.status {
        case .enabled: return .ready
        case .requiresApproval: return .needsApproval
        default: return .failed(problem)
        }
    }

    static func openSettings() { SMAppService.openSystemSettingsLoginItems() }
}

/// The backend, run by the install helper.
final class HelperSession: NSObject, BackendSession, InstallHelperEvents {
    var onEvent: ((BackendEvent) -> Void)?
    var onLog: ((String) -> Void)?
    var onTerminate: ((Int32) -> Void)?
    private let connection: NSXPCConnection
    private var ended = false

    convenience init(requirement: String) {
        let connection = NSXPCConnection(machServiceName: InstallHelperNames.machService, options: .privileged)
        connection.setCodeSigningRequirement(requirement)
        self.init(connection: connection)
    }

    init(connection: NSXPCConnection) {
        self.connection = connection
        super.init()
        connection.remoteObjectInterface = NSXPCInterface(with: InstallHelperCalls.self)
        connection.exportedInterface = NSXPCInterface(with: InstallHelperEvents.self)
        connection.exportedObject = WeakEvents(self)
        let lost: () -> Void = { [weak self] in DispatchQueue.main.async { self?.end(-1) } }
        connection.interruptionHandler = lost
        connection.invalidationHandler = lost
        connection.resume()
    }

    deinit { connection.invalidate() }

    /// `completion` gets nil when the backend runs, else the reason.
    func start(authorization: Data, completion: @escaping (String?) -> Void) {
        call(completion) { $0.start(authorization: authorization, reply: $1) }
    }

    func send(answerId id: String, value: JSONValue?) {
        guard let line = try? JSONEncoder().encode(BackendAnswer(id: id, value: value)) else { return }
        (connection.remoteObjectProxy as? InstallHelperCalls)?.send(line: line)
    }

    /// The helper takes the partition from the backend's own result.
    func writeConfig(_ config: InstallConfig, efiPartUUID: String, completion: @escaping (Error?) -> Void) {
        do {
            let data = try InstallConfigWriter.encode(config)
            call({ completion($0.map(HelperError.init)) }) { $0.writeInstallConfig(data, reply: $1) }
        } catch { completion(error) }
    }

    func received(line: Data) { DispatchQueue.main.async { self.deliver(line: line) } }
    func finished(exitCode: Int32) { DispatchQueue.main.async { self.end(exitCode) } }

    private struct HelperError: LocalizedError {
        let errorDescription: String?
        init(_ text: String) { errorDescription = text }
    }

    private func end(_ code: Int32) {
        guard !ended else { return }
        ended = true
        onTerminate?(code)
    }

    /// One call with exactly one completion, on the main thread.
    private func call(_ completion: @escaping (String?) -> Void,
                      _ body: (InstallHelperCalls, @escaping (String?) -> Void) -> Void) {
        var done = false
        let once: (String?) -> Void = { text in
            DispatchQueue.main.async {
                guard !done else { return }
                done = true
                completion(text)
            }
        }
        let proxy = connection.remoteObjectProxyWithErrorHandler {
            once("The install helper did not answer: \($0.localizedDescription)")
        }
        guard let calls = proxy as? InstallHelperCalls else { return once("The install helper is not available.") }
        body(calls, once)
    }

    /// NSXPCConnection keeps its exported object; this breaks the cycle.
    private final class WeakEvents: NSObject, InstallHelperEvents {
        weak var target: HelperSession?
        init(_ target: HelperSession) { self.target = target }
        func received(line: Data) { target?.received(line: line) }
        func finished(exitCode: Int32) { target?.finished(exitCode: exitCode) }
    }
}
