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
        let directory = try Fixture.temporaryDirectory()
        let script = directory.appendingPathComponent("backend.sh")
        try """
        echo '{"event":"message","level":"progress","text":"\(progress) \(Fake.joined)"}'
        echo '{"event":"message","level":"error","text":"\(Fake.joined)"}'
        echo '{"event":"result","status":"failure","reason":"\(Fake.joined)","kind":"exception"}'
        exit 1
        """.write(to: script, atomically: true, encoding: .utf8)
        let flow = InstallFlowViewModel()
        plant(in: flow)
        flow.startBackend(pythonPath: "/bin/sh", mainPyPath: script.path, workingDirectory: directory)
        await waitUntil("the failure") {
            if case .failed = flow.step { return true }
            return false
        }
        return flow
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
        let flow = InstallFlowViewModel.fixture(step: .failed(long))
        var state = FlowState()
        state.reduce(.openRequest(.request(url: URL(fileURLWithPath: Fake.path), summary: long, outputFilename: long)))
        for draft in [HelpRequest.install(flow, system: system), HelpRequest.write(state, system: system)] {
            XCTAssertLessThan(draft.url.absoluteString.count, HelpRequest.urlLimit)
            XCTAssertEqual(URLComponents(url: draft.url, resolvingAgainstBaseURL: false)?.host, "github.com")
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
