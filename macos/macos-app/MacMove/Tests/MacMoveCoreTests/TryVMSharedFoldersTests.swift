import Foundation
import XCTest

@testable import MacMoveCore

final class TryVMSharedFoldersTests: XCTestCase {
    private var root: URL!
    private var home: String { root.path + "/Users/ada" }
    private var volume: String { root.path + "/Volumes/Stick" }

    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory
            .appendingPathComponent("tryvm-share-\(UUID().uuidString)")
        for dir in ["Users/ada/Documents/x", "Users/ada/Library/Mail", "Users/ada/LibraryStuff",
                    "Volumes/Stick/photos"] {
            try makeDirectory(root.path + "/" + dir)
        }
    }

    override func tearDownWithError() throws {
        try FileManager.default.removeItem(at: root)
    }

    private func makeDirectory(_ path: String) throws {
        try FileManager.default.createDirectory(atPath: path, withIntermediateDirectories: true)
    }

    private func link(_ path: String, to target: String) throws {
        try FileManager.default.createSymbolicLink(atPath: path, withDestinationPath: target)
    }

    private func check(_ path: String, home: String? = nil) -> TryVMFolderCheck.Refusal? {
        TryVMFolderCheck.refusal(for: path, home: home ?? self.home, volumeRoots: ["/", volume])
    }

    func testRefusesTheProtectedFolders() {
        XCTAssertEqual(check("/"), .filesystemRoot)
        XCTAssertEqual(check("/Users"), .usersFolder)
        XCTAssertEqual(check(home), .homeFolder)
        XCTAssertEqual(check(home + "/"), .homeFolder)
        XCTAssertEqual(check(volume), .volumeRoot)
        XCTAssertEqual(check(home + "/Library"), .library)
        XCTAssertEqual(check(home + "/Library/Mail"), .library)
    }

    func testRefusesAFolderThatContainsAProtectedOne() {
        XCTAssertEqual(check(root.path), .containsProtected)
        XCTAssertEqual(check(root.path + "/Users"), .containsProtected)
        XCTAssertEqual(check(root.path + "/Volumes"), .containsProtected)
    }

    func testRefusesWhatIsNotAnExistingAbsoluteDirectory() throws {
        try Data().write(to: URL(fileURLWithPath: home + "/file"))
        XCTAssertEqual(check("Documents"), .notAbsolute)
        XCTAssertEqual(check(""), .notAbsolute)
        XCTAssertEqual(check(home + "/nothing"), .missing)
        XCTAssertEqual(check(home + "/nothing/../Documents"), .missing)
        XCTAssertEqual(check(home + "/file"), .notADirectory)
        XCTAssertEqual(check(home + "/Documents", home: "ada"), .homeUnknown)
    }

    func testAllowsAnOrdinaryFolder() {
        XCTAssertNil(check(home + "/Documents"))
        XCTAssertNil(check(home + "/Documents/x"))
        XCTAssertNil(check(volume + "/photos"))
        XCTAssertNil(check(home + "/LibraryStuff"), "a shared prefix is not a parent")
    }

    func testResolvesSymbolicLinksAndDotDot() throws {
        try link(home + "/Documents/mail", to: home + "/Library/Mail")
        try link(home + "/Documents/up", to: "..")
        try link(root.path + "/homelink", to: home)
        XCTAssertEqual(check(home + "/Documents/mail"), .library)
        XCTAssertEqual(check(home + "/Documents/up"), .homeFolder)
        XCTAssertEqual(check(home + "/Documents/.."), .homeFolder)
        XCTAssertEqual(check(home + "/Documents/../Library"), .library)
        // `..` after a link leaves the link's target, not the link's parent.
        XCTAssertEqual(check(home + "/Documents/mail/.."), .library)
        // The protected paths are resolved too.
        XCTAssertEqual(check(home, home: root.path + "/homelink"), .homeFolder)
        XCTAssertEqual(check(home + "/Library", home: root.path + "/homelink"), .library)
    }

    func testIgnoresCase() throws {
        // On a case-insensitive volume these are the folders made above.
        try makeDirectory(root.path + "/Users/ADA/library/x")
        XCTAssertEqual(check(root.path + "/Users/ADA"), .homeFolder)
        XCTAssertEqual(check(root.path + "/Users/ADA/library/x"), .library)
    }

    func testTreatsTheDataVolumeSpellingAsTheSamePath() {
        let data = "/System/Volumes/Data"
        XCTAssertEqual(check(data + home), .homeFolder)
        XCTAssertEqual(check(home + "/Library", home: data + home), .library)
        XCTAssertEqual(check(data), .filesystemRoot)
        XCTAssertEqual(check(data + "/Users"), .usersFolder)
        XCTAssertNil(check(data + home + "/Documents"))
    }

    func testShareListIsReadOnlyUnlessWritesAreAllowed() {
        var list = TryVMShareList()
        XCTAssertNil(list.add(home + "/Documents", home: home, volumeRoots: []))
        XCTAssertNil(list.add(volume + "/photos", home: home, volumeRoots: [], writable: true))
        XCTAssertEqual(list.folders.map(\.writable), [false, true])

        XCTAssertTrue(list.setWritable(true, for: home + "/Documents"))
        XCTAssertTrue(list.setWritable(false, for: volume + "/photos"))
        XCTAssertFalse(list.setWritable(true, for: home + "/LibraryStuff"))
        XCTAssertEqual(list.folders.map(\.writable), [true, false])
    }

    func testShareListRefusesAndDoesNotRepeatAFolder() {
        var list = TryVMShareList()
        XCTAssertEqual(list.add(home, home: home, volumeRoots: []), .homeFolder)
        XCTAssertTrue(list.folders.isEmpty)

        XCTAssertNil(list.add(home + "/Documents", home: home, volumeRoots: [], writable: true))
        XCTAssertNil(list.add(home + "/Documents/x/..", home: home, volumeRoots: []))
        XCTAssertEqual(list.folders.count, 1)
        XCTAssertEqual(list.folders.first?.writable, false, "the last choice wins")
    }

    func testRemoveSaysWhenTheVMMustStopFirst() {
        var list = TryVMShareList()
        let documents = home + "/Documents"
        XCTAssertNil(list.add(documents, home: home, volumeRoots: []))

        XCTAssertEqual(list.remove(documents, vmRunning: true, canDetach: false), .vmMustStop)
        XCTAssertEqual(list.folders.count, 1, "it is still shared")
        XCTAssertEqual(list.remove(documents, vmRunning: true, canDetach: true), .removed)
        XCTAssertEqual(list.remove(documents, vmRunning: false, canDetach: false), .notShared)

        XCTAssertNil(list.add(documents, home: home, volumeRoots: []))
        XCTAssertEqual(list.remove(documents, vmRunning: false, canDetach: false), .removed)
        XCTAssertTrue(list.folders.isEmpty)
    }

    func testRemovesAFolderThatIsNoLongerThere() throws {
        var list = TryVMShareList()
        XCTAssertNil(list.add(home + "/Documents/x", home: home, volumeRoots: []))
        let stored = try XCTUnwrap(list.folders.first?.path)
        try FileManager.default.removeItem(atPath: stored)
        try link(stored, to: home + "/LibraryStuff")
        XCTAssertEqual(list.remove(stored, vmRunning: false, canDetach: false), .removed)
    }
}
