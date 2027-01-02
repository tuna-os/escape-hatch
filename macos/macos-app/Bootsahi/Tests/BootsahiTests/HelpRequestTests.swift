import Foundation
import MacMoveCore
@testable import MediaWriterCore
import XCTest
@testable import Bootsahi

/// The draft goes on a public issue. Fake secrets and personal data are
/// planted in every free-text input the two flows hold; none may come out.
@MainActor
final class HelpRequestTests: XCTestCase {
    private enum Fake {
        static let password = "hunter2-Sup3rSecret"
        static let wifi = "Smith-Family-WiFi"
        static let email = "jane.doe@example.com"
        static let user = "janedoe"
        static let host = "janes-macbook"
        static let path = "/Users/janedoe/Documents/taxes.pdf"
        static let serial = "C02XG0FDH7JY"
        static let uuid = "3F2504E0-4F89-11D3-9A0C-0305E82C3301"

        static let all = [password, wifi, email, user, host, path, serial, uuid]
        static let joined = all.joined(separator: " ")
    }

    private let system = DiagnosticReport.SystemFacts(
        appVersion: "1.2.3", macOSVersion: "15.5.0", architecture: .arm64, model: "MacBookAir10,1")

    private func assertClean(_ draft: HelpDraft, file: StaticString = #filePath, line: UInt = #line) {
        let everything = draft.text + draft.fileText + draft.url.absoluteString.removingPercentEncoding!
        for secret in Fake.all {
            XCTAssertNil(everything.range(of: secret, options: .caseInsensitive),
                         "the draft holds \(secret)", file: file, line: line)
        }
    }

    private func query(_ draft: HelpDraft) -> [String: String] {
        let items = URLComponents(url: draft.url, resolvingAgainstBaseURL: false)?.queryItems ?? []
        return Dictionary(items.map { ($0.name, $0.value ?? "") }, uniquingKeysWith: { first, _ in first })
    }

    private func plant(in flow: InstallFlowViewModel) {
        flow.config = InstallConfig(
            targetImgref: "ghcr.io/\(Fake.user)/\(Fake.host):\(Fake.serial)",
            rootPartition: Fake.uuid, espPartition: Fake.path,
            filesystem: Fake.password, hostname: Fake.host,
            encryption: .init(type: Fake.password),
            user: .init(username: Fake.user, fullname: Fake.email, password: Fake.password, groups: [Fake.serial]),
            wifi: .init(ssid: Fake.wifi), cosignIdentity: Fake.email, cosignIssuer: Fake.path)
        flow.backup = BackupAnswer(state: .confirmed, location: Fake.joined, opened: true)
        flow.open(migrate: .init(image: "ghcr.io/\(Fake.user)/x:\(Fake.serial)", switchMode: Fake.password))
    }

    private func failedInstall(progress: String) async throws -> InstallFlowViewModel {
        try await failedInstall(backend: """
        echo '{"event":"message","level":"progress","text":"\(progress) \(Fake.joined)"}'
        echo '{"event":"message","level":"error","text":"\(Fake.joined)"}'
        echo '{"event":"result","status":"failure","reason":"\(Fake.joined)","kind":"exception"}'
        exit 1
        """)
    }

    /// Runs a backend script through the real process, until the move failed.
    private func failedInstall(backend body: String) async throws -> InstallFlowViewModel {
        let directory = try Fixture.temporaryDirectory()
        let script = directory.appendingPathComponent("backend.sh")
        try body.write(to: script, atomically: true, encoding: .utf8)
        let flow = InstallFlowViewModel()
        plant(in: flow)
        flow.startBackend(pythonPath: "/bin/sh", mainPyPath: script.path, workingDirectory: directory)
        await waitUntil("the failure") {
            if case .failed = flow.step { return true }
            return false
        }
        return flow
    }

    /// A write of a system named `name` that is running: to the first stick, or to a file.
    private func startedWrite(name: String, toFile: Bool = false) -> FlowState {
        var state = FlowState()
        state.reduce(.openSystem(OtherSystem(id: "fake", name: name, from: "example.org", file: "fake.iso")))
        state.reduce(.drivesUpdated([Drive(id: Fake.serial, path: Fake.uuid, name: Fake.wifi,
                                           sizeBytes: 32_000_000_000, mounted: [])]))
        if toFile {
            state.reduce(.saveISO(URL(fileURLWithPath: Fake.path)))
        } else {
            state.reduce(.requestErase)
            state.reduce(.confirmErase)
        }
        return state
    }

