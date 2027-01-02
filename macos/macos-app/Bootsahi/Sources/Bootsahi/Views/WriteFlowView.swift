// SPDX-License-Identifier: Apache-2.0
// Copyright TunaOS contributors.
//
// Adapted from tuna-os/iso-builder desktop/macos/Sources/TunaOSMediaWriter/Views.swift
// (b7774cf) under the Apache License, Version 2.0 (see LICENSE-APACHE-2.0 at
// the root of this Swift package). Modified in Bootsahi: the pages have the
// shape and the words of the Linux app, Back on step 1 returns to the start, cell links show
// their installer image and cannot be saved as an ISO, and the UI-smoke hooks
// are gone. Distributed as part of Bootsahi (Escape Hatch for macOS,
// GPL-3.0).

import AppKit
import MediaWriterCore
import SwiftUI
import UniformTypeIdentifiers

// The "Write a USB installer" mode: Choose → USB stick → Create → Done. All
// state lives in MediaWriterCore's `FlowState`; these views only render it and
// send `FlowAction`s. The bundled `tunaos-media-helper` does the work
// (helper/PROTOCOL.md).

struct WriteRootView: View {
    @EnvironmentObject private var writer: FlowController

    var body: some View {
        Group {
            switch writer.state.step {
            case .choose: WriteChooseView()
            case .destination: WriteDestinationView()
            case .progress: WriteProgressView()
            case .done: WriteDoneView()
            }
        }
        .animation(.easeInOut(duration: 0.18), value: writer.state.step)
        // Loads the helper's catalog the first time the mode is opened; a
        // link that arrived first is opened once it has loaded.
        .onAppear { writer.start() }
        .alert(Strings.linkErrorTitle, isPresented: Binding(
            get: { writer.state.linkError != nil },
            set: { if !$0 { writer.send(.dismissLinkError) } })
        ) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(writer.state.linkError ?? "")
        }
    }
}

// MARK: - 1. Choose

private struct WriteChooseView: View {
    @EnvironmentObject private var app: AppModeModel
    @EnvironmentObject private var writer: FlowController
    @State private var importError: String?
    @Environment(\.hardware) private var hardware

    private var state: FlowState { writer.state }

    var body: some View {
        page
            // File > Open a File From iso.tunaos.org… sets this.
            .fileImporter(isPresented: $app.openingRequest, allowedContentTypes: [.json]) { result in
                do {
                    writer.send(.openRequest(try BuildRequestFile.load(try result.get())))
                } catch let failure as HelperFailure {
                    importError = failure.message
                } catch {
                    importError = error.localizedDescription
                }
            }
            .alert(Strings.requestUnreadable, isPresented: Binding(
                get: { importError != nil }, set: { if !$0 { importError = nil } })
            ) {
                Button("OK", role: .cancel) {}
            } message: {
                Text(importError == Strings.requestUnreadable ? "" : importError ?? "")
            }
    }

