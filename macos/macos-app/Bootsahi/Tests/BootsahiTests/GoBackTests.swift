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
}
