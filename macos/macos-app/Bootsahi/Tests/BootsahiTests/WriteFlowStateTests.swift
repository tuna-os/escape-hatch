// SPDX-License-Identifier: Apache-2.0
// Copyright TunaOS contributors.
//
// Copied from tuna-os/iso-builder desktop/macos/Tests/MediaWriterCoreTests/FlowStateTests.swift
// (b7774cf) under the Apache License, Version 2.0 (see LICENSE-APACHE-2.0 at
// the root of this Swift package). Modified in Bootsahi: links carry a cell.
// Distributed as part of Bootsahi (Escape Hatch for macOS, GPL-3.0).

import Foundation
@testable import MediaWriterCore
import XCTest

final class WriteFlowStateTests: XCTestCase {
    private let usb = Drive(id: "usb-1", path: "/dev/disk4", name: "SanDisk Ultra", sizeBytes: 32_010_928_128, bus: "usb")
    private let sd = Drive(id: "sd-2", path: "/dev/disk5", name: "SD Card", sizeBytes: 15_938_355_200, bus: "sd")

    func testTheBasePickerFollowsTheSharedNotTestedLabel() {
        XCTAssertEqual(Strings.baseNotTested("Fixture base", label: "Fixture Label"), "Fixture base (fixture label)")
        XCTAssertEqual(Strings.baseNotTested("Fixture base"),
                       Strings.baseNotTested("Fixture base", label: SwitchStrings.notTested))
    }

    /// Only a Bootables listing gets no live overlay, so no installer (#1000).
    /// Checks which set of texts each source takes, not what they say.
    func testOnlyAnImageWithoutTheLiveOverlayMayHaveNoInstaller() throws {
        let target = try XCTUnwrap(try Fixture.catalog.targets.first)
        let system = OtherSystem(id: "vanilla", name: "Vanilla OS",
                                 from: "github.com/Vanilla-OS", file: "vanilla.iso")
        let installs: [BuildSource] = [
            .target(target), .cell(target: target, ref: "ref", digest: ""),
            .request(url: URL(fileURLWithPath: "/tmp/r.json"), summary: "r", outputFilename: nil),
            .system(system),
        ]
        for source in installs {
            XCTAssertFalse(source.mayLackInstaller)
            XCTAssertEqual(source.mediumText, .installer)
        }
        let listing = BuildSource.bootables(listing: "tuna-os/bonito-gnome", displayName: "Bonito", signedBy: "tuna-os/tunaOS")
        XCTAssertTrue(listing.mayLackInstaller)
        XCTAssertEqual(listing.mediumText, .tryOnly)
    }

    func testAListingIsAnInstallerOnlyWhenTheHelperSaysSo() {
        for installer in [true, false] {
            var state = FlowState()
            state.reduce(.openBootables(listing: "a/bb", displayName: "B", signedBy: "a/bb", installer: installer))
            XCTAssertEqual(state.source?.mayLackInstaller, !installer)
            XCTAssertEqual(state.source?.mediumText, installer ? .installer : .tryOnly)
        }
    }

    private func loaded() throws -> FlowState {
        var state = FlowState()
        XCTAssertEqual(state.reduce(.reloadCatalog), .loadCatalog)
        XCTAssertTrue(state.loadingCatalog)
        state.reduce(.catalogLoaded(try Fixture.catalog))
        XCTAssertFalse(state.loadingCatalog)
        return state
    }

    private func atDestination() throws -> FlowState {
        var state = try loaded()
        state.reduce(.continueToDestination)
        XCTAssertEqual(state.step, .destination)
        return state
    }

    // MARK: Choose

    /// The picker lists each platform by its label, so two with one label
    /// are a choice the user cannot make.
    func testEveryPlatformHasItsOwnLabel() {
        let platforms = ["linux/amd64", "linux/amd64/v2", "linux/arm64"]
        XCTAssertEqual(Set(platforms.map(Strings.platformLabel)).count, platforms.count)
    }