    @ViewBuilder private var page: some View {
        // An organization that limits the systems gets the builder instead of
        // the list.
        if writer.offersOtherSystems {
            SystemPickerView()
        } else if state.catalog != nil {
            WizardPage(title: Text(Strings.chooseTitle), subtitle: Text(Strings.chooseSubtitle), back: back) {
                VStack(spacing: Metrics.groupSpacing) {
                    desktopGrid
                    options
                }
            } actions: {
                Button(Strings.continueButton) { writer.send(.continueToDestination) }
                    .primaryAction()
                    .disabled(state.source == nil)
            }
        } else if let failure = state.catalogError {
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

    private var desktopGrid: some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 200), spacing: Metrics.itemSpacing)],
                  spacing: Metrics.itemSpacing) {
            ForEach(state.availableDesktops) { desktop in
                WriteDesktopCard(desktop: desktop, selected: desktop.id == state.desktopID,
                                 untested: state.isUntested(desktop: desktop.id)) {
                    writer.send(.selectDesktop(desktop.id))
                }
            }
        }
    }

    /// Linux offers only its own processor type. A Mac makes the stick for
    /// another computer, so here the type is a choice too.
    private var options: some View {
        RowGroup(title: Text(Strings.baseGroup), description: testResults.map { Text($0) }) {
            optionRow(Strings.baseLabel, selection: Binding(
                get: { state.baseID ?? "" },
                set: { writer.send(.selectBase($0)) }),
                choices: state.availableBases.map { ($0.id, state.label(of: $0)) })
            if state.availablePlatforms.count > 1 {
                Divider()
                optionRow(Strings.computerTypeLabel, selection: Binding(
                    get: { state.platform },
                    set: { writer.send(.selectPlatform($0)) }),
                    choices: state.availablePlatforms.map { ($0, Strings.platformLabel($0)) })
            }
        }
    }

    /// What was tested on the chosen image, or why it counts as not tested.
    private var testResults: String? {
        let lines = [state.selectedTarget?.testNote, state.testedOn.map(Strings.testedOn)]
            .compactMap { $0 }.filter { !$0.isEmpty }
        return lines.isEmpty ? nil : lines.joined(separator: "\n")
    }

    private func optionRow(_ label: String, selection: Binding<String>, choices: [(String, String)]) -> some View {
        HStack {
            Text(label)
                .accessibilityHidden(true)
            Spacer(minLength: Metrics.itemSpacing)
            Picker(label, selection: selection) {
                ForEach(choices, id: \.0) { Text($0.1).tag($0.0) }
            }
            .pickerStyle(.menu)
            .labelsHidden()
            .fixedSize()
        }
        .padding(.horizontal, Metrics.sectionSpacing)
        .padding(.vertical, Metrics.itemSpacing)
    }
}

struct OtherSystemsSheet: View {
    let systems: [OtherSystem]
    let pick: (OtherSystem) -> Void
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(spacing: 0) {
            Text(Strings.otherSystemsLabel)
                .font(.headline)
                .padding(Metrics.sectionSpacing)
            ScrollView {
                RowGroup(description: Text(Strings.otherSystemsNote)) {
                    ForEach(Array(systems.enumerated()), id: \.element.id) { index, system in
                        if index > 0 { Divider() }
                        NavigationRow(title: Text(system.name), lines: [
                            system.from,
                            system.bytes > 0 ? Strings.systemSize(Format.bytes(system.bytes)) : "",
                        ], action: {
                            dismiss()
                            pick(system)
                        }) { SystemLogo(name: system.name, listing: system.look) }
                    }
                }
                .padding(.horizontal, Metrics.margin)
                .padding(.bottom, Metrics.margin)
            }
            Divider()
            HStack {
                Spacer()
                Button(Strings.cancelButton) { dismiss() }
                    .keyboardShortcut(.cancelAction)
            }
            .padding(Metrics.itemSpacing)
        }
        .frame(width: 480, height: 480)
    }
}

/// An image that the person types, and the GitHub repository that must have
/// signed it. A refusal shows here, so that the fields can be corrected.
struct OwnImageSheet: View {
    @EnvironmentObject private var writer: FlowController
    @Environment(\.dismiss) private var dismiss
    @State private var image = ""
    @State private var signer = ""
    /// What the app itself put in the signer field.
    @State private var filled = ""

