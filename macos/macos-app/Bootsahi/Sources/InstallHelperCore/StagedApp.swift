import Foundation

/// A copy of the app that only root can change, checked after the copy. The
/// person owns the app in /Applications, so their other processes can change
/// it at any time; what runs as root must come from here.
public struct StagedApp {
    public let directory: URL
    public let app: URL

    var source: URL { app.appendingPathComponent("Contents/Resources/asahi-installer/src") }
    var python: URL { app.appendingPathComponent("Contents/Resources/asahi-installer/python/bin/python3") }
    /// Where the backend starts and writes installer.log.
    public var work: URL { directory.appendingPathComponent("work") }

    /// `parent` must be a directory that only root can write.
    public static func make(from app: URL, in parent: URL, verify: (URL) throws -> Void) throws -> StagedApp {
        // mkdtemp makes a new directory with mode 0700, or fails.
        var template = Array(parent.appendingPathComponent("org.tunaos.EscapeHatch.XXXXXX").path.utf8CString)
        guard mkdtemp(&template) != nil else { throw CocoaError(.fileWriteUnknown) }
        let directory = URL(fileURLWithPath: String(cString: template), isDirectory: true)
        let staged = StagedApp(directory: directory, app: directory.appendingPathComponent("App.app"))
        do {
            let fm = FileManager.default
            try fm.copyItem(at: app, to: staged.app)
            try refuseOutsideLinks(in: staged.app)
            try verify(staged.app)
            try fm.createDirectory(at: staged.work, withIntermediateDirectories: false,
                                   attributes: [.posixPermissions: 0o700])
            // The backend reads its data files relative to where it starts.
            for name in try fm.contentsOfDirectory(atPath: staged.source.path) {
                try fm.createSymbolicLink(at: staged.work.appendingPathComponent(name),
                                          withDestinationURL: staged.source.appendingPathComponent(name))
            }
        } catch {
            staged.remove()
            throw error
        }
        return staged
    }

    /// A copied link still points where it did. If the app, or a directory in
    /// it, is a link to files outside the copy, those files can change after
    /// the check. The bundled Python has links to names next to them only.
    private static func refuseOutsideLinks(in copy: URL) throws {
        let fm = FileManager.default
        for path in [""] + (try fm.subpathsOfDirectory(atPath: copy.path)) {
            let item = path.isEmpty ? copy.path : copy.path + "/" + path
            guard try fm.attributesOfItem(atPath: item)[.type] as? FileAttributeType == .typeSymbolicLink else { continue }
            let target = try fm.destinationOfSymbolicLink(atPath: item)
            if path.isEmpty || target.contains("/") || target == ".." || target == "." {
                throw CodeIdentity.Failure("The app contains a link to other files: \(path)")
            }
        }
    }

    public func remove() { try? FileManager.default.removeItem(at: directory) }

    /// The options and environment of the backend. Nothing comes from the app.
    func configure(_ process: Process) {
        process.executableURL = python
        // -E -s: no PYTHON* variables, no user packages. -B: no bytecode.
        process.arguments = ["-E", "-s", "-B", source.appendingPathComponent("main.py").path, "--json"]
        process.currentDirectoryURL = work
        process.environment = ["PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": "/var/root", "USER": "root",
                               "LOGNAME": "root", "LC_ALL": "en_US.UTF-8", "LANG": "en_US.UTF-8"]
    }
}
