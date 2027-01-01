// SPDX-License-Identifier: Apache-2.0
// Copyright TunaOS contributors.
//
// Copied from tuna-os/iso-builder desktop/macos/Tests/MediaWriterCoreTests/FlowControllerTests.swift
// (b7774cf) under the Apache License, Version 2.0 (see LICENSE-APACHE-2.0 at
// the root of this Swift package). Modified in Bootsahi: success needs `done`, exit 130, cells.
// Distributed as part of Bootsahi (Escape Hatch for macOS, GPL-3.0).

import Foundation
@testable import MediaWriterCore
import XCTest

/// The whole flow against the fake helper: real processes, real JSONL, the
/// events-file path for writes (what the elevated write uses), no UI.
@MainActor
final class WriteFlowControllerTests: XCTestCase {
    private lazy var directory: URL = try! Fixture.temporaryDirectory()
    private var argsLog: URL { directory.appendingPathComponent("args.log") }

    private func makeController(_ env: [String: String] = [:]) -> FlowController {
        var environment = ["FAKE_HELPER_ARGS_LOG": argsLog.path]
        environment.merge(env) { _, new in new }
        let controller = FlowController(
            client: Fixture.client(environment),
            writeMode: .eventsFile,
            stagingDirectory: directory.appendingPathComponent("staging"))
        controller.drivePollInterval = 0.1
        return controller
    }

    private func invocations() -> [String] {
        ((try? String(contentsOf: argsLog, encoding: .utf8)) ?? "").split(separator: "\n").map(String.init)
    }

    private func toDestination(_ controller: FlowController) async {
        controller.start()
        await waitUntil("catalog") { controller.state.catalog != nil }
        controller.send(.continueToDestination)
        await waitUntil("drives") { !controller.state.drives.isEmpty }
    }

    func testUSBFlowHappyPath() async throws {
        let controller = makeController()
        await toDestination(controller)
        XCTAssertEqual(controller.state.drives.count, 2)
        controller.send(.selectDrive("fake-usb-0001"))
        controller.send(.requestErase)
        XCTAssertEqual(controller.state.pendingErase?.name, "SanDisk Ultra")
        controller.send(.confirmErase)
        XCTAssertEqual(controller.state.step, .progress)

        await waitUntil("writing stage") { controller.state.stage == .writing || controller.state.step == .done }
        await waitUntil("done") { controller.state.step == .done }
        XCTAssertEqual(controller.state.outcome, .wroteDrive(controller.state.drives.first { $0.id == "fake-usb-0001" }!))
        XCTAssertEqual(controller.state.fraction ?? 0, 1.0, accuracy: 0.0001)

        let calls = invocations()
        XCTAssertTrue(calls.contains { $0.hasPrefix("version") })
        XCTAssertTrue(calls.contains { $0.hasPrefix("catalog") })
        XCTAssertTrue(calls.contains { $0.hasPrefix("drives --exclude") })
        let build = try XCTUnwrap(calls.first { $0.hasPrefix("build") })
        XCTAssertTrue(build.contains("--target yellowfin:gnome:linux/amd64"), build)
        let write = try XCTUnwrap(calls.first { $0.hasPrefix("write") })
        XCTAssertTrue(write.contains("--device fake-usb-0001"), write)
        XCTAssertTrue(write.contains("--events"), write)
        XCTAssertTrue(write.contains("--cancel-file"), write)

        let staged = directory.appendingPathComponent("staging/tunaos-yellowfin-gnome-amd64.iso")
        XCTAssertFalse(FileManager.default.fileExists(atPath: staged.path), "staged ISO removed after a good write")

        // Drive polling stops once the Destination step is left.
        let pollsAtDone = invocations().filter { $0.hasPrefix("drives") }.count
        try await Task.sleep(nanoseconds: 400_000_000)
        XCTAssertEqual(invocations().filter { $0.hasPrefix("drives") }.count, pollsAtDone)
    }

    func testSaveISOOnly() async throws {
        let controller = makeController()
        controller.start()
        await waitUntil("catalog") { controller.state.catalog != nil }
        controller.send(.selectDesktop("kde"))
        controller.send(.continueToDestination)
        XCTAssertEqual(controller.state.step, .destination)
        let out = directory.appendingPathComponent("My TunaOS.iso")
        controller.send(.saveISO(out))
        await waitUntil("done") { controller.state.step == .done }
        XCTAssertEqual(controller.state.outcome, .savedISO(out))
        XCTAssertTrue(try String(contentsOf: out, encoding: .utf8).hasPrefix("FAKE-ISO yellowfin:kde:linux/amd64"))
        XCTAssertFalse(invocations().contains { $0.hasPrefix("write") })
    }

