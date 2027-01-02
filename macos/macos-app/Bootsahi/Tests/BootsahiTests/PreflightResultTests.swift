import MacMoveCore
import XCTest
@testable import Bootsahi

/// The report-only preflight result of the Mac install (ADR 0003,
/// catalog/schema/preflight.v1.schema.json). Codes, ids and statuses only,
/// never the text of a sentence.
@MainActor
final class PreflightResultTests: XCTestCase {

    private let listed = SupportedModel(
        model: "MacBookAir10,1", name: "MacBook Air (M1, 2020)",
        product: "J313AP", soc: "T8103", caution: "Read this.")
    private var supported: HardwareGate.Status { .supported(listed) }
    private let waiver = BackupAnswer(state: .waived)

    private func profile(fileVault: Bool = false, snapshots: Int = 0, macOS: String = "14.6.1") -> MacProfile {
        MoveWelcomeTests.profile(arch: "arm64", model: "MacBookAir10,1", brand: "Apple M1", bridge: .none,
                                 macOS: macOS, fileVault: fileVault, snapshots: snapshots)
    }

    private var entry: CatalogEntry {
        let signer = TrustedSigners.all[0]
        return CatalogEntry(variant: "bonito", desktop: "gnome", stream: "stable",
                            imgref: "ghcr.io/tuna-os/bonito:gnome-asahi", description: "fixture",
                            cosignIdentity: signer.cosignIdentity, cosignIssuer: signer.cosignIssuer,
                            verified: true)
    }

    private func build(profile: MacProfile? = nil, hardware: HardwareGate.Status? = nil,
                       policy: ManagedPolicy = ManagedPolicy(), entry: CatalogEntry? = nil,
                       hasInstallBackend: Bool = true, backup: BackupAnswer? = nil) -> PreflightResult {
        .build(profile: profile, hardware: hardware, policy: policy, selectedEntry: entry,
               hasInstallBackend: hasInstallBackend, driveMode: false, backup: backup ?? waiver)
    }

    private func check(_ id: String, in result: PreflightResult) throws -> PreflightResult.Check {
        try XCTUnwrap(result.checks.first { $0.id == id }, id)
    }

