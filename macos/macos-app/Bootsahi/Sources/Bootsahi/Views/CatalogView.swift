import MediaWriterCore
import SwiftUI

/// Pick a system: one row each, and a click opens the next step, as in the
/// Linux app's "Choose a system".
struct CatalogView: View {
    @EnvironmentObject var app: AppModeModel
    @EnvironmentObject var flow: InstallFlowViewModel
    @Environment(\.listings) private var listings

    var body: some View {
        // Only offer entries that have passed the Asahi golden-manifest
        // harness (tuna-os/tunaOS#910). An unverified image may leave a Mac
        // unbootable after the recoveryOS blessing step — the single worst
        // outcome this project can produce (#41). An entry must also name a
        // signer the app trusts at compile time; the bootstrap agent refuses
        // any other at first boot, after the disk is repartitioned (#193).
        // The organization's AllowedImages policy narrows the list further.
        let offered = flow.offeredEntries
        if offered.isEmpty {
            StatusPage(windowTitle: Strings.movePageTitle, symbol: "shippingbox",
                       title: Text(Strings.moveNoOffers), message: Text(emptyMessage), back: back) {
                if app.writeChoice == .available {
                    Button(Strings.modeWrite) {
                        back()
                        app.chooseWrite()
                    }
                    .primaryAction()
                }
            }
        } else {
            WizardPage(windowTitle: Strings.movePageTitle, title: Text(Strings.moveChooseTitle),
                       subtitle: Text(Strings.moveChooseDescription), back: back) {
                VStack(alignment: .leading, spacing: Metrics.groupSpacing) {
                    if let notice = flow.linkNotice {
                        Label(notice, systemImage: "info.circle")
                            .foregroundStyle(.secondary)
                    }
                    if let linked = flow.linkedEntry, offered.contains(linked) {
                        group([linked], title: Strings.moveLinkedGroup)
                        let others = offered.filter { $0 != linked }
                        if !others.isEmpty { group(others, title: Strings.moveOthersGroup) }
                    } else {
                        group(offered, title: Strings.forThisMac)
                    }
                    if app.writeChoice == .available { otherComputer }
                }
            }
        }
    }

    private func back() { app.leaveInstall(flow: flow) }

    /// The way to the systems that this Mac cannot run.
    private var otherComputer: some View {
        RowGroup(title: Text(Strings.forOtherComputer)) {
            NavigationRow(title: Text(Strings.otherComputerRow), lines: [Strings.otherComputerRowSubtitle],
                          action: {
                              back()
                              app.chooseWrite()
                          }) { RowIcon(symbol: "externaldrive") }
        }
    }

    private func group(_ entries: [CatalogEntry], title: String?) -> some View {
        RowGroup(title: title.map { Text($0) }) {
            ForEach(Array(entries.enumerated()), id: \.element.id) { index, entry in
                if index > 0 { Divider() }
                NavigationRow(title: Text(flow.title(for: entry)),
                              lines: [entry.subtitle, entry.description, entry.codeNameDetail ?? ""],
                              action: { pick(entry) }) {
                    SystemLogo(name: flow.logoName(for: entry), listing: flow.listing(for: entry, in: listings))
                } badge: {
                    if flow.linkedEntry == entry { Tag(text: Text("From a link")) }
                    if flow.isPreview(entry) { Tag(text: Text(Strings.experimental), tint: .orange) }
                    // Stable needs no word; anything else is worth knowing.
                    if entry.stream.lowercased() != "stable" {
                        Tag(text: Text(entry.stream.capitalized), tint: .orange)
                    }
                }
            }
        }
    }

    private func pick(_ entry: CatalogEntry) {
        flow.selectedEntry = entry
        flow.advanceToOptions()
    }

    private var emptyMessage: String {
        // Empty while verified images exist: the organization's policy removed them all.
        (flow.catalog?.entries ?? []).contains { $0.isOfferable }
            ? ManagedPolicy.noAllowedImages
            : String(localized: "No tested systems are available right now. This app offers a system only after it passes a full install test on Apple Silicon Macs. An untested system can stop your Mac from starting up.")
    }
}
