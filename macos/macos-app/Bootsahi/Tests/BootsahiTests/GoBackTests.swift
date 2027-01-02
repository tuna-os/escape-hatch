import MediaWriterCore
import XCTest

final class GoBackTests: XCTestCase {
    /// The way back to macOS is one text, on a screen before the move and on
    /// the screen after it (issue #1164).
    func testWayBackToMacOSShowsBeforeAndAfterTheMove() {
        XCTAssertFalse(Strings.goBackToMacOS.isEmpty)
        XCTAssertTrue(Strings.movePlan.contains(Strings.goBackToMacOS))
        XCTAssertTrue(Strings.moveDoneBody(name: "Example").contains(Strings.goBackToMacOS))
    }

    func testSheetNamesTargetDateAndWayBack() {
        let date = Date(timeIntervalSince1970: 1_767_312_000) // 2026-01-02 UTC
        let text = GoBackSheet.text(target: "Example OS", date: date)
        XCTAssertTrue(text.contains("Example OS"))
        XCTAssertTrue(text.range(of: #"\d{4}-\d{2}-\d{2}"#, options: .regularExpression) != nil)
        XCTAssertTrue(text.contains(Strings.goBackToMacOS))
        XCTAssertTrue(text.contains(Strings.macRecoveryURL.absoluteString))
        XCTAssertTrue(text.contains(GoBackSheet.supportURL.absoluteString))
        for step in Strings.goBackSheetFailSteps { XCTAssertTrue(text.contains(step)) }
    }

    func testSaveReportsSavedCancelledAndFailed() {
        let url = URL(fileURLWithPath: "/tmp/x.txt")
        struct Boom: Error {}
        var written: (String, URL)?
        XCTAssertEqual(GoBackSheet.save(text: "t", pick: { url }, write: { written = ($0, $1) }), .saved)
        XCTAssertEqual(written?.0, "t")
        XCTAssertEqual(written?.1, url)
        XCTAssertEqual(GoBackSheet.save(text: "t", pick: { nil }, write: { _, _ in XCTFail() }), .cancelled)
        XCTAssertEqual(GoBackSheet.save(text: "t", pick: { url }, write: { _, _ in throw Boom() }), .failed)
    }
}