    func testWriteFailureShowsMessageAndRetryReusesBuiltISO() async throws {
        let controller = makeController(["FAKE_HELPER_FAIL": "write"])
        await toDestination(controller)
        controller.send(.selectDrive("fake-sd-0002"))
        controller.send(.requestErase)
        controller.send(.confirmErase)
        await waitUntil("done") { controller.state.step == .done }
        XCTAssertEqual(controller.state.outcome,
                       .failed(message: "The USB stick was unplugged or changed. Plug it in again and retry."))
        XCTAssertTrue(controller.state.log.contains("simulated"), controller.state.log)
        XCTAssertTrue(controller.state.log.contains("[error:device-changed]"), controller.state.log)
        XCTAssertEqual(controller.state.failureCode, .helperError)

        controller.send(.tryAgain)
        XCTAssertEqual(controller.state.step, .destination)
        controller.send(.requestErase)
        controller.send(.confirmErase)
        await waitUntil("done again") { controller.state.step == .done }
        XCTAssertEqual(invocations().filter { $0.hasPrefix("build") }.count, 1, "second attempt reuses the staged ISO")
        XCTAssertEqual(invocations().filter { $0.hasPrefix("write") }.count, 2)
    }

    func testBuildFailure() async {
        let controller = makeController(["FAKE_HELPER_FAIL": "build"])
        await toDestination(controller)
        controller.send(.requestErase) // nothing selected yet: two drives
        XCTAssertNil(controller.state.pendingErase)
        controller.send(.selectDrive("fake-usb-0001"))
        controller.send(.requestErase)
        controller.send(.confirmErase)
        await waitUntil("done") { controller.state.step == .done }
        XCTAssertEqual(controller.state.outcome,
                       .failed(message: "The download was interrupted. Check your internet connection and try again."))
        XCTAssertEqual(controller.state.failureCode, .helperError)
        XCTAssertFalse(invocations().contains { $0.hasPrefix("write") })
    }

    func testCancelDuringBuild() async throws {
        let controller = makeController(["FAKE_HELPER_DELAY": "0.2"])
        await toDestination(controller)
        controller.send(.selectDrive("fake-usb-0001"))
        controller.send(.requestErase)
        controller.send(.confirmErase)
        await waitUntil("downloading") { controller.state.stage == .downloading }
        controller.cancel()
        await waitUntil("back at destination") { controller.state.step == .destination }
        XCTAssertEqual(controller.state.notice, Strings.cancelledNotice)
        XCTAssertFalse(invocations().contains { $0.hasPrefix("write") })
    }

    func testCancelDuringWrite() async throws {
        let controller = makeController(["FAKE_HELPER_DELAY": "0.15"])
        await toDestination(controller)
        controller.send(.selectDrive("fake-usb-0001"))
        controller.send(.requestErase)
        controller.send(.confirmErase)
        await waitUntil("writing", timeout: 60) { controller.state.stage == .writing }
        controller.cancel()
        await waitUntil("back at destination") { controller.state.step == .destination }
        XCTAssertEqual(controller.state.notice, Strings.cancelledNotice)
    }

    func testProtocolMismatchBlocksTheApp() async {
        let controller = makeController(["FAKE_HELPER_PROTOCOL": "2"])
        controller.start()
        await waitUntil("catalog error") { controller.state.catalogError != nil }
        XCTAssertEqual(controller.state.catalogError?.message, Strings.helperTooOld)
        XCTAssertNil(controller.state.catalog)
        XCTAssertEqual(controller.state.catalogError?.code, .helperTooOld)
    }

    func testCatalogFailureAndRetry() async {
        let controller = makeController(["FAKE_HELPER_FAIL": "catalog"])
        controller.start()
        await waitUntil("catalog error") { controller.state.catalogError != nil }
        XCTAssertEqual(controller.state.catalogError?.message, "Could not reach iso.tunaos.org.")
        controller.start() // catalog still nil and not loading: start() retries
        await waitUntil("reloaded") { !controller.state.loadingCatalog }
    }

    func testDrivesFailureIsSurfaced() async {
        let controller = makeController(["FAKE_HELPER_FAIL": "drives"])
        controller.start()
        await waitUntil("catalog") { controller.state.catalog != nil }
        controller.send(.continueToDestination)
        await waitUntil("drives error") { controller.state.drivesError != nil }
        XCTAssertEqual(controller.state.drivesError, "Could not list drives.")
    }