    func testDefaultsComeFromCatalogDefaultTarget() throws {
        let state = try loaded()
        XCTAssertEqual(state.step, .choose)
        XCTAssertEqual(state.platform, "linux/amd64")
        XCTAssertEqual(state.desktopID, "gnome")
        XCTAssertEqual(state.baseID, "yellowfin")
        // Standard/generic wins over the nvidia variant of the same base+desktop.
        XCTAssertEqual(state.selectedTarget?.id, "yellowfin:gnome:linux/amd64")
        XCTAssertEqual(state.availableDesktops.map(\.id), ["gnome", "kde", "niri", "xfce"])
        XCTAssertEqual(state.availableBases.map(\.id), ["yellowfin", "albacore"])
    }

    func testBaseFollowsDesktop() throws {
        var state = try loaded()
        state.reduce(.selectDesktop("niri"))
        XCTAssertEqual(state.baseID, "skipjack", "only base offering niri")
        state.reduce(.selectDesktop("kde"))
        XCTAssertEqual(state.baseID, "skipjack", "current base kept when it offers the desktop")
        state.reduce(.selectDesktop("gnome"))
        XCTAssertEqual(state.baseID, "yellowfin", "falls back to the catalog default base")
        state.reduce(.selectBase("albacore"))
        XCTAssertEqual(state.selectedTarget?.id, "albacore:gnome:linux/amd64")
        state.reduce(.selectBase("skipjack"))
        XCTAssertEqual(state.baseID, "albacore", "bases not offering the desktop are rejected")
        state.reduce(.selectDesktop("cosmic"))
        XCTAssertEqual(state.desktopID, "gnome", "unknown desktops are rejected")
    }

    func testPlatformSwitch() throws {
        var state = try loaded()
        XCTAssertEqual(state.availablePlatforms, ["linux/amd64", "linux/arm64"])
        state.reduce(.selectPlatform("linux/arm64"))
        XCTAssertEqual(state.availableDesktops.map(\.id), ["gnome"])
        XCTAssertEqual(state.availableBases.map(\.id), ["yellowfin", "albacore"])
        XCTAssertEqual(state.selectedTarget?.id, "yellowfin:gnome:linux/arm64")
        XCTAssertEqual(state.defaultISOFilename, "tunaos-yellowfin-gnome-arm64.iso")
        state.reduce(.selectPlatform("linux/riscv64"))
        XCTAssertEqual(state.platform, "linux/arm64")
    }

    // MARK: Untested images

    func testUntestedImagesAreListedAndATestedOneIsChosen() throws {
        var state = try loaded()
        XCTAssertEqual(state.availableDesktops.map(\.id), ["gnome", "kde", "niri", "xfce"])
        XCTAssertTrue(state.isUntested(desktop: "xfce"))
        XCTAssertFalse(state.isUntested(desktop: "gnome"))
        XCTAssertEqual(state.selectedTarget?.isUntested, false)
        XCTAssertFalse(state.isUntestedSource)

        state.reduce(.selectDesktop("xfce"))
        let target = try XCTUnwrap(state.selectedTarget)
        XCTAssertTrue(target.isUntested)
        XCTAssertNotNil(target.testNote)
        let base = try XCTUnwrap(state.availableBases.first)
        XCTAssertNotEqual(state.label(of: base), base.label)
        state.reduce(.continueToDestination)
        XCTAssertTrue(state.isUntestedSource)
    }

    /// A catalog without test results behaves as before; a result this app
    /// does not know is not a pass.
    func testOnlyAPassCountsAsTested() throws {
        var target = Catalog.Target(id: "a:gnome:linux/amd64", base: "a", desktop: "gnome", platform: "linux/amd64")
        XCTAssertFalse(target.isUntested)
        target.tested = "passed"
        XCTAssertFalse(target.isUntested)
        target.tested = "something new"
        XCTAssertTrue(target.isUntested)
    }

    func testLinksObeyTheTestResults() throws {
        var state = try loaded()
        state.reduce(link("albacore:gnome-nvidia:linux/amd64"))
        XCTAssertEqual(state.step, .destination)
        XCTAssertTrue(state.isUntestedSource)

        state.reduce(.back)
        let failed = try XCTUnwrap(state.catalog?.withheld?.first)
        state.reduce(link(failed.id, cell: "ghcr.io/tuna-os/skipjack-installer:gnome"))
        XCTAssertEqual(state.step, .choose)
        XCTAssertEqual(state.linkError?.contains(failed.note), true)
    }

