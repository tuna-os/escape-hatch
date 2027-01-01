import MediaWriterCore
import SwiftUI

// Step 1 of the USB writer: the desktops of bootables.org, project by
// project, with the site's words. A click opens the system's page, where the
// window takes that system's look.

struct SystemPickerView: View {
    @EnvironmentObject private var app: AppModeModel
    @EnvironmentObject private var writer: FlowController
    @EnvironmentObject private var flow: InstallFlowViewModel
    @Environment(\.hardware) private var hardware
    @State private var showingSystems = false
    @State private var showingImage = false

    private var state: FlowState { writer.state }
    private var search: String { app.listPlace.search }
    private var desktop: String { app.listPlace.desktop }

    var body: some View {
        if let picked = state.listings.first(where: { $0.id == state.selectedListing }) {
            SystemPage(listing: picked)
        } else if !state.listings.isEmpty {
            ScrollViewReader { page in
                list.onAppear {
                    if let opened = app.listPlace.opened { page.scrollTo(opened, anchor: .center) }
                }
            }
        } else if let failure = state.listingsError ?? (state.loadingCatalog ? nil : state.catalogError) {
            StatusPage(symbol: "wifi.exclamationmark", title: Text(Strings.catalogFailedTitle),
                       message: Text(failure.message), back: back) {
                Button(Strings.retryButton) { writer.send(.reloadCatalog) }
                    .primaryAction()
                DetailsButton(text: failure.details)
                ReportButton {
                    .write(writer.state, check: app.compatibility(hardware: hardware), hardware: hardware)
                }
            }
        } else {
            LoadingPage(title: Text(Strings.loadingCatalog), back: back)
        }
    }

    private func back() { app.leaveWrite(writer: writer) }

    private var list: some View {
        let found = SystemList.families(state.listings, desktop: desktop, search: search)
        // The suggested systems come first, and only there.
        let start = search.isEmpty && desktop.isEmpty ? found.flatMap(\.systems).filter(\.first.recommended) : []
        let families = start.isEmpty ? found : found.compactMap { family in
            var rest = family
            rest.systems.removeAll { start.contains($0) }
            return rest.systems.isEmpty ? nil : rest
        }
        return WizardPage(title: Text(Strings.pickTitle), subtitle: Text(Strings.pickSubtitle), back: back) {
            VStack(alignment: .leading, spacing: Metrics.groupSpacing) {
                if search.isEmpty, desktop.isEmpty { thisMac }
                otherComputerHeading
                if found.isEmpty {
                    Text(Strings.pickNoMatch)
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity)
                }
                if !start.isEmpty {
                    RowGroup(title: Text(Strings.newHere), description: Text(Strings.newHereBody)) {
                        ForEach(Array(start.enumerated()), id: \.element.id) { index, system in
                            if index > 0 { Divider() }
                            row(system)
                        }
                    }
                }
                ForEach(families) { family in
                    RowGroup(title: Text(family.name), description: family.summary.isEmpty ? nil : Text(family.summary)) {
                        ForEach(Array(family.systems.enumerated()), id: \.element.id) { index, system in
                            if index > 0 { Divider() }
                            row(system)
                        }
                    }
                }
                if search.isEmpty, desktop.isEmpty { more }
                Link(Strings.pickSource, destination: Strings.bootablesURL)
                    .font(.callout)
                    .frame(maxWidth: .infinity)
            }
        }
        .onAppear {
            if flow.catalog == nil, let url = AppResources.url(forResource: "catalog", withExtension: "json") {
                flow.loadCatalog(from: url)
            }
        }
        .searchable(text: $app.listPlace.search, prompt: Text(Strings.pickSearch))
        .toolbar {
            ToolbarItem {
                Picker(Strings.pickDesktop, selection: $app.listPlace.desktop) {
                    Text(Strings.pickAnyDesktop).tag("")
                    Divider()
                    ForEach(SystemList.desktops(state.listings), id: \.id) { Text($0.name).tag($0.id) }
                }
                .pickerStyle(.menu)
            }
        }
        .sheet(isPresented: $showingSystems) {
            OtherSystemsSheet(systems: state.systems) { writer.send(.openSystem($0)) }
        }
        .sheet(isPresented: $showingImage) { OwnImageSheet() }
    }

    /// The systems that install on the Mac in use. A row opens the check of
    /// this Mac, whose caution nobody may skip.
    @ViewBuilder private var thisMac: some View {
        if app.installChoice(hardware: hardware) == .available {
            let offered = flow.offeredEntries
            if !offered.isEmpty {
                RowGroup(title: Text(Strings.forThisMac), description: Text(Strings.forThisMacBody)) {
                    ForEach(Array(offered.enumerated()), id: \.element.id) { index, entry in
                        if index > 0 { Divider() }
                        NavigationRow(title: Text(flow.title(for: entry)), lines: [entry.subtitle, entry.description],
                                      action: {
                                          flow.selectedEntry = entry
                                          app.leaveWrite(writer: writer)
                                          app.openInstallCheck()
                                      }) {
                            SystemLogo(name: flow.logoName(for: entry),
                                       listing: flow.listing(for: entry, in: state.listings))
                        } badge: {
                            if flow.isPreview(entry) { Tag(text: Text(Strings.experimental), tint: .orange) }
                        }
                    }
                }
            }
        } else if app.installChoice(hardware: hardware) != .turnedOff {
            // This copy of the app cannot install, or this Mac cannot take it.
            let reason = app.hasInstallBackend ? Strings.thisMacCannot : AppModeModel.missingBackendText
            RowGroup(title: Text(Strings.forThisMac)) {
                RowLabel(title: Text(reason)) {
                    RowIcon(symbol: "laptopcomputer")
                } trailing: { EmptyView() }
            }
        }
    }

    private var otherComputerHeading: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(Strings.forOtherComputer)
                .font(.title2.weight(.bold))
                .accessibilityAddTraits(.isHeader)
            Text(hardware.isIntel ? Strings.otherComputerBodyIntel : Strings.otherComputerBody)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func row(_ system: SystemGroup) -> some View {
        let first = system.first
        return NavigationRow(title: Text(first.name).fontWeight(.medium),
                             lines: [first.summary, Strings.systemFacts(first)],
                             action: {
                                 app.listPlace.opened = system.id
                                 writer.send(.selectListing(first.id))
                             }) {
            SystemLogo(name: first.name, listing: first)
        } badge: {
            if first.recommended { Tag(text: Text(Strings.goodFirstDesktop), tint: .green) }
            if first.experimental { Tag(text: Text(Strings.experimental), tint: .orange) }
        }
        .id(system.id)
    }

    private var more: some View {
        RowGroup(title: Text(Strings.pickMore)) {
            if !state.systems.isEmpty {
                NavigationRow(title: Text(Strings.otherSystemsLabel), lines: [Strings.otherSystemsSubtitle],
                              action: { showingSystems = true }) { RowIcon(symbol: "square.stack.3d.up") }
                Divider()
            }
            NavigationRow(title: Text(Strings.imageTitle), lines: [Strings.imageSubtitle],
                          action: { showingImage = true }) { RowIcon(symbol: "shippingbox") }
        }
    }
}

