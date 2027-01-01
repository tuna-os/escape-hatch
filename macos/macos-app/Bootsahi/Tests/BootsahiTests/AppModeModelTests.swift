import Foundation
import MacMoveCore
import MediaWriterCore
import XCTest
@testable import Bootsahi

/// The mode chooser's gate and where tunaos-media-writer:// links go.
///
/// The writer behind these is real (MediaWriterCore's FlowController on the
/// fake helper); nothing here waits for it, because a link only selects a
/// target and never starts a job.
@MainActor
final class AppModeModelTests: XCTestCase {
    private let link = URL(string: "tunaos-media-writer://build?target=yellowfin%3Akde%3Alinux%2Famd64")!

    private func makeWriter() throws -> FlowController {
        FlowController(
            client: Fixture.client(),
            writeMode: .eventsFile,
            stagingDirectory: try Fixture.temporaryDirectory())
    }

    private let listed = SupportedModel(
        model: "MacBookAir10,1", name: "MacBook Air (M1, 2020)",
        product: "J313AP", soc: "T8103", caution: "Read this.")

    /// An app whose check of this Mac is done, on an M1.
    private func checkedApp(_ screen: AppModeModel.Screen = .installCheck) -> AppModeModel {
        AppModeModel(screen: screen, macProfile: MoveWelcomeTests.generations[2].profile)
    }

    // MARK: The page says what the app can do

    func testAnAppThatCannotInstallShowsNoRouteBesideMacOS() throws {
        let m1 = MoveWelcomeTests.generations[2].profile
        let cases = [(AppModeModel(hasInstallBackend: false, macProfile: m1),
                      MacCompatibility.Reason.appCannotInstall),
                     (AppModeModel(policy: ManagedPolicy(disableMigrate: true), macProfile: m1),
                      MacCompatibility.Reason.installTurnedOff)]
        for (app, reason) in cases {
            let check = try XCTUnwrap(app.compatibility(hardware: .supported(listed)))
            XCTAssertEqual(check.beside.verdict, .noGo)
            XCTAssertEqual(check.beside.reasons, [reason])
            XCTAssertEqual(check.beside.steps, [])
            XCTAssertFalse(check.alternatives.isEmpty)
        }
    }

    func testWithWritingOffThePageOffersNoStick() throws {
        let app = AppModeModel(policy: ManagedPolicy(disableWriteMedia: true), hasInstallBackend: false,
                               macProfile: MoveWelcomeTests.generations[0].profile)
        let check = try XCTUnwrap(app.compatibility(hardware: .unsupported(model: "x", reason: "x")))
        XCTAssertEqual(check.usb.verdict, .noGo)
        XCTAssertEqual(check.alternatives, [.keepMacOS])
        app.open(link: migrateLink, writer: try makeWriter(), install: try makeInstall(), installStep: .welcome)
        XCTAssertNotNil(app.linkRefusal)
        XCTAssertNotEqual(app.linkRefusal, AppModeModel.missingBackendText, "it offers a USB installer")
    }

    // MARK: The install choice keeps the hardware gate

    func testAnUnlistedMacCannotEnterTheInstall() {
        let app = checkedApp()
        let refused = HardwareGate.Status.unsupported(model: "Mac15,3", reason: "not listed")
        XCTAssertFalse(app.chooseInstall(gate: refused, acknowledged: true))
        XCTAssertEqual(app.screen, .installCheck)
        // …and can still write a USB installer.
        app.chooseWrite()
        XCTAssertEqual(app.screen, .write)
    }

    func testAListedMacNeedsTheCautionAcknowledged() {
        let app = checkedApp()
        XCTAssertFalse(app.chooseInstall(gate: .supported(listed), acknowledged: false))
        XCTAssertEqual(app.screen, .installCheck)
        XCTAssertTrue(app.chooseInstall(gate: .supported(listed), acknowledged: true))
        XCTAssertEqual(app.screen, .install)
    }