    // MARK: Success needs exit 0 AND `done` (helper/PROTOCOL.md)

    private func confirmWrite(_ controller: FlowController) async {
        await toDestination(controller)
        controller.send(.selectDrive("fake-usb-0001"))
        controller.send(.requestErase)
        controller.send(.confirmErase)
    }

    /// A write that exits 0 but never says `done` must not tell the user
    /// their stick is ready.
    func testWriteExitZeroWithoutDoneIsAFailure() async {
        let controller = makeController(["FAKE_HELPER_NO_DONE": "write"])
        await confirmWrite(controller)
        await waitUntil("done") { controller.state.step == .done }
        XCTAssertEqual(controller.state.outcome, .failed(message: Strings.helperStoppedUnexpectedly))
        XCTAssertTrue(controller.state.log.contains("without a done event"), controller.state.log)
        XCTAssertEqual(controller.state.failureCode, .helperStopped)
    }

    /// A build that exits 0 without `done` never reaches the stick.
    func testBuildExitZeroWithoutDoneNeverWrites() async {
        let controller = makeController(["FAKE_HELPER_NO_DONE": "build"])
        await confirmWrite(controller)
        await waitUntil("done") { controller.state.step == .done }
        XCTAssertEqual(controller.state.outcome, .failed(message: Strings.helperStoppedUnexpectedly))
        XCTAssertEqual(controller.state.failureCode, .helperStopped)
        XCTAssertFalse(invocations().contains { $0.hasPrefix("write") })
    }

    /// Exit 130 is a cancel, not a failure, even when the app did not ask
    /// for it: back to the USB-stick step with the "write it again" notice.
    func testHelperExit130IsCancelled() async {
        let controller = makeController(["FAKE_HELPER_INTERRUPT": "write"])
        await confirmWrite(controller)
        await waitUntil("back at destination") { controller.state.step == .destination }
        XCTAssertNil(controller.state.outcome)
        XCTAssertEqual(controller.state.notice, Strings.cancelledNotice)
    }

    func testAStagingDirectoryThatCannotBeMadeHasItsCode() async throws {
        try Data().write(to: directory.appendingPathComponent("staging"))
        let controller = makeController()
        await confirmWrite(controller)
        await waitUntil("done") { controller.state.step == .done }
        XCTAssertEqual(controller.state.failureCode, .stagingDirectory)
        XCTAssertFalse(invocations().contains { $0.hasPrefix("build") })
    }

    // MARK: Cell links: medium, then write

    private let cellRef = "ghcr.io/tuna-os/installer-medium:yellowfin-kde"
    /// The manifest the fake helper's `medium` reports by default.
    private let fakeManifest = "sha256:" + String(repeating: "a", count: 64)

    private func openCellLink(_ controller: FlowController, digest: String) async {
        controller.open(link: URL(string: "tunaos-media-writer://build?target=yellowfin%3Akde%3Alinux%2Famd64"
            + "&cell=ghcr.io%2Ftuna-os%2Finstaller-medium%3Ayellowfin-kde&digest=\(digest)")!)
        controller.start()
        await waitUntil("linked destination") { controller.state.step == .destination }
        await waitUntil("drives") { !controller.state.drives.isEmpty }
        controller.send(.selectDrive("fake-usb-0001"))
        controller.send(.requestErase)
        controller.send(.confirmErase)
    }

    func testCellLinkStagesWithMediumThenWritesTheStagedImage() async throws {
        let controller = makeController()
        await openCellLink(controller, digest: fakeManifest)
        await waitUntil("done") { controller.state.step == .done }
        XCTAssertEqual(controller.state.outcome, .wroteDrive(controller.state.drives.first { $0.id == "fake-usb-0001" }!))

        let staged = directory.appendingPathComponent("staging/staged.img").path
        let calls = invocations()
        XCTAssertFalse(calls.contains { $0.hasPrefix("build") }, "a cell is never built")
        let medium = try XCTUnwrap(calls.first { $0.hasPrefix("medium") })
        XCTAssertTrue(medium.contains("--cell \(cellRef) --out \(staged)"), medium)
        let write = try XCTUnwrap(calls.first { $0.hasPrefix("write") })
        XCTAssertTrue(write.contains("--iso \(staged) --device fake-usb-0001"), write)
        XCTAssertFalse(FileManager.default.fileExists(atPath: staged), "staged image removed after a good write")
    }

