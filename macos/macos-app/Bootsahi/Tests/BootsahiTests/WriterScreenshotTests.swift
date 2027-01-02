import AppKit
import CryptoKit
import SwiftUI
import XCTest
@testable import Bootsahi
@testable import MediaWriterCore

/// Pictures of the USB writer for the install guide on tunaos.org.
///
/// These show the whole window, with its title bar, its Back button and the
/// erase question, because the guide points at them. So the app's own root
/// view runs in a window and the window server makes the picture. A process
/// may always capture its own windows.
///
/// The systems are entries of the Bootables catalog and the drives are test
/// data. Nothing is downloaded but the logos, and nothing is written.
///
/// Opt-in like `ScreenshotCaptureTests`, and it writes to the same directory.
@MainActor
final class WriterScreenshotTests: XCTestCase {

    private static let picked = "tuna-os/bonito-gnome"

    /// brand/ at the root of the repository.
    private static let brand: URL = {
        var root = Fixture.fakeHelper
        for _ in 0..<5 { root.deleteLastPathComponent() }
        return root.appendingPathComponent("brand", isDirectory: true)
    }()

    func testCaptureWriter() async throws {
        guard let dir = ProcessInfo.processInfo.environment["BOOTSAHI_CAPTURE_DIR"] else {
            throw XCTSkip("BOOTSAHI_CAPTURE_DIR not set — capture is opt-in")
        }
        let out = URL(fileURLWithPath: dir, isDirectory: true)
        try FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
        NSApplication.shared.setActivationPolicy(.regular)
        NSApplication.shared.finishLaunching()
        NSApplication.shared.activate(ignoringOtherApps: true)

        let client = Fixture.client()
        let drives = try await client.drives(exclude: nil)
        let listings = try await Self.listings(client)
        try await loadLogos(of: listings)

        // The start screen, with a funnel that can send but never does.
        let suites = ["start", "question"].map { "org.tunaos.tests.writer.\($0).\(UUID().uuidString)" }
        let answered = try XCTUnwrap(UserDefaults(suiteName: suites[0]))
        let unanswered = try XCTUnwrap(UserDefaults(suiteName: suites[1]))
        defer { zip(suites, [answered, unanswered]).forEach { $1.removePersistentDomain(forName: $0) } }
        let answeredFunnel = Funnel(defaults: answered, transport: { _ in })
        answeredFunnel.setEnabled(false)
        let unansweredFunnel = Funnel(defaults: unanswered, transport: { _ in })
        XCTAssertTrue(unansweredFunnel.shouldAsk)
        try await capture(FlowState(), "writer-0-start", to: out, screen: .chooser, funnel: answeredFunnel)
        try await capture(FlowState(), "writer-0-funnel-question", to: out, screen: .chooser,
                          funnel: unansweredFunnel, consentQuestion: true)

        var list = FlowState()
        list.reduce(.catalogLoaded(try Fixture.catalog))
        list.reduce(.listingsLoaded(listings))
        try await capture(list, "writer-1-choose", to: out)

        var system = list
        system.reduce(.selectListing(Self.picked))
        try await capture(system, "writer-2-system", to: out)

        try await capture(list, "writer-2-own-image", to: out, ownImage: true)

        var destination = system
        // An Intel or AMD stick gets the TunaOS installer.
        destination.reduce(.openBootables(listing: Self.picked, displayName: "Bonito GNOME", signedBy: "tuna-os/tunaOS",
                                          installer: true))
        destination.reduce(.drivesUpdated(drives))
        try await capture(destination, "writer-3-destination", to: out)
        try await capture(destination, "writer-4-erase", to: out, eraseDrive: try XCTUnwrap(drives.first))

        var job = destination
        job.reduce(.selectDrive(drives.first?.id))
        job.reduce(.requestErase)
        job.reduce(.confirmErase)
        XCTAssertEqual(job.step, .progress)
        job.reduce(.helperEvent(.progress(ProgressEvent(
            phase: "download", current: 1_100_000_000, total: 2_600_000_000, unit: "bytes"))))
        try await capture(job, "writer-5-downloading", to: out)
        job.reduce(.helperEvent(.progress(ProgressEvent(phase: "erofs", current: 1, total: 2, unit: "steps"))))
        try await capture(job, "writer-6-building", to: out)
        job.reduce(.helperEvent(.progress(ProgressEvent(
            phase: "write", current: 2_300_000_000, total: 3_200_000_000, unit: "bytes"))))
        try await capture(job, "writer-7-writing", to: out)
        job.reduce(.finished(.wroteDrive(try XCTUnwrap(drives.first))))
        try await capture(job, "writer-8-done", to: out)

        // The failure screens, and the report that they make.
        var failed = destination
        failed.reduce(.selectDrive(drives.first?.id))
        failed.reduce(.requestErase)
        failed.reduce(.confirmErase)
        failed.reduce(.failed(.helperStopped, message: Strings.helperStoppedUnexpectedly))
        try await capture(failed, "writer-report-1-write-failed", to: out)
        try await capture(failed, "writer-report-2-install-failed", to: out, installFailed: true)
        let hardware = HardwareGate.Status.supported(try XCTUnwrap(SupportedModels.bundled()?.models.first))
        try await capture(failed, "writer-report-3-preview", to: out,
                          report: .write(failed, check: nil, hardware: hardware))

        // The builder, with a system that no test has installed.
        var untested = FlowState()
        untested.reduce(.catalogLoaded(try Fixture.catalog))
        untested.reduce(.selectDesktop("xfce"))
        try await capture(untested, "writer-9-untested-choose", to: out, builder: true)
        untested.reduce(.continueToDestination)
        untested.reduce(.drivesUpdated(drives))
        try await capture(untested, "writer-10-untested-destination", to: out, builder: true)
        try await capture(untested, "writer-11-untested-erase", to: out,
                          eraseDrive: try XCTUnwrap(drives.first), builder: true)
    }

