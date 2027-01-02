import AppKit
import MacMoveCore
import MediaWriterCore
import SwiftUI

/// Which system, shared folders and Linux apps a Try VM gets. It ends in a
/// plan. The plan leads to the Try window, which starts nothing by itself.
struct TrySetupView: View {
    @EnvironmentObject var app: AppModeModel
    @EnvironmentObject var writer: FlowController
    @StateObject private var setup = TrySetupModel()

    private let hardware: HardwareGate.Status

    init(hardware: HardwareGate.Status = HardwareGate.current()) {
        self.hardware = hardware
    }

    var body: some View {
        WizardPage(windowTitle: Strings.movePageTitle, title: Text(SwitchStrings.tryName),
                   back: { app.leaveTrySetup() }) {
            VStack(spacing: Metrics.groupSpacing) {
                systemsGroup
                foldersGroup
                appsGroup
                noticeGroup
            }
        } actions: {
            if case .plan(let plan)? = setup.plan {
                Button(String(localized: "Open window")) {
                    app.openTryVM(plan: plan, bookmarks: setup.bookmarks)
                }
                .primaryAction()
            }
        }
        .task {
            refresh()
            setup.loadApps()
        }
        .onReceive(writer.$moves) { refresh(moves: $0) }
    }

    // `$moves` emits before `writer.moves` changes, so the emitted value is passed on.
    private func refresh(moves: [MoveListing]? = nil) {
        setup.update(eligibility: app.tryEligibility(hardware: hardware), host: app.tryHost,
                     profile: app.macProfile, moves: moves ?? writer.moves, policy: app.policy)
    }

    // MARK: Systems

    private var systemsGroup: some View {
        RowGroup(title: Text(String(localized: "Linux system"))) {
            let options = setup.systems
            if options.isEmpty {
                RowLabel(title: Text(String(localized: "No Linux system that runs on this Mac is listed yet"))) {
                    RowIcon(symbol: "questionmark.circle")
                } trailing: { EmptyView() }
            }
            ForEach(Array(options.enumerated()), id: \.element.id) { index, option in
                if index > 0 { Divider() }
                Button { setup.selectedSystem = option.id } label: {
                    RowLabel(title: Text(option.name)) {
                        RowIcon(symbol: setup.selectedSystem == option.id ? "checkmark.circle.fill" : "circle")
                    } trailing: { EmptyView() }
                }
                .buttonStyle(.plain)
            }
            ForEach(setup.refusedSystems) { refused in
                Divider()
                RowLabel(title: Text(refused.name), lines: [TryVMCopy.refusal(refused.refusal)]) {
                    RowIcon(symbol: "xmark.octagon")
                } trailing: { EmptyView() }
            }
        }
    }

    // MARK: Folders

    private var foldersGroup: some View {
        RowGroup(title: Text(String(localized: "Shared folders")),
                 description: Text(String(localized: "Linux sees only the folders you add here. They are read-only until you allow writing."))) {
            ForEach(setup.shares.folders, id: \.path) { folder in
                RowLabel(title: Text(folder.path)) {
                    RowIcon(symbol: "folder")
                } trailing: {
                    Toggle(String(localized: "Allow writing"), isOn: Binding(
                        get: { folder.writable },
                        set: { setup.setWritable($0, for: folder.path) }))
                        .toggleStyle(.switch)
                    Button(String(localized: "Remove")) { setup.removeFolder(folder.path) }
                }
                Divider()
            }
            NavigationRow(title: Text(String(localized: "Add folder\u{2026}")), action: chooseFolder) {
                RowIcon(symbol: "plus.circle")
            }
            if let refusal = setup.folderRefusal {
                Divider()
                RowLabel(title: Text(TryVMCopy.folder(refusal))) {
                    RowIcon(symbol: "exclamationmark.triangle")
                } trailing: { EmptyView() }
            }
            if setup.bookmarkFailed {
                Divider()
                RowLabel(title: Text(String(localized: "The app could not keep access to that folder, so it was not added."))) {
                    RowIcon(symbol: "exclamationmark.triangle")
                } trailing: { EmptyView() }
            }
        }
    }

    private func chooseFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        if panel.runModal() == .OK, let url = panel.url { setup.addFolder(url) }
    }

    // MARK: Apps

    @ViewBuilder
    private var appsGroup: some View {
        RowGroup(title: Text(String(localized: "Apps")),
                 description: Text(String(localized: "Linux apps that do what your Mac apps do. Nothing is installed unless you choose it."))) {
            if setup.appsUnreadable {
                RowLabel(title: Text(String(localized: "The app could not read the list of Linux equivalents."))) {
                    RowIcon(symbol: "exclamationmark.triangle")
                } trailing: { EmptyView() }
            }
            let proposed = setup.proposals?.proposed ?? []
            let above = setup.appsUnreadable
            if setup.proposals != nil {
                ForEach(Array(proposed.enumerated()), id: \.element.flatpak) { index, proposal in
                    if index > 0 || above { Divider() }
                    RowLabel(title: Text(proposal.flatpak),
                             lines: [proposal.macApps.map(\.name).joined(separator: ", ")]) {
                        RowIcon(symbol: "app")
                    } trailing: {
                        Toggle(proposal.flatpak, isOn: Binding(
                            get: { setup.isChosen(proposal.flatpak) },
                            set: { setup.setChosen($0, flatpak: proposal.flatpak) }))
                            .labelsHidden()
                    }
                }
                let unavailable = setup.unavailable
                ForEach(Array(unavailable.enumerated()), id: \.element.flatpak) { index, item in
                    if index > 0 || above || !proposed.isEmpty { Divider() }
                    RowLabel(title: Text(item.flatpak), lines: [TryVMCopy.unavailable(item.code)]) {
                        RowIcon(symbol: "xmark.octagon")
                    } trailing: { EmptyView() }
                }
                if !setup.staysOnMac.isEmpty {
                    if above || !proposed.isEmpty || !unavailable.isEmpty { Divider() }
                    RowLabel(title: Text(String(localized: "These apps have no Linux equivalent and stay on your Mac")),
                             lines: [setup.staysOnMac.map(\.name).joined(separator: ", ")]) {
                        RowIcon(symbol: "desktopcomputer")
                    } trailing: { EmptyView() }
                }
                if proposed.isEmpty && setup.unavailable.isEmpty && setup.staysOnMac.isEmpty {
                    RowLabel(title: Text(String(localized: "No Mac apps were found"))) {
                        RowIcon(symbol: "questionmark.circle")
                    } trailing: { EmptyView() }
                }
            } else if !setup.appsUnreadable {
                RowLabel(title: Text(String(localized: "Looking at your apps\u{2026}"))) {
                    RowIcon(symbol: "hourglass")
                } trailing: { EmptyView() }
            }
        }
    }

    // MARK: Notice

    private var noticeGroup: some View {
        RowGroup {
            RowLabel(title: Text(String(localized: "Work in the window stays in the window")),
                     lines: [String(localized: "Files and apps made inside the Linux window do not carry over to a direct start yet."),
                             String(localized: "The step that puts a system on the window's disk is not built yet, so the window cannot start Linux.")]) {
                RowIcon(symbol: "info.circle")
            } trailing: { EmptyView() }
        }
    }
}
