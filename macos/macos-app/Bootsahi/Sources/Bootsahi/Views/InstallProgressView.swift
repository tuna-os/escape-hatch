import MediaWriterCore
import SwiftUI

/// Renders backend progress messages, and whatever ask (if any) is currently
/// outstanding. Covers both the .diskSlider step (the backend's first `size`
/// ask, for the APFS resize) and .installing (everything after) — in practice
/// they're the same screen, since asks of any kind can arrive at any point in
/// the backend's own flow.
struct InstallProgressView: View {
    @EnvironmentObject var flow: InstallFlowViewModel
    @State private var showLog: Bool

    /// `previewShowLog` opens the details for the documentation screenshot,
    /// so that the picture shows the log that the walkthrough describes.
    init(previewShowLog: Bool = false) {
        _showLog = State(initialValue: previewShowLog)
    }

    private var name: String { flow.selectedEntry?.title ?? Strings.newSystem }

    var body: some View {
        if let ask = flow.pendingAsk {
            WizardPage(windowTitle: Strings.movePageTitle, title: Text(ask.prompt)) {
                VStack(spacing: Metrics.groupSpacing) {
                    // A new ask is a new view: its answer starts from its own
                    // default, never from the last answer.
                    AskView(ask: ask) { flow.answer($0) }
                        .id(ask.id)
                    details
                }
            }
        } else if flow.step == .diskSlider {
            // The backend has not run yet: a spinner here would say that the
            // move already runs.
            StatusPage(windowTitle: Strings.movePageTitle, symbol: "laptopcomputer",
                       title: Text(Strings.moveConfirmTitle), message: Text(Strings.moveConfirmBody(name: name)),
                       back: { flow.backToOptions() }) {
                Button(Strings.moveStart(name: name)) { flow.startBundledBackend() }
                    .primaryAction()
            }
        } else {
            WizardPage(windowTitle: Strings.movePageTitle, title: Text(Strings.moveRunning(name: name))) {
                VStack(spacing: Metrics.itemSpacing) {
                    // The backend reports no completion fraction, so the bar
                    // shows only that work goes on. The backend's own wording
                    // stays in the log.
                    ProgressView()
                        .progressViewStyle(.linear)
                    Text(InstallStage.current(in: flow.log))
                    Text(Strings.moveRunningHint)
                        .font(.callout)
                        .foregroundStyle(.secondary)
                    details
                        .padding(.top, Metrics.itemSpacing)
                }
            }
        }
    }

    private var details: some View {
        DisclosureGroup(Strings.showDetails, isExpanded: $showLog) {
            logSection
                .padding(.top, Metrics.rowSpacing)
        }
    }

    @ViewBuilder
    private var logSection: some View {
        if showLog {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 2) {
                    ForEach(Array(flow.log.enumerated()), id: \.offset) { _, msg in
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            // Level as a symbol as well as a colour: colour
                            // alone fails for the ~8% of men with a colour
                            // vision deficiency, and red-vs-green is exactly
                            // the distinction that matters in an install log.
                            Image(systemName: symbol(for: msg.level))
                                .font(.caption2)
                                .foregroundStyle(style(for: msg.level))
                                .accessibilityHidden(true)
                            Text(msg.text)
                                .font(.system(.caption, design: .monospaced))
                                .textSelection(.enabled)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
                .padding(Metrics.rowSpacing)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .frame(height: 220)
            .cardSurface()
        }
    }

    private func symbol(for level: MessageLevel) -> String {
        switch level {
        case .error: return "xmark.circle.fill"
        case .warning: return "exclamationmark.triangle.fill"
        case .success: return "checkmark.circle.fill"
        case .progress, .info, .message: return "arrow.right.circle"
        case .question, .prompt, .choice: return "questionmark.circle"
        case .plain: return "circle"
        }
    }

    private func style(for level: MessageLevel) -> Color {
        switch level {
        case .error: return .red
        case .warning: return .orange
        case .success: return .green
        case .progress, .info, .message: return .accentColor
        default: return .secondary
        }
    }
}

// MARK: - Asks

private struct AskView: View {
    let ask: BackendAsk
    let respond: (JSONValue?) -> Void

    @State private var sizeBytes: Double = 0
    @State private var textValue: String = ""
    @State private var choice: String?