    /// The link pins a manifest; a staged image with another one is never
    /// written, and is not kept.
    func testCellDigestMismatchIsRefusedBeforeTheWrite() async throws {
        let controller = makeController()
        await openCellLink(controller, digest: "sha256:" + String(repeating: "b", count: 64))
        await waitUntil("done") { controller.state.step == .done }
        XCTAssertEqual(controller.state.outcome, .failed(message: Strings.cellDigestChanged))
        XCTAssertEqual(controller.state.failureCode, .digestChanged)
        XCTAssertFalse(invocations().contains { $0.hasPrefix("write") })
        XCTAssertFalse(FileManager.default.fileExists(
            atPath: directory.appendingPathComponent("staging/staged.img").path))
    }

    // MARK: An image that the person typed

    func testATypedImageIsCheckedForItsSignerThenBuilt() async throws {
        let controller = makeController()
        controller.start()
        await waitUntil("catalog") { controller.state.catalog != nil }
        controller.open(image: " ghcr.io/me/my-os ", signer: "me/my-os@testing")
        await waitUntil("destination") { controller.state.step == .destination }
        XCTAssertEqual(controller.state.source, .image(
            reference: "ghcr.io/me/my-os:latest", signer: "me/my-os@testing", signedBy: "me/my-os",
            digest: "sha256:own", installer: false))
        XCTAssertFalse(invocations().contains { $0.hasPrefix("build") || $0.hasPrefix("write") })
        let out = directory.appendingPathComponent("own.iso")
        controller.send(.saveISO(out))
        await waitUntil("done") { controller.state.step == .done }
        XCTAssertEqual(controller.state.outcome, .savedISO(out))
        let build = try XCTUnwrap(invocations().first { $0.hasPrefix("build") })
        XCTAssertTrue(build.hasPrefix("build --image ghcr.io/me/my-os:latest --signed-by me/my-os@testing"), build)
    }

    func testATypedImageOfAnotherSignerSelectsNothing() async throws {
        for env in [["FAKE_HELPER_SIGNED_BY": "someone/else"], ["FAKE_HELPER_FAIL": "check-image"]] {
            let controller = makeController(env)
            controller.start()
            await waitUntil("catalog") { controller.state.catalog != nil }
            controller.open(image: "ghcr.io/me/my-os", signer: "me/my-os")
            await waitUntil("refusal") { !controller.imageProblem.isEmpty }
            XCTAssertEqual(controller.state.step, .choose)
            XCTAssertNil(controller.state.request)
            XCTAssertNil(controller.state.linkError)
        }
    }

    func testAWrongFieldOrALimitedChoiceNeverReachesTheHelper() async throws {
        let controller = makeController()
        controller.open(image: "docker.io/me/my-os", signer: "me/my-os")
        XCTAssertFalse(controller.imageProblem.isEmpty)
        controller.open(image: "ghcr.io/me/my-os", signer: "me")
        XCTAssertFalse(controller.imageProblem.isEmpty)
        controller.offersOtherSystems = false
        controller.open(image: "ghcr.io/me/my-os", signer: "me/my-os")
        XCTAssertFalse(controller.checkingImage)
        XCTAssertTrue(invocations().isEmpty)
    }

    func testATypedImageThatMovedAfterItsCheckIsNotKept() async throws {
        let controller = makeController(["FAKE_HELPER_BUILD_DIGEST": "sha256:moved"])
        controller.start()
        await waitUntil("catalog") { controller.state.catalog != nil }
        controller.open(image: "ghcr.io/me/my-os", signer: "me/my-os")
        await waitUntil("destination") { controller.state.step == .destination }
        let out = directory.appendingPathComponent("moved.iso")
        controller.send(.saveISO(out))
        await waitUntil("done") { controller.state.step == .done }
        XCTAssertEqual(controller.state.outcome, .failed(message: Strings.imageChanged))
        XCTAssertFalse(FileManager.default.fileExists(atPath: out.path))
    }

    // MARK: Bootables links: check-image, then build --bootables, then write

    private let bazzite = "tunaos-media-writer://build?bootables=ublue-os%2Fbazzite"

    private func chooseDriveAndErase(_ controller: FlowController) async {
        await waitUntil("drives") { !controller.state.drives.isEmpty }
        controller.send(.selectDrive("fake-usb-0001"))
        controller.send(.requestErase)
        controller.send(.confirmErase)
    }