    func testTheFieldIdsAreTheFormsFieldIds() throws {
        let form = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent(".github/ISSUE_TEMPLATE/\(HelpRequest.template)")
        let text = try String(contentsOf: form, encoding: .utf8)
        let ids = text.split(separator: "\n").compactMap { line -> String? in
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            return trimmed.hasPrefix("id: ") ? String(trimmed.dropFirst(4)) : nil
        }
        XCTAssertEqual(ids, HelpRequest.fieldIds)
    }

    func testAFailedInstallFillsTheFormAndLeaksNothing() async throws {
        let flow = try await failedInstall(progress: "Downloading")
        let draft = HelpRequest.install(flow, system: system)
        assertClean(draft)
        let values = query(draft)
        XCTAssertEqual(values["template"], HelpRequest.template)
        for id in ["stopped", "app-said", "old-starts", "old-system", "new-system", "computer"] {
            XCTAssertFalse((values[id] ?? "").isEmpty, id)
        }
        XCTAssertTrue(values["computer"]?.contains("MacBookAir10,1") == true)
        for id in HelpRequest.fieldIds {
            XCTAssertNotNil(draft.text.range(of: HelpText.headings[id]!), id)
        }
        XCTAssertTrue(draft.fileText.hasPrefix(draft.text))
    }

    func testAnUnreadableModelIsLeftForThePerson() {
        var odd = system
        odd.model = Fake.serial
        let draft = HelpRequest.install(InstallFlowViewModel.fixture(step: .failed(Fake.joined)), system: odd)
        assertClean(draft)
        XCTAssertNil(query(draft)["computer"])
    }

    func testTheLinkStaysShortWithLongInputs() {
        let long = String(repeating: "Ünïcode & spaces ", count: 400)
        let entry = CatalogEntry(variant: "x", desktop: "gnome", stream: "stable", imgref: "ghcr.io/example/x:y",
                                 description: "fixture", cosignIdentity: "identity", cosignIssuer: "issuer",
                                 verified: true, name: long)
        let flow = InstallFlowViewModel.fixture(step: .failed(""), selectedEntry: entry)
        var state = startedWrite(name: long)
        state.reduce(.failed(.helperStopped, message: long))
        for draft in [HelpRequest.install(flow, system: system), HelpRequest.write(state, system: system)] {
            // The name is in the draft whole, so the link had to be cut.
            XCTAssertGreaterThan(draft.title.count, HelpRequest.urlLimit)
            XCTAssertLessThan(draft.url.absoluteString.count, HelpRequest.urlLimit)
            XCTAssertEqual(URLComponents(url: draft.url, resolvingAgainstBaseURL: false)?.host, "github.com")
            XCTAssertFalse((query(draft)["title"] ?? "").isEmpty)
            XCTAssertFalse((query(draft)["old-starts"] ?? "").isEmpty)
        }
    }

    func testTheOldSystemSafetyDependsOnWhatTheMoveDid() async throws {
        let early = try await failedInstall(progress: "Downloading")
        let late = try await failedInstall(progress: "Installing m1n1")
        XCTAssertTrue(HelpRequest.installLeftDiskUntouched(early))
        XCTAssertFalse(HelpRequest.installLeftDiskUntouched(late))
        let earlyDraft = HelpRequest.install(early, system: system)
        let lateDraft = HelpRequest.install(late, system: system)
        XCTAssertNotEqual(query(earlyDraft)["old-starts"], query(lateDraft)["old-starts"])
        XCTAssertEqual(HelpRequest.installSafety(early), query(earlyDraft)["old-starts"])
        assertClean(lateDraft)
    }

    func testAMoveThatNeverStartedLeftTheDiskAlone() {
        let idle = InstallFlowViewModel.fixture(step: .failed(""))
        XCTAssertTrue(HelpRequest.installLeftDiskUntouched(idle))
        let copying = InstallFlowViewModel.fixture(
            step: .failed(""), log: [.init(level: .progress, text: "Installing OS")])
        XCTAssertFalse(HelpRequest.installLeftDiskUntouched(copying))
    }

    func testAFailedDownloadAfterTheDiskWasResizedMayHaveChangedIt() {
        let log = [BackendMessage(level: .progress, text: "Resizing the macOS container..."),
                   BackendMessage(level: .progress, text: "Downloading bootsahi-boot payload...")]
        // The latest step alone is a download: the earlier one must count.
        XCTAssertEqual(InstallStage.phase(in: log), .downloading)
        let flow = InstallFlowViewModel.fixture(step: .failed(""), log: log)
        XCTAssertFalse(HelpRequest.installLeftDiskUntouched(flow))
        XCTAssertNil(HelpRequest.install(flow, system: system).text.range(of: HelpText.installUntouched))
        // A check, then a download, changed nothing.
        let early = InstallFlowViewModel.fixture(step: .failed(""), log: [
            BackendMessage(level: .progress, text: "Collecting system information..."),
            BackendMessage(level: .progress, text: "Downloading bootsahi-boot payload...")])
        XCTAssertTrue(HelpRequest.installLeftDiskUntouched(early))
    }

