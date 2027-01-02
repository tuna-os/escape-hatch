import MediaWriterCore
import SwiftUI

struct ContentView: View {
    @EnvironmentObject var flow: InstallFlowViewModel
    @EnvironmentObject private var app: AppModeModel
    @Environment(\.hardware) private var hardware

    var body: some View {
        Group {
            switch flow.step {
            case .welcome:
                // Only for the moment before the catalog is loaded.
                LoadingPage(title: Text(Strings.loadingCatalog))
            case .catalog:
                CatalogView()
            case .options:
                OptionsView()
            case .diskSlider, .installing:
                InstallProgressView()
            case .recoveryWalkthrough:
                RecoveryWalkthroughView()
            case .done:
                // The recovery screen's button only moves here; it does not
                // shut the Mac down. So this screen says what to do next, in
                // full: the steps of the last screen are no longer in sight.
                StatusPage(windowTitle: Strings.movePageTitle, symbol: "checkmark", tint: .green,
                           title: Text(Strings.moveDoneTitle), message: Text(Strings.moveDoneBody(name: name))) {
                    quit
                }
            case .failed(let reason):
                // The reason is backend text for a bug report, not for the
                // user to act on. It sits one click away, selectable.
                StatusPage(windowTitle: Strings.movePageTitle, symbol: "minus.circle.fill",
                           title: Text(Strings.moveFailedTitle(name: name)), message: Text(verbatim: "\(Strings.moveFailedBody)\n\n\(HelpRequest.installSafety(flow))")) {
                    HelpButton {
                        HelpRequest.install(flow)
                    } report: {
                        .install(flow, check: app.compatibility(hardware: hardware), hardware: hardware)
                    }
                    DetailsButton(text: reason)
                    ReportButton {
                        .install(flow, check: app.compatibility(hardware: hardware), hardware: hardware)
                    }
                    quit
                }
            }
        }
        // A crossfade rather than a hard cut. macOS assistants transition; a
        // full-window instant swap reads as a page load, which is a large part
        // of why this app felt like a website in a window.
        .animation(.easeInOut(duration: 0.18), value: flow.step)
        .onAppear { flow.startE2EDriveIfEnabled() }
    }

    private var name: String { flow.selectedTitle ?? Strings.newSystem }

    private var quit: some View {
        Button(Strings.quitButton) { NSApp.terminate(nil) }
            .secondaryAction()
    }
}
