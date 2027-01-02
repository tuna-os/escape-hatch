import AppKit
import MediaWriterCore
import SwiftUI

@main
struct BootsahiApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @StateObject private var flow: InstallFlowViewModel
    @StateObject private var app: AppModeModel
    @StateObject private var writer: FlowController
    private let options: LaunchOptions

    init() {
        // `--make-startup-disk BSDNAME MOUNTPOINT` (D5, Intel only) runs the
        // startup-disk step with no window and exits. The Intel VM E2E calls it
        // with sudo; see Backend/StartupDisk.swift.
        if let status = StartupDiskCommand.runIfRequested(CommandLine.arguments) {
            exit(status)
        }
        let options = LaunchOptions.parse(CommandLine.arguments)
        self.options = options
        // The organization's managed preferences (configuration profile).
        let policy = ManagedPolicy.read()
        _flow = StateObject(wrappedValue: InstallFlowViewModel(policy: policy))
        // Drive mode (E2EDrive) scripts the Mac install, so it starts there.
        _app = StateObject(wrappedValue: AppModeModel(screen: E2EDrive.isEnabled ? .install : .chooser,
                                                      policy: policy,
                                                      hasInstallBackend: InstallBackend.locate()?.canStart() ?? false,
                                                      funnel: .live()))
        _writer = StateObject(wrappedValue: options.makeWriter())
    }

    var body: some Scene {
        // A single-window assistant, so: one window, no tabs, no "New Window".
        // Leaving the defaults in place gave this app a File > New Window that
        // opened a second, independent installer — a genuinely dangerous
        // affordance for something that repartitions a disk, and the kind of
        // detail that makes an app feel un-Mac precisely because the menus are
        // wrong rather than the pixels. `Window` (not `WindowGroup`) also makes
        // Launch Services deliver a tunaos-media-writer:// link to this one
        // window instead of opening a second one for it.
        Window(Strings.appName, id: "main") {
            AppRootView()
                .environmentObject(flow)
                .environmentObject(app)
                .environmentObject(writer)
                .frame(minWidth: 480, minHeight: 520)
                .onReceive(flow.$step) { appDelegate.moveIsRunning = $0 == .installing }
                .onReceive(writer.$state) { appDelegate.writeIsRunning = $0.step == .progress }
                // CFBundleURLTypes (Packaging/Info.plist) registers the
                // scheme; a link opened while the app runs arrives here too.
                .onOpenURL { app.open(link: $0, writer: writer, install: flow, installStep: flow.step) }
                .task {
                    if let target = options.target {
                        app.open(targetArgument: target, writer: writer, install: flow, installStep: flow.step)
                    }
                    if let migrate = options.migrate {
                        app.open(migrateArgument: migrate, install: flow, installStep: flow.step)
                    }
                }
        }
        .windowResizability(.contentMinSize)
        // The Linux app's window.
        .defaultSize(width: 640, height: 720)
        .commands {
            CommandGroup(replacing: .newItem) {
                Button(Strings.openRequestButton) { app.openingRequest = true }
                    .keyboardShortcut("o")
                    .disabled(app.screen != .write || writer.state.step != .choose || writer.state.catalog == nil)
            }
            // The app has no help book, so macOS's own Help item only says
            // that help isn't available. The guide is the help.
            CommandGroup(replacing: .help) {
                Link(Strings.installDocsLink, destination: Strings.installDocsURL)
                Link(Strings.startFromUSBLink, destination: Strings.startFromUSBURL)
            }
        }
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    /// A job that quitting would stop part way through.
    @MainActor var moveIsRunning = false { didSet { updateCloseButton() } }
    @MainActor var writeIsRunning = false { didSet { updateCloseButton() } }

    /// Closing the only window quits the app, and by then there is no window
    /// left to go back to. So the window can't close while a job runs; Quit
    /// asks.
    @MainActor private func updateCloseButton() {
        let busy = moveIsRunning || writeIsRunning
        for window in NSApp.windows where window.styleMask.contains(.titled) && window.sheetParent == nil {
            if busy { window.styleMask.remove(.closable) } else { window.styleMask.insert(.closable) }
        }
    }

    @MainActor func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard moveIsRunning || writeIsRunning else { return .terminateNow }
        let alert = NSAlert()
        alert.messageText = Strings.quitHeading
        alert.informativeText = moveIsRunning ? Strings.quitMoveBody : Strings.quitWriteBody
        alert.addButton(withTitle: Strings.quitKeep)
        alert.addButton(withTitle: Strings.quitButton).hasDestructiveAction = true
        return alert.runModal() == .alertSecondButtonReturn ? .terminateNow : .terminateCancel
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}

/// The window's content: whichever screen `AppModeModel` says.
struct AppRootView: View {
    @EnvironmentObject private var app: AppModeModel
    @EnvironmentObject private var flow: InstallFlowViewModel
    @EnvironmentObject private var writer: FlowController
    @State private var writerWatch: FunnelWatch?

