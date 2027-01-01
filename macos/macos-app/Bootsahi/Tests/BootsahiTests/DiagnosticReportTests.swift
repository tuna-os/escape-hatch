import Foundation
import MacMoveCore
@testable import MediaWriterCore
import XCTest
@testable import Bootsahi

/// The report goes on a public issue. Fake secrets and personal data are
/// planted in every free-text input the two flows hold; none may come out.
@MainActor
final class DiagnosticReportTests: XCTestCase {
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
    private let hardware = HardwareGate.Status.unsupported(model: Fake.serial, reason: Fake.joined)

    private var check: MacCompatibility {
        MacCompatibility.evaluate(MoveWelcomeTests.generations[2].profile, modelListed: true)
    }

    private func fields(_ report: DiagnosticReport) -> [String: String] {
        var fields: [String: String] = [:]
        for line in report.text.split(separator: "\n") {
            let parts = line.components(separatedBy: ": ")
            if parts.count == 2 { fields[parts[0]] = parts[1] }
        }
        return fields
    }

    private func assertClean(_ report: DiagnosticReport, file: StaticString = #filePath, line: UInt = #line) {
        for secret in Fake.all {
            XCTAssertNil(report.text.range(of: secret, options: .caseInsensitive),
                         "the report holds \(secret)", file: file, line: line)
        }
    }

    private func plant(in flow: InstallFlowViewModel) {
        flow.config = InstallConfig(
            targetImgref: "ghcr.io/\(Fake.user)/\(Fake.host):\(Fake.serial)",
            rootPartition: Fake.uuid, espPartition: Fake.path,
            filesystem: Fake.password, hostname: Fake.host,
            encryption: .init(type: Fake.password),
            user: .init(username: Fake.user, fullname: Fake.email, password: Fake.password, groups: [Fake.serial]),
            wifi: .init(ssid: Fake.wifi), cosignIdentity: Fake.email, cosignIssuer: Fake.path)
        flow.open(migrate: .init(image: "ghcr.io/\(Fake.user)/x:\(Fake.serial)", switchMode: Fake.password))
    }