    func testTheAppOpensOnTheStartPageAndTheFirstRowOpensTheCheck() {
        let app = checkedApp(.chooser)
        XCTAssertEqual(app.screen, .chooser)
        XCTAssertFalse(app.chooseInstall(gate: .supported(listed), acknowledged: true),
                       "the start page does not skip the check")
        app.openInstallCheck()
        XCTAssertEqual(app.screen, .installCheck)
        app.backToStart()
        XCTAssertEqual(app.screen, .chooser)
    }

    func testThePolicyKeepsTheCheckClosed() {
        let app = AppModeModel(policy: ManagedPolicy(disableMigrate: true))
        app.openInstallCheck()
        XCTAssertEqual(app.screen, .chooser)
        XCTAssertEqual(AppModeModel(screen: .installCheck, policy: ManagedPolicy(disableMigrate: true)).screen, .chooser)
    }

    // MARK: Back

    /// Back from a system returns to the same search and place in the list;
    /// only leaving the USB writer forgets them.
    func testLeavingTheWriterForgetsThePlaceInTheList() throws {
        let app = AppModeModel()
        app.chooseWrite()
        app.listPlace = .init(search: "niri", desktop: "", opened: "tuna-os/bonito-niri")
        app.leaveWrite(writer: try makeWriter())
        XCTAssertEqual(app.screen, .chooser)
        XCTAssertEqual(app.listPlace, .init())
    }

    func testBackFromTheCatalogReturnsToTheCheckAndTheInstallCanReopen() {
        let app = checkedApp()
        let flow = InstallFlowViewModel()
        XCTAssertTrue(app.chooseInstall(gate: .supported(listed), acknowledged: true))
        flow.advanceToCatalog()
        app.leaveInstall(flow: flow)
        XCTAssertEqual(app.screen, .installCheck)
        XCTAssertTrue(app.chooseInstall(gate: .supported(listed), acknowledged: true))
        flow.advanceToCatalog()
        XCTAssertEqual(flow.step, .catalog)
    }

    /// Back exists only before the backend runs.
    func testBackNeverLeavesALaterInstallStep() {
        for step: InstallFlowViewModel.Step in [.options, .diskSlider, .installing, .recoveryWalkthrough, .done, .failed("x")] {
            let app = AppModeModel(screen: .install)
            let flow = InstallFlowViewModel.fixture(step: step)
            app.leaveInstall(flow: flow)
            XCTAssertEqual(app.screen, .install, "\(step)")
            XCTAssertEqual(flow.step, step)
        }
        for step: InstallFlowViewModel.Step in [.installing, .recoveryWalkthrough, .done, .failed("x")] {
            let flow = InstallFlowViewModel.fixture(step: step)
            flow.backToOptions()
            flow.backToCatalog()
            XCTAssertEqual(flow.step, step)
        }
        let flow = InstallFlowViewModel.fixture(step: .diskSlider)
        flow.backToOptions()
        XCTAssertEqual(flow.step, .options)
        flow.backToCatalog()
        XCTAssertEqual(flow.step, .catalog)
    }

    // MARK: Links

    func testALinkOpensTheWriterOnItsTargetWithoutStartingAJob() throws {
        let writer = try makeWriter()
        let app = AppModeModel()
        app.open(link: link, writer: writer, install: InstallFlowViewModel(), installStep: .welcome)
        XCTAssertEqual(app.screen, .write)
        XCTAssertNil(app.linkRefusal)
        // The catalog is not loaded yet: the link waits for it, on step 1.
        XCTAssertEqual(writer.state.pendingLink, LaunchLink.Link(target: "yellowfin:kde:linux/amd64"))
        XCTAssertEqual(writer.state.step, .choose)
        XCTAssertNil(writer.state.job)
    }

    func testAMalformedLinkChangesNothing() throws {
        let writer = try makeWriter()
        let app = AppModeModel(screen: .chooser)
        app.open(link: URL(string: "tunaos-media-writer://build?target=not-a-target")!,
                 writer: writer, install: InstallFlowViewModel(), installStep: .welcome)
        XCTAssertEqual(app.screen, .chooser)
        XCTAssertEqual(app.linkRefusal, Strings.linkInvalid)
        XCTAssertNil(writer.state.pendingLink)
    }