    private func json(_ result: PreflightResult) throws -> [String: Any] {
        let data = try JSONEncoder().encode(result)
        return try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    // ── shape ─────────────────────────────────────────────────────────────

    func testTopLevelKeysAndRequiredChecks() throws {
        let result = build(profile: profile(), hardware: supported, entry: entry)
        let object = try json(result)
        XCTAssertEqual(Set(object.keys), ["schemaVersion", "platform", "checks", "backup", "summary", "verdict"])
        XCTAssertEqual(object["schemaVersion"] as? Int, 1)
        XCTAssertEqual(object["platform"] as? String, "macos")
        let ids = Set(result.checks.map(\.id))
        XCTAssertTrue(Set(PreflightResult.requiredIDs).isSubset(of: ids))
        XCTAssertTrue(ids.contains("system-state"))
        let summary = try XCTUnwrap(object["summary"] as? [String: Any])
        XCTAssertEqual(Set(summary.keys), ["willChange", "kept", "goBack", "powerLoss"])
    }

    func testEveryBlockOrUnknownCheckHasAReasonAndOnlyAStopAlternative() {
        let results = [build(), build(profile: profile(), hardware: supported, entry: entry),
                       build(hardware: .unsupported(model: "x", reason: "r"), hasInstallBackend: false)]
        for result in results {
            for check in result.checks {
                XCTAssertNotEqual(check.alternative?.action.rawValue, "usb-try", check.id)
                if check.status == .block || check.status == .unknown {
                    XCTAssertFalse((check.reason ?? "").isEmpty, check.id)
                    XCTAssertEqual(check.alternative?.action, .stop, check.id)
                    XCTAssertFalse((check.alternative?.text ?? "").isEmpty, check.id)
                }
            }
        }
    }

    // ── checks ────────────────────────────────────────────────────────────

    func testEncryptionFollowsFileVault() throws {
        XCTAssertEqual(try check("encryption", in: build(profile: profile(fileVault: true))).status, .warn)
        XCTAssertEqual(try check("encryption", in: build(profile: profile(fileVault: false))).status, .pass)
        XCTAssertEqual(try check("encryption", in: build()).status, .unknown)
        var unknown = profile()
        unknown.os.fileVault = nil
        XCTAssertEqual(try check("encryption", in: build(profile: unknown)).status, .unknown)
        XCTAssertFalse((try check("encryption", in: build(profile: profile(fileVault: true))).reason ?? "").isEmpty)
    }

    func testArchitectureFollowsTheHardwareGate() throws {
        XCTAssertEqual(try check("architecture", in: build(hardware: supported)).status, .pass)
        let refused = build(hardware: .unsupported(model: "Mac15,3", reason: "not listed"))
        XCTAssertEqual(try check("architecture", in: refused).status, .block)
        XCTAssertEqual(try check("architecture", in: build()).status, .unknown)
    }

    func testSystemState() throws {
        func state(_ result: PreflightResult) throws -> PreflightResult.Status {
            try check("system-state", in: result).status
        }
        XCTAssertEqual(try state(build(profile: profile(), entry: entry)), .pass)
        XCTAssertEqual(try state(build(profile: profile(snapshots: 2), entry: entry)), .warn)
        XCTAssertEqual(try state(build(profile: profile(), entry: nil)), .block)
        XCTAssertEqual(try state(build(profile: profile(), entry: entry, hasInstallBackend: false)), .block)
        XCTAssertEqual(try state(build(profile: profile(macOS: "12.0"), entry: entry)), .block)
        var off = ManagedPolicy()
        off.disableMigrate = true
        XCTAssertEqual(try state(build(profile: profile(), policy: off, entry: entry)), .block)
        var denied = ManagedPolicy()
        denied.allowedImages = ["another-image"]
        XCTAssertEqual(try state(build(profile: profile(), policy: denied, entry: entry)), .block)
        XCTAssertEqual(try state(build(entry: entry)), .unknown)
    }

    func testWhatTheAppDoesNotMeasureIsUnknown() throws {
        let result = build(profile: profile(), hardware: supported, entry: entry)
        for id in ["esp-space", "disk-space", "secure-boot", "ram", "network", "wifi", "gpu"] {
            XCTAssertEqual(try check(id, in: result).status, .unknown, id)
        }
        for id in ["wifi", "gpu"] {
            XCTAssertEqual(try check(id, in: result).acknowledged, false, id)
        }
    }

    // ── verdict ───────────────────────────────────────────────────────────

    func testVerdictIsBlockedWhileAnythingIsUnknown() {
        XCTAssertEqual(build(profile: profile(), hardware: supported, entry: entry).verdict, .blocked)
    }

    func testVerdictTransitions() {
        func passing(_ id: String) -> PreflightResult.Check { .init(id: id, status: .pass) }
        func acknowledged(_ id: String, _ value: Bool) -> PreflightResult.Check {
            .init(id: id, status: .unknown, reason: "r",
                  alternative: .init(action: .stop, text: "t"), acknowledged: value)
        }
        let others = PreflightResult.requiredIDs.filter { $0 != "wifi" && $0 != "gpu" }.map(passing)
        let backup = waiver.preflight
        XCTAssertEqual(PreflightResult(checks: others + [acknowledged("wifi", true), acknowledged("gpu", true)],
                                       backup: backup).verdict, .ready)
        XCTAssertEqual(PreflightResult(checks: others + [acknowledged("wifi", true), acknowledged("gpu", false)],
                                       backup: backup).verdict, .blocked)
        XCTAssertEqual(PreflightResult(checks: others + [passing("wifi"), passing("gpu")],
                                       backup: BackupAnswer().preflight).verdict, .blocked)
        XCTAssertEqual(PreflightResult(checks: others, backup: backup).verdict, .blocked)
        let blocked = PreflightResult.Check(id: "system-state", status: .block, reason: "r",
                                            alternative: .init(action: .stop, text: "t"))
        XCTAssertEqual(PreflightResult(checks: others + [passing("wifi"), passing("gpu"), blocked],
                                       backup: backup).verdict, .blocked)
        XCTAssertEqual(PreflightResult(checks: others + [passing("wifi"), passing("gpu")],
                                       backup: backup).verdict, .ready)
    }

    // ── the file ──────────────────────────────────────────────────────────

    func testTryWriteWritesPreflightJSON() throws {
        let directory = try Fixture.temporaryDirectory().appendingPathComponent("Logs/Bootsahi")
        let result = build(profile: profile(), hardware: supported, entry: entry)
        XCTAssertTrue(PreflightResult.tryWrite(to: directory, result: result))
        let data = try Data(contentsOf: directory.appendingPathComponent("preflight.json"))
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertEqual(object["platform"] as? String, "macos")
        XCTAssertEqual(object["verdict"] as? String, "blocked")
    }

    func testTryWriteReportsAFailureWithoutThrowing() throws {
        let file = try Fixture.temporaryDirectory().appendingPathComponent("file")
        try Data().write(to: file)
        XCTAssertFalse(PreflightResult.tryWrite(to: file.appendingPathComponent("inside"), result: build()))
    }

    // ── the install flow ──────────────────────────────────────────────────

    func testStartWritesTheResultOnlyOnceTheBackupIsAnswered() throws {
        let directory = try Fixture.temporaryDirectory()
        let file = directory.appendingPathComponent("preflight.json")
        let flow = InstallFlowViewModel.fixture(step: .diskSlider, selectedEntry: entry)
        flow.recordCheck(profile: profile(fileVault: true), hardware: supported)
        flow.start(nil, environment: [:], preflightDirectory: directory)
        XCTAssertFalse(FileManager.default.fileExists(atPath: file.path))
        flow.backup = waiver
        flow.start(nil, environment: [:], preflightDirectory: directory)
        let data = try Data(contentsOf: file)
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        let checks = try XCTUnwrap(object["checks"] as? [[String: Any]])
        let encryption = try XCTUnwrap(checks.first { $0["id"] as? String == "encryption" })
        XCTAssertEqual(encryption["status"] as? String, "warn")
        XCTAssertEqual(flow.failureCode, .backendMissing)
    }

    func testAFailedWriteDoesNotStopTheInstall() throws {
        let file = try Fixture.temporaryDirectory().appendingPathComponent("file")
        try Data().write(to: file)
        let flow = InstallFlowViewModel.fixture(step: .diskSlider, backup: waiver)
        flow.start(nil, environment: [:], preflightDirectory: file.appendingPathComponent("inside"))
        XCTAssertEqual(flow.failureCode, .backendMissing)
    }
}
