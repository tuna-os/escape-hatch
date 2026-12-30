import AppKit
import MediaWriterCore
import SwiftUI

/// The only screen when the organization's policy turns off both modes
/// (DisableMigrate and DisableWriteMedia). It offers nothing but Quit.
struct TurnedOffView: View {
    var body: some View {
        StatusPage(symbol: "lock", title: Text(ManagedPolicy.appTurnedOffTitle),
                   message: Text(ManagedPolicy.appTurnedOffDetail)) {
            Button(Strings.quitButton) { NSApplication.shared.terminate(nil) }
                .primaryAction()
            ManagedNote()
        }
    }
}

/// A quiet line that tells the user an organization manages this app.
struct ManagedNote: View {
    var body: some View {
        Label(ManagedPolicy.managedNote, systemImage: "building.2")
            .font(.caption)
            .foregroundStyle(.secondary)
            .accessibilityElement(children: .combine)
    }
}
