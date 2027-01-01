import MediaWriterCore
import XCTest
@testable import Bootsahi

/// The backup-or-waiver step before the install backend (ADR 0003): the three
/// states, the gate on the backend, and the fields of the preflight result's
/// `backup` object (catalog/schema/preflight.v1.schema.json).
@MainActor
final class BackupAnswerTests: XCTestCase {

    private let copy = BackupAnswer(state: .confirmed, location: " my USB drive ", opened: true)
    private let waiver = BackupAnswer(state: .waived)
    private var incomplete: [BackupAnswer] {
        [BackupAnswer(),
         BackupAnswer(state: .confirmed),
         BackupAnswer(state: .confirmed, location: "  ", opened: true),
         BackupAnswer(state: .confirmed, location: "my USB drive", opened: false)]
    }

    // ── states and fields ─────────────────────────────────────────────────

    func testAnIncompleteCopyIsNotAnswered() {
        for answer in incomplete {
            XCTAssertFalse(answer.isAnswered, "\(answer)")
            XCTAssertEqual(answer.preflight, .init(state: .notAnswered), "\(answer)")
        }
    }

    func testAConfirmedCopyHasWhatWhereAndVerification() {
        XCTAssertTrue(copy.isAnswered)
        let result = copy.preflight
        XCTAssertEqual(result.state, .confirmed)
        XCTAssertEqual(result.location, "my USB drive")
        XCTAssertFalse((result.what ?? []).isEmpty)
        XCTAssertFalse((result.verification ?? "").isEmpty)
        XCTAssertNil(result.consequence)
    }

    func testAWaiverNeedsNoTypingAndStatesTheConsequence() {
        XCTAssertTrue(waiver.isAnswered)
        XCTAssertEqual(waiver.preflight.state, .waived)
        XCTAssertFalse((waiver.preflight.consequence ?? "").isEmpty)
        XCTAssertNil(waiver.preflight.location)
    }

    func testTheEncodedKeysAreTheSchemaKeys() throws {
        func keys(_ answer: BackupAnswer) throws -> (state: String?, keys: Set<String>) {
            let data = try JSONEncoder().encode(answer.preflight)
            let object = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
            return (object["state"] as? String, Set(object.keys))
        }
        let open = try keys(BackupAnswer())
        XCTAssertEqual(open.state, "not-answered")
        XCTAssertEqual(open.keys, ["state"])
        let confirmed = try keys(copy)
        XCTAssertEqual(confirmed.state, "confirmed")
        XCTAssertEqual(confirmed.keys, ["state", "what", "where", "verification"])
        let waived = try keys(waiver)
        XCTAssertEqual(waived.state, "waived")
        XCTAssertEqual(waived.keys, ["state", "consequence"])
    }

    // ── the gate ──────────────────────────────────────────────────────────

    func testTheBackendDoesNotStartWithoutAnAnswer() {
        for answer in incomplete {
            let flow = InstallFlowViewModel.fixture(step: .diskSlider)
            flow.backup = answer
            // A missing backend fails the flow, so an unchanged step shows
            // that the start did not get that far.
            flow.start(nil, environment: [:])
            XCTAssertEqual(flow.step, .diskSlider, "\(answer)")
            flow.apply(.startBackend)
            XCTAssertEqual(flow.step, .diskSlider, "\(answer)")
        }
    }

    func testAnAnswerLetsTheStartGoOn() {
        for answer in [copy, waiver] {
            let flow = InstallFlowViewModel.fixture(step: .diskSlider)
            flow.backup = answer
            flow.start(nil, environment: [:])
            XCTAssertEqual(flow.failureCode, .backendMissing, "\(answer)")
        }
    }

    func testEachVisitToTheDiskPageStartsUnanswered() {
        let flow = InstallFlowViewModel.fixture(step: .options)
        flow.config.hostname = "tuna-mini"
        flow.advanceToDiskSlider()
        XCTAssertEqual(flow.backup, BackupAnswer())
        flow.backup = waiver
        flow.backToOptions()
        flow.advanceToDiskSlider()
        XCTAssertEqual(flow.backup, BackupAnswer())
    }

    // ── drive mode ────────────────────────────────────────────────────────

    func testDriveModeGivesAnExplicitAnswer() throws {
        func directive(_ json: String) throws -> E2EDrive.Directive {
            try JSONDecoder().decode(E2EDrive.Directive.self, from: Data(json.utf8))
        }
        let flow = InstallFlowViewModel.fixture(step: .diskSlider)
        flow.apply(try directive(#"{"action": "setBackup", "state": "confirmed", "where": "drive", "opened": true}"#))
        XCTAssertEqual(flow.backup, BackupAnswer(state: .confirmed, location: "drive", opened: true))
        flow.apply(try directive(#"{"action": "setBackup", "state": "waived"}"#))
        XCTAssertEqual(flow.backup.preflight.state, .waived)
        XCTAssertThrowsError(try directive(#"{"action": "setBackup"}"#))
    }
}