    /// The fake helper's catalog entries, in the order of the real catalog,
    /// with the system that the guide picks.
    private static func listings(_ client: HelperClient) async throws -> [Listing] {
        let all = try await client.listings()
        let model = try XCTUnwrap(all.first { $0.family == "tunaos" })
        let versions = [("gnome", "GNOME", "GNOME on Fedora. You get new versions of apps early."),
                        ("kde", "KDE Plasma", "KDE Plasma on Fedora."),
                        ("niri", "Niri", "Niri on Fedora."),
                        ("xfce", "XFCE", "XFCE on Fedora.")]
        let bonito = versions.map { id, name, summary in
            Listing(listing: "tuna-os/bonito-\(id)", name: "Bonito", variant: name, summary: summary,
                    desktop: id, desktopName: name, base: "Fedora 44",
                    family: model.family, familyName: model.familyName, familySummary: model.familySummary,
                    logo: model.logo, color: model.color)
        }
        return all.filter { $0.family == "universal-blue" } + bonito + all.filter { $0.family == "tunaos" }
    }

    /// Fetches the logos first, so that no picture shows a half-loaded list.
    /// Without a network the app shows letters, so a missing logo is no failure.
    private func loadLogos(of listings: [Listing]) async throws {
        let urls = Set(listings.compactMap { BrandLook.safeLogo($0.logo) })
        // The fish of TunaOS is the same file as brand/icon.svg. Put it where
        // the app keeps the logos that it has loaded, so that the picked
        // system has its logo in each picture.
        if let fish = urls.first(where: { $0.lastPathComponent == "fish.svg" }) {
            let name = SHA256.hash(data: Data(fish.absoluteString.utf8)).map { String(format: "%02x", $0) }.joined()
            let folder = try XCTUnwrap(FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first)
                .appendingPathComponent("org.tunaos.MediaWriter/logos", isDirectory: true)
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try Data(contentsOf: Self.brand.appendingPathComponent("icon.svg"))
                .write(to: folder.appendingPathComponent(name), options: .atomic)
        }
        let end = Date().addingTimeInterval(60)
        while Date() < end, urls.contains(where: { LogoStore.shared.images[$0] == nil }) {
            // Asks again for a logo that failed: GitHub limits a busy runner.
            for url in urls { LogoStore.shared.load(url) }
            try await Task.sleep(nanoseconds: 3_000_000_000)
        }
        for url in urls where LogoStore.shared.images[url] == nil { print("  no logo from \(url)") }
    }