    var body: some View {
        // The page's title asks the question.
        VStack(spacing: Metrics.groupSpacing) {
            switch ask.kind {
            case .choice:
                choicePicker

            case .yesno:
                // macOS order: Cancel leading, the default button trailing.
                HStack(spacing: Metrics.itemSpacing) {
                    Button("Cancel") { respond(.bool(false)) }
                        .secondaryAction()
                        .keyboardShortcut(.cancelAction)
                    Button("Continue") { respond(.bool(true)) }.primaryAction()
                }

            case .size:
                sizeSlider

            case .password, .input:
                HStack(spacing: Metrics.itemSpacing) {
                    Group {
                        if ask.kind == .password {
                            SecureField("Password", text: $textValue)
                        } else {
                            TextField("Answer", text: $textValue)
                        }
                    }
                    .textFieldStyle(.roundedBorder)
                    // VoiceOver reads the question, not a bare "text field".
                    .accessibilityLabel(Text(ask.prompt))
                    .frame(maxWidth: 280)
                    Button("Continue") { respond(.string(textValue)) }.primaryAction()
                }

            case .continueAck:
                Button("Continue") { respond(.null) }.primaryAction()
            }
        }
        .onAppear(perform: seedDefaults)
    }

    private var choicePicker: some View {
        // Radio buttons rather than a row of push buttons: these are mutually
        // exclusive choices the user reviews before committing, which is
        // exactly what `.radioGroup` means on macOS. A row of buttons instead
        // fires an irreversible action on first click, with no chance to read
        // the other options first.
        VStack(spacing: Metrics.groupSpacing) {
            Picker(ask.prompt, selection: $choice) {
                ForEach(sortedOptions, id: \.key) { key, label in
                    Text(label).tag(String?.some(key))
                }
            }
            .pickerStyle(.radioGroup)
            .labelsHidden()
            .padding(Metrics.sectionSpacing)
            .frame(maxWidth: .infinity, alignment: .leading)
            .cardSurface()

            Button("Continue") {
                if let choice { respond(.string(choice)) }
            }
            .primaryAction()
            .disabled(choice == nil)
        }
    }

    /// The size ask carries real byte counts (`min`/`max`/`total`), and the
    /// previous version ignored them: it showed a 0–100 percentage and sent the
    /// literal string "50%". That is not a rendering shortcut, it is a wrong
    /// answer on the wire — this ask is the APFS resize, so the number decides
    /// how much of the user's disk macOS keeps.
    private var sizeSlider: some View {
        VStack(spacing: Metrics.groupSpacing) {
            VStack(alignment: .leading, spacing: Metrics.itemSpacing) {
            HStack(alignment: .firstTextBaseline) {
                Text(format(Int64(sizeBytes)))
                    .font(.title2.weight(.medium).monospacedDigit())
                Text("for the new system")
                    .foregroundStyle(.secondary)
                Spacer(minLength: 0)
                if let total = ask.total {
                    Text("\(format(total - Int64(sizeBytes))) left for macOS")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .monospacedDigit()
                }
            }

            Slider(
                value: $sizeBytes,
                in: Double(ask.min ?? 0)...Double(max(ask.max ?? 1, (ask.min ?? 0) + 1))
            ) {
                Text("Space for the new system")
            } minimumValueLabel: {
                Text(format(ask.min ?? 0)).font(.caption).foregroundStyle(.secondary)
            } maximumValueLabel: {
                Text(format(ask.max ?? 0)).font(.caption).foregroundStyle(.secondary)
            }
            .labelsHidden()
            }
            .padding(Metrics.sectionSpacing)
            .cardSurface()

            Button("Continue") { respond(.int(Int64(sizeBytes))) }
                .primaryAction()
        }
    }

    private func seedDefaults() {
        switch ask.kind {
        case .size:
            // Prefer the backend's own default; fall back to the low end rather
            // than the midpoint, because the conservative choice is the one that
            // leaves the user's existing macOS install the most room.
            switch ask.defaultValue {
            case .int(let v): sizeBytes = Double(v)
            case .double(let v): sizeBytes = v
            default: sizeBytes = Double(ask.min ?? 0)
            }
        case .choice:
            choice = ask.defaultValue?.stringValue ?? sortedOptions.first?.key
        case .input:
            textValue = ask.defaultValue?.stringValue ?? ""
        default:
            break
        }
    }

    private func format(_ bytes: Int64) -> String {
        let f = ByteCountFormatter()
        f.countStyle = .file
        f.allowedUnits = [.useGB, .useTB]
        return f.string(fromByteCount: bytes)
    }

    private var sortedOptions: [(key: String, value: String)] {
        (ask.options ?? [:]).sorted { $0.key < $1.key }
    }
}
