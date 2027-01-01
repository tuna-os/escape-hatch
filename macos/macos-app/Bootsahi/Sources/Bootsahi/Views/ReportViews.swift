import AppKit
import MediaWriterCore
import SwiftUI
import UniformTypeIdentifiers

/// "Make a Report" on a failure screen. The app sends nothing: the person
/// reads the text, saves it and attaches it to an issue.
struct ReportButton: View {
    let make: @MainActor () -> DiagnosticReport
    @State private var report: DiagnosticReport? = nil

    var body: some View {
        Button(Strings.reportButton) { report = make() }
            .secondaryAction()
            .sheet(item: $report) { ReportSheet(report: $0) }
    }
}

/// The exact text of the report, with Save and a link to a new issue.
struct ReportSheet: View {
    let report: DiagnosticReport
    @Environment(\.dismiss) private var dismiss
    @State private var saveFailed = false

    var body: some View {
        VStack(spacing: 0) {
            Text(Strings.reportNote)
                .font(.callout)
                .fixedSize(horizontal: false, vertical: true)
                .padding(Metrics.itemSpacing)
            Divider()
            ScrollView {
                Text(verbatim: report.text)
                    .font(.callout.monospaced())
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(Metrics.sectionSpacing)
            }
            Divider()
            HStack {
                Button(Strings.openIssueButton) { NSWorkspace.shared.open(DiagnosticReport.issueURL) }
                Spacer()
                Button(Strings.closeButton) { dismiss() }
                    .keyboardShortcut(.cancelAction)
                Button(Strings.saveReportButton, action: save)
                    .keyboardShortcut(.defaultAction)
            }
            .padding(Metrics.itemSpacing)
        }
        .frame(width: 480, height: 460)
        .alert(Strings.reportSaveFailed, isPresented: $saveFailed) {
            Button("OK", role: .cancel) {}
        }
    }

    private func save() {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = DiagnosticReport.filename
        panel.allowedContentTypes = [.plainText]
        panel.canCreateDirectories = true
        let handle: (NSApplication.ModalResponse) -> Void = { response in
            guard response == .OK, let url = panel.url else { return }
            do {
                try report.save(to: url)
            } catch {
                saveFailed = true
            }
        }
        if let window = NSApp.keyWindow {
            panel.beginSheetModal(for: window, completionHandler: handle)
        } else {
            handle(panel.runModal())
        }
    }
}