    func testBootablesLinkChecksThenOpensStepTwoWithoutBuilding() async throws {
        let controller = makeController()
        controller.open(link: URL(string: bazzite)!)
        await waitUntil("step 2") { controller.state.step == .destination }
        XCTAssertEqual(controller.state.source, .bootables(
            listing: "ublue-os/bazzite", displayName: "Fake ublue-os/bazzite", signedBy: "ublue-os/bazzite"))
        XCTAssertNil(controller.state.linkError)
        XCTAssertNil(controller.state.job)
        // Step 2 polls `drives`; only the check may precede a build or write.
        let calls = invocations().filter { !$0.hasPrefix("drives") }
        XCTAssertEqual(calls.count, 1)
        XCTAssertTrue(calls[0].hasPrefix("check-image --bootables ublue-os/bazzite"), calls[0])
        XCTAssertFalse(calls[0].contains("--platform"), calls[0])
        XCTAssertFalse(calls.contains { $0.hasPrefix("build") || $0.hasPrefix("write") })
    }

    /// The listing picked in the app and the one from a link share this path.
    func testTheHelpersInstallerFlagReachesTheSource() async {
        for (value, installer) in [("true", true), ("false", false), ("", false)] {
            let controller = makeController(["FAKE_HELPER_INSTALLER": value])
            controller.open(link: URL(string: bazzite)!)
            await waitUntil("step 2") { controller.state.step == .destination }
            XCTAssertEqual(controller.state.source?.mayLackInstaller, !installer, value)
        }
    }

    func testRefusedBootablesListingSelectsNothingAndShowsTheHelpersReason() async {
        let controller = makeController(["FAKE_HELPER_FAIL": "check-image"])
        controller.open(link: URL(string: bazzite)!)
        await waitUntil("refusal") { controller.state.linkError != nil }
        XCTAssertEqual(controller.state.linkError, "Bootables does not list that system.")
        XCTAssertEqual(controller.state.step, .choose)
        XCTAssertNil(controller.state.request)
    }

    func testBootablesBuildUsesOnlyTheListingAndThenWrites() async throws {
        let controller = makeController()
        controller.open(link: URL(string: bazzite)!)
        await waitUntil("step 2") { controller.state.step == .destination }
        await chooseDriveAndErase(controller)
        await waitUntil("done") { controller.state.step == .done }
        guard case .wroteDrive? = controller.state.outcome else { return XCTFail("\(String(describing: controller.state.outcome))") }
        let staged = directory.appendingPathComponent("staging/bootables-ublue-os-bazzite.iso").path
        let calls = invocations()
        let build = try XCTUnwrap(calls.first { $0.hasPrefix("build") })
        XCTAssertTrue(build.hasPrefix("build --bootables ublue-os/bazzite --out \(staged)"), build)
        XCTAssertFalse(build.contains("--image") || build.contains("--target"), build)
        XCTAssertFalse(build.contains("--platform"), build)
        XCTAssertTrue(calls.contains { $0.hasPrefix("write --iso \(staged)") })
    }

    func testTheChosenPlatformGoesToTheCheckAndTheBuild() async throws {
        for platform in ["linux/arm64", "linux/amd64"] {
            try? FileManager.default.removeItem(at: argsLog)
            let controller = makeController()
            controller.open(bootables: "ublue-os/bazzite", platform: platform)
            await waitUntil("step 2") { controller.state.step == .destination }
            await chooseDriveAndErase(controller)
            await waitUntil("done") { controller.state.step == .done }
            let calls = invocations()
            let check = try XCTUnwrap(calls.first { $0.hasPrefix("check-image") })
            XCTAssertTrue(check.hasPrefix("check-image --bootables ublue-os/bazzite --platform \(platform)"), check)
            let build = try XCTUnwrap(calls.first { $0.hasPrefix("build") })
            XCTAssertTrue(build.hasPrefix("build --bootables ublue-os/bazzite --out "), build)
            XCTAssertTrue(build.contains(" --platform \(platform)"), build)
        }
    }

    /// The catalog changed between the check and the build: the signer of
    /// the build is not the one the user was shown. Nothing is written.
    func testBootablesSignerChangedAtBuildTimeStopsBeforeTheWrite() async {
        let controller = makeController(["FAKE_HELPER_BUILD_SIGNED_BY": "someone/else"])
        controller.open(link: URL(string: bazzite)!)
        await waitUntil("step 2") { controller.state.step == .destination }
        await chooseDriveAndErase(controller)
        await waitUntil("done") { controller.state.step == .done }
        XCTAssertEqual(controller.state.outcome,
                       .failed(message: Strings.bootablesSignerChanged(signer: "ublue-os/bazzite")))
        XCTAssertEqual(controller.state.failureCode, .signerChanged)
        XCTAssertFalse(invocations().contains { $0.hasPrefix("write") })
        XCTAssertFalse(FileManager.default.fileExists(
            atPath: directory.appendingPathComponent("staging/bootables-ublue-os-bazzite.iso").path))
    }