    func testContinueNeedsASource() {
        var state = FlowState()
        XCTAssertNil(state.reduce(.continueToDestination))
        XCTAssertEqual(state.step, .choose)
    }

    func testOpenRequestSkipsToDestinationAndBackClearsIt() throws {
        var state = try loaded()
        let request = BuildSource.request(url: URL(fileURLWithPath: "/tmp/build-request.json"), summary: "yellowfin:kde", outputFilename: "custom.iso")
        state.reduce(.openRequest(request))
        XCTAssertEqual(state.step, .destination)
        XCTAssertEqual(state.source, request)
        XCTAssertEqual(state.defaultISOFilename, "custom.iso")
        state.reduce(.back)
        XCTAssertEqual(state.step, .choose)
        XCTAssertEqual(state.source, .target(state.selectedTarget!))
    }

    // MARK: Destination

    func testDriveSelectionAndHotplug() throws {
        var state = try atDestination()
        state.reduce(.drivesUpdated([usb]))
        XCTAssertEqual(state.selectedDriveID, "usb-1", "a single drive is preselected")
        state.reduce(.drivesUpdated([usb, sd]))
        XCTAssertEqual(state.selectedDriveID, "usb-1", "selection survives a refresh")
        state.reduce(.selectDrive("sd-2"))
        XCTAssertEqual(state.selectedDrive, sd)
        state.reduce(.selectDrive("gone"))
        XCTAssertNil(state.selectedDriveID)
        state.reduce(.selectDrive("sd-2"))
        state.reduce(.drivesUpdated([usb]))
        XCTAssertEqual(state.selectedDriveID, "usb-1", "unplugged selection is cleared, lone drive reselected")
        state.reduce(.drivesUpdated([]))
        XCTAssertNil(state.selectedDriveID)
        state.reduce(.drivesFailed("boom"))
        XCTAssertEqual(state.drivesError, "boom")
        state.reduce(.drivesUpdated([]))
        XCTAssertNil(state.drivesError)
    }

    func testEraseNeedsConfirmation() throws {
        var state = try atDestination()
        XCTAssertNil(state.reduce(.requestErase), "nothing selected")
        XCTAssertNil(state.pendingErase)
        XCTAssertNil(state.reduce(.confirmErase), "no pending confirmation")
        XCTAssertEqual(state.step, .destination)

        state.reduce(.drivesUpdated([usb, sd]))
        state.reduce(.selectDrive("usb-1"))
        state.reduce(.requestErase)
        XCTAssertEqual(state.pendingErase, usb)
        state.reduce(.dismissErase)
        XCTAssertNil(state.pendingErase)
        XCTAssertEqual(state.step, .destination)

        state.reduce(.requestErase)
        let effect = state.reduce(.confirmErase)
        let job = Job(source: .target(state.selectedTarget!), destination: .drive(usb))
        XCTAssertEqual(effect, .startJob(job))
        XCTAssertEqual(state.step, .progress)
        XCTAssertEqual(state.job, job)
        XCTAssertNil(state.pendingErase)
        XCTAssertNil(state.fraction)
        XCTAssertEqual(state.stage, .preparing)
    }

    func testUnpluggingDuringConfirmationCancelsIt() throws {
        var state = try atDestination()
        state.reduce(.drivesUpdated([usb, sd]))
        state.reduce(.selectDrive("sd-2"))
        state.reduce(.requestErase)
        state.reduce(.drivesUpdated([usb]))
        XCTAssertNil(state.pendingErase)
        XCTAssertNil(state.reduce(.confirmErase))
        XCTAssertEqual(state.step, .destination)
    }

    func testSaveISO() throws {
        var state = try atDestination()
        let url = URL(fileURLWithPath: "/tmp/x.iso")
        XCTAssertEqual(state.reduce(.saveISO(url)), .startJob(Job(source: state.source!, destination: .isoFile(url))))
        XCTAssertEqual(state.step, .progress)
    }

    // MARK: Progress

