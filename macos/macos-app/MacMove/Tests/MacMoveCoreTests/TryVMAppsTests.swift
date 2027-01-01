import Foundation
import XCTest

@testable import MacMoveCore

final class TryVMAppsTests: XCTestCase {
    private let catalog = Data("""
    {"version": 1, "applications": [
      {"flatpak": "org.mozilla.firefox", "match": {"macosBundleId": ["org.mozilla.firefox"]}},
      {"flatpak": "com.google.Chrome", "match": {"macosBundleId": ["com.google.Chrome"]}},
      {"flatpak": "com.google.Chrome", "match": {"macosBundleId": ["com.microsoft.edgemac"]}},
      {"flatpak": "org.chromium.Chromium", "match": {}}
    ]}
    """.utf8)

    private func app(_ bundleId: String, _ name: String) -> InstalledMacApp {
        InstalledMacApp(bundleId: bundleId, name: name, version: nil)
    }

    private func propose(_ apps: [InstalledMacApp],
                         noGuestBuild: Set<String> = []) throws -> TryVMAppProposals {
        try TryVMAppProposals.make(installed: apps, catalog: catalog, noGuestBuild: noGuestBuild)
    }

    func testProposesTheFlatpakOfAMatch() throws {
        let firefox = app("org.mozilla.firefox", "Firefox")
        let result = try propose([firefox])
        XCTAssertEqual(result.proposed, [.init(flatpak: "org.mozilla.firefox", macApps: [firefox])])
        XCTAssertEqual(result.unavailable, [])
        XCTAssertEqual(result.staysOnMac, [])
    }

    func testIgnoresASCIICaseOnly() throws {
        let upper = app("ORG.Mozilla.FireFox", "Firefox")
        XCTAssertEqual(try propose([upper]).proposed.map(\.flatpak), ["org.mozilla.firefox"])
        // U+212A, the Kelvin sign, lowercases to "k" outside ASCII.
        let kelvin = Data("""
        {"version": 1, "applications": [{"flatpak": "a.b", "match": {"macosBundleId": ["k"]}}]}
        """.utf8)
        let result = try TryVMAppProposals.make(installed: [app("\u{212A}", "K")], catalog: kelvin,
                                                noGuestBuild: [])
        XCTAssertEqual(result.proposed, [])
    }

    func testAnAppWithNoMatchStaysOnTheMac() throws {
        let zed = app("com.example.zed", "Zed")
        let art = app("com.example.Art", "Art")
        let result = try propose([zed, art])
        XCTAssertEqual(result.proposed, [])
        XCTAssertEqual(result.staysOnMac, [art, zed])
    }

    func testTwoMacAppsGiveOneProposalInAStableOrder() throws {
        let chrome = app("com.google.Chrome", "Google Chrome")
        let edge = app("com.microsoft.edgemac", "Microsoft Edge")
        let firefox = app("org.mozilla.firefox", "Firefox")
        let result = try propose([firefox, edge, chrome])
        XCTAssertEqual(result.proposed, [
            .init(flatpak: "com.google.Chrome", macApps: [chrome, edge]),
            .init(flatpak: "org.mozilla.firefox", macApps: [firefox]),
        ])
        XCTAssertEqual(result, try propose([chrome, firefox, edge]))
    }

    func testAFlatpakWithNoGuestBuildIsListedApartAndNeverOffered() throws {
        let chrome = app("com.google.Chrome", "Google Chrome")
        let result = try propose([chrome], noGuestBuild: ["com.google.Chrome"])
        XCTAssertEqual(result.proposed, [])
        XCTAssertEqual(result.unavailable, [.init(flatpak: "com.google.Chrome", macApps: [chrome])])
        XCTAssertEqual(result.unavailable.first?.code, .noGuestBuild)
        XCTAssertEqual(result.staysOnMac, [])

        var choice = TryVMAppChoice(result)
        XCTAssertFalse(choice.choose("com.google.Chrome"))
        XCTAssertEqual(choice.flatpaks, [])
    }

    func testNothingIsChosenUntilTheCallerChooses() throws {
        var choice = TryVMAppChoice(try propose([
            app("org.mozilla.firefox", "Firefox"), app("com.google.Chrome", "Google Chrome"),
        ]))
        XCTAssertEqual(choice.flatpaks, [])
        XCTAssertTrue(choice.choose("org.mozilla.firefox"))
        XCTAssertTrue(choice.choose("com.google.Chrome"))
        XCTAssertEqual(choice.flatpaks, ["com.google.Chrome", "org.mozilla.firefox"])
        choice.remove("com.google.Chrome")
        XCTAssertEqual(choice.flatpaks, ["org.mozilla.firefox"])
    }

    func testRefusesAnIDThatWasNotProposed() throws {
        var choice = TryVMAppChoice(try propose([app("org.mozilla.firefox", "Firefox")]))
        XCTAssertFalse(choice.choose("com.google.Chrome"))
        XCTAssertEqual(choice.flatpaks, [])
    }

    func testRefusesAnotherCatalogVersion() {
        // The version decides before the entries, whose shape may differ.
        let next = Data(#"{"version": 2, "applications": {}}"#.utf8)
        XCTAssertThrowsError(try TryVMAppProposals.make(installed: [], catalog: next, noGuestBuild: [])) {
            XCTAssertEqual($0 as? TryVMAppProposals.CatalogError, .unsupportedVersion(2))
        }
    }

    func testReadsTheInstalledAppsOfTheFolders() throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("tryvm-apps-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: root) }
        let contents = root.appendingPathComponent("Firefox.app/Contents")
        try FileManager.default.createDirectory(at: contents, withIntermediateDirectories: true)
        try PropertyListSerialization.data(
            fromPropertyList: ["CFBundleIdentifier": "org.mozilla.firefox"], format: .xml, options: 0
        ).write(to: contents.appendingPathComponent("Info.plist"))

        let result = try TryVMAppProposals.make(applicationFolders: [root], catalog: catalog,
                                                noGuestBuild: [])
        XCTAssertEqual(result.proposed, [
            .init(flatpak: "org.mozilla.firefox", macApps: [app("org.mozilla.firefox", "Firefox")]),
        ])
    }

    func testDecodesTheCatalogOfTheRepository() throws {
        var root = URL(fileURLWithPath: #filePath)
        // Tests/MacMoveCoreTests/<file> in macos/macos-app/MacMove.
        for _ in 0..<6 { root.deleteLastPathComponent() }
        let data = try Data(contentsOf: root.appendingPathComponent("bootc-migrate/catalog/apps.json"))
        let result = try TryVMAppProposals.make(
            installed: [app("org.mozilla.firefox", "Firefox")], catalog: data, noGuestBuild: [])
        XCTAssertEqual(result.proposed.map(\.flatpak), ["org.mozilla.firefox"])
    }
}