    /// Runs the real process path with a backend that says private things.
    private func failedInstall(kind: String) async throws -> InstallFlowViewModel {
        let directory = try Fixture.temporaryDirectory()
        let script = directory.appendingPathComponent("backend.sh")
        try """
        echo '{"event":"message","level":"progress","text":"Downloading \(Fake.joined)"}'
        echo '{"event":"message","level":"error","text":"\(Fake.joined)"}'
        echo 'not JSON: \(Fake.joined)'
        echo '{"event":"result","status":"failure","reason":"\(Fake.joined)","kind":"\(kind)"}'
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

    func testAFailedInstallReportsCodesAndNothingPrivate() async throws {
        let flow = try await failedInstall(kind: "exception")
        let report = DiagnosticReport.install(flow, check: check, hardware: hardware, system: system)
        assertClean(report)
        let values = fields(report)
        XCTAssertEqual(values["app-version"], "1.2.3")
        XCTAssertEqual(values["macos-version"], "15.5.0")
        XCTAssertEqual(values["architecture"], "arm64")
        XCTAssertEqual(values["mac-model"], "MacBookAir10,1")
        XCTAssertEqual(values["mode"], "install")
        XCTAssertEqual(values["step"], "installing")
        XCTAssertEqual(values["phase"], "downloading")
        XCTAssertEqual(values["result-status"], "failure")
        XCTAssertEqual(values["result-kind"], "exception")
        XCTAssertEqual(values["error-code"], InstallFailureCode.backendFailure.rawValue)
        XCTAssertEqual(values["hardware-gate"], "unsupported")
        XCTAssertEqual(values["check-beside"], check.beside.verdict.rawValue)
        XCTAssertNotNil(values["check-wifi"])
    }

    func testAnUnknownResultKindIsNotCopied() async throws {
        let flow = try await failedInstall(kind: Fake.serial)
        let report = DiagnosticReport.install(flow, check: nil, hardware: hardware, system: system)
        assertClean(report)
        XCTAssertEqual(fields(report)["result-kind"], "unknown")
    }

    func testTheFailureSentenceIsNeverCopied() {
        let flow = InstallFlowViewModel.fixture(step: .failed(Fake.joined),
                                                log: [.init(level: .plain, text: Fake.joined)])
        plant(in: flow)
        let report = DiagnosticReport.install(flow, check: nil, hardware: hardware, system: system)
        assertClean(report)
        XCTAssertEqual(fields(report)["error-code"], "unknown")
        XCTAssertEqual(fields(report)["phase"], "unknown")
    }

    private func writeJob() throws -> FlowState {
        var state = FlowState()
        state.reduce(.catalogLoaded(try Fixture.catalog))
        state.reduce(.openRequest(.request(url: URL(fileURLWithPath: Fake.path), summary: Fake.email,
                                           outputFilename: Fake.user)))
        state.reduce(.drivesUpdated([Drive(id: Fake.serial, path: Fake.uuid, name: Fake.wifi,
                                           sizeBytes: 32_000_000_000, mounted: ["/Volumes/\(Fake.user)"])]))
        state.reduce(.requestErase)
        state.reduce(.confirmErase)
        XCTAssertEqual(state.step, .progress)
        state.reduce(.helperEvent(.progress(ProgressEvent(phase: "download", message: Fake.joined))))
        state.reduce(.appendLog(Fake.joined))
        return state
    }

    func testAFailedWriteReportsCodesAndNothingPrivate() throws {
        for (kind, printed) in [("network", "network"), (Fake.serial, "unknown")] {
            var state = try writeJob()
            state.reduce(.helperEvent(.error(ErrorEvent(kind: kind, message: Fake.joined))))
            state.reduce(.failed(.helperError, message: Fake.joined))
            let report = DiagnosticReport.write(state, check: check, hardware: hardware, system: system)
            assertClean(report)
            let values = fields(report)
            XCTAssertEqual(values["mode"], "write-usb")
            XCTAssertEqual(values["step"], "done")
            XCTAssertEqual(values["phase"], "downloading")
            XCTAssertEqual(values["result-status"], "failure")
            XCTAssertEqual(values["result-kind"], printed)
            XCTAssertEqual(values["error-code"], WriteFailureCode.helperError.rawValue)
        }
    }

    func testAFailedCatalogReportsCodesAndNothingPrivate() {
        var state = FlowState()
        state.reduce(.reloadCatalog)
        state.reduce(.catalogFailed(HelperFailure(message: Fake.joined, details: Fake.joined)))
        let report = DiagnosticReport.write(state, check: nil, hardware: hardware, system: system)
        assertClean(report)
        XCTAssertEqual(fields(report)["error-code"], WriteFailureCode.catalog.rawValue)
    }

    func testASystemValueOfAnotherShapeIsUnknown() {
        let odd = DiagnosticReport.SystemFacts(
            appVersion: Fake.email, macOSVersion: "15.5\n\(Fake.user)", architecture: nil, model: Fake.serial)
        let report = DiagnosticReport.write(FlowState(), check: nil, hardware: hardware, system: odd)
        assertClean(report)
        for key in ["app-version", "macos-version", "architecture", "mac-model"] {
            XCTAssertEqual(fields(report)[key], "unknown", key)
        }
    }

    func testTheSavedFileIsThePreviewedText() throws {
        let report = DiagnosticReport.write(FlowState(), check: check, hardware: hardware, system: system)
        let url = try Fixture.temporaryDirectory().appendingPathComponent("report.txt")
        try report.save(to: url)
        XCTAssertEqual(try Data(contentsOf: url), Data(report.text.utf8))
    }

    func testTheIssueLinkCarriesNoReport() {
        XCTAssertNil(DiagnosticReport.issueURL.query)
        XCTAssertNil(DiagnosticReport.issueURL.fragment)
    }
}
