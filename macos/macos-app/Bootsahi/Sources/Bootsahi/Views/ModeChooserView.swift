import MacMoveCore
import MediaWriterCore
import SwiftUI

/// The first screen: pick a mode. The same two rows, in the same words, as
/// the Linux app's start page; one click opens the mode.
///
/// The hardware gate is on the next page (`InstallCheckView`), like the check
/// that the Linux app runs. Only the organization's policy (ManagedPolicy)
/// turns off a row here.
struct ModeChooserView: View {
    @EnvironmentObject var app: AppModeModel
    @State private var asking = false

    var body: some View {
        WizardPage(title: Text(Strings.startTitle)) {
            VStack(spacing: Metrics.groupSpacing) {
                // No golden path has passed its gate (docs/support-matrix.md). A notice only.
                Text(verbatim: "\(SwitchStrings.notTested). \(SwitchStrings.pathUntestedWarning)")
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
                RowGroup {
                    row(Strings.modeMove, Strings.modeMoveSubtitle, symbol: "laptopcomputer",
                        enabled: !app.policy.disableMigrate) { app.openInstallCheck() }
                    Divider()
                    row(Strings.modeWrite, Strings.modeWriteSubtitle, symbol: "externaldrive",
                        enabled: app.writeChoice == .available) { app.chooseWrite() }
                }
                if app.funnel.available {
                    RowGroup {
                        RowLabel(title: Text(Strings.funnelSwitch), lines: [Strings.funnelSwitchSubtitle]) {
                            RowIcon(symbol: "chart.bar")
                        } trailing: {
                            Toggle(Strings.funnelSwitch, isOn: Binding(
                                get: { app.sharesStepCounts },
                                set: { app.setSharesStepCounts($0) }))
                                .labelsHidden()
                        }
                    }
                }
                if app.policy.isManaged {
                    ManagedNote()
                }
            }
        }
        .onAppear { asking = app.funnel.shouldAsk }
        // Closing the question is a no.
        .alert(Strings.funnelHeading, isPresented: $asking) {
            Button(Strings.funnelNo, role: .cancel) { app.setSharesStepCounts(false) }
            Button(Strings.funnelYes) { app.setSharesStepCounts(true) }
        } message: {
            Text(Strings.funnelBody)
        }
    }

    private func row(_ title: String, _ subtitle: String, symbol: String, enabled: Bool,
                     action: @escaping () -> Void) -> some View {
        NavigationRow(title: Text(title), lines: [enabled ? subtitle : ManagedPolicy.turnedOffText],
                      action: action) {
            RowIcon(symbol: enabled ? symbol : "lock")
        }
        .disabled(!enabled)
    }
}

/// Can this Mac do it, and what will happen: between the start page and the
/// list of systems. A Mac that can't gets the reason and the other mode,
/// never a form that ends in a failure. Both show what the check of this Mac
/// found (`MacCompatibility`).
struct InstallCheckView: View {
    @EnvironmentObject var app: AppModeModel
    @EnvironmentObject var flow: InstallFlowViewModel

    private let hardware: HardwareGate.Status
    /// The user's acknowledgement of this model's caution text. Continue
    /// stays disabled until it is set.
    @State private var cautionAcknowledged = false

    init(hardware: HardwareGate.Status = HardwareGate.current()) {
        self.hardware = hardware
    }

    var body: some View {
        page.task {
            await app.checkThisMac()
            // The person went back before the check ended: nothing to count.
            guard !Task.isCancelled else { return }
            app.countCheck(hardware: hardware)
        }
    }

    private var check: MacCompatibility? { app.compatibility(hardware: hardware) }

    @ViewBuilder
    private var page: some View {
        switch (app.installChoice(hardware: hardware), hardware) {
        case (.available, .supported(let model)):
            if let check, check.beside.verdict == .noGo {
                // The reasons are in the check below.
                unavailable(nil)
            } else {
                review(model)
            }
        case (.turnedOff, _):
            unavailable(ManagedPolicy.turnedOffText)
        case (.missingBackend, _):
            // The alternatives in the check say what to do instead.
            unavailable(MoveCopy.reason(.appCannotInstall))
        case (_, .unsupported(_, let reason)):
            // The reason alone: a model identifier such as "Mac15,3" means
            // nothing to the person reading it.
            unavailable(reason)
        case (.unsupportedHardware, .supported):
            unavailable(nil)
        }
    }

    private var tryRow: some View {
        RowGroup {
            NavigationRow(title: Text(SwitchStrings.tryName),
                          lines: [String(localized: "Run Linux in a window on this Mac, without changing it.")],
                          action: { app.openTryCheck() }) {
                RowIcon(symbol: "macwindow")
            }
        }
    }

    private func unavailable(_ reason: String?) -> some View {
        WizardPage(windowTitle: Strings.movePageTitle, title: Text(Strings.moveUnavailableTitle),
                   subtitle: reason.map { Text($0) }, back: { app.backToStart() }) {
            VStack(spacing: Metrics.groupSpacing) {
                MoveCompatibilityView(check: check)
                tryRow
            }
        } actions: {
            if app.writeChoice == .available {
                Button(Strings.modeWrite) { app.chooseWrite() }
                    .primaryAction()
            } else {
                Button(Strings.backButton) { app.backToStart() }
                    .secondaryAction()
            }
        }
    }

    private func review(_ model: SupportedModel) -> some View {
        WizardPage(windowTitle: Strings.movePageTitle, title: Text(Strings.movePlanTitle), back: { app.backToStart() }) {
            VStack(spacing: Metrics.groupSpacing) {
                // First: it is what to know before any change.
                MoveCompatibilityView(check: check)
                tryRow
                RowGroup {
                    ForEach(Array(Strings.movePlan.enumerated()), id: \.offset) { index, line in
                        if index > 0 { Divider() }
                        RowLabel(title: Text(line)) {
                            RowIcon(symbol: Self.planSymbols[index])
                        } trailing: { EmptyView() }
                    }
                }
                RowGroup(title: Text(verbatim: model.name)) {
                    RowLabel(title: Text(verbatim: model.caution)) {
                        RowIcon(symbol: "exclamationmark.triangle", tint: .orange)
                    } trailing: { EmptyView() }
                    Divider()
                    Toggle("I have read this and want to continue", isOn: $cautionAcknowledged)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, Metrics.sectionSpacing)
                        .padding(.vertical, Metrics.itemSpacing)
                }
            }
        } actions: {
            Button(Strings.continueButton, action: proceed)
                .primaryAction()
                .disabled(check == nil || !HardwareGate.canContinue(hardware, acknowledged: cautionAcknowledged))
        }
    }

    /// One for each line of `Strings.movePlan`.
    private static let planSymbols = ["folder", "internaldrive", "arrow.down.circle", "power", "arrow.uturn.backward"]

    private func proceed() {
        guard app.chooseInstall(gate: hardware, acknowledged: cautionAcknowledged) else { return }
        if let url = AppResources.url(forResource: "catalog", withExtension: "json") {
            flow.loadCatalog(from: url)
        }
        flow.recordCheck(profile: app.macProfile, hardware: hardware)
        flow.advanceToCatalog()
    }
}