    /// A link must never pull the window away from an install that is
    /// repartitioning the disk or waiting for the recoveryOS step.
    func testALinkNeverInterruptsABusyInstall() throws {
        for step: InstallFlowViewModel.Step in [.diskSlider, .installing, .recoveryWalkthrough] {
            let writer = try makeWriter()
            let app = AppModeModel(screen: .install)
            app.open(link: link, writer: writer, install: InstallFlowViewModel(), installStep: step)
            XCTAssertEqual(app.screen, .install, "\(step)")
            XCTAssertEqual(app.linkRefusal, Strings.linkBusyInstall, "\(step)")
            XCTAssertNil(writer.state.pendingLink, "\(step)")
        }
    }

    func testALinkMayLeaveAnInstallThatHasNotStarted() throws {
        for step: InstallFlowViewModel.Step in [.catalog, .options, .done, .failed("x")] {
            let writer = try makeWriter()
            let app = AppModeModel(screen: .install)
            app.open(link: link, writer: writer, install: InstallFlowViewModel(), installStep: step)
            XCTAssertEqual(app.screen, .write, "\(step)")
            XCTAssertNil(app.linkRefusal, "\(step)")
        }
    }

    func testBootablesLinkRoutesToTheWriterAndIsRefusedDuringAJob() throws {
        let bootables = URL(string: "tunaos-media-writer://build?bootables=ublue-os%2Fbazzite")!
        var running = FlowState()
        running.step = .progress
        let writer = FlowController(
            client: Fixture.client(), writeMode: .eventsFile,
            stagingDirectory: try Fixture.temporaryDirectory(), state: running)
        let app = AppModeModel(screen: .chooser)
        app.open(link: bootables, writer: writer, install: InstallFlowViewModel(), installStep: .welcome)
        XCTAssertEqual(app.screen, .write)
        XCTAssertEqual(writer.state.linkError, Strings.linkBusy)
        XCTAssertEqual(writer.state.step, .progress)
    }

    func testDisableWriteMediaRefusesBootablesLinksAndMalformedOnesAreInvalid() throws {
        let writer = try makeWriter()
        let off = AppModeModel(screen: .chooser, policy: ManagedPolicy(disableWriteMedia: true))
        off.open(link: URL(string: "tunaos-media-writer://build?bootables=ublue-os%2Fbazzite")!,
                 writer: writer, install: InstallFlowViewModel(), installStep: .welcome)
        XCTAssertEqual(off.screen, .chooser)
        XCTAssertEqual(off.linkRefusal, ManagedPolicy.turnedOffText)

        let app = AppModeModel(screen: .chooser)
        app.open(link: URL(string: "tunaos-media-writer://build?bootables=a%2Fb&target=x%3Ay%3Alinux%2Famd64")!,
                 writer: writer, install: InstallFlowViewModel(), installStep: .welcome)
        XCTAssertEqual(app.screen, .chooser)
        XCTAssertEqual(app.linkRefusal, Strings.linkInvalid)
    }

    func testAllowedImagesRefusesBootablesLinksButAnEmptyListRoutes() throws {
        let bootables = URL(string: "tunaos-media-writer://build?bootables=ublue-os%2Fbazzite")!
        let writer = try makeWriter()
        let app = AppModeModel(screen: .chooser, policy: ManagedPolicy(allowedImages: ["yellowfin:kde:linux/amd64"]))
        app.open(link: bootables, writer: writer, install: InstallFlowViewModel(), installStep: .welcome)
        XCTAssertEqual(app.screen, .chooser)
        XCTAssertEqual(app.linkRefusal, ManagedPolicy.bootablesRefused)
        XCTAssertEqual(app.linkRefusal,
                       "This link cannot be opened. This app offers only the systems that your organization or the app's publisher chose.")
        XCTAssertEqual(writer.state.step, .choose)

        app.linkRefusal = nil
        app.open(link: URL(string: "tunaos-media-writer://build?system=vanilla-os")!,
                 writer: writer, install: InstallFlowViewModel(), installStep: .welcome)
        XCTAssertEqual(app.screen, .chooser)
        XCTAssertEqual(app.linkRefusal, ManagedPolicy.bootablesRefused)

        let open = AppModeModel(screen: .chooser, policy: ManagedPolicy(allowedImages: []))
        open.open(link: bootables, writer: try makeWriter(), install: InstallFlowViewModel(), installStep: .welcome)
        XCTAssertEqual(open.screen, .write)
        XCTAssertNil(open.linkRefusal)
    }

