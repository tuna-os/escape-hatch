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
        flow.backup = BackupAnswer(state: .confirmed, location: Fake.joined, opened: true)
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

    /// The kinds of `helper/internal/protocol`, so a new one cannot be missed.
    func testEveryHelperKindIsPrintedByName() throws {
        var root = URL(fileURLWithPath: #filePath)
        for _ in 0..<6 { root.deleteLastPathComponent() }
        let source = try String(contentsOf: root.appendingPathComponent("helper/internal/protocol/protocol.go"),
                                encoding: .utf8)
        let kinds = source.split(separator: "\n").filter { $0.contains(" Kind = \"") }
            .map { $0.components(separatedBy: "\"")[1] }
        XCTAssertTrue(kinds.contains("signature") && kinds.contains("image-mismatch"), "\(kinds)")
        for kind in kinds {
            var state = try writeJob()
            state.reduce(.helperEvent(.error(ErrorEvent(kind: kind, message: Fake.joined))))
            state.reduce(.failed(.helperError, message: Fake.joined))
            let report = DiagnosticReport.write(state, check: nil, hardware: hardware, system: system)
            XCTAssertEqual(fields(report)["result-kind"], kind)
        }
    }

    private func catalogReport(_ client: HelperClient) async -> [String: String] {
        let controller = FlowController(client: client, writeMode: .eventsFile,
                                        stagingDirectory: FileManager.default.temporaryDirectory)
        controller.start()
        await waitUntil("the catalog failure") {
            !controller.state.loadingCatalog
                && (controller.state.catalogError ?? controller.state.listingsError) != nil
        }
        let report = DiagnosticReport.write(controller.state, check: nil, hardware: hardware, system: system)
        assertClean(report)
        return fields(report)
    }

    func testCatalogAndListingsFailuresSayWhy() async throws {
        let directory = try Fixture.temporaryDirectory()
        let silent = directory.appendingPathComponent("silent.sh")
        try "#!/bin/sh\nexit 0\n".write(to: silent, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: silent.path)
        let missing = directory.appendingPathComponent("no-such-helper")

        let cases: [(HelperClient, String, String)] = [
            (Fixture.client(["FAKE_HELPER_FAIL": "catalog"]), "catalog", "network"),
            (Fixture.client(["FAKE_HELPER_FAIL": "listings"]), "listings", "network"),
            (Fixture.client(["FAKE_HELPER_PROTOCOL": "2"]), "helper-too-old", "none"),
            (HelperClient(executable: silent), "helper-stopped", "none"),
            (HelperClient(executable: missing), "helper-not-started", "none"),
        ]
        for (client, code, kind) in cases {
            let values = await catalogReport(client)
            XCTAssertEqual(values["error-code"], code)
            XCTAssertEqual(values["result-kind"], kind, code)
        }
    }

    func testAHelperThatCannotStartTheJobIsNotAHelperError() async throws {
        let helper = try Fixture.temporaryDirectory().appendingPathComponent("helper.sh")
        try FileManager.default.copyItem(at: Fixture.fakeHelper, to: helper)
        let controller = FlowController(client: HelperClient(executable: helper), writeMode: .eventsFile,
                                        stagingDirectory: try Fixture.temporaryDirectory())
        controller.start()
        await waitUntil("catalog") { controller.state.catalog != nil }
        controller.send(.continueToDestination)
        await waitUntil("drives") { !controller.state.drives.isEmpty }
        controller.send(.selectDrive("fake-usb-0001"))
        controller.send(.requestErase)
        try FileManager.default.removeItem(at: helper)
        controller.send(.confirmErase)
        await waitUntil("the failure") { controller.state.step == .done }
        let values = fields(.write(controller.state, check: nil, hardware: hardware, system: system))
        XCTAssertEqual(values["error-code"], "helper-not-started")
        XCTAssertEqual(values["result-kind"], "none")
    }

    func testARefusedAdministratorLaunchHasItsOwnCode() {
        let failed = HelperClient.elevationFailure(output: Fake.joined, stderr: "")
        XCTAssertEqual(failed.appFailure, .permissionFailed)
        let dismissed = HelperClient.elevationFailure(output: "User canceled. (-128)", stderr: "")
        XCTAssertNil(dismissed.appFailure)
        XCTAssertTrue(dismissed.cancelled)
    }

    /// Each way a backend run can end, through the real process.
    func testEveryEndOfABackendRunHasItsCode() async throws {
        let success = #"{"event":"result","status":"success"}"#
        let aborted = #"{"event":"result","status":"aborted"}"#
        let cases: [(String, InstallFailureCode)] = [
            ("echo '\(success)'; exit 1", .exitAfterSuccess),
            ("echo '\(success)'; exit 0", .noEFIUUID),
            ("echo '\(aborted)'; exit 0", .backendAborted),
            ("exit 0", .noResult),
        ]
        for (body, code) in cases {
            let flow = try await finished(backend: body)
            XCTAssertEqual(flow.failureCode, code)
            XCTAssertEqual(flow.failureStep, .installing, code.rawValue)
        }
    }

    private func finished(backend body: String) async throws -> InstallFlowViewModel {
        let directory = try Fixture.temporaryDirectory()
        let script = directory.appendingPathComponent("backend.sh")
        try body.write(to: script, atomically: true, encoding: .utf8)
        let flow = InstallFlowViewModel()
        flow.startBackend(pythonPath: "/bin/sh", mainPyPath: script.path, workingDirectory: directory)
        await waitUntil("the failure") {
            if case .failed = flow.step { return true }
            return false
        }
        return flow
    }

    func testAConfigThatCannotBeWrittenHasItsCode() async throws {
        let directory = try Fixture.temporaryDirectory()
        let script = directory.appendingPathComponent("backend.sh")
        // The backend stays up, so that the test ends the run itself.
        try """
        echo '{"event":"result","status":"success","efiPartUuid":"aabbccdd"}'
        exec sleep 5
        """.write(to: script, atomically: true, encoding: .utf8)
        let flow = InstallFlowViewModel()
        flow.startBackend(pythonPath: "/bin/sh", mainPyPath: script.path, workingDirectory: directory)
        await waitUntil("the result") { flow.backendResult != nil }
        flow.finishBackend(exitCode: 0) { _, _ in throw CocoaError(.fileWriteUnknown) }
        XCTAssertEqual(flow.failureCode, .configWrite)
    }

    func testEveryRefusalToStartHasItsCode() throws {
        let missing = try Fixture.temporaryDirectory().appendingPathComponent("none/main.py").path
        let bundled = InstallBackend(mainPath: missing, pythonPath: "/bin/sh", isBundled: true)
        let unlaunchable = InstallBackend(mainPath: missing, pythonPath: missing, isBundled: false)
        let cases: [(InstallBackend?, uid_t, InstallFailureCode)] = [
            (nil, 501, .backendMissing),
            (bundled, 501, .noAdministrator),
            (bundled, 0, .workingDirectory),
            (unlaunchable, 501, .backendLaunch),
        ]
        for (backend, user, code) in cases {
            let flow = InstallFlowViewModel.fixture(step: .diskSlider)
            flow.backup = BackupAnswer(state: .waived)
            flow.start(backend, environment: [:], effectiveUserID: user,
                       preflightDirectory: try Fixture.temporaryDirectory())
            XCTAssertEqual(flow.failureCode, code)
        }
    }

    func testAModelThatCouldNotBeReadIsNotCalledUnsupported() {
        var profile = MoveWelcomeTests.generations[2].profile
        profile.hardware.model = ""
        let report = DiagnosticReport.write(
            FlowState(), check: MacCompatibility.evaluate(profile, modelListed: false),
            hardware: HardwareGate.status(arch: "arm64", model: "", in: nil), system: system)
        XCTAssertEqual(fields(report)["check-beside-reasons"], "model-unknown")
        XCTAssertEqual(fields(report)["hardware-gate"], "model-unknown")
    }

    func testEveryCheckReasonIsPrintedByName() {
        var every = check
        every.usb.reasons = [.noUSBBoot, .noIntelInstaller, .modelNotListed, .modelUnknown]
        every.beside.reasons = [.appCannotInstall, .installTurnedOff, .writeTurnedOff]
            + MoveRefusal.allCases.map(MacCompatibility.Reason.move)
        let values = fields(.write(FlowState(), check: every, hardware: hardware, system: system))
        XCTAssertEqual(values["check-usb-reasons"],
                       "no-usb-boot, no-intel-installer, model-not-listed, model-unknown")
        XCTAssertEqual(values["check-beside-reasons"],
                       (["app-cannot-install", "install-turned-off", "write-turned-off"]
                           + MoveRefusal.allCases.map(\.rawValue)).joined(separator: ", "))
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