    func testProgressStagesAndMonotonicBar() throws {
        var state = try atDestination()
        state.reduce(.drivesUpdated([usb]))
        state.reduce(.requestErase)
        state.reduce(.confirmErase)

        state.reduce(.helperEvent(.progress(ProgressEvent(phase: "download", current: 50, total: 100, unit: "bytes"))))
        XCTAssertEqual(state.stage, .downloading)
        XCTAssertEqual(state.fraction!, 0.20, accuracy: 0.0001)
        XCTAssertEqual(state.bytesDone, 50)
        XCTAssertEqual(state.bytesTotal, 100)

        state.reduce(.helperEvent(.progress(ProgressEvent(phase: "erofs", current: 0, total: 4, unit: "steps"))))
        XCTAssertEqual(state.stage, .building)
        XCTAssertEqual(state.fraction!, 0.50, accuracy: 0.0001)
        XCTAssertNil(state.bytesDone, "step counts are not shown as sizes")

        // An out-of-order earlier phase never moves the bar backwards.
        state.reduce(.helperEvent(.progress(ProgressEvent(phase: "download", current: 1, total: 100))))
        XCTAssertEqual(state.fraction!, 0.50, accuracy: 0.0001)

        state.reduce(.helperEvent(.progress(ProgressEvent(phase: "mystery", current: 1, total: 1))))
        XCTAssertEqual(state.stage, .downloading, "unknown phases are ignored")

        state.reduce(.awaitingPermission)
        XCTAssertEqual(state.stage, .waitingForPermission)

        state.reduce(.helperEvent(.progress(ProgressEvent(phase: "write", current: 1, total: 2, unit: "bytes"))))
        XCTAssertEqual(state.stage, .writing)
        XCTAssertEqual(state.fraction!, 0.785, accuracy: 0.0001)
        state.reduce(.helperEvent(.progress(ProgressEvent(phase: "verify", current: 2, total: 2, unit: "bytes"))))
        XCTAssertEqual(state.stage, .verifying)
        XCTAssertEqual(state.fraction!, 1.0, accuracy: 0.0001)

        state.reduce(.helperEvent(.log(LogEvent(level: "warn", message: "slow mirror"))))
        state.reduce(.helperEvent(.error(ErrorEvent(kind: "engine", message: "boom"))))
        state.reduce(.appendLog("stderr line\n"))
        XCTAssertEqual(state.log, "[warn] slow mirror\n[error:engine] boom\nstderr line\n")
    }

    func testISOOnlyBands() {
        XCTAssertEqual(OverallProgress.band(for: .download, writesDrive: false), 0...0.60)
        XCTAssertEqual(OverallProgress.band(for: .iso, writesDrive: false).upperBound, 1.0, accuracy: 0.0001)
        XCTAssertEqual(OverallProgress.band(for: .unpack, writesDrive: true).lowerBound, 0.40, accuracy: 0.0001)
        XCTAssertEqual(OverallProgress.band(for: .iso, writesDrive: true).upperBound, 0.65, accuracy: 0.0001)
        XCTAssertEqual(OverallProgress.fraction(ProgressEvent(phase: "download", current: 5, total: 0), writesDrive: false), 0)
        XCTAssertEqual(OverallProgress.fraction(ProgressEvent(phase: "download", current: 500, total: 100), writesDrive: false), 0.6)
    }

    func testEventsOutsideProgressAreIgnored() throws {
        var state = try atDestination()
        state.reduce(.helperEvent(.progress(ProgressEvent(phase: "write", current: 1, total: 2))))
        XCTAssertNil(state.fraction)
        XCTAssertNil(state.reduce(.finished(.wroteDrive(usb))))
        XCTAssertEqual(state.step, .destination)
    }

    // MARK: Done / retry / cancel

