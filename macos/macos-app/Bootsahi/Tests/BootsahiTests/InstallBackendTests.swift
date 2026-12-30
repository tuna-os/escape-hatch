import XCTest
@testable import Bootsahi

/// Which backend and Python the app starts, and how. The bundles here are
/// made of small stand-in files; no test starts the real backend.
final class InstallBackendTests: XCTestCase {
    private enum Contents { case nothing, main, mainAndPython }

    /// Files must exist before `Bundle(url:)`: a Bundle caches its listing.
    private func bundle(_ contents: Contents, python: String = "#!/bin/sh\n", main: String = "") throws -> Bundle {
        let root = try Fixture.temporaryDirectory().appendingPathComponent("Test.app")
        let backend = root.appendingPathComponent("Contents/Resources/asahi-installer")
        let source = backend.appendingPathComponent("src")
        let bin = backend.appendingPathComponent("python/bin")
        let fm = FileManager.default
        try fm.createDirectory(at: source, withIntermediateDirectories: true)
        try fm.createDirectory(at: bin, withIntermediateDirectories: true)
        if contents != .nothing {
            try Data(main.utf8).write(to: source.appendingPathComponent("main.py"))
            try Data("1\n".utf8).write(to: source.appendingPathComponent("version.tag"))
        }
        if contents == .mainAndPython {
            let file = bin.appendingPathComponent("python3")
            try Data(python.utf8).write(to: file)
            try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: file.path)
        }
        return try XCTUnwrap(Bundle(url: root))
    }

    func testTheOverrideWinsAndTheBundleIsNext() throws {
        XCTAssertNil(InstallBackend.locate(environment: [:], bundle: try bundle(.nothing)))

        let override = try XCTUnwrap(InstallBackend.locate(
            environment: ["BOOTSAHI_BACKEND_MAIN": "/dev/main.py"], bundle: try bundle(.main)))
        XCTAssertEqual(override.mainPath, "/dev/main.py")
        XCTAssertFalse(override.isBundled)

        let bundled = try XCTUnwrap(InstallBackend.locate(environment: [:], bundle: try bundle(.main)))
        XCTAssertTrue(bundled.isBundled)
        XCTAssertTrue(bundled.mainPath.hasSuffix("asahi-installer/src/main.py"))
    }

    func testTheBundledPythonIsPreferredToTheSystemOne() throws {
        let with = try bundle(.mainAndPython)
        let python = try XCTUnwrap(InstallBackend.locate(environment: [:], bundle: with)).pythonPath
        XCTAssertTrue(python.hasSuffix("asahi-installer/python/bin/python3"))
        XCTAssertEqual(InstallBackend.locate(environment: ["BOOTSAHI_PYTHON_PATH": "/dev/py"], bundle: with)?.pythonPath,
                       "/dev/py")
        XCTAssertEqual(InstallBackend.locate(environment: [:], bundle: try bundle(.main))?.pythonPath,
                       "/usr/bin/python3")
    }

    func testTheBundledBackendNeedsRootAndTheOverrideDoesNot() {
        let bundled = InstallBackend(mainPath: "/a/main.py", pythonPath: "/p", isBundled: true)
        XCTAssertFalse(bundled.canStart(effectiveUserID: 501, hasHelper: false))
        XCTAssertTrue(bundled.canStart(effectiveUserID: 0, hasHelper: false))
        XCTAssertTrue(bundled.canStart(effectiveUserID: 501, hasHelper: true))
        let override = InstallBackend(mainPath: "/a/main.py", pythonPath: "/p", isBundled: false)
        XCTAssertTrue(override.canStart(effectiveUserID: 501, hasHelper: false))
    }

    func testTheBundledBackendGetsAFixedEnvironment() throws {
        let app = ["HOME": "/Users/x", "PATH": "/tmp/evil", "PYTHONPATH": "/tmp/evil",
                   "DYLD_INSERT_LIBRARIES": "/tmp/evil.dylib", "REPO_BASE": "http://evil", "https_proxy": "http://proxy:1"]
        let bundled = InstallBackend(mainPath: "/a/main.py", pythonPath: "/p", isBundled: true)
        let environment = try XCTUnwrap(bundled.processEnvironment(from: app))
        XCTAssertEqual(environment["HOME"], "/Users/x")
        XCTAssertEqual(environment["https_proxy"], "http://proxy:1")
        XCTAssertFalse(environment.values.contains { $0.contains("evil") })
        let override = InstallBackend(mainPath: "/a/main.py", pythonPath: "/p", isBundled: false)
        XCTAssertNil(override.processEnvironment(from: app))
    }

    /// A stand-in backend answers over the real pipes, from a bundle it must
    /// not write to.
    @MainActor
    func testABundledRunSpeaksTheProtocolAndLeavesTheBundleAlone() async throws {
        // The stand-in "Python" is a shell script. $1 to $3 are the options.
        let script = """
        #!/bin/sh
        [ "$1 $2 $3 $5" = "-E -s -B --json" ] || exit 9
        [ -r version.tag ] || exit 8
        echo log > installer.log
        echo '{"event":"ask","kind":"input","id":"q1","prompt":"p"}'
        read -r answer
        case "$answer" in *q1*) ;; *) exit 7 ;; esac
        echo '{"event":"result","status":"aborted","reason":"stand-in"}'
        """
        let app = try bundle(.mainAndPython, python: script)
        let backend = try XCTUnwrap(InstallBackend.locate(environment: [:], bundle: app))
        let directory = try backend.makeWorkingDirectory(in: try Fixture.temporaryDirectory())
        let mode = try FileManager.default.attributesOfItem(atPath: directory.path)[.posixPermissions] as? Int
        XCTAssertEqual(mode, 0o700)

        let process = InstallerProcess(
            pythonPath: backend.pythonPath, mainPyPath: backend.mainPath, workingDirectory: directory,
            pythonArguments: backend.pythonArguments, environment: backend.processEnvironment(from: [:]))
        var result: BackendResult?
        var status: Int32?
        process.onEvent = { event in
            if case .ask(let ask) = event { process.send(answerId: ask.id, value: nil) }
            if case .result(let value) = event { result = value }
        }
        process.onTerminate = { status = $0 }
        try process.start()
        let deadline = Date().addingTimeInterval(20)
        while status == nil, Date() < deadline {
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTAssertEqual(status, 0)
        XCTAssertEqual(result?.status, .aborted)

        let source = URL(fileURLWithPath: backend.mainPath).deletingLastPathComponent().path
        XCTAssertTrue(FileManager.default.fileExists(atPath: directory.appendingPathComponent("installer.log").path))
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: source).sorted(), ["main.py", "version.tag"])
    }
}