    /// The picked system, whose look the window takes. Neutral before that.
    private var brand: Listing? {
        switch app.screen {
        case .write: return writer.state.brand
        case .install where flow.step != .welcome && flow.step != .catalog:
            return flow.selectedEntry.flatMap { flow.listing(for: $0, in: writer.state.listings) }
        default: return nil
        }
    }

    var body: some View {
        Group {
            if let move = MoveLaunch.launched {
                // Drive mode only (MoveLaunch): the move flow's first screen.
                MoveWelcomeView(profile: move.0, eligibility: move.1)
            } else {
                screen
            }
        }
        .animation(.easeInOut(duration: 0.18), value: app.screen)
        .branded(brand)
        .environment(\.listings, writer.state.listings)
        // The install list takes its logos from the writer's catalog.
        .onChange(of: app.screen) {
            if $0 == .install { writer.start() }
            // A read that failed (offline) is tried again.
            if $0 == .installCheck || $0 == .install { writer.loadMoves() }
        }
        // The Move list's Bootables names and logos, also for a user who
        // never opens the writer.
        .task { writer.loadMoves() }
        .task {
            // Counting on from an earlier run.
            app.funnel.send(name: "app_open")
            writerWatch = FunnelWatch(app.funnel, state: writer.state)
        }
        .onReceive(writer.$state) { writerWatch?.written($0) }
        .onReceive(flow.$step) { Self.count($0, app.funnel) }
        .onReceive(writer.$moves) { flow.show(moves: $0) }
        .alert(Strings.linkErrorTitle, isPresented: Binding(
            get: { app.linkRefusal != nil },
            set: { if !$0 { app.linkRefusal = nil } })
        ) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(app.linkRefusal ?? "")
        }
    }

    /// The steps of the Mac install that the counts name.
    private static func count(_ step: InstallFlowViewModel.Step, _ funnel: Funnel) {
        switch step {
        case .options: funnel.send(name: "app_image_chosen")
        case .installing: funnel.send(name: "app_keep_chosen") // every move keeps macOS
        case .recoveryWalkthrough, .done: funnel.send(name: "app_move_finished")
        case .failed: funnel.send(name: "app_move_failed")
        case .welcome, .catalog, .diskSlider: break
        }
    }

    @ViewBuilder
    private var screen: some View {
        Group {
            switch app.screen {
            case .chooser: ModeChooserView()
            case .installCheck: InstallCheckView()
            case .install: ContentView()
            case .write: WriteRootView()
            case .turnedOff: TurnedOffView()
            }
        }
    }
}

/// Command-line switches. Apart from `--target`, only development uses them;
/// a user double-clicking the app gets the bundled helper and the password
/// prompt.
struct LaunchOptions: Equatable {
    /// `--fake-helper PATH`: use a protocol-speaking stand-in
    /// (Fixtures/fake-helper.sh). Writes then run unprivileged through the
    /// events-file path, never through the administrator prompt.
    var fakeHelper: URL?
    /// `--catalog-base-url URL`, passed to `helper catalog --base-url`.
    var catalogBaseURL: String?
    /// `--target ID`: open the writer on that catalog target, as a
    /// tunaos-media-writer://build?target=ID link does (helper/PROTOCOL.md).
    var target: String?
    /// `--migrate IMAGE`: open the Mac install on that system, as a
    /// tunaos-media-writer://migrate?image=IMAGE link does (helper/PROTOCOL.md).
    var migrate: String?

    static func parse(_ arguments: [String]) -> LaunchOptions {
        var options = LaunchOptions()
        var iterator = arguments.dropFirst().makeIterator()
        while let arg = iterator.next() {
            switch arg {
            case "--fake-helper":
                options.fakeHelper = iterator.next().map { URL(fileURLWithPath: $0) }
            case "--catalog-base-url":
                options.catalogBaseURL = iterator.next()
            case "--target":
                options.target = iterator.next() ?? "" // missing value: refused, visibly
            case "--migrate":
                options.migrate = iterator.next() ?? "" // missing value: refused, visibly
            default:
                break // AppKit's own -NSDocumentRevisionsDebugMode etc.
            }
        }
        return options
    }

    /// The helper bundled in Contents/MacOS (scripts/build-app.sh puts it
    /// there), staging into the user's Caches.
    @MainActor
    func makeWriter() -> FlowController {
        let helper = fakeHelper
            ?? Bundle.main.url(forAuxiliaryExecutable: "tunaos-media-helper")
            ?? Bundle.main.bundleURL.appendingPathComponent("Contents/MacOS/tunaos-media-helper")
        let caches = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        let writer = FlowController(
            client: HelperClient(executable: helper),
            writeMode: fakeHelper == nil ? .administrator(prompt: Strings.elevationPrompt) : .eventsFile,
            stagingDirectory: caches.appendingPathComponent("org.tunaos.MediaWriter", isDirectory: true)
        )
        writer.catalogBaseURL = catalogBaseURL
        writer.offersOtherSystems = ManagedPolicy.read().allowedImages.isEmpty
        return writer
    }
}