    func testFailureTryAgainAndStartOver() throws {
        var state = try atDestination()
        state.reduce(.drivesUpdated([usb]))
        state.reduce(.requestErase)
        state.reduce(.confirmErase)
        state.reduce(.finished(.failed(message: "The USB stick changed.")))
        XCTAssertEqual(state.step, .done)
        XCTAssertEqual(state.outcome, .failed(message: "The USB stick changed."))
        state.reduce(.tryAgain)
        XCTAssertEqual(state.step, .destination)
        XCTAssertNil(state.outcome)
        XCTAssertEqual(state.selectedDriveID, "usb-1", "drive choice is kept for the retry")

        state.reduce(.requestErase)
        state.reduce(.confirmErase)
        state.reduce(.finished(.wroteDrive(usb)))
        XCTAssertEqual(state.outcome, .wroteDrive(usb))
        state.reduce(.startOver)
        XCTAssertEqual(state.step, .choose)
        XCTAssertNil(state.outcome)
        XCTAssertNil(state.job)
    }

    func testCancelReturnsToDestinationWithNotice() throws {
        var state = try atDestination()
        state.reduce(.saveISO(URL(fileURLWithPath: "/tmp/x.iso")))
        state.reduce(.cancelled)
        XCTAssertEqual(state.step, .destination)
        XCTAssertEqual(state.notice, Strings.cancelledNotice)
        XCTAssertNil(state.job)
        state.reduce(.back)
        state.reduce(.continueToDestination)
        XCTAssertNil(state.notice)
    }

    // MARK: Job arguments

    func testHelperArguments() {
        let target = Catalog.Target(id: "yellowfin:gnome:linux/amd64", base: "yellowfin", desktop: "gnome", platform: "linux/amd64")
        XCTAssertEqual(
            Job(source: .target(target), destination: .drive(usb)).buildArguments(output: "/c/out.iso"),
            ["build", "--target", "yellowfin:gnome:linux/amd64", "--out", "/c/out.iso"])
        XCTAssertEqual(
            Job(source: .request(url: URL(fileURLWithPath: "/d/req.json"), summary: "", outputFilename: nil), destination: .drive(usb))
                .buildArguments(output: "/c/out.iso"),
            ["build", "--request", "/d/req.json", "--out", "/c/out.iso"])
        XCTAssertEqual(Job.writeArguments(iso: "/c/out.iso", drive: usb), ["write", "--iso", "/c/out.iso", "--device", "usb-1"])
    }

    func testBootablesJobArgumentsAreOnlyTheListing() {
        let job = Job(source: .bootables(listing: "ublue-os/bazzite", displayName: "Bazzite", signedBy: "ublue-os/bazzite"),
                      destination: .drive(usb))
        XCTAssertEqual(job.buildArguments(output: "/c/out.iso"),
                       ["build", "--bootables", "ublue-os/bazzite", "--out", "/c/out.iso"])
    }

    func testBootablesPlatformReachesTheBuildAndTellsSourcesApart() {
        func source(_ platform: String?) -> BuildSource {
            .bootables(listing: "a/bb", displayName: "B", signedBy: "a/bb", platform: platform)
        }
        for platform in ["linux/amd64", "linux/arm64"] {
            XCTAssertEqual(Job(source: source(platform), destination: .drive(usb)).buildArguments(output: "/c/out.iso"),
                           ["build", "--bootables", "a/bb", "--out", "/c/out.iso", "--platform", platform])
        }
        // The staged ISO kept for Try Again is matched by its source.
        XCTAssertNotEqual(source("linux/amd64"), source("linux/arm64"))
        XCTAssertNotEqual(source(nil), source("linux/arm64"))
    }

    func testBootablesLinkOpensStepTwoAndWaitsThenRefusesDuringAJob() {
        var state = FlowState()
        XCTAssertNil(state.reduce(.openBootables(listing: "ublue-os/bazzite", displayName: "Bazzite", signedBy: "ublue-os/bazzite")))
        XCTAssertEqual(state.step, .destination)
        XCTAssertNil(state.job)
        XCTAssertEqual(state.source, .bootables(listing: "ublue-os/bazzite", displayName: "Bazzite", signedBy: "ublue-os/bazzite"))

        state.step = .progress
        state.request = nil
        state.reduce(.openBootables(listing: "a/bb", displayName: "B", signedBy: "a/bb"))
        XCTAssertEqual(state.step, .progress)
        XCTAssertNil(state.request)
        XCTAssertEqual(state.linkError, Strings.linkBusy)
    }

