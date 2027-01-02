import MediaWriterCore
import SwiftUI
import UniformTypeIdentifiers

/// The last page before the install backend starts: what can be lost, what to
/// copy, and a confirmed copy or a waiver. Neither choice is preselected.
struct BackupConfirmView: View {
    @EnvironmentObject var flow: InstallFlowViewModel
    @State private var goBackSaveNote: String?

    private var name: String { flow.selectedTitle ?? Strings.newSystem }

    var body: some View {
        WizardPage(windowTitle: Strings.movePageTitle,
                   title: Text(Strings.moveConfirmTitle),
                   subtitle: Text(Strings.moveConfirmBody(name: name)),
                   back: { flow.backToOptions() }) {
            VStack(alignment: .leading, spacing: Metrics.itemSpacing) {
                Label {
                    Text(BackupAnswer.warning)
                } icon: {
                    Image(systemName: "exclamationmark.triangle")
                        .foregroundStyle(.orange)
                }
                ForEach(BackupAnswer.checklist, id: \.self) { Text($0) }

                Picker(BackupAnswer.question, selection: choice) {
                    Text(BackupAnswer.haveChoice).tag(BackupAnswer.State?.some(.confirmed))
                    Text(BackupAnswer.waiveChoice).tag(BackupAnswer.State?.some(.waived))
                }
                .pickerStyle(.radioGroup)
                .labelsHidden()
                .accessibilityLabel(Text(BackupAnswer.question))

                switch flow.backup.state {
                case .confirmed:
                    TextField(BackupAnswer.locationQuestion, text: $flow.backup.location,
                              prompt: Text(BackupAnswer.locationQuestion))
                        .labelsHidden()
                        .textFieldStyle(.roundedBorder)
                        .accessibilityLabel(Text(BackupAnswer.locationQuestion))
                    Toggle(BackupAnswer.openedStatement, isOn: $flow.backup.opened)
                        .accessibilityLabel(Text(BackupAnswer.openedStatement))
                case .waived:
                    Text(BackupAnswer.consequence)
                case .notAnswered:
                    EmptyView()
                }

                Divider()
                HStack {
                    Button(Strings.goBackSaveButton, action: saveGoBackSheet)
                        .accessibilityLabel(Text(Strings.goBackSaveButton))
                    Text(goBackSaveNote ?? Strings.goBackSaveHint)
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
            }
            .fixedSize(horizontal: false, vertical: true)
            .padding(Metrics.sectionSpacing)
            .frame(maxWidth: .infinity, alignment: .leading)
            .cardSurface()
        } actions: {
            Button(Strings.moveStart(name: name)) { flow.startBundledBackend() }
                .primaryAction()
                .disabled(!flow.backup.isAnswered)
                .accessibilityLabel(Text(Strings.moveStart(name: name)))
        }
    }

    private func saveGoBackSheet() {
        let result = GoBackSheet.save(text: GoBackSheet.text(target: name), pick: {
            let panel = NSSavePanel()
            panel.nameFieldStringValue = GoBackSheet.filename
            panel.allowedContentTypes = [.plainText]
            panel.canCreateDirectories = true
            guard panel.runModal() == .OK else { return nil }
            return panel.url
        })
        switch result {
        case .saved: goBackSaveNote = Strings.goBackSaved
        case .failed: goBackSaveNote = Strings.goBackSaveFailed
        case .cancelled: break
        }
    }

    /// The radio group has no button for "not answered".
    private var choice: Binding<BackupAnswer.State?> {
        Binding(
            get: { flow.backup.state == .notAnswered ? nil : flow.backup.state },
            set: { flow.backup.state = $0 ?? .notAnswered }
        )
    }
}
