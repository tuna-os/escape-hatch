import Foundation

/// The helper without launchd: one install at a time, for one connection.
public final class InstallHelperService: NSObject, NSXPCListenerDelegate {
    /// The steps that need root, so that tests can replace them.
    public struct Steps {
        public var authorize: (Data) -> Bool
        public var stage: () throws -> StagedApp
        public var writeConfig: (Data, String) throws -> Void
        public var keepLog: (StagedApp) -> Void
        public var keepAwake: Bool

        public init(authorize: @escaping (Data) -> Bool, stage: @escaping () throws -> StagedApp,
                    writeConfig: @escaping (Data, String) throws -> Void,
                    keepLog: @escaping (StagedApp) -> Void, keepAwake: Bool) {
            self.authorize = authorize
            self.stage = stage
            self.writeConfig = writeConfig
            self.keepLog = keepLog
            self.keepAwake = keepAwake
        }
    }

    let steps: Steps
    let queue = DispatchQueue(label: "org.tunaos.MediaWriter.InstallHelper")
    /// On `queue`.
    var busy = false
    private var connections = 0

    public init(steps: Steps) { self.steps = steps }

    /// No app is connected and no backend runs.
    public func isIdle() -> Bool { queue.sync { connections == 0 && !busy } }

    public func listener(_ listener: NSXPCListener, shouldAcceptNewConnection connection: NSXPCConnection) -> Bool {
        connection.exportedInterface = NSXPCInterface(with: InstallHelperCalls.self)
        connection.remoteObjectInterface = NSXPCInterface(with: InstallHelperEvents.self)
        let session = Session(service: self, app: connection.remoteObjectProxy as? InstallHelperEvents)
        connection.exportedObject = session
        connection.invalidationHandler = { [weak self, weak session] in
            self?.queue.async { session?.close(); self?.connections -= 1 }
        }
        // An interruption means that the app ended. End the connection too.
        connection.interruptionHandler = { [weak connection] in connection?.invalidate() }
        queue.sync { connections += 1 }
        connection.resume()
        return true
    }

    /// One connection's calls. All state is on the service's queue.
    final class Session: NSObject, InstallHelperCalls {
        private let service: InstallHelperService
        private let app: InstallHelperEvents?
        private var run: InstallRun?
        private var closed = false
        /// Set after a success result and a clean exit; used once.
        private var configTarget: String?
        static let maximumMessage = 64 * 1024

        init(service: InstallHelperService, app: InstallHelperEvents?) {
            self.service = service
            self.app = app
        }

        func start(authorization: Data, reply: @escaping (String?) -> Void) {
            let reserved = service.queue.sync { () -> Bool in
                guard !service.busy, !closed else { return false }
                service.busy = true
                configTarget = nil
                return true
            }
            guard reserved else { return reply("Another installation is running.") }
            // Slow, and may wait for the person: not on the queue.
            guard service.steps.authorize(authorization) else {
                service.queue.sync { service.busy = false }
                return reply("An administrator did not allow the installation.")
            }
            let staged: StagedApp
            do { staged = try service.steps.stage() } catch {
                service.queue.sync { service.busy = false }
                return reply(error.localizedDescription)
            }
            service.queue.async { self.begin(staged, reply: reply) }
        }

        private func begin(_ staged: StagedApp, reply: (String?) -> Void) {
            func fail(_ text: String) {
                staged.remove()
                service.busy = false
                reply(text)
            }
            guard !closed else { return fail("The app closed.") }
            let run = InstallRun(queue: service.queue)
            run.onLine = { [app] line in app?.received(line: line) }
            // Keeps this session until the backend ends, also after a close.
            run.onFinish = { status in
                self.configTarget = status == 0 ? run.efiPartUUID : nil
                self.run = nil
                self.service.steps.keepLog(staged)
                staged.remove()
                self.service.busy = false
                self.app?.finished(exitCode: status)
            }
            do { try run.start(staged, keepAwake: service.steps.keepAwake) } catch {
                run.onFinish = nil
                return fail("The installer did not start: \(error.localizedDescription)")
            }
            self.run = run
            reply(nil)
        }

        func send(line: Data) {
            // One line is one answer.
            guard line.count <= Self.maximumMessage, !line.contains(0x0A) else { return }
            service.queue.async { self.run?.send(line) }
        }

        func writeInstallConfig(_ config: Data, reply: @escaping (String?) -> Void) {
            let target = service.queue.sync { () -> String? in
                defer { configTarget = nil }
                return configTarget
            }
            guard let target else { return reply("No finished installation is waiting for its settings.") }
            guard config.count <= Self.maximumMessage,
                  (try? JSONSerialization.jsonObject(with: config)) is [String: Any] else {
                return reply("The settings are not valid.")
            }
            do { try service.steps.writeConfig(config, target); reply(nil) } catch { reply(error.localizedDescription) }
        }

        func close() {
            closed = true
            configTarget = nil
            run?.closeInput()
        }
    }
}