    func testAStickTooSmallForTheSystemCannotBeErased() {
        var state = FlowState()
        state.reduce(.openSystem(OtherSystem(id: "big", name: "Big", from: "example.org", file: "big.iso", bytes: usb.sizeBytes + 1)))
        XCTAssertEqual(state.step, .destination)
        state.reduce(.drivesUpdated([usb]))
        XCTAssertEqual(state.selectedDriveID, usb.id)
        XCTAssertFalse(state.canWrite)
        state.reduce(.requestErase)
        XCTAssertNil(state.pendingErase)

        state.reduce(.openSystem(OtherSystem(id: "fits", name: "Fits", from: "example.org", file: "fits.iso", bytes: usb.sizeBytes)))
        XCTAssertTrue(state.canWrite)
        XCTAssertTrue(state.canSaveISO)
        state.reduce(.requestErase)
        XCTAssertEqual(state.pendingErase, usb)

        state.reduce(.openSystem(OtherSystem(id: "raw", name: "Raw", from: "example.org", file: "raw.img")))
        XCTAssertFalse(state.canSaveISO)
        XCTAssertNil(state.reduce(.saveISO(URL(fileURLWithPath: "/tmp/raw.iso"))))
    }

    func testRefusedBootablesLinkSelectsNothing() {
        var state = FlowState()
        state.reduce(.bootablesRefused("nope"))
        XCTAssertEqual(state.linkError, "nope")
        XCTAssertEqual(state.step, .choose)
        XCTAssertNil(state.request)
    }

    func testBuildRequestFile() throws {
        let dir = try Fixture.temporaryDirectory()
        let good = dir.appendingPathComponent("build-request.json")
        try #"{"schemaVersion":1,"image":"ghcr.io/tuna-os/yellowfin:kde","options":{"outputFilename":"yellowfin-kde.iso"}}"#
            .write(to: good, atomically: true, encoding: .utf8)
        XCTAssertEqual(try BuildRequestFile.load(good), .request(url: good, summary: "yellowfin:kde", outputFilename: "yellowfin-kde.iso"))

        let bad = dir.appendingPathComponent("other.json")
        try #"{"schemaVersion":2,"image":"x"}"#.write(to: bad, atomically: true, encoding: .utf8)
        XCTAssertThrowsError(try BuildRequestFile.load(bad)) {
            XCTAssertEqual(($0 as? HelperFailure)?.message, Strings.requestUnreadable)
        }
    }

    func testByteFormattingIsNumeric() {
        XCTAssertFalse(Format.bytes(0).contains("Zero"), Format.bytes(0))
        XCTAssertTrue(Format.bytes(32_010_928_128).contains("32"), Format.bytes(32_010_928_128))
    }

    // MARK: Links (--target / tunaos-media-writer://)

    private func link(_ id: String, cell: String = "", digest: String = "") -> FlowAction {
        .openTarget(LaunchLink.Link(target: id, cell: cell, digest: digest))
    }

    func testLinkBeforeCatalogOpensOnDestinationOnceLoaded() throws {
        var state = FlowState()
        state.reduce(.reloadCatalog)
        XCTAssertNil(state.reduce(link("yellowfin:kde:linux/amd64")))
        XCTAssertEqual(state.step, .choose)
        XCTAssertEqual(state.pendingLink, LaunchLink.Link(target: "yellowfin:kde:linux/amd64"))
        XCTAssertNil(state.reduce(.catalogLoaded(try Fixture.catalog)), "a link never starts a job")
        XCTAssertNil(state.pendingLink)
        XCTAssertEqual(state.step, .destination)
        XCTAssertEqual(state.source, .target(try XCTUnwrap(state.catalog?.targets.first { $0.id == "yellowfin:kde:linux/amd64" })))
        XCTAssertEqual(state.desktopID, "kde")
        XCTAssertEqual(state.baseID, "yellowfin")
        XCTAssertNil(state.job)
        state.reduce(.back)
        XCTAssertEqual(state.step, .choose)
        XCTAssertEqual(state.selectedTarget?.id, "yellowfin:kde:linux/amd64", "step 1 shows what the link picked")
    }