    var body: some View {
        VStack(alignment: .leading, spacing: Metrics.itemSpacing) {
            Text(Strings.imageTitle).font(.headline)
            Text(Strings.imageIntro)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            Group {
                field(Strings.imageField, text: $image)
                field(Strings.imageSignerField, text: $signer)
            }
            .disabled(writer.checkingImage)
            Text(Strings.imageWarning)
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            if writer.checkingImage {
                HStack {
                    ProgressView().controlSize(.small)
                    Text(Strings.imageChecking).foregroundStyle(.secondary)
                }
            } else if !writer.imageProblem.isEmpty {
                Text(writer.imageProblem)
                    .foregroundStyle(.red)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                Spacer()
                Button(Strings.cancelButton) { dismiss() }
                    .keyboardShortcut(.cancelAction)
                Button(Strings.imageCheck) { writer.open(image: image, signer: signer) }
                    .keyboardShortcut(.defaultAction)
                    .disabled(writer.checkingImage)
            }
        }
        .padding(Metrics.margin)
        .frame(width: 480)
        // ghcr.io/OWNER/NAME names its repository, until the person says otherwise.
        .onChange(of: image) { typed in
            guard signer == filled else { return }
            filled = CustomImage.defaultSigner(typed.trimmingCharacters(in: .whitespacesAndNewlines))
            signer = filled
        }
        // The check passed: step 2 is open behind this sheet.
        .onChange(of: writer.state.step) { _ in dismiss() }
        .onDisappear { writer.closeImage() }
    }

    private func field(_ title: String, text: Binding<String>) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
            TextField(title, text: text)
                .labelsHidden()
                .textFieldStyle(.roundedBorder)
                .disableAutocorrection(true)
        }
    }
}

private struct WriteDesktopCard: View {
    // Qualified: Bootsahi's own `Catalog` is the Mac install catalog.
    let desktop: MediaWriterCore.Catalog.Desktop
    let selected: Bool
    /// Every image of this desktop is untested.
    let untested: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 4) {
                HStack {
                    Text(desktop.label).font(.headline)
                    if untested { Tag(text: Text(Strings.notTested), tint: .orange) }
                }
                Text(desktop.description ?? "")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .lineLimit(3)
                    .multilineTextAlignment(.leading)
                    .frame(maxWidth: .infinity, minHeight: 34, alignment: .topLeading)
            }
            .padding(.horizontal, Metrics.sectionSpacing)
            .padding(.vertical, Metrics.itemSpacing)
            .cardSurface(selected: selected)
            .contentShape(RoundedRectangle(cornerRadius: Metrics.cornerRadius, style: .continuous))
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

// MARK: - 2. Destination

private extension FlowState {
    /// What goes on the stick, in words.
    func label(of source: BuildSource?) -> String {
        switch source {
        case .request(_, let summary, _)?:
            return "\(Strings.fromRequestLabel): \(summary)"
        case .target(let target)?, .cell(let target, _, _)?:
            return Strings.sourceLabel(
                desktop: catalog?.desktops.first { $0.id == target.desktop }?.label ?? target.desktop,
                base: catalog?.bases.first { $0.id == target.base }?.label ?? target.base)
        case .bootables(_, let displayName, _, _, _)?:
            return displayName
        case .image(let reference, _, _, _, _)?:
            return reference.split(separator: "/").last.map(String.init) ?? reference
        case .system(let system)?:
            return system.name
        case nil:
            return ""
        }
    }

    /// The picked system's name, where it has a short one.
    func systemName(of source: BuildSource?) -> String? {
        switch source {
        case .bootables?, .image?, .system?: return label(of: source)
        case .target?, .cell?: return Strings.tunaOS
        case .request?, nil: return nil
        }
    }
}

private struct WriteDestinationView: View {
    @EnvironmentObject private var writer: FlowController

    private var state: FlowState { writer.state }

    private var medium: MediumText { state.source?.mediumText ?? .installer }

    /// Under "USB Sticks": the warning, or where the system comes from when
    /// that is not TunaOS. The erase question repeats the warning.
    private var drivesDescription: String {
        let about = [medium.note, sourceDescription].filter { !$0.isEmpty }.joined(separator: " ")
        return state.isUntestedSource ? "\(Strings.untestedWarning) \(about)" : about
    }

