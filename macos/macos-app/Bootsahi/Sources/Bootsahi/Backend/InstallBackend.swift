import Foundation

/// The asahi-installer backend this copy of the app can start: the
/// development override (`BOOTSAHI_BACKEND_MAIN`), or the copy that
/// `scripts/build-app.sh` puts in the bundle when `BACKEND_DIR` is set.
///
/// The bundled copy needs root. The install helper gives it that, in a build
/// with a Developer ID signature; else it starts only in a root process.
/// The backend resizes APFS containers, writes raw partitions and runs
/// `bputil`, and it does not check its own rights: without root it stops
/// somewhere in the middle. See docs/adr/0002-elevated-install-backend.md.
struct InstallBackend: Equatable {
    var mainPath: String
    var pythonPath: String
    var isBundled: Bool

    static func locate(
        environment: [String: String] = ProcessInfo.processInfo.environment,
        bundle: Bundle = .main
    ) -> InstallBackend? {
        let bundledMain = bundle.url(forResource: "asahi-installer/src/main", withExtension: "py")?.path
        guard let mainPath = environment["BOOTSAHI_BACKEND_MAIN"] ?? bundledMain else { return nil }
        let bundledPython = bundle.resourceURL?
            .appendingPathComponent("asahi-installer/python/bin/python3").path
        let python = environment["BOOTSAHI_PYTHON_PATH"]
            ?? bundledPython.flatMap { FileManager.default.isExecutableFile(atPath: $0) ? $0 : nil }
            ?? "/usr/bin/python3"
        return InstallBackend(mainPath: mainPath, pythonPath: python,
                              isBundled: environment["BOOTSAHI_BACKEND_MAIN"] == nil)
    }

    /// Whether an install can start. The development override can always
    /// start: it is for protocol tests with a stand-in backend.
    func canStart(effectiveUserID: uid_t = geteuid(), hasHelper: Bool = InstallHelper.requirement() != nil) -> Bool {
        !isBundled || effectiveUserID == 0 || hasHelper
    }

    /// For the bundled copy: ignore PYTHON* variables and the user's
    /// site-packages, and write no bytecode, which would break the app's
    /// signature.
    var pythonArguments: [String] { isBundled ? ["-E", "-s", "-B"] : [] }

    /// The environment for the bundled copy: a fixed PATH, and only the named
    /// variables from the app's own environment. The backend reads others
    /// (REPO_BASE, IPSW_BASE, EXPERT, REPORT) that change what it downloads,
    /// offers or reports. nil means the app's environment.
    func processEnvironment(from environment: [String: String]) -> [String: String]? {
        guard isBundled else { return nil }
        let kept = ["HOME", "USER", "LOGNAME", "TMPDIR",
                    "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"]
        var result = environment.filter { kept.contains($0.key) }
        result["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        result["LC_ALL"] = "en_US.UTF-8"
        result["LANG"] = "en_US.UTF-8"
        return result
    }

    /// The directory to start main.py in. It reads its data files from there
    /// and writes `installer.log` there, so the bundled copy must not start in
    /// the signed (and maybe read-only) app. It gets a new private directory
    /// with a link to each file. The directory stays after the run, because
    /// the backend tells the user to attach that log to a bug report.
    func makeWorkingDirectory(in parent: URL = FileManager.default.temporaryDirectory) throws -> URL {
        let source = URL(fileURLWithPath: mainPath).deletingLastPathComponent()
        guard isBundled else { return source }
        let fm = FileManager.default
        let directory = parent.appendingPathComponent("EscapeHatch-install-\(UUID().uuidString)", isDirectory: true)
        try fm.createDirectory(at: directory, withIntermediateDirectories: false,
                               attributes: [.posixPermissions: 0o700])
        for name in try fm.contentsOfDirectory(atPath: source.path) {
            try fm.createSymbolicLink(at: directory.appendingPathComponent(name),
                                      withDestinationURL: source.appendingPathComponent(name))
        }
        return directory
    }
}