    private func capture(_ state: FlowState, _ name: String, to out: URL, eraseDrive: Drive? = nil,
                         builder: Bool = false, ownImage: Bool = false, installFailed: Bool = false,
                         report: DiagnosticReport? = nil, screen: AppModeModel.Screen? = nil,
                         funnel: Funnel = .unavailable, consentQuestion: Bool = false) async throws {
        let writer = FlowController(client: Fixture.client(), writeMode: .eventsFile,
                                    stagingDirectory: try Fixture.temporaryDirectory(), state: state)
        writer.offersOtherSystems = !builder
        let root = report.map { AnyView(ReportSheet(report: $0)) } ?? AnyView(AppRootView())
        let host = NSHostingView(rootView: root
            .environmentObject(InstallFlowViewModel.fixture(step: installFailed ? .failed("") : .welcome))
            .environmentObject(AppModeModel(screen: screen ?? (installFailed ? .install : .write), funnel: funnel))
            .environmentObject(writer)
            // A listed Mac, not the build machine: the list shows both groups.
            .environment(\.hardware, .supported(try XCTUnwrap(SupportedModels.bundled()?.models.first))))
        // The title, the Back button and the search field live in the title bar.
        if #available(macOS 14.0, *) { host.sceneBridgingOptions = .all }
        let window = ActiveWindow(contentRect: NSRect(x: 0, y: 0, width: 640, height: 720),
                              styleMask: [.titled, .closable, .miniaturizable, .resizable],
                              backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.appearance = NSAppearance(named: .aqua)
        window.contentView = host
        window.setContentSize(NSSize(width: 640, height: 720))
        window.center()
        window.makeKeyAndOrderFront(nil)
        defer {
            if let sheet = window.attachedSheet { window.endSheet(sheet) }
            window.close()
        }
        if let eraseDrive {
            writer.send(.selectDrive(eraseDrive.id))
            writer.send(.requestErase)
            await waitUntil("the erase question") { window.attachedSheet != nil }
            try Self.showAppIcon(in: try XCTUnwrap(window.attachedSheet))
        }
        if consentQuestion {
            await waitUntil("the consent question") { window.attachedSheet != nil }
            try Self.showAppIcon(in: try XCTUnwrap(window.attachedSheet))
        }
        if ownImage {
            let sheet = NSWindow(contentViewController: NSHostingController(
                rootView: OwnImageSheet().environmentObject(writer)))
            sheet.isReleasedWhenClosed = false
            window.beginSheet(sheet, completionHandler: nil)
            await waitUntil("the image fields") { window.attachedSheet != nil }
        }
        // Lets the crossfade and the sheet's animation end.
        try await Task.sleep(nanoseconds: 1_500_000_000)

        // Front to back.
        let windows = [window.attachedSheet, window].compactMap { $0 }
        let image = try XCTUnwrap(Self.picture(of: windows), "\(name): the window server gave no picture")
        XCTAssertGreaterThan(MoveWelcomeTests.ink(image), 0.01, "\(name) rendered blank")
        let png = try XCTUnwrap(NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]))
        try png.write(to: out.appendingPathComponent("\(name).png"))
        if eraseDrive != nil { writer.send(.back) } // stops the drive poll
    }

    /// The erase question shows the app's icon. A test bundle has none and
    /// shows a folder, so put in the picture that build-app.sh makes the
    /// app's icon from.
    private static func showAppIcon(in sheet: NSWindow) throws {
        let icon = try XCTUnwrap(NSImage(contentsOf: brand.appendingPathComponent("icon-192.png")))
        var views = [try XCTUnwrap(sheet.contentView)]
        while let view = views.popLast() {
            if let image = view as? NSImageView { image.image = icon }
            views += view.subviews
        }
    }

    /// A test bundle may not become the active app, and then the window draws
    /// its main button grey, as if it were disabled. This one draws as the
    /// active window, as the app's window does for the person who uses it.
    /// The @objc methods stand in for AppKit's own of the same names.
    private final class ActiveWindow: NSWindow {
        override var isKeyWindow: Bool { true }
        override var isMainWindow: Bool { true }
        @objc func hasKeyAppearance() -> Bool { true }
        @objc func hasMainAppearance() -> Bool { true }
        @objc func _hasActiveAppearance() -> Bool { true }
        @objc func _hasActiveControls() -> Bool { true }
    }

    private static func picture(of windows: [NSWindow]) -> CGImage? {
        var ids = windows.map { UnsafeRawPointer(bitPattern: UInt($0.windowNumber)) }
        guard let array = CFArrayCreate(nil, &ids, ids.count, nil) else { return nil }
        return CGImage(windowListFromArrayScreenBounds: .null, windowArray: array,
                       imageOption: [.boundsIgnoreFraming, .bestResolution])
    }
}