    private var sourceDescription: String {
        switch state.source {
        case .cell(_, let ref, let digest)?:
            return Strings.cellImage(digest.isEmpty ? ref : digest)
        case .bootables(_, _, let signedBy, _, _)?, .image(_, _, let signedBy, _, _)?:
            return Strings.bootablesImage(signer: signedBy)
        case .system(let system)?:
            return [Strings.systemSource(name: system.name, from: system.from), Strings.systemChecksum, system.note]
                .filter { !$0.isEmpty }.joined(separator: " ")
        default:
            return Strings.drivesGroupDescription
        }
    }

    /// "TunaOS GNOME · based on Fedora 44", and for which computer: on a Mac
    /// that is a choice of the step before.
    private var sourceSummary: String {
        let label = state.label(of: state.source)
        switch state.source {
        case .target(let target)?, .cell(let target, _, _)?:
            return "\(label) · \(Strings.platformLabel(target.platform))"
        case .bootables(_, _, _, let platform?, _)? where platform == "linux/arm64":
            return "\(label) · \(Strings.platformLabel(platform))"
        default:
            return label
        }
    }

    var body: some View {
        WizardPage(windowTitle: Strings.destinationTitle, windowSubtitle: sourceSummary,
                   back: { writer.send(.back) }) {
            VStack(alignment: .leading, spacing: Metrics.groupSpacing) {
                BrandLogo()
                    .frame(maxWidth: .infinity)
                if let notice = state.notice {
                    Label(notice, systemImage: "info.circle")
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                RowGroup(title: Text(Strings.drivesGroup), description: Text(drivesDescription)) {
                    if state.drives.isEmpty {
                        noDrives
                    }
                    ForEach(Array(state.drives.enumerated()), id: \.element.id) { index, drive in
                        if index > 0 { Divider() }
                        row(drive)
                    }
                }
                if let error = state.drivesError {
                    // A symbol as well as red: colour alone does not carry
                    // meaning for everyone.
                    Label(error, systemImage: "exclamationmark.triangle.fill")
                        .foregroundStyle(.red)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if state.canSaveISO {
                    RowGroup(title: Text(Strings.saveGroup)) {
                        NavigationRow(title: Text(medium.save), lines: [Strings.saveISOSubtitle, medium.note],
                                      action: saveISO) { RowIcon(symbol: "square.and.arrow.down") }
                    }
                }
            }
        }
        .alert(eraseTitle, isPresented: Binding(
            get: { writer.state.pendingErase != nil },
            set: { if !$0 { writer.send(.dismissErase) } })
        ) {
            Button(Strings.eraseButton, role: .destructive) { writer.send(.confirmErase) }
            Button(Strings.cancelButton, role: .cancel) { writer.send(.dismissErase) }
        } message: {
            Text(eraseMessage)
        }
    }

    private var noDrives: some View {
        let needs = state.source?.otherSystem?.bytes ?? 0
        return RowLabel(title: Text(Strings.noDrivesTitle),
                        lines: [needs > 0 ? Strings.noDrives(size: Format.bytes(needs)) : Strings.noDrives]) {
            RowIcon(symbol: "externaldrive")
        } trailing: {
            ProgressView().controlSize(.small)
        }
    }

    private func row(_ drive: Drive) -> some View {
        let tooSmall = state.isTooSmall(drive)
        var lines = [volumes(on: drive), "\(Format.bytes(drive.sizeBytes)) · \(Strings.driveBus(drive.bus))"]
        if tooSmall, let system = state.source?.otherSystem {
            lines.append(Strings.driveTooSmall(name: system.name, size: Format.bytes(system.bytes)))
        }
        return NavigationRow(title: Text(drive.name), lines: lines, action: {
            writer.send(.selectDrive(drive.id))
            writer.send(.requestErase)
        }) { RowIcon(symbol: drive.bus == "sd" ? "sdcard" : "externaldrive") }
            .disabled(tooSmall)
    }

    /// The names a person knows the stick by. Its files stay unread: macOS
    /// would ask for permission first.
    private func volumes(on drive: Drive) -> String {
        (drive.mounted ?? []).map { URL(fileURLWithPath: $0).lastPathComponent }.joined(separator: ", ")
    }

    private var eraseMessage: String {
        let names = state.pendingErase.map(volumes(on:)) ?? ""
        var parts = [names.isEmpty ? Strings.eraseMessage : Strings.eraseMessage(volumes: names)]
        if state.isUntestedSource { parts.insert(Strings.untestedWarning, at: 0) }
        switch state.source {
        case .system(let system)?: parts.append(Strings.systemSource(name: system.name, from: system.from))
        case .bootables(_, _, let signer, _, _)?, .image(_, _, let signer, _, _)?: parts.append(Strings.bootablesImage(signer: signer))
        default: break
        }
        if !medium.note.isEmpty { parts.append(medium.note) }
        return parts.joined(separator: " ")
    }

    private var eraseTitle: String {
        guard let drive = state.pendingErase else { return "" }
        return Strings.eraseTitle(name: drive.name, size: Format.bytes(drive.sizeBytes))
    }

    private func saveISO() {
        let panel = NSSavePanel()
        panel.message = medium.savePanel
        panel.nameFieldStringValue = state.defaultISOFilename
        panel.allowedContentTypes = [UTType(filenameExtension: "iso") ?? .diskImage]
        panel.canCreateDirectories = true
        let handle: (NSApplication.ModalResponse) -> Void = { response in
            if response == .OK, let url = panel.url {
                writer.send(.saveISO(url))
            }
        }
        if let window = NSApp.keyWindow {
            panel.beginSheetModal(for: window, completionHandler: handle)
        } else {
            handle(panel.runModal())
        }
    }
}

// MARK: - 3. Progress

private struct WriteProgressView: View {
    @EnvironmentObject private var writer: FlowController

    private var state: FlowState { writer.state }

    var body: some View {
        VStack(spacing: Metrics.itemSpacing) {
            BrandLogo(size: 72)
                .padding(.bottom, Metrics.itemSpacing)
            Text(stageLabel)
                .font(.title.weight(.bold))
                .accessibilityAddTraits(.isHeader)
            if stageLabel != Strings.phaseDownloading(name: state.label(of: state.job?.source)) {
                Text(state.label(of: state.job?.source))
                    .foregroundStyle(.secondary)
            }
            Group {
                if let fraction {
                    ProgressView(value: fraction)
                    Text(fraction.formatted(.percent.precision(.fractionLength(0))))
                        .monospacedDigit()
                        .foregroundStyle(.secondary)
                } else {
                    ProgressView()
                }
            }
            .progressViewStyle(.linear)
            .padding(.top, Metrics.rowSpacing)
            // Bytes only for the download, as in the Linux app: they count
            // one step, and the bar counts the whole job.
            if state.stage == .downloading, let done = state.bytesDone, let total = state.bytesTotal, total > 0 {
                Text(Strings.bytesProgress(current: Format.bytes(done), total: Format.bytes(total)))
                    .monospacedDigit()
            }
            Text(hint)
                .font(.callout)
                .foregroundStyle(.secondary)
            parts
                .padding(.top, Metrics.rowSpacing)
            Button(Strings.cancelButton) { writer.cancel() }
                .secondaryAction()
                .keyboardShortcut(.cancelAction)
                .padding(.top, Metrics.itemSpacing)
        }
        .multilineTextAlignment(.center)
        .frame(maxWidth: 420)
        .padding(Metrics.groupSpacing)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .wizardWindow(title: Strings.appName, subtitle: "", back: nil)
    }

    private var fraction: Double? { state.stage == .waitingForPermission ? nil : state.fraction }

    private var stageLabel: String {
        if state.stage == .downloading, let name = state.systemName(of: state.job?.source) {
            return Strings.phaseDownloading(name: name)
        }
        if state.stage == .building, let source = state.job?.source { return source.mediumText.building }
        return state.stage.label
    }

    private var hint: String {
        switch (state.stage, state.job?.destination) {
        case (.waitingForPermission, _): return Strings.permissionHint
        case (.building, _): return Strings.buildHint
        case (_, .isoFile(let url)?): return Strings.savingTo(path: url.path)
        default: return Strings.keepPluggedIn
        }
    }

    /// Download ✓ · Build ✓ · Write ● · Check ○
    private var parts: some View {
        let parts = state.job?.parts ?? []
        let now = state.stage.part.flatMap { parts.firstIndex(of: $0) } ?? -1
        return HStack(spacing: Metrics.sectionSpacing) {
            ForEach(Array(parts.enumerated()), id: \.offset) { index, part in
                HStack(spacing: 6) {
                    Image(systemName: index < now ? "checkmark" : index == now ? "circle.fill" : "circle")
                        .font(.caption)
                        .foregroundStyle(index < now ? AnyShapeStyle(.green) : index == now ? AnyShapeStyle(.tint) : AnyShapeStyle(.secondary))
                    Text(part.label)
                        .fontWeight(index == now ? .semibold : .regular)
                }
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(Text(part.label))
                .accessibilityValue(Text(index < now ? Strings.partDone : index == now ? Strings.partNow : ""))
            }
        }
    }
}

// MARK: - 4. Done

private struct WriteDoneView: View {
    @EnvironmentObject private var writer: FlowController
    @EnvironmentObject private var app: AppModeModel
    @Environment(\.hardware) private var hardware

    private var state: FlowState { writer.state }

    var body: some View {
        switch state.outcome {
        case .wroteDrive?:
            StatusPage(branded: true, symbol: "checkmark", tint: .green, title: Text(Strings.doneTitleUSB), message: Text(usbMessage)) {
                Link(Strings.startFromUSBLink, destination: Strings.startFromUSBURL).brandText()
                if isTunaOS {
                    Link(Strings.installDocsLink, destination: Strings.installDocsURL).brandText()
                }
                startOver
            }
        case .savedISO(let url)?:
            StatusPage(branded: true, symbol: "checkmark", tint: .green, title: Text(medium.doneFile),
                       message: Text(withNote(Strings.doneMessageISO(path: url.path)))) {
                Button(Strings.showInFinder) { NSWorkspace.shared.activateFileViewerSelecting([url]) }
                    .secondaryAction()
                startOver
            }
        case .failed(let message)?:
            StatusPage(symbol: "minus.circle.fill", title: Text(failedTitle), message: Text(message)) {
                Button(Strings.tryAgain) { writer.send(.tryAgain) }
                    .primaryAction()
                Button(Strings.chooseAnother) { writer.send(.startOver) }
                    .secondaryAction()
                DetailsButton(text: state.log)
                HelpButton {
                    HelpRequest.write(writer.state)
                } report: {
                    .write(writer.state, check: app.compatibility(hardware: hardware), hardware: hardware)
                }
                ReportButton {
                    .write(writer.state, check: app.compatibility(hardware: hardware), hardware: hardware)
                }
            }
        case nil:
            LoadingPage(title: Text(""))
        }
    }

    private var startOver: some View {
        Button(Strings.startOver) { writer.send(.startOver) }
            .primaryAction()
    }

    private var systemName: String? { state.systemName(of: state.job?.source) }

    private var medium: MediumText { state.job?.source.mediumText ?? .installer }

    private func withNote(_ body: String) -> String {
        [body, medium.note].filter { !$0.isEmpty }.joined(separator: "\n\n")
    }

    private var isTunaOS: Bool {
        switch state.job?.source {
        case .target?, .cell?: return true
        default: return false
        }
    }

    private var usbMessage: String {
        let body = withNote(medium.doneDrive(systemName))
        let note = state.job?.source.otherSystem?.note ?? ""
        return note.isEmpty ? body : "\(body)\n\n\(note)"
    }

    private var failedTitle: String {
        Strings.failedTitle(kind: state.failureKind, name: systemName,
                            downloading: state.failureStage == .downloading, medium: medium)
    }
}