    func testTargetArgumentIsCheckedLikeALink() throws {
        let writer = try makeWriter()
        let app = AppModeModel()
        app.open(targetArgument: "", writer: writer, install: InstallFlowViewModel(), installStep: .welcome)
        XCTAssertEqual(app.screen, .chooser)
        XCTAssertEqual(app.linkRefusal, Strings.linkInvalid)
        app.linkRefusal = nil
        app.open(targetArgument: "yellowfin:kde:linux/amd64", writer: writer, install: InstallFlowViewModel(), installStep: .welcome)
        XCTAssertEqual(app.screen, .write)
        XCTAssertEqual(writer.state.pendingLink, LaunchLink.Link(target: "yellowfin:kde:linux/amd64"))
    }

    func testLaunchOptionsParseTarget() {
        let options = LaunchOptions.parse(["Bootsahi", "-NSDocumentRevisionsDebugMode", "YES",
                                           "--target", "yellowfin:kde:linux/amd64"])
        XCTAssertEqual(options.target, "yellowfin:kde:linux/amd64")
        XCTAssertNil(options.fakeHelper)
        XCTAssertEqual(LaunchOptions.parse(["Bootsahi", "--target"]).target, "",
                       "a --target without a value is refused, not ignored")
    }

    // MARK: Migrate links

    private let migrateLink = URL(string: "tunaos-media-writer://migrate?image=bonito-gnome")!

    private let identity = "https://github.com/tuna-os/tunaOS/.github/workflows/reusable-build-image.yml@refs/heads/main"
    private let issuer = "https://token.actions.githubusercontent.com"

    private func installEntry(id: String, imgref: String) -> CatalogEntry {
        CatalogEntry(variant: "bonito", desktop: "gnome", stream: "stable",
                     imgref: imgref, description: "fixture",
                     cosignIdentity: identity, cosignIssuer: issuer, verified: true,
                     catalogId: id)
    }

    /// An install flow whose catalog is loaded, so a migrate link resolves
    /// at once instead of waiting for it.
    private func makeInstall() throws -> InstallFlowViewModel {
        let flow = InstallFlowViewModel()
        let url = try Fixture.temporaryDirectory().appendingPathComponent("catalog.json")
        try JSONEncoder().encode(Catalog(generatedAt: "t", entries: [
            installEntry(id: "bonito-gnome", imgref: "ghcr.io/tuna-os/bonito:gnome-asahi"),
            installEntry(id: "grouper-gnome", imgref: "ghcr.io/tuna-os/grouper:gnome-asahi"),
        ])).write(to: url)
        flow.loadCatalog(from: url)
        return flow
    }

    func testAMigrateLinkOpensTheInstallOnItsSystem() throws {
        let writer = try makeWriter()
        let install = try makeInstall()
        let app = checkedApp(.chooser)
        app.open(link: migrateLink, writer: writer, install: install, installStep: .welcome)
        XCTAssertEqual(app.screen, .installCheck, "the hardware gate is on the check page")
        XCTAssertNil(app.linkRefusal)
        XCTAssertFalse(app.chooseInstall(gate: .supported(listed), acknowledged: false),
                       "a link does not skip the caution")
        XCTAssertTrue(app.chooseInstall(gate: .supported(listed), acknowledged: true))
        XCTAssertEqual(app.screen, .install)
        install.advanceToCatalog()
        XCTAssertEqual(install.step, .catalog)
        XCTAssertEqual(install.selectedEntry?.catalogId, "bonito-gnome")
        XCTAssertEqual(install.linkedEntry?.catalogId, "bonito-gnome")
        XCTAssertNil(writer.state.pendingLink, "a migrate link never reaches the writer")
    }

