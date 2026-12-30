import InstallHelperCore
import XCTest
@testable import Bootsahi

/// The install helper without root and without launchd: the real service and
/// the real app session, over an anonymous XPC listener. A shell script stands
/// in for Python; no test starts the real backend or touches a disk.
@MainActor
final class InstallHelperTests: XCTestCase {
    private final class Probe: @unchecked Sendable {
        var allow = true
        var stageError: Error?
        var written: [(String, String)] = []
        var logs: [String] = []
        var staged: [URL] = []
    }

    private let success = #"echo '{"event":"result","status":"success","efiPartUuid":"AAAAAAAA-1111"}'"#
    private var kept: [AnyObject] = []

    private func app(script: String) throws -> URL {
        let root = try Fixture.temporaryDirectory().appendingPathComponent("Test.app")
        let backend = root.appendingPathComponent("Contents/Resources/asahi-installer")
        let fm = FileManager.default
        for name in ["src", "python/bin"] {
            try fm.createDirectory(at: backend.appendingPathComponent(name), withIntermediateDirectories: true)
        }
        try Data("m\n".utf8).write(to: backend.appendingPathComponent("src/main.py"))
        let python = backend.appendingPathComponent("python/bin/python3")
        try Data("#!/bin/sh\n\(script)\n".utf8).write(to: python)
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: python.path)
        return root
    }

    private func helper(_ script: String, _ probe: Probe) throws -> (InstallHelperService, () -> HelperSession) {
        let source = try app(script: script)
        let parent = try Fixture.temporaryDirectory()
        let service = InstallHelperService(steps: .init(
            authorize: { $0 == Data("proof".utf8) && probe.allow },
            stage: {
                if let error = probe.stageError { throw error }
                let staged = try StagedApp.make(from: source, in: parent) { _ in }
                probe.staged.append(staged.directory)
                return staged
            },
            writeConfig: { probe.written.append((String(decoding: $0, as: UTF8.self), $1)) },
            keepLog: { probe.logs.append((try? String(contentsOf: $0.work.appendingPathComponent("installer.log"), encoding: .utf8)) ?? "") },
            keepAwake: false))
        let listener = NSXPCListener.anonymous()
        listener.delegate = service
        listener.resume()
        kept += [service, listener]
        return (service, { HelperSession(connection: NSXPCConnection(listenerEndpoint: listener.endpoint)) })
    }

    private func start(_ session: HelperSession, proof: String = "proof") async -> String? {
        await withCheckedContinuation { done in
            session.start(authorization: Data(proof.utf8)) { done.resume(returning: $0) }
        }
    }

    private func write(_ session: HelperSession, uuid: String) async -> Error? {
        let config = InstallConfig(targetImgref: "ghcr.io/x/y:z", filesystem: "btrfs", hostname: "h")
        return await withCheckedContinuation { done in
            session.writeConfig(config, efiPartUUID: uuid) { done.resume(returning: $0) }
        }
    }

    private func wait(_ condition: () -> Bool) async throws {
        let deadline = Date().addingTimeInterval(15)
        while !condition(), Date() < deadline { try await Task.sleep(nanoseconds: 20_000_000) }
        XCTAssertTrue(condition(), "timed out")
    }

    func testARunAsksAnswersAndWritesTheSettingsOnce() async throws {
        let probe = Probe()
        let (service, connect) = try helper("""
        [ "$1 $2 $3 $5" = "-E -s -B --json" ] || exit 9
        [ "$HOME $USER" = "/var/root root" ] || exit 8
        echo log > installer.log
        echo '{"event":"ask","kind":"input","id":"q1","prompt":"p"}'
        read -r answer
        case "$answer" in *q1*) ;; *) exit 7 ;; esac
        \(success)
        """, probe)
        let session = connect()
        var status: Int32?
        var result: BackendResult?
        session.onEvent = { event in
            if case .ask(let ask) = event { session.send(answerId: ask.id, value: nil) }
            if case .result(let value) = event { result = value }
        }
        session.onTerminate = { status = $0 }
        let early = await write(session, uuid: "AAAAAAAA-1111")
        XCTAssertNotNil(early, "no settings before a success")
        let problem = await start(session)
        XCTAssertNil(problem)
        try await wait { status != nil }
        XCTAssertEqual(status, 0)
        XCTAssertEqual(result?.status, .success)
        XCTAssertEqual(probe.logs, ["log\n"])
        XCTAssertFalse(FileManager.default.fileExists(atPath: probe.staged[0].path), "the root copy is removed")

        // The helper uses the backend's partition, not the caller's.
        let first = await write(session, uuid: "EEEEEEEE-9999")
        XCTAssertNil(first)
        XCTAssertEqual(probe.written.map(\.1), ["AAAAAAAA-1111"])
        let second = await write(session, uuid: "AAAAAAAA-1111")
        XCTAssertNotNil(second)
        XCTAssertFalse(service.isIdle())
    }

    func testNothingStartsWithoutAnAdministrator() async throws {
        let probe = Probe()
        let (_, connect) = try helper(success, probe)
        let session = connect()
        let forged = await start(session, proof: "forged")
        XCTAssertNotNil(forged)
        XCTAssertTrue(probe.staged.isEmpty)
        let honest = await start(session)
        XCTAssertNil(honest, "a refusal does not block the next try")
    }

    func testAFailedCopyOrSignatureStopsTheStart() async throws {
        let probe = Probe()
        probe.stageError = CocoaError(.fileReadCorruptFile)
        let (_, connect) = try helper(success, probe)
        let session = connect()
        let refused = await start(session)
        XCTAssertNotNil(refused)
        probe.stageError = nil
        let retry = await start(session)
        XCTAssertNil(retry)
    }

    func testAFailedRunGetsNoSettings() async throws {
        for script in [success + "\nexit 3", #"echo '{"event":"result","status":"failure","efiPartUuid":"AAAAAAAA-1111"}'"#] {
            let probe = Probe()
            let (_, connect) = try helper(script, probe)
            let session = connect()
            var ended = false
            session.onTerminate = { _ in ended = true }
            _ = await start(session)
            try await wait { ended }
            let refused = await write(session, uuid: "AAAAAAAA-1111")
            XCTAssertNotNil(refused)
            XCTAssertTrue(probe.written.isEmpty)
        }
    }

    /// A quit app must not kill a backend that may be resizing a disk. The
    /// backend sees end-of-file at its next question, and only then ends.
    func testALostAppEndsTheRunAtItsNextQuestionAndBlocksASecond() async throws {
        let probe = Probe()
        let gate = try Fixture.temporaryDirectory().appendingPathComponent("gate")
        let (service, connect) = try helper("""
        echo '{"event":"message","level":"info","text":"resizing"}'
        while [ ! -e '\(gate.path)' ]; do sleep 0.05; done
        read -r answer || echo stopped > installer.log
        """, probe)
        var first: HelperSession? = connect()
        var resizing = false
        first?.onEvent = { _ in resizing = true }
        let problem = await start(first!)
        XCTAssertNil(problem)
        try await wait { resizing }
        first = nil
        let second = connect()
        try await Task.sleep(nanoseconds: 300_000_000)
        let busy = await start(second)
        XCTAssertNotNil(busy, "one install at a time")
        XCTAssertTrue(probe.logs.isEmpty, "still running")
        try Data().write(to: gate)
        try await wait { !probe.logs.isEmpty }
        XCTAssertEqual(probe.logs, ["stopped\n"])
        kept.append(service)
    }

    func testTheFlowKeepsItsScreenOnARefusalAndMovesOnSuccess() async throws {
        let probe = Probe()
        probe.allow = false
        let (_, connect) = try helper(success, probe)
        let flow = InstallFlowViewModel()
        await flow.start(connect(), authorization: Data("proof".utf8))
        XCTAssertEqual(flow.step, .welcome)
        guard case .refused = flow.startNotice else { return XCTFail("no notice") }
        probe.allow = true
        await flow.start(connect(), authorization: Data("proof".utf8))
        try await wait { flow.step == .recoveryWalkthrough }
        XCTAssertEqual(probe.written.map(\.1), ["AAAAAAAA-1111"])
    }

    func testTheRootCopyIsPrivateAndCheckedAfterTheCopy() throws {
        let source = try app(script: "true")
        let parent = try Fixture.temporaryDirectory()
        var checked: URL?
        let staged = try StagedApp.make(from: source, in: parent) { copy in
            checked = copy
            // A change to the original after the copy has no effect.
            try Data("evil".utf8).write(to: source.appendingPathComponent("Contents/Resources/asahi-installer/src/main.py"))
        }
        XCTAssertEqual(checked, staged.app)
        XCTAssertEqual(try String(contentsOf: staged.work.appendingPathComponent("main.py"), encoding: .utf8), "m\n")
        let mode = try FileManager.default.attributesOfItem(atPath: staged.directory.path)[.posixPermissions] as? Int
        XCTAssertEqual(mode, 0o700)
        XCTAssertThrowsError(try StagedApp.make(from: source, in: parent) { _ in throw CocoaError(.fileReadCorruptFile) })
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: parent.path).count, 1, "a refused copy is removed")
    }

    /// Else a swap after the check would run other files as root.
    func testTheRootCopyHasNoLinksToOtherFiles() throws {
        let real = try app(script: "true")
        let parent = try Fixture.temporaryDirectory()
        let fm = FileManager.default
        let link = try Fixture.temporaryDirectory().appendingPathComponent("Link.app")
        try fm.createSymbolicLink(at: link, withDestinationURL: real)
        XCTAssertThrowsError(try StagedApp.make(from: link, in: parent) { _ in })

        let bin = real.appendingPathComponent("Contents/Resources/asahi-installer/python/bin")
        try fm.createSymbolicLink(atPath: bin.appendingPathComponent("python").path, withDestinationPath: "python3")
        try StagedApp.make(from: real, in: parent) { _ in }.remove()
        let source = real.appendingPathComponent("Contents/Resources/asahi-installer/src")
        let moved = try Fixture.temporaryDirectory().appendingPathComponent("src")
        try fm.moveItem(at: source, to: moved)
        try fm.createSymbolicLink(at: source, withDestinationURL: moved)
        XCTAssertThrowsError(try StagedApp.make(from: real, in: parent) { _ in })
        XCTAssertEqual(try fm.contentsOfDirectory(atPath: parent.path), [])
    }

    func testTheSignatureCheckSeesEachChange() throws {
        let app = try Fixture.temporaryDirectory().appendingPathComponent("Test.app")
        let contents = app.appendingPathComponent("Contents")
        let fm = FileManager.default
        for name in ["MacOS", "Resources"] {
            try fm.createDirectory(at: contents.appendingPathComponent(name), withIntermediateDirectories: true)
        }
        try fm.copyItem(atPath: "/usr/bin/true", toPath: contents.appendingPathComponent("MacOS/Test").path)
        try Data("good".utf8).write(to: contents.appendingPathComponent("Resources/main.py"))
        let info = ["CFBundleExecutable": "Test", "CFBundleIdentifier": "org.example.test", "CFBundlePackageType": "APPL"]
        try PropertyListSerialization.data(fromPropertyList: info, format: .xml, options: 0)
            .write(to: contents.appendingPathComponent("Info.plist"))
        let sign = Process()
        sign.executableURL = URL(fileURLWithPath: "/usr/bin/codesign")
        sign.arguments = ["--force", "--sign", "-", app.path]
        sign.standardError = FileHandle.nullDevice
        try sign.run()
        sign.waitUntilExit()
        XCTAssertEqual(sign.terminationStatus, 0)

        try CodeIdentity.verify(bundle: app, requirement: #"identifier "org.example.test""#)
        // An ad-hoc signature never passes for ours, whatever its identifier.
        let ours = try XCTUnwrap(CodeIdentity.requirement(identifier: "org.example.test", teamID: "ABCDE12345"))
        XCTAssertThrowsError(try CodeIdentity.verify(bundle: app, requirement: ours))
        try Data("evil".utf8).write(to: contents.appendingPathComponent("Resources/main.py"))
        XCTAssertThrowsError(try CodeIdentity.verify(bundle: app, requirement: #"identifier "org.example.test""#))
    }

    func testABuildWithoutATeamHasNoHelper() throws {
        XCTAssertNil(CodeIdentity.ownTeamID())
        for team in ["", "abcde12345", "ABCDE1234", "ABCDE12345\n", "A\" or true "] {
            XCTAssertNil(CodeIdentity.requirement(identifier: "x", teamID: team))
        }
        let app = try app(script: "true")
        let bundle = try XCTUnwrap(Bundle(url: app))
        XCTAssertNil(InstallHelper.requirement(bundle: bundle, teamID: "ABCDE12345"), "no helper in this app")
        let daemons = app.appendingPathComponent("Contents/Library/LaunchDaemons")
        try FileManager.default.createDirectory(at: daemons, withIntermediateDirectories: true)
        try Data().write(to: daemons.appendingPathComponent(InstallHelperNames.plistName))
        XCTAssertNil(InstallHelper.requirement(bundle: bundle, teamID: nil))
        XCTAssertNotNil(InstallHelper.requirement(bundle: bundle, teamID: "ABCDE12345"))
    }

    func testTheAuthorizationCheckRefusesOtherData() {
        XCTAssertFalse(InstallAuthorization.check(Data()))
        XCTAssertFalse(InstallAuthorization.check(Data(repeating: 0, count: 31)))
    }
}
