import Foundation
import MediaWriterCore
import XCTest
@testable import Bootsahi

/// Managed preferences (docs/managed-preferences.md): only forced keys count,
/// the allow-list narrows the install catalog, and the mode chooser and links
/// obey DisableMigrate and DisableWriteMedia.
@MainActor
final class ManagedPolicyTests: XCTestCase {
    /// A preference domain: `forced` holds the profile's keys, `user` the
    /// values a user wrote with `defaults write`.
    private struct Source: ManagedPreferenceSource {
        var forced: [String: Any] = [:]
        var user: [String: Any] = [:]

        func objectIsForced(forKey key: String) -> Bool { forced[key] != nil }
        func object(forKey key: String) -> Any? { forced[key] ?? user[key] }
    }

    private let identity = "https://github.com/tuna-os/tunaOS/.github/workflows/reusable-build-image.yml@refs/heads/main"
    private let issuer = "https://token.actions.githubusercontent.com"
    private let link = URL(string: "tunaos-media-writer://build?target=yellowfin%3Akde%3Alinux%2Famd64")!

    private var repoRoot: URL {
        var url = URL(fileURLWithPath: #filePath)
        for _ in 0..<5 { url.deleteLastPathComponent() }
        return url
    }

    private func entry(_ id: String?, imgref: String) -> CatalogEntry {
        CatalogEntry(variant: "bonito", desktop: "gnome", stream: "stable",
                     imgref: imgref, description: "fixture",
                     cosignIdentity: identity, cosignIssuer: issuer, verified: true,
                     catalogId: id)
    }

    private var bonito: CatalogEntry { entry("bonito-gnome", imgref: "ghcr.io/tuna-os/bonito:gnome-asahi") }
    private var grouper: CatalogEntry { entry("grouper-gnome", imgref: "ghcr.io/tuna-os/grouper:gnome-asahi") }

    private func makeWriter() throws -> FlowController {
        FlowController(client: Fixture.client(), writeMode: .eventsFile,
                       stagingDirectory: try Fixture.temporaryDirectory())
    }

    // MARK: Reading the policy

    func testNothingForcedIsNoPolicy() {
        let policy = ManagedPolicy.read(from: Source())
        XCTAssertEqual(policy, ManagedPolicy())
        XCTAssertFalse(policy.isManaged)
    }

    func testAValueTheUserWroteIsNotPolicy() {
        let user: [String: Any] = ["DisableMigrate": true, "DisableWriteMedia": true,
                                   "AllowedImages": ["bonito-gnome"], "DefaultImage": "bonito-gnome"]
        XCTAssertEqual(ManagedPolicy.read(from: Source(user: user)), ManagedPolicy())
    }

    /// The real UserDefaults: a plain `set` is never forced.
    func testUnforcedUserDefaultsAreIgnored() throws {
        let suite = "ManagedPolicyTests.\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set(true, forKey: ManagedPolicy.Key.disableMigrate)
        defaults.set(["bonito-gnome"], forKey: ManagedPolicy.Key.allowedImages)
        XCTAssertEqual(ManagedPolicy.read(from: defaults), ManagedPolicy())
    }

    func testForcedKeysAreRead() {
        let policy = ManagedPolicy.read(from: Source(forced: [
            "DisableMigrate": true,
            "DisableWriteMedia": NSNumber(value: 1), // as a plist <integer>/<true/> arrives
            "AllowedImages": [" bonito-gnome ", "", "ghcr.io/tuna-os/grouper:gnome-asahi"],
            "DefaultImage": " bonito-gnome\n",
        ]))
        XCTAssertTrue(policy.disableMigrate)
        XCTAssertTrue(policy.disableWriteMedia)
        XCTAssertEqual(policy.allowedImages, ["bonito-gnome", "ghcr.io/tuna-os/grouper:gnome-asahi"])
        XCTAssertEqual(policy.defaultImage, "bonito-gnome")
        XCTAssertTrue(policy.isManaged)
        XCTAssertTrue(policy.turnsOffApp)
    }

    func testAForcedKeyOfTheWrongTypeHasNoEffectButStillMarksTheAppManaged() {
        let policy = ManagedPolicy.read(from: Source(forced: [
            "DisableMigrate": "yes", "AllowedImages": "bonito-gnome", "DefaultImage": ["x"],
        ]))
        XCTAssertFalse(policy.disableMigrate)
        XCTAssertEqual(policy.allowedImages, [])
        XCTAssertNil(policy.defaultImage)
        XCTAssertTrue(policy.isManaged)
    }

    func testAForcedFalseStillMarksTheAppManaged() {
        let policy = ManagedPolicy.read(from: Source(forced: ["DisableMigrate": false]))
        XCTAssertFalse(policy.disableMigrate)
        XCTAssertTrue(policy.isManaged)
    }

    // MARK: AllowedImages and DefaultImage

    func testAnEmptyAllowListAllowsEverything() {
        XCTAssertTrue(ManagedPolicy().allows(bonito))
        XCTAssertTrue(ManagedPolicy().allows(entry(nil, imgref: "ghcr.io/x/y:z")))
    }

    func testTheAllowListMatchesAnIdOrAnExactReference() {
        let byId = ManagedPolicy(allowedImages: ["bonito-gnome"])
        XCTAssertTrue(byId.allows(bonito))
        XCTAssertFalse(byId.allows(grouper))
        let byRef = ManagedPolicy(allowedImages: ["ghcr.io/tuna-os/grouper:gnome-asahi"])
        XCTAssertTrue(byRef.allows(grouper))
        XCTAssertFalse(byRef.allows(bonito))
        XCTAssertFalse(byRef.allows(entry(nil, imgref: "ghcr.io/tuna-os/grouper:gnome")),
                       "a reference must match exactly")
        XCTAssertFalse(byId.allows(entry(nil, imgref: "ghcr.io/tuna-os/bonito:gnome-asahi-x")))
    }

    func testDefaultImagePreselectsOnlyAnAllowedEntry() {
        XCTAssertEqual(ManagedPolicy(defaultImage: "grouper-gnome").preselection(in: [bonito, grouper]), grouper)
        XCTAssertNil(ManagedPolicy(allowedImages: ["bonito-gnome"], defaultImage: "grouper-gnome")
            .preselection(in: [bonito, grouper]))
        XCTAssertNil(ManagedPolicy(defaultImage: "marlin-gnome").preselection(in: [bonito, grouper]))
        XCTAssertNil(ManagedPolicy().preselection(in: [bonito, grouper]))
    }

    func testEveryBundledCatalogEntryHasAnId() throws {
        let url = repoRoot.appendingPathComponent("macos-app/Bootsahi/Sources/Bootsahi/Resources/catalog.json")
        let catalog = try JSONDecoder().decode(Bootsahi.Catalog.self, from: Data(contentsOf: url))
        XCTAssertFalse(catalog.entries.isEmpty)
        for e in catalog.entries {
            XCTAssertNotNil(e.catalogId, "\(e.imgref) has no id; AllowedImages and DefaultImage name images by it")
        }
    }

    // MARK: The install flow obeys the allow-list

    func testTheInstallFlowOffersOnlyAllowedEntries() {
        let flow = InstallFlowViewModel.fixture(
            step: .catalog, catalog: Bootsahi.Catalog(generatedAt: "t", entries: [bonito, grouper]),
            policy: ManagedPolicy(allowedImages: ["grouper-gnome"]))
        XCTAssertEqual(flow.offeredEntries, [grouper])
        flow.apply(.selectCatalogEntry(imgref: bonito.imgref))
        XCTAssertNil(flow.selectedEntry, "drive mode must not reach an entry the policy hides")
    }

    func testAdvanceToOptionsRefusesAnImageThePolicyDoesNotAllow() {
        let flow = InstallFlowViewModel.fixture(
            step: .catalog, selectedEntry: bonito,
            policy: ManagedPolicy(allowedImages: ["grouper-gnome"]))
        flow.advanceToOptions()
        XCTAssertEqual(flow.step, .catalog)
        XCTAssertEqual(flow.config.targetImgref, "")
    }

    func testLoadingTheCatalogPreselectsTheDefaultImage() throws {
        let url = try Fixture.temporaryDirectory().appendingPathComponent("catalog.json")
        try JSONEncoder().encode(Bootsahi.Catalog(generatedAt: "t", entries: [bonito, grouper])).write(to: url)
        let flow = InstallFlowViewModel(policy: ManagedPolicy(defaultImage: "grouper-gnome"))
        flow.loadCatalog(from: url)
        XCTAssertEqual(flow.selectedEntry, grouper)

        let plain = InstallFlowViewModel()
        plain.loadCatalog(from: url)
        XCTAssertNil(plain.selectedEntry, "no policy: nothing is preselected")
        XCTAssertEqual(flow.offeredEntries.first?.catalogId, "grouper-gnome", "the default is the first row")
        XCTAssertEqual(flow.offeredEntries.count, 2)
    }

    // MARK: The mode chooser

    func testDisableMigrateTurnsOffTheInstallAndItsTextWinsOverTheHardwareGate() {
        let app = AppModeModel(screen: .chooser, policy: ManagedPolicy(disableMigrate: true),
                               macProfile: MoveWelcomeTests.generations[2].profile)
        let listed = HardwareGate.Status.supported(SupportedModel(
            model: "MacBookAir10,1", name: "MacBook Air (M1, 2020)",
            product: "J313AP", soc: "T8103", caution: "Read this."))
        XCTAssertEqual(app.installChoice(hardware: listed), .turnedOff)
        XCTAssertEqual(app.installChoice(hardware: .unsupported(model: "Mac15,3", reason: "not listed")), .turnedOff)
        XCTAssertFalse(app.chooseInstall(gate: listed, acknowledged: true))
        XCTAssertEqual(app.screen, .chooser)
        XCTAssertEqual(app.writeChoice, .available)
        app.chooseWrite()
        XCTAssertEqual(app.screen, .write)
    }

    func testWithoutPolicyTheHardwareGateDecides() {
        let app = AppModeModel(screen: .chooser)
        XCTAssertEqual(app.installChoice(hardware: .unsupported(model: "Mac15,3", reason: "not listed")),
                       .unsupportedHardware)
        XCTAssertEqual(app.writeChoice, .available)
    }

    func testDisableWriteMediaTurnsOffTheWriterAndRefusesLinks() throws {
        let writer = try makeWriter()
        let app = AppModeModel(screen: .chooser, policy: ManagedPolicy(disableWriteMedia: true))
        XCTAssertEqual(app.writeChoice, .turnedOff)
        app.chooseWrite()
        XCTAssertEqual(app.screen, .chooser)

        app.open(link: link, writer: writer, install: InstallFlowViewModel(), installStep: .welcome)
        XCTAssertEqual(app.screen, .chooser)
        XCTAssertEqual(app.linkRefusal, ManagedPolicy.turnedOffText)
        XCTAssertNil(writer.state.pendingLink)

        app.linkRefusal = nil
        app.open(targetArgument: "yellowfin:kde:linux/amd64", writer: writer, install: InstallFlowViewModel(), installStep: .welcome)
        XCTAssertEqual(app.linkRefusal, ManagedPolicy.turnedOffText)
        XCTAssertNil(writer.state.pendingLink)
    }

    func testBothTurnedOffShowsOnlyTheTurnedOffScreen() throws {
        let writer = try makeWriter()
        let policy = ManagedPolicy(disableMigrate: true, disableWriteMedia: true)
        for start: AppModeModel.Screen in [.chooser, .installCheck, .install, .write] {
            let app = AppModeModel(screen: start, policy: policy)
            XCTAssertEqual(app.screen, .turnedOff, "\(start)")
            app.openInstallCheck()
            app.open(link: link, writer: writer, install: InstallFlowViewModel(), installStep: .welcome)
            XCTAssertEqual(app.screen, .turnedOff, "\(start)")
            XCTAssertEqual(app.linkRefusal, ManagedPolicy.turnedOffText)
        }
    }

    func testAStartScreenThePolicyTurnsOffFallsBackToTheChooser() {
        XCTAssertEqual(AppModeModel(screen: .install, policy: ManagedPolicy(disableMigrate: true)).screen, .chooser)
        XCTAssertEqual(AppModeModel(screen: .write, policy: ManagedPolicy(disableWriteMedia: true)).screen, .chooser)
        XCTAssertEqual(AppModeModel(screen: .install, policy: ManagedPolicy(disableWriteMedia: true)).screen, .install)
    }
}