    func testAMigrateLinkOnARefusedMacStaysOnTheCheck() throws {
        let install = try makeInstall()
        let app = checkedApp(.chooser)
        app.open(link: migrateLink, writer: try makeWriter(), install: install, installStep: .welcome)
        let refused = HardwareGate.Status.unsupported(model: "Mac15,3", reason: "not listed")
        XCTAssertFalse(app.chooseInstall(gate: refused, acknowledged: true))
        XCTAssertEqual(app.screen, .installCheck)
        app.chooseWrite()
    }

    func testAMigrateLinkKeepsAnOpenInstallOnScreen() throws {
        let install = try makeInstall()
        let app = AppModeModel(screen: .install)
        app.open(link: migrateLink, writer: try makeWriter(), install: install, installStep: .catalog)
        XCTAssertEqual(app.screen, .install)
        XCTAssertEqual(install.selectedEntry?.catalogId, "bonito-gnome")
    }

    // MARK: A copy of the app with no installer backend

    func testWithNoBackendTheInstallIsRefusedBeforeTheForm() throws {
        let app = AppModeModel(screen: .installCheck, hasInstallBackend: false,
                               macProfile: MoveWelcomeTests.generations[2].profile)
        XCTAssertEqual(app.installChoice(hardware: .supported(listed)), .missingBackend)
        XCTAssertFalse(app.chooseInstall(gate: .supported(listed), acknowledged: true))
        XCTAssertEqual(app.screen, .installCheck)

        let install = try makeInstall()
        app.open(link: migrateLink, writer: try makeWriter(), install: install, installStep: .welcome)
        XCTAssertEqual(app.screen, .installCheck)
        XCTAssertEqual(app.linkRefusal, AppModeModel.missingBackendText)
        XCTAssertNil(install.selectedEntry)

        app.chooseWrite()
        XCTAssertEqual(app.screen, .write, "the writer needs no installer backend")
    }

    func testThePolicyTextWinsOverAMissingBackend() {
        let app = AppModeModel(screen: .chooser, policy: ManagedPolicy(disableMigrate: true),
                               hasInstallBackend: false)
        XCTAssertEqual(app.installChoice(hardware: .supported(listed)), .turnedOff)
    }

    func testAMigrateLinkWaitsForTheCatalog() throws {
        let writer = try makeWriter()
        let install = InstallFlowViewModel()
        let app = AppModeModel()
        app.open(link: migrateLink, writer: writer, install: install, installStep: .welcome)
        XCTAssertEqual(app.screen, .installCheck)
        XCTAssertNil(app.linkRefusal)
        XCTAssertNil(install.selectedEntry, "nothing to match before the catalog loads")
        let url = try Fixture.temporaryDirectory().appendingPathComponent("catalog.json")
        try JSONEncoder().encode(Catalog(generatedAt: "t", entries: [
            installEntry(id: "bonito-gnome", imgref: "ghcr.io/tuna-os/bonito:gnome-asahi"),
        ])).write(to: url)
        install.loadCatalog(from: url)
        XCTAssertEqual(install.selectedEntry?.catalogId, "bonito-gnome")
    }

    func testAMigrateLinkToAnUnknownSystemShowsANotice() throws {
        let writer = try makeWriter()
        let install = try makeInstall()
        let app = AppModeModel()
        app.open(link: URL(string: "tunaos-media-writer://migrate?image=ohio")!,
                 writer: writer, install: install, installStep: .welcome)
        XCTAssertEqual(app.screen, .installCheck)
        XCTAssertEqual(install.linkNotice, Strings.linkUnknownTarget)
    }

