import MacMoveCore
import MediaWriterCore
import SwiftUI

/// Can this Mac try Linux in a window? When it can't, the reasons and what to
/// do instead. The VM itself is not built yet.
struct TryCheckView: View {
    @EnvironmentObject var app: AppModeModel

    private let hardware: HardwareGate.Status

    init(hardware: HardwareGate.Status = HardwareGate.current()) {
        self.hardware = hardware
    }

    private var eligibility: TryVMEligibility? { app.tryEligibility(hardware: hardware) }
    private var check: MacCompatibility? { app.compatibility(hardware: hardware) }

    var body: some View {
        Group {
            if let eligibility, !eligibility.canTry {
                WizardPage(windowTitle: Strings.movePageTitle, title: Text(SwitchStrings.tryName),
                           back: { app.leaveTryCheck() }) {
                    content
                } actions: {
                    fallbackActions(eligibility)
                }
            } else {
                WizardPage(windowTitle: Strings.movePageTitle, title: Text(SwitchStrings.tryName),
                           back: { app.leaveTryCheck() }) {
                    content
                } actions: {
                    if eligibility?.canTry == true {
                        Button(String(localized: "Set up")) { app.openTrySetup(hardware: hardware) }
                            .primaryAction()
                    }
                }
            }
        }
        .task { await app.checkThisMac() }
    }

    @ViewBuilder
    private var content: some View {
        if let eligibility {
            if eligibility.canTry {
                RowGroup {
                    RowLabel(title: Text(String(localized: "This Mac can run Linux in a window")),
                             lines: [String(localized: "It has the memory and the free space. The window will use half of this Mac's memory and up to 40 GB of disk space."),
                                     String(localized: "Running Linux in a window is not built into this app yet.")]) {
                        RowIcon(symbol: "checkmark.circle")
                    } trailing: { EmptyView() }
                }
            } else {
                VStack(spacing: Metrics.groupSpacing) {
                    RowGroup(title: Text(String(localized: "Why not"))) {
                        ForEach(Array(eligibility.reasons.enumerated()), id: \.offset) { index, reason in
                            if index > 0 { Divider() }
                            RowLabel(title: Text(TryVMCopy.reason(reason))) {
                                RowIcon(symbol: "xmark.octagon")
                            } trailing: { EmptyView() }
                        }
                    }
                    RowGroup(title: Text(String(localized: "What you can do instead"))) {
                        ForEach(Array(eligibility.offers.enumerated()), id: \.offset) { index, offer in
                            if index > 0 { Divider() }
                            RowLabel(title: Text(TryVMCopy.offer(offer))) {
                                RowIcon(symbol: "arrow.turn.down.right")
                            } trailing: { EmptyView() }
                        }
                    }
                }
            }
        } else {
            HStack(spacing: Metrics.itemSpacing) {
                ProgressView().controlSize(.small)
                Text(String(localized: "Checking this Mac\u{2026}"))
            }
        }
    }

    @ViewBuilder
    private func fallbackActions(_ eligibility: TryVMEligibility) -> some View {
        if eligibility.offers.contains(.usbStick), app.writeChoice == .available {
            Button(Strings.modeWrite) { app.chooseWrite() }
                .primaryAction()
        }
        if eligibility.offers.contains(.installBesideMacOS), check?.beside.verdict != .noGo {
            Button(String(localized: "Install beside macOS")) { app.leaveTryCheck() }
                .secondaryAction()
        }
        Button(String(localized: "Keep macOS")) { app.backToStart() }
            .secondaryAction()
    }
}
