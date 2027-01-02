import Foundation

/// Opt-in counts of the steps that people reach (docs/funnel.md). No UI.
///
/// Off until the person says yes. A request names the step and nothing else,
/// and a failure is ignored: counting never gets in the way. It matches the
/// Linux app's tunaos_media_writer/funnel.py; change both together.
public final class Funnel: @unchecked Sendable {
    /// The GoatCounter account that bootables.org counts into.
    public static let endpoint = "https://bootables.goatcounter.com/count"
    /// GoatCounter drops a User-Agent without a space and a slash.
    public static let userAgent = "Escape Hatch/app"
    /// The app_ prefix keeps these apart from the counts of the website.
    public static let events: Set<String> = [
        "app_open",
        "app_image_chosen",
        "app_download_started",
        "app_download_finished",
        "app_preflight_pass",
        "app_preflight_fail",
        "app_keep_chosen",
        "app_move_finished",
        "app_move_failed",
    ]
    public static let timeout: TimeInterval = 5

    public typealias Transport = @Sendable (URLRequest) -> Void

    private let defaults: UserDefaults?
    private let key: String
    private let transport: Transport?
    private let queue: DispatchQueue
    private let lock = NSLock()
    private var on: Bool
    private var sent: Set<String> = []

    /// A funnel that never sends and never asks.
    public static var unavailable: Funnel { Funnel(defaults: nil, transport: nil) }

    /// The real one, for the app. Tests and the drive mode get none.
    public static func live(defaults: UserDefaults = .standard) -> Funnel {
        let env = ProcessInfo.processInfo.environment
        if env["XCTestConfigurationFilePath"] != nil || env["BOOTSAHI_E2E_DRIVE"] != nil {
            return .unavailable
        }
        return Funnel(defaults: defaults, transport: Funnel.fire(_:))
    }

    /// defaults: where the person's choice is stored; nil: never send.
    /// transport: how a request leaves; it runs off the main thread, on `queue`.
    public init(defaults: UserDefaults?, key: String = "shareStepCounts", transport: Transport?,
                queue: DispatchQueue = DispatchQueue(label: "org.tunaos.funnel", qos: .utility)) {
        self.defaults = defaults
        self.key = key
        self.transport = transport
        self.queue = queue
        // Anything but a stored "yes" is off, also an unreadable value, and a
        // funnel that cannot send is never on.
        on = defaults != nil && transport != nil && defaults?.string(forKey: key) == "yes"
    }

    public var available: Bool { defaults != nil && transport != nil }

    public var enabled: Bool {
        lock.lock(); defer { lock.unlock() }
        return on
    }

    /// No choice is stored yet.
    public var shouldAsk: Bool {
        guard let defaults, available else { return false }
        return defaults.object(forKey: key) == nil
    }

    public func setEnabled(_ enabled: Bool) {
        lock.lock()
        on = enabled && available
        lock.unlock()
        defaults?.set(enabled ? "yes" : "no", forKey: key)
    }

    public func send(name: String) {
        guard let transport, let request = Funnel.request(for: name) else { return }
        lock.lock()
        let go = on && !sent.contains(name)
        if go { sent.insert(name) }
        lock.unlock()
        guard go else { return }
        queue.async { [self] in
            // Turned off while the request waited: nothing leaves.
            guard enabled else { return }
            transport(request)
        }
    }

    /// For tests: until the requests so far have left.
    public func wait() { queue.sync {} }

    /// nil for a name outside the fixed set.
    public static func request(for name: String) -> URLRequest? {
        guard events.contains(name),
              let url = URL(string: "\(endpoint)?p=funnel/\(name)&e=true") else { return nil }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData,
                                 timeoutInterval: timeout)
        request.httpMethod = "GET"
        request.httpShouldHandleCookies = false
        request.setValue(userAgent, forHTTPHeaderField: "User-Agent")
        return request
    }

    private static let session: URLSession = {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.httpCookieStorage = nil
        configuration.httpShouldSetCookies = false
        configuration.urlCache = nil
        configuration.requestCachePolicy = .reloadIgnoringLocalAndRemoteCacheData
        configuration.timeoutIntervalForRequest = timeout
        configuration.timeoutIntervalForResource = timeout
        configuration.waitsForConnectivity = false
        return URLSession(configuration: configuration)
    }()

    /// The answer is ignored: no queue and no retry.
    private static func fire(_ request: URLRequest) {
        session.dataTask(with: request) { _, _, _ in }.resume()
    }
}

/// Counts the steps that the USB writer reaches. Only a change counts: a step
/// reached before the person said yes is not sent later.
public final class FunnelWatch {
    private let funnel: Funnel
    private var step: FlowStep
    private var downloading = false

    public init(_ funnel: Funnel, state: FlowState) {
        self.funnel = funnel
        step = state.step
    }

    public func written(_ state: FlowState) {
        let before = step
        step = state.step
        if step == .destination, before != .destination { funnel.send(name: "app_image_chosen") }
        if downloading {
            let after = step == .progress && state.stage != .downloading
            // `.done` also holds a failed job: a failed download is not a finished one.
            var finished = after
            if step == .done {
                switch state.outcome {
                case .wroteDrive?, .savedISO?: finished = true
                case .failed?, nil: break
                }
            }
            if finished { funnel.send(name: "app_download_finished") }
            downloading = step == .progress && !after
        } else if step == .progress, state.stage == .downloading {
            downloading = true
            funnel.send(name: "app_download_started")
        }
    }
}