    func testBootablesLinkIsRefusedWhileAJobRunsAndSpawnsNothing() {
        var state = FlowState()
        state.step = .progress
        let controller = FlowController(
            client: Fixture.client(["FAKE_HELPER_ARGS_LOG": argsLog.path]),
            writeMode: .eventsFile,
            stagingDirectory: directory.appendingPathComponent("staging"),
            state: state)
        controller.open(link: URL(string: bazzite)!)
        XCTAssertEqual(controller.state.linkError, Strings.linkBusy)
        XCTAssertEqual(controller.state.step, .progress)
        XCTAssertTrue(invocations().isEmpty, "no helper is started for a refused link")
    }

    // MARK: Systems that are not bootc images: system --id, then write

    private let vanilla = "tunaos-media-writer://build?system=vanilla-os"

    func testSystemLinkOpensStepTwoThenWritesItsOwnInstaller() async throws {
        let controller = makeController()
        controller.open(link: URL(string: vanilla)!)
        await waitUntil("step 2") { controller.state.step == .destination }
        XCTAssertEqual(controller.state.source?.otherSystem?.id, "vanilla-os")
        XCTAssertNil(controller.state.job)
        XCTAssertFalse(invocations().contains { $0.contains("--out") || $0.hasPrefix("write") })

        await chooseDriveAndErase(controller)
        await waitUntil("done") { controller.state.step == .done }
        guard case .wroteDrive? = controller.state.outcome else { return XCTFail("\(String(describing: controller.state.outcome))") }
        let staged = directory.appendingPathComponent("staging/vanilla-os.iso").path
        let calls = invocations()
        XCTAssertTrue(calls.contains { $0.hasPrefix("system --id vanilla-os --out \(staged)") }, "\(calls)")
        XCTAssertTrue(calls.contains { $0.hasPrefix("write --iso \(staged)") })
        XCTAssertFalse(calls.contains { $0.hasPrefix("build") })
    }

    func testSystemInstallerThatWasNotCheckedIsNeverWritten() async {
        let controller = makeController(["FAKE_HELPER_SYSTEM_VERIFIED": "false"])
        controller.open(link: URL(string: vanilla)!)
        await waitUntil("step 2") { controller.state.step == .destination }
        await chooseDriveAndErase(controller)
        await waitUntil("done") { controller.state.step == .done }
        guard case .failed? = controller.state.outcome else { return XCTFail("\(String(describing: controller.state.outcome))") }
        XCTAssertEqual(controller.state.failureCode, .installerNotChecked)
        XCTAssertFalse(invocations().contains { $0.hasPrefix("write") })
        XCTAssertFalse(FileManager.default.fileExists(
            atPath: directory.appendingPathComponent("staging/vanilla-os.iso").path))
    }

    func testRefusedSystemSelectsNothingAndShowsTheHelpersReason() async {
        let controller = makeController(["FAKE_HELPER_FAIL": "system"])
        controller.open(link: URL(string: vanilla)!)
        await waitUntil("refusal") { controller.state.linkError != nil }
        XCTAssertEqual(controller.state.linkError, "The catalog has no such system.")
        XCTAssertEqual(controller.state.step, .choose)
        XCTAssertNil(controller.state.request)
    }

    func testOtherSystemsAreListedByNameUnlessTheChoiceIsLimited() async {
        let controller = makeController()
        controller.start()
        await waitUntil("systems") { !controller.state.systems.isEmpty }
        XCTAssertEqual(controller.state.systems.map(\.id), ["shanios", "vanilla-os"])

        let limited = makeController()
        limited.offersOtherSystems = false
        let before = invocations().filter { $0.hasPrefix("systems") }.count
        limited.start()
        await waitUntil("catalog") { limited.state.catalog != nil }
        try? await Task.sleep(nanoseconds: 200_000_000)
        XCTAssertTrue(limited.state.systems.isEmpty)
        XCTAssertEqual(invocations().filter { $0.hasPrefix("systems") }.count, before)
    }
}
