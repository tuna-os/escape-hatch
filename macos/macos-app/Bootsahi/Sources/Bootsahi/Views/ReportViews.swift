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

/// "Get Help" on a failure screen. The app sends nothing: the person reads the
/// draft of an issue and opens it on GitHub, or saves it to send later.
struct HelpButton: View {
    let make: @MainActor () -> HelpDraft
    let report: @MainActor () -> DiagnosticReport
    @State private var draft: HelpDraft? = nil

    var body: some View {
        Button(HelpText.button) { draft = make() }
            .secondaryAction()
            .sheet(item: $draft) { HelpSheet(draft: $0, report: report) }
    }
}

extension HelpDraft: Identifiable {
    var id: String { text }
}

/// The whole draft, what to do without a GitHub account, and how to send it later.
struct HelpSheet: View {
    let draft: HelpDraft
    let report: @MainActor () -> DiagnosticReport
    @Environment(\.dismiss) private var dismiss
    @State private var reportToShow: DiagnosticReport? = nil
    @State private var saveFailed = false

    var body: some View {
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: Metrics.itemSpacing) {
                    Text(HelpText.intro)
                    Text(HelpText.noAccountSteps)
                    Text(HelpText.sendLater)
                    Button(Strings.reportButton) { reportToShow = report() }
                        .secondaryAction()
                    Text(verbatim: draft.text)
                        .font(.callout.monospaced())
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(Metrics.itemSpacing)
                        .background(Color.secondary.opacity(0.12), in: RoundedRectangle(cornerRadius: 6))
                }
                .font(.callout)
                .fixedSize(horizontal: false, vertical: true)
                .padding(Metrics.sectionSpacing)
            }
            Divider()
            HStack {
                Button(HelpText.openButton) { NSWorkspace.shared.open(draft.url) }
                Spacer()
                Button(Strings.closeButton) { dismiss() }
                    .keyboardShortcut(.cancelAction)
                Button(HelpText.saveButton, action: save)
                    .keyboardShortcut(.defaultAction)
            }
            .padding(Metrics.itemSpacing)
        }
        .frame(width: 520, height: 560)
        .sheet(item: $reportToShow) { ReportSheet(report: $0) }
        .alert(HelpText.saveFailed, isPresented: $saveFailed) {
            Button("OK", role: .cancel) {}
        }
    }

    private func save() {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = HelpRequest.filename
        panel.allowedContentTypes = [.plainText]
        panel.canCreateDirectories = true
        let handle: (NSApplication.ModalResponse) -> Void = { response in
            guard response == .OK, let url = panel.url else { return }
            do {
                try Data(draft.fileText.utf8).write(to: url, options: .atomic)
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