    func testAMalformedMigrateLinkChangesNothing() throws {
        let writer = try makeWriter()
        let install = try makeInstall()
        let app = AppModeModel(screen: .chooser)
        app.open(link: URL(string: "tunaos-media-writer://migrate?image=Ohio")!,
                 writer: writer, install: install, installStep: .welcome)
        XCTAssertEqual(app.screen, .chooser)
        XCTAssertEqual(app.linkRefusal, Strings.linkInvalid)
        XCTAssertNil(install.selectedEntry)
    }

    /// A migrate link must never pull the window away from an install that
    /// is repartitioning the disk or waiting for the recoveryOS step.
    func testAMigrateLinkNeverInterruptsABusyInstall() throws {
        for step: InstallFlowViewModel.Step in [.diskSlider, .installing, .recoveryWalkthrough] {
            let writer = try makeWriter()
            let install = try makeInstall()
            let app = AppModeModel(screen: .install)
            app.open(link: migrateLink, writer: writer, install: install, installStep: step)
            XCTAssertEqual(app.screen, .install, "\(step)")
            XCTAssertEqual(app.linkRefusal, Strings.linkBusyInstall, "\(step)")
            XCTAssertNil(install.selectedEntry, "\(step)")
        }
    }

    func testDisableMigrateRefusesMigrateLinksButNotBuildLinks() throws {
        let writer = try makeWriter()
        let install = try makeInstall()
        let app = AppModeModel(screen: .chooser, policy: ManagedPolicy(disableMigrate: true))
        app.open(link: migrateLink, writer: writer, install: install, installStep: .welcome)
        XCTAssertEqual(app.screen, .chooser)
        XCTAssertEqual(app.linkRefusal, ManagedPolicy.turnedOffText)
        XCTAssertNil(install.selectedEntry)

        app.linkRefusal = nil
        app.open(link: link, writer: writer, install: install, installStep: .welcome)
        XCTAssertEqual(app.screen, .write, "DisableMigrate leaves the writer alone")
        XCTAssertNil(app.linkRefusal)
    }

    func testDisableWriteMediaRefusesBuildLinksButNotMigrateLinks() throws {
        let writer = try makeWriter()
        let install = try makeInstall()
        let app = AppModeModel(screen: .chooser, policy: ManagedPolicy(disableWriteMedia: true))
        app.open(link: link, writer: writer, install: install, installStep: .welcome)
        XCTAssertEqual(app.screen, .chooser)
        XCTAssertEqual(app.linkRefusal, ManagedPolicy.turnedOffText)

        app.linkRefusal = nil
        app.open(link: migrateLink, writer: writer, install: install, installStep: .welcome)
        XCTAssertEqual(app.screen, .installCheck)
        XCTAssertNil(app.linkRefusal)
        XCTAssertEqual(install.selectedEntry?.catalogId, "bonito-gnome")
    }

    func testMigrateArgumentIsCheckedLikeALink() throws {
        let writer = try makeWriter()
        let install = try makeInstall()
        let app = AppModeModel()
        app.open(migrateArgument: "", install: install, installStep: .welcome)
        XCTAssertEqual(app.screen, .chooser)
        XCTAssertEqual(app.linkRefusal, Strings.linkInvalid)
        app.linkRefusal = nil
        app.open(migrateArgument: "bonito-gnome", install: install, installStep: .welcome)
        XCTAssertEqual(app.screen, .installCheck)
        XCTAssertEqual(install.selectedEntry?.catalogId, "bonito-gnome")
        XCTAssertNil(writer.state.pendingLink)
    }

    func testLaunchOptionsParseMigrate() {
        let options = LaunchOptions.parse(["Bootsahi", "--migrate", "ohio"])
        XCTAssertEqual(options.migrate, "ohio")
        XCTAssertNil(options.target)
        XCTAssertEqual(LaunchOptions.parse(["Bootsahi", "--migrate"]).migrate, "",
                       "a --migrate without a value is refused, not ignored")
    }
}