    func testLinkKeepsTheExactTarget() throws {
        var state = try loaded()
        state.reduce(link("yellowfin:gnome-nvidia:linux/amd64"))
        XCTAssertEqual(state.step, .destination)
        guard case .target(let target)? = state.source else { return XCTFail("no target source") }
        XCTAssertEqual(target.id, "yellowfin:gnome-nvidia:linux/amd64", "not the standard/generic sibling")
        state.reduce(link("yellowfin:gnome:linux/arm64"))
        XCTAssertEqual(state.platform, "linux/arm64")
        guard case .target(let arm)? = state.source else { return XCTFail("no target source") }
        XCTAssertEqual(arm.id, "yellowfin:gnome:linux/arm64")
    }

    func testUnknownOrInvalidLinkSelectsNothing() throws {
        var state = try loaded()
        state.reduce(link("yellowfin:cosmic:linux/amd64"))
        XCTAssertEqual(state.step, .choose)
        XCTAssertNil(state.request)
        XCTAssertEqual(state.linkError, Strings.linkUnknownTarget)
        state.reduce(.dismissLinkError)
        XCTAssertNil(state.linkError)
        state.reduce(.linkRejected)
        XCTAssertEqual(state.linkError, Strings.linkInvalid)
        XCTAssertEqual(state.step, .choose)
        XCTAssertEqual(state.selectedTarget?.id, "yellowfin:gnome:linux/amd64")
    }

    /// A cell outside the registry and organization of the catalog image is
    /// refused at once, before the user picks a drive.
    func testForeignCellIsRefusedBeforeTheDrivePick() throws {
        var state = try loaded()
        state.reduce(link("yellowfin:kde:linux/amd64", cell: "evil.example/x/y:1"))
        XCTAssertEqual(state.step, .choose)
        XCTAssertNil(state.request)
        XCTAssertEqual(state.linkError, Strings.linkInvalid)
    }

    func testLinkNeverInterruptsAJob() throws {
        var state = try atDestination()
        state.reduce(.saveISO(URL(fileURLWithPath: "/tmp/x.iso")))
        XCTAssertEqual(state.step, .progress)
        state.reduce(link("yellowfin:kde:linux/amd64"))
        XCTAssertEqual(state.step, .progress)
        XCTAssertEqual(state.linkError, Strings.linkBusy)
        XCTAssertEqual(state.job?.buildArguments(output: "o").dropFirst(2).first, "yellowfin:gnome:linux/amd64")
        state.reduce(.finished(.savedISO(URL(fileURLWithPath: "/tmp/x.iso"))))
        state.reduce(link("yellowfin:kde:linux/amd64"))
        XCTAssertEqual(state.step, .destination, "from Done straight to the linked system")
        XCTAssertNil(state.outcome)
    }

    // MARK: Cell links (…&cell=REF&digest=sha256:…)

    private let cellRef = "ghcr.io/tuna-os/installer-medium:yellowfin-kde"
    private let cellDigest = "sha256:" + String(repeating: "ab", count: 32)

    func testCellLinkStagesTheCellWithMediumNotABuild() throws {
        var state = try loaded()
        XCTAssertNil(state.reduce(link("yellowfin:kde:linux/amd64", cell: cellRef, digest: cellDigest)),
                     "a cell link never starts a job either")
        XCTAssertEqual(state.step, .destination)
        let target = try XCTUnwrap(state.catalog?.targets.first { $0.id == "yellowfin:kde:linux/amd64" })
        XCTAssertEqual(state.source, .cell(target: target, ref: cellRef, digest: cellDigest))
        XCTAssertEqual(state.defaultISOFilename, "staged.img")

        XCTAssertNil(state.reduce(.saveISO(URL(fileURLWithPath: "/tmp/x.iso"))), "a cell is not saved as an ISO")
        XCTAssertEqual(state.step, .destination)

        state.reduce(.drivesUpdated([usb]))
        state.reduce(.requestErase)
        guard case .startJob(let job)? = state.reduce(.confirmErase) else { return XCTFail("no job") }
        XCTAssertEqual(job.buildArguments(output: "/c/staged.img"),
                       ["medium", "--cell", cellRef, "--out", "/c/staged.img"])

        // medium reports only `download`: it fills the bar up to the write.
        state.reduce(.helperEvent(.progress(ProgressEvent(phase: "download", current: 1, total: 1, unit: "bytes"))))
        XCTAssertEqual(state.fraction!, 0.65, accuracy: 0.0001)
    }