    func testAFailureAfterTheInstallerSucceededMayHaveChangedTheDisk() async throws {
        let success = #"{"event":"result","status":"success"}"#
        // No step the log names: only the code and the result say what happened.
        for (body, code) in [("echo '\(success)'; exit 1", InstallFailureCode.exitAfterSuccess),
                             ("echo '\(success)'; exit 0", .noEFIUUID)] {
            let flow = try await failedInstall(backend: body)
            XCTAssertEqual(flow.failureCode, code)
            XCTAssertTrue(flow.log.isEmpty)
            XCTAssertFalse(HelpRequest.installLeftDiskUntouched(flow), code.rawValue)
            XCTAssertEqual(HelpRequest.installSafety(flow), HelpText.installMayHaveChanged, code.rawValue)
        }
    }

    func testAFailedWriteNamesTheStageItWasIn() {
        // No helper error event: only `stage` knows where the job was.
        for (phase, stage) in [("download", ProgressStage.downloading), ("write", .writing), ("verify", .verifying)] {
            var state = startedWrite(name: "Fake")
            state.reduce(.helperEvent(.progress(ProgressEvent(phase: phase))))
            state.reduce(.failed(.helperStopped, message: Fake.joined))
            XCTAssertEqual(state.stage, stage)
            let stopped = query(HelpRequest.write(state, system: system))["stopped"] ?? ""
            XCTAssertTrue(stopped.contains(stage.label), phase)
            XCTAssertFalse(stopped.contains(ProgressStage.preparing.label), phase)
        }
        // The stage of an earlier failure does not carry over to the next job.
        var state = startedWrite(name: "Fake")
        state.reduce(.helperEvent(.error(ErrorEvent(kind: "network", message: Fake.joined))))
        state.reduce(.failed(.helperError, message: Fake.joined))
        state.reduce(.tryAgain)
        state.reduce(.requestErase)
        state.reduce(.confirmErase)
        state.reduce(.helperEvent(.progress(ProgressEvent(phase: "write"))))
        state.reduce(.failed(.helperStopped, message: Fake.joined))
        XCTAssertTrue((query(HelpRequest.write(state, system: system))["stopped"] ?? "")
            .contains(ProgressStage.writing.label))
    }

    func testASavedFileIsNotSaidToBeAStick() {
        var stick = startedWrite(name: "Fake")
        var file = startedWrite(name: "Fake", toFile: true)
        XCTAssertEqual(file.job?.writesDrive, false)
        stick.reduce(.failed(.helperStopped, message: ""))
        file.reduce(.failed(.helperStopped, message: ""))
        let stickDraft = HelpRequest.write(stick, system: system)
        let fileDraft = HelpRequest.write(file, system: system)
        XCTAssertEqual(stickDraft.title, HelpText.writeFailedTitle(name: "Fake"))
        XCTAssertEqual(query(stickDraft)["old-starts"], HelpText.writeSafety)
        XCTAssertNotEqual(fileDraft.title, stickDraft.title)
        XCTAssertNotEqual(query(fileDraft)["old-starts"], HelpText.writeSafety)
        XCTAssertNil(fileDraft.text.range(of: HelpText.writeSafety))
        XCTAssertNil(fileDraft.text.range(of: HelpText.writeStopped))
        XCTAssertFalse((query(fileDraft)["old-starts"] ?? "").isEmpty)
    }

    func testAFailedWriteLeaksNothing() throws {
        var state = FlowState()
        state.reduce(.catalogLoaded(try Fixture.catalog))
        state.reduce(.openRequest(.request(url: URL(fileURLWithPath: Fake.path), summary: Fake.email,
                                           outputFilename: Fake.user)))
        state.reduce(.drivesUpdated([Drive(id: Fake.serial, path: Fake.uuid, name: Fake.wifi,
                                           sizeBytes: 32_000_000_000, mounted: ["/Volumes/\(Fake.user)"])]))
        state.reduce(.requestErase)
        state.reduce(.confirmErase)
        state.reduce(.helperEvent(.progress(ProgressEvent(phase: "download", message: Fake.joined))))
        state.reduce(.appendLog(Fake.joined))
        state.reduce(.helperEvent(.error(ErrorEvent(kind: "network", message: Fake.joined))))
        state.reduce(.failed(.helperError, message: Fake.joined))
        let draft = HelpRequest.write(state, system: system)
        assertClean(draft)
        XCTAssertFalse((query(draft)["old-starts"] ?? "").isEmpty)
        XCTAssertFalse((query(draft)["stopped"] ?? "").isEmpty)
    }
}