/// One system, in its own colours: what it is, which version, and Continue.
private struct SystemPage: View {
    @EnvironmentObject private var writer: FlowController
    let listing: Listing

    private var versions: [Listing] { SystemList.versions(of: listing.id, in: writer.state.listings) }
    private var platform: String { writer.state.platform(for: listing) }

    var body: some View {
        WizardPage(windowTitle: listing.name, windowSubtitle: listing.familyName, back: back) {
            VStack(spacing: Metrics.groupSpacing) {
                VStack(spacing: Metrics.itemSpacing) {
                    SystemLogo(name: listing.name, listing: listing, size: 96)
                    Text(listing.name)
                        .font(.largeTitle.weight(.bold))
                        .accessibilityAddTraits(.isHeader)
                    Text(listing.summary)
                        .foregroundStyle(.secondary)
                    Label(Strings.forOtherComputer, systemImage: "pc")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                    if listing.recommended || listing.experimental {
                        Tag(text: Text(listing.recommended ? Strings.goodFirstDesktop : Strings.experimental),
                            tint: listing.recommended ? .green : .orange)
                    }
                }
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity)

                RowGroup {
                    if versions.count > 1 {
                        fact(Strings.versionLabel) {
                            Picker(Strings.versionLabel, selection: Binding(
                                get: { listing.id }, set: { writer.send(.selectListing($0)) })) {
                                ForEach(versions) { Text(Strings.versionName($0)).tag($0.id) }
                            }
                            .pickerStyle(.menu)
                            .labelsHidden()
                            .fixedSize()
                            .tint(.primary) // the system's own color is a fill, too dark for text
                        }
                        Divider()
                    }
                    fact(Strings.computerTypeLabel) {
                        if listing.platforms.count > 1 {
                            Picker(Strings.computerTypeLabel, selection: Binding(
                                get: { platform }, set: { writer.send(.selectListingPlatform($0)) })) {
                                ForEach(listing.platforms, id: \.self) { Text(Strings.platformLabel($0)).tag($0) }
                            }
                            .pickerStyle(.menu)
                            .labelsHidden()
                            .fixedSize()
                            .tint(.primary)
                        } else {
                            Text(Strings.platformLabel(platform))
                        }
                    }
                    Divider()
                    fact(Strings.desktopLabel) { Text(listing.desktopName) }
                    Divider()
                    fact(Strings.baseLabel) { Text(listing.base) }
                }
                if !listing.variantNote.isEmpty {
                    Text(listing.variantNote)
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let page = listing.page {
                    Link(Strings.seeScreenshots, destination: page).brandText()
                }
            }
            .disabled(writer.checkingImage)
        } actions: {
            if writer.checkingImage {
                ProgressView().controlSize(.small)
                Text(Strings.checkingSignature).foregroundStyle(.secondary)
            } else {
                Button(Strings.continueButton) { writer.open(bootables: listing.id, platform: platform) }
                    .primaryAction()
            }
        }
    }

    private func back() {
        writer.cancelCheck()
        writer.send(.selectListing(nil))
    }

    private func fact<Value: View>(_ label: String, @ViewBuilder value: () -> Value) -> some View {
        HStack {
            Text(label)
            Spacer(minLength: Metrics.itemSpacing)
            value().foregroundStyle(.secondary)
        }
        .padding(.horizontal, Metrics.sectionSpacing)
        .padding(.vertical, Metrics.itemSpacing)
    }
}
