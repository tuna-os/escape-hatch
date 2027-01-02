import AppKit
import MacMoveCore
import MediaWriterCore
import SwiftUI
import Virtualization

/// Shows the VM's screen. The view only displays a machine that the runner
/// owns.
struct VirtualMachineScreen: NSViewRepresentable {
    let machine: VZVirtualMachine?

    func makeNSView(context: Context) -> VZVirtualMachineView {
        let view = VZVirtualMachineView()
        view.capturesSystemKeys = false
        view.virtualMachine = machine
        return view
    }

    func updateNSView(_ view: VZVirtualMachineView, context: Context) {
        if view.virtualMachine !== machine { view.virtualMachine = machine }
    }
}

/// The Try window: the plan in short, the Linux screen and Start and Stop. The
/// step that puts a system on the guest disk is not built, so Start says so
/// and nothing boots.
struct TryVMView: View {
    @EnvironmentObject var app: AppModeModel
    @ObservedObject var runner: TryVMRunner

    private var back: (() -> Void)? {
        runner.status.isActive ? nil : { app.leaveTryVM() }
    }

    var body: some View {
        WizardPage(windowTitle: Strings.movePageTitle, title: Text(SwitchStrings.tryName),
                   scrolls: false,
                   back: back) {
            ScrollView {
                VStack(spacing: Metrics.groupSpacing) {
                    screenGroup
                    planGroup
                    noticeGroup
                }
            }
        } actions: {
            if runner.status.isActive {
                Button(String(localized: "Stop")) { runner.requestStop() }
                    .disabled(runner.status != .running)
                if runner.status == .running || runner.status == .stopping {
                    Button(String(localized: "Force stop")) { Task { await runner.forceStop() } }
                        .disabled(runner.isForceStopping)
                }
            } else {
                Button(String(localized: "Start")) { Task { await runner.start() } }
                    .primaryAction()
            }
        }
    }

    private var screenGroup: some View {
        RowGroup {
            VirtualMachineScreen(machine: runner.machine)
                .frame(minHeight: 240)
                .overlay {
                    if runner.machine == nil { Image(systemName: "display").font(.largeTitle).foregroundStyle(.secondary) }
                }
            if let text = statusText {
                Divider()
                RowLabel(title: Text(text)) {
                    RowIcon(symbol: statusSymbol)
                } trailing: { EmptyView() }
            }
        }
    }

    private var statusSymbol: String {
        switch runner.status {
        case .failed, .guestMissing: return "exclamationmark.triangle"
        case .running: return "play.circle"
        case .starting, .stopping: return "hourglass"
        case .idle, .stopped: return "stop.circle"
        }
    }

    private var statusText: String? {
        if let problem = runner.stopProblem { return problem }
        switch runner.status {
        case .idle: return nil
        case .guestMissing:
            return String(localized: "No system has been put on this window's disk yet, so Linux cannot start. That step is not built yet.")
        case .starting: return String(localized: "Starting\u{2026}")
        case .running: return String(localized: "Linux is running in this window.")
        case .stopping: return String(localized: "Waiting for Linux to shut down\u{2026}")
        case .stopped: return String(localized: "Linux has stopped.")
        case .failed(let message): return message
        }
    }

    private var planGroup: some View {
        let plan = runner.session.plan
        return RowGroup(title: Text(String(localized: "This window"))) {
            RowLabel(title: Text(plan.imageRef),
                     lines: [String(localized: "\(plan.cpuCount) cores, \(ByteCountFormatter.string(fromByteCount: plan.memoryBytes, countStyle: .memory)) of memory")]) {
                RowIcon(symbol: "cpu")
            } trailing: { EmptyView() }
            ForEach(plan.shares, id: \.tag) { share in
                Divider()
                RowLabel(title: Text(share.path),
                         lines: [share.readOnly
                                 ? String(localized: "Linux can read this folder")
                                 : String(localized: "Linux can read and change this folder")]) {
                    RowIcon(symbol: "folder")
                } trailing: { EmptyView() }
            }
        }
    }

    private var noticeGroup: some View {
        RowGroup {
            RowLabel(title: Text(String(localized: "Work in the window stays in the window")),
                     lines: [String(localized: "The step that puts a system on the disk and the carry-over of files and apps to a direct start are not built yet.")]) {
                RowIcon(symbol: "info.circle")
            } trailing: { EmptyView() }
        }
    }
}