    func testBackFromACellLinkDropsTheCell() throws {
        var state = try loaded()
        state.reduce(link("yellowfin:kde:linux/amd64", cell: cellRef))
        state.reduce(.back)
        XCTAssertEqual(state.step, .choose)
        XCTAssertEqual(state.selectedTarget?.id, "yellowfin:kde:linux/amd64")
        state.reduce(.continueToDestination)
        guard case .target? = state.source else { return XCTFail("Continue on step 1 builds the target") }
    }

    func testCellLinkBeforeCatalogKeepsItsCell() throws {
        var state = FlowState()
        state.reduce(.reloadCatalog)
        state.reduce(link("yellowfin:kde:linux/amd64", cell: cellRef, digest: cellDigest))
        state.reduce(.catalogLoaded(try Fixture.catalog))
        XCTAssertEqual(state.step, .destination)
        guard case .cell(_, let ref, let digest)? = state.source else { return XCTFail("cell lost") }
        XCTAssertEqual(ref, cellRef)
        XCTAssertEqual(digest, cellDigest)
    }

    // A target with a pinned installer image stages the prepared image
    // instead of building one, exactly like a deep link's cell: the picker
    // never asks the user to choose. The pin values are Ohio's published
    // installer image (image-installer run 49049779386).
    func testPinnedTargetStagesItsCellWithoutALink() {
        let pin = Catalog.InstallerPin(
            ref: "ghcr.io/tuna-os/ohio-installer:ohio-tuna-20261213",
            manifestDigest: "sha256:a886d4719f2a6384989471762e52c4cebaa63d3c1d4ab47085bbebd99ec8a7ed",
            sha256: "sha256:327cabd40d2e7fac48affaad686b49639bcfbfb0547bbae4c1a573e070dc9921",
            sizeBytes: 22_579_003_904,
            receiptDigest: "sha256:111da880268b37131ffcff2c08de15b66c895ce835e00670c0b59b428ad964f6",
            cosignIdentity: "https://github.com/tuna-os/tunaOS/.github/workflows/image-installer.yml@c8eb42170503ea21e9f3d93e373df78ec612906f")
        let ohio = Catalog.Target(
            id: "ohio:tuna:linux/amd64", base: "ohio", desktop: "tuna", platform: "linux/amd64",
            image: "ghcr.io/tuna-os/ohio:stable", installer: pin)
        let plain = Catalog.Target(
            id: "bonito:gnome:linux/amd64", base: "bonito", desktop: "gnome", platform: "linux/amd64",
            image: "ghcr.io/tuna-os/bonito:gnome")
        var state = FlowState()
        state.reduce(.catalogLoaded(Catalog(
            snapshotDigest: nil, defaultTarget: "ohio:tuna:linux/amd64",
            desktops: [.init(id: "tuna", label: "Tuna Desktop", description: nil),
                       .init(id: "gnome", label: "GNOME", description: nil)],
            bases: [.init(id: "ohio", label: "GNOME OS"), .init(id: "bonito", label: "Fedora 44")],
            targets: [ohio, plain])))
        XCTAssertEqual(state.selectedTarget?.id, "ohio:tuna:linux/amd64")
        XCTAssertEqual(state.source, .cell(target: ohio, ref: pin.ref, digest: pin.manifestDigest))
        XCTAssertEqual(state.defaultISOFilename, "staged.img")
        guard let source = state.source else { return XCTFail("no source") }
        XCTAssertEqual(
            Job(source: source, destination: .drive(usb)).buildArguments(output: "/c/staged.img"),
            ["medium", "--cell", pin.ref, "--out", "/c/staged.img"],
            "a pinned target is staged with medium, not built")
        state.reduce(.selectDesktop("gnome"))
        state.reduce(.selectBase("bonito"))
        XCTAssertEqual(state.source, .target(plain))
    }
}
