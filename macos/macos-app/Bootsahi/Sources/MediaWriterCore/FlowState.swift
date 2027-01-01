// SPDX-License-Identifier: Apache-2.0
// Copyright TunaOS contributors.
//
// Copied from tuna-os/iso-builder desktop/macos/Sources/MediaWriterCore/FlowState.swift
// (b7774cf) under the Apache License, Version 2.0 (see LICENSE-APACHE-2.0 at
// the root of this Swift package). Modified in Bootsahi: prepared installer cells from links.
// Distributed as part of Bootsahi (Escape Hatch for macOS, GPL-3.0).

import Foundation

// The 4-step flow (Choose → Destination → Progress → Done) as a pure value
// type: `reduce` applies an action and returns the side effect the controller
// must run. Everything here is unit-tested without processes or UI.

public enum FlowStep: Int, CaseIterable, Sendable {
    case choose, destination, progress, done
}

public enum BuildSource: Equatable, Sendable {
    case target(Catalog.Target)
    /// A `build-request.json` exported from iso.tunaos.org.
    case request(url: URL, summary: String, outputFilename: String?)
    /// A prepared installer cell named by a link (`…&cell=REF`), staged with
    /// `medium` instead of built. `digest` ("" = not pinned) must equal the
    /// staged manifest.
    case cell(target: Catalog.Target, ref: String, digest: String)

    /// A Bootables listing (`…build?bootables=OWNER%2FID`) whose image the
    /// helper checked: `signedBy` is the repository that signed it, shown to
    /// the user and compared with the signer of the build. `platform` is the
    /// kind of computer the stick is for; nil from a link, which names none.
    /// `installer`: the helper says it puts an installer on the stick.
    case bootables(listing: String, displayName: String, signedBy: String, platform: String? = nil,
                   installer: Bool = false)

    /// An image that the person typed, after the helper checked that `signer`
    /// (OWNER/NAME or OWNER/NAME@BRANCH) signed it. `digest` is what the check
    /// found; the build must report the same one.
    case image(reference: String, signer: String, signedBy: String, digest: String, installer: Bool)

    /// A system that is not a bootc image: the project's own installer is
    /// downloaded, compared with the project's checksum and written.
    case system(OtherSystem)

    public var isCell: Bool {
        if case .cell = self { return true }
        return false
    }

    /// An image that is not in the catalog has an installer only when the
    /// helper says it adds one (`installer`, helper/PROTOCOL.md).
    public var mayLackInstaller: Bool {
        switch self {
        case .bootables(_, _, _, _, let installer), .image(_, _, _, _, let installer): return !installer
        default: return false
        }
    }

    public var mediumText: MediumText { mayLackInstaller ? .tryOnly : .installer }

    /// Downloaded as it is; nothing is built.
    public var isReadyMade: Bool {
        if case .system = self { return true }
        return isCell
    }

    public var otherSystem: OtherSystem? {
        if case .system(let system) = self { return system }
        return nil
    }
}

public enum Destination: Equatable, Sendable {
    case drive(Drive)
    case isoFile(URL)
}

public struct Job: Equatable, Sendable {
    public var source: BuildSource
    public var destination: Destination

    public init(source: BuildSource, destination: Destination) {
        self.source = source
        self.destination = destination
    }

    /// The steps of this job. A ready-made installer needs no build, and a
    /// saved file is neither written to a stick nor read back.
    public var parts: [ProgressStage.Part] {
        [.download] + (source.isReadyMade ? [] : [.build]) + (writesDrive ? [.write, .check] : [])
    }

    public var writesDrive: Bool {
        if case .drive = destination { return true }
        return false
    }

    /// The first helper step: `build` for targets and build requests,
    /// `medium` for a prepared installer cell. Its output is what `write`
    /// puts on the stick.
    public func buildArguments(output: String) -> [String] {
        switch source {
        case .target(let target):
            return ["build", "--target", target.id, "--out", output]
        case .request(let url, _, _):
            return ["build", "--request", url.path, "--out", output]
        case .cell(_, let ref, _):
            return ["medium", "--cell", ref, "--out", output]
        case .bootables(let listing, _, _, let platform, _):
            return ["build", "--bootables", listing, "--out", output] + (platform.map { ["--platform", $0] } ?? [])
        case .image(let reference, let signer, _, _, _):
            return ["build", "--image", reference, "--signed-by", signer, "--out", output]
        case .system(let system):
            return ["system", "--id", system.id, "--out", output]
        }
    }

    public static func writeArguments(iso: String, drive: Drive) -> [String] {
        ["write", "--iso", iso, "--device", drive.id]
    }
}

public enum ProgressStage: Equatable, Sendable {
    case preparing, downloading, building, waitingForPermission, writing, verifying

    public var label: String {
        switch self {
        case .preparing: return Strings.phasePreparing
        case .downloading: return Strings.phaseDownloading
        case .building: return MediumText.installer.building
        case .waitingForPermission: return Strings.phaseWaitingForPermission
        case .writing: return Strings.phaseWriting
        case .verifying: return Strings.phaseVerifying
        }
    }

    /// The list under the progress bar: what a job does, in order.
    public enum Part: Equatable, Sendable {
        case download, build, write, check

        public var label: String {
            switch self {
            case .download: return Strings.partDownload
            case .build: return Strings.partBuild
            case .write: return Strings.partWrite
            case .check: return Strings.partCheck
            }
        }
    }

    /// Nil before the first step has begun.
    public var part: Part? {
        switch self {
        case .preparing: return nil
        case .downloading: return .download
        case .building: return .build
        case .waitingForPermission, .writing: return .write
        case .verifying: return .check
        }
    }

    init(_ phase: HelperPhase) {
        switch phase {
        case .download: self = .downloading
        case .unpack, .overlay, .erofs, .esp, .iso: self = .building
        case .write: self = .writing
        case .verify: self = .verifying
        }
    }
}

/// Why the writer failed, as a stable code for the diagnostic report.
public enum WriteFailureCode: String, Sendable {
    case catalog, listings
    case helperTooOld = "helper-too-old"
    case stagingDirectory = "staging-directory"
    case helperNotStarted = "helper-not-started"
    case permissionFailed = "permission-failed"
    case helperError = "helper-error"
    case helperStopped = "helper-stopped"
    case signerChanged = "signer-changed"
    case installerNotChecked = "installer-not-checked"
    case digestChanged = "digest-changed"
}

public enum Outcome: Equatable, Sendable {
    case wroteDrive(Drive)
    case savedISO(URL)
    case failed(message: String)
}

public enum FlowAction: Equatable, Sendable {
    case reloadCatalog
    case catalogLoaded(Catalog)
    case catalogFailed(HelperFailure)
    case selectDesktop(String)
    case selectBase(String)
    case selectPlatform(String)
    case openRequest(BuildSource)
    /// `--target ID` or tunaos-media-writer://build?target=ID[&cell=…&digest=…]
    /// (see LaunchLink).
    case openTarget(LaunchLink.Link)
    /// A link or `--target` value LaunchLink refused.
    case linkRejected
    case dismissLinkError
    /// A Bootables link whose listing and image signature the helper checked
    /// (`FlowController.open(bootables:)`): opens step 2 like a target link.
    case openBootables(listing: String, displayName: String, signedBy: String, platform: String? = nil,
                       installer: Bool = false)
    /// A system from the list on step 1 or from a link, as the helper read
    /// it from the signed Bootables catalog: opens step 2 like a target link.
    case openSystem(OtherSystem)
    /// A typed image that the helper checked (`FlowController.open(image:signer:)`):
    /// opens step 2 like a target link.
    case openImage(BuildSource)
    case systemsLoaded([OtherSystem])
    case listingsLoaded([Listing])
    case listingsFailed(HelperFailure)
    /// Opens the page of a system of the list, or closes it. Its image is
    /// checked when the person goes on (`FlowController.open(bootables:)`).
    case selectListing(String?)
    /// The kind of computer the stick is for, on the page of a listed system.
    case selectListingPlatform(String)
    /// A Bootables link the helper refused: nothing is selected.
    case bootablesRefused(String)
    /// A link arrived during a build or write.
    case linkBusy
    case continueToDestination
    case back
    case drivesUpdated([Drive])
    case drivesFailed(String)
    case selectDrive(String?)
    case requestErase
    case dismissErase
    case confirmErase
    case saveISO(URL)
    case helperEvent(HelperEvent)
    case appendLog(String)
    case awaitingPermission
    case finished(Outcome)
    /// `.finished(.failed)` with the code of the failure.
    case failed(WriteFailureCode, message: String)
    case cancelled
    case tryAgain
    case startOver
}

public enum FlowEffect: Equatable, Sendable {
    case loadCatalog
    case startJob(Job)
}

/// Overall progress for the single progress bar: each phase owns a band of
/// 0…1 so the bar never jumps backwards between phases.
public enum OverallProgress {
    static let buildPhases: [HelperPhase] = [.unpack, .overlay, .erofs, .esp, .iso]

    /// `fetchesCell`: a cell is staged by `medium`, and another system's
    /// installer by `system`. Both report only `download`, so the download owns the whole band before the write.
    public static func band(for phase: HelperPhase, writesDrive: Bool, fetchesCell: Bool = false) -> ClosedRange<Double> {
        let download: ClosedRange<Double> = fetchesCell ? 0...0.65 : writesDrive ? 0...0.40 : 0...0.60
        let build: ClosedRange<Double> = writesDrive ? 0.40...0.65 : 0.60...1.0
        switch phase {
        case .download:
            return download
        case .write:
            return 0.65...0.92
        case .verify:
            return 0.92...1.0
        default:
            let index = Double(buildPhases.firstIndex(of: phase) ?? 0)
            let width = (build.upperBound - build.lowerBound) / Double(buildPhases.count)
            let lower = build.lowerBound + index * width
            return lower...(lower + width)
        }
    }

    public static func fraction(_ event: ProgressEvent, writesDrive: Bool, fetchesCell: Bool = false) -> Double? {
        guard let phase = event.knownPhase else { return nil }
        let band = band(for: phase, writesDrive: writesDrive, fetchesCell: fetchesCell)
        var inPhase = 0.0
        if let current = event.current, let total = event.total, total > 0 {
            inPhase = min(max(Double(current) / Double(total), 0), 1)
        }
        return band.lowerBound + (band.upperBound - band.lowerBound) * inPhase
    }
}

public struct FlowState: Equatable, Sendable {
    public var step: FlowStep = .choose

    // 1. Choose
    public var catalog: Catalog?
    public var catalogError: HelperFailure?
    public var loadingCatalog = false
    public var platform: String
    public var desktopID: String?
    public var baseID: String?
    /// Systems that are not bootc images, by name. Empty until they are
    /// loaded, and when they could not be.
    public var systems: [OtherSystem] = []
    /// The systems of the signed Bootables catalog, project by project.
    public var listings: [Listing] = []
    public var listingsError: HelperFailure?
    /// The system whose page is open, and whose look the window takes.
    public var selectedListing: String?
    /// The kind of computer the person chose on that page; nil = its default.
    private var listingChoice: String?
    /// Overrides the desktop/base/platform choice: a build-request.json, or
    /// the exact catalog target a link opened (editions included).
    public var request: BuildSource?
    /// A link that arrived before the catalog; opened once it loads.
    public var pendingLink: LaunchLink.Link?
    /// Shown as an alert on any step.
    public var linkError: String?

    // 2. Destination
    public var drives: [Drive] = []
    public var drivesError: String?
    public var selectedDriveID: String?
    public var pendingErase: Drive?
    public var notice: String?

    // 3. Progress
    public var job: Job?
    public var stage: ProgressStage = .preparing
    /// nil = indeterminate.
    public var fraction: Double?
    public var bytesDone: Int64?
    public var bytesTotal: Int64?

    // 4. Done
    public var outcome: Outcome?
    /// The kind of the helper's last error event, and the stage it came in:
    /// the failure page's title depends on both.
    public private(set) var failureKind: String?
    public private(set) var failureStage: ProgressStage = .preparing
    /// Why the job failed; nil before it did.
    public private(set) var failureCode: WriteFailureCode?
    /// Helper log for "Show Details" (stderr + `log` events of the last job).
    public var log = ""

    /// macOS cannot boot these images (Apple Silicon) or is the wrong place to
    /// run them, so the stick is for a PC: default to x86-64 rather than the
    /// Mac's own architecture. ARM targets stay reachable under More options.
    public init(preferredPlatform: String = "linux/amd64") {
        platform = preferredPlatform
    }

    // MARK: Derived

    private func targets(desktop: String? = nil, base: String? = nil, platform: String? = nil) -> [Catalog.Target] {
        (catalog?.targets ?? []).filter {
            (desktop == nil || $0.desktop == desktop)
                && (base == nil || $0.base == base)
                && (platform == nil || $0.platform == platform)
        }
    }

    public var availableDesktops: [Catalog.Desktop] {
        let ids = Set(targets(platform: platform).map(\.desktop))
        return (catalog?.desktops ?? []).filter { ids.contains($0.id) }
    }

    public var availableBases: [Catalog.Base] {
        guard let desktopID else { return [] }
        let ids = Set(targets(desktop: desktopID, platform: platform).map(\.base))
        return (catalog?.bases ?? []).filter { ids.contains($0.id) }
    }

    public var availablePlatforms: [String] {
        let all = Set(targets(desktop: desktopID).map(\.platform))
        return all.sorted { a, b in
            // x86-64 first, then alphabetical.
            (a.hasPrefix("linux/amd64") ? 0 : 1, a) < (b.hasPrefix("linux/amd64") ? 0 : 1, b)
        }
    }

    public var selectedTarget: Catalog.Target? {
        guard let desktopID, let baseID else { return nil }
        return target(desktop: desktopID, base: baseID)
    }

    /// What picking this base for this desktop gives.
    private func target(desktop: String, base: String) -> Catalog.Target? {
        let matches = targets(desktop: desktop, base: base, platform: platform)
        return matches.first(where: \.isStandardGeneric) ?? matches.first
    }

    /// Every image of this desktop for the chosen computer type is untested.
    public func isUntested(desktop: String) -> Bool {
        targets(desktop: desktop, platform: platform).allSatisfy(\.isUntested)
    }

    /// A choice in the base picker: "Fedora 44 (not tested)".
    public func label(of base: Catalog.Base) -> String {
        guard let desktopID, target(desktop: desktopID, base: base.id)?.isUntested == true else { return base.label }
        return Strings.baseNotTested(base.label)
    }

    /// The day the test results were read, for people. nil when unknown.
    public var testedOn: String? {
        guard catalog?.targets.contains(where: { $0.tested != nil }) == true,
              let text = catalog?.generatedAt, let date = ISO8601DateFormatter().date(from: text) else { return nil }
        let formatter = DateFormatter()
        formatter.dateStyle = .long
        formatter.timeStyle = .none
        formatter.timeZone = TimeZone(identifier: "UTC")
        return formatter.string(from: date)
    }

    /// The chosen system is not tested.
    public var isUntestedSource: Bool {
        switch source {
        case .target(let target)?, .cell(let target, _, _)?: return target.isUntested
        default: return false
        }
    }

    public var source: BuildSource? {
        if let request { return request }
        guard let target = selectedTarget else { return nil }
        // A target with a pinned installer image stages the prepared image
        // instead of building one: the cell and its manifest digest ride
        // the source exactly like a deep link's, so the cell path (medium
        // + digest check) applies unchanged.
        if let pin = target.installer {
            return .cell(target: target, ref: pin.ref, digest: pin.manifestDigest)
        }
        return .target(target)
    }

    /// The listing whose name, logo and colour the window shows: the open one,
    /// or the one on its way to the stick. Nil until something is picked.
    public var brand: Listing? {
        let picked = step == .choose ? nil : job?.source ?? source
        switch picked {
        case .bootables(let listing, _, _, _, _)?:
            return listings.first { $0.id == listing }
        case .target(let target)?, .cell(let target, _, _)?:
            return listings.first { $0.id == "tuna-os/\(target.base)-\(target.desktop)" }
        case .request?, .system?, .image?:
            return nil
        case nil:
            return listings.first { $0.id == selectedListing }
        }
    }

    /// The kind of computer a stick of this listing is for.
    public func platform(for listing: Listing) -> String {
        listingChoice.flatMap { listing.platforms.contains($0) ? $0 : nil } ?? listing.platforms[0]
    }

    public var selectedDrive: Drive? {
        drives.first { $0.id == selectedDriveID }
    }

    /// The chosen system's installer does not fit on this stick.
    public func isTooSmall(_ drive: Drive) -> Bool {
        drive.sizeBytes < source?.otherSystem?.bytes ?? 0
    }

    /// "Save as ISO File" fits: a cell, and some other systems' installers,
    /// are raw images for a stick.
    public var canSaveISO: Bool {
        guard let source, !source.isCell else { return false }
        return source.otherSystem.map { $0.file.lowercased().hasSuffix(".iso") } ?? true
    }

    /// A stick is selected and it is large enough.
    public var canWrite: Bool {
        selectedDrive.map { !isTooSmall($0) } ?? false
    }

    public var defaultISOFilename: String {
        switch source {
        case .request(_, _, let name?):
            return name
        case .target(let t):
            let arch = t.platform.split(separator: "/").dropFirst().first.map(String.init) ?? "amd64"
            return "tunaos-\(t.base)-\(t.desktop)-\(arch).iso"
        case .bootables(let listing, _, _, let platform, _):
            let arm = platform == "linux/arm64" ? "-arm64" : ""
            return "bootables-\(listing.replacingOccurrences(of: "/", with: "-"))\(arm).iso"
        case .image(let reference, _, _, _, _):
            let name = reference.split(separator: "/").last?.prefix { $0 != ":" } ?? "image"
            return "\(name.prefix(100)).iso"
        case .system(let system):
            return "\(system.id).iso"
        case .cell:
            // The staged raw image (helper/PROTOCOL.md `medium`), never saved
            // as an ISO.
            return "staged.img"
        default:
            return "tunaos.iso"
        }
    }

    private var defaultParts: (base: String?, desktop: String?) {
        guard let id = catalog?.defaultTarget else { return (nil, nil) }
        let parts = id.split(separator: ":", maxSplits: 2).map(String.init)
        return (parts.first, parts.count > 1 ? parts[1] : nil)
    }

    // MARK: Reducer

    private mutating func resolveSelection() {
        if availableDesktops.isEmpty, let first = catalog?.targets.first(where: \.isStandardGeneric) ?? catalog?.targets.first {
            platform = first.platform
        }
        // Where the app chooses, it takes a tested image before an untested one.
        let desktops = availableDesktops.map(\.id)
        if desktopID == nil || !desktops.contains(desktopID!) {
            let tested = desktops.filter { !isUntested(desktop: $0) }
            let preferred = defaultParts.desktop
            desktopID = (tested.isEmpty ? desktops : tested).first { $0 == preferred }
                ?? tested.first ?? desktops.first
        }
        let bases = availableBases.map(\.id)
        if baseID == nil || !bases.contains(baseID!) {
            let tested = bases.filter { target(desktop: desktopID ?? "", base: $0)?.isUntested == false }
            let preferred = defaultParts.base
            baseID = (tested.isEmpty ? bases : tested).first { $0 == preferred } ?? tested.first ?? bases.first
        }
    }

    private mutating func resetProgress() {
        stage = .preparing
        fraction = nil
        bytesDone = nil
        bytesTotal = nil
        log = ""
        outcome = nil
        notice = nil
        failureKind = nil
        failureCode = nil
    }

    @discardableResult
    public mutating func reduce(_ action: FlowAction) -> FlowEffect? {
        switch action {
        case .reloadCatalog:
            loadingCatalog = true
            catalogError = nil
            listingsError = nil
            return .loadCatalog

        case .catalogLoaded(let loaded):
            loadingCatalog = false
            catalogError = nil
            catalog = loaded
            resolveSelection()
            if let link = pendingLink {
                pendingLink = nil
                return reduce(.openTarget(link))
            }

        case .catalogFailed(let failure):
            loadingCatalog = false
            catalogError = failure

        case .selectDesktop(let id):
            guard availableDesktops.contains(where: { $0.id == id }) else { return nil }
            desktopID = id
            resolveSelection()

        case .selectBase(let id):
            guard availableBases.contains(where: { $0.id == id }) else { return nil }
            baseID = id

        case .selectPlatform(let id):
            guard availablePlatforms.contains(id) else { return nil }
            platform = id
            resolveSelection()

        case .openRequest(let source):
            guard step == .choose else { return nil }
            request = source
            step = .destination
            notice = nil

        case .continueToDestination:
            guard step == .choose, source != nil else { return nil }
            step = .destination
            notice = nil

        case .openTarget(let link):
            // Exactly like picking the target on step 1 and pressing
            // Continue; never starts a job: the user still picks a drive
            // and confirms the erase.
            guard step != .progress else {
                linkError = Strings.linkBusy
                return nil
            }
            guard let catalog else {
                pendingLink = link
                return nil
            }
            if let withheld = catalog.withheld?.first(where: { $0.id == link.target }) {
                linkError = Strings.linkWithheld(reason: withheld.note)
                return nil
            }
            guard let target = catalog.targets.first(where: { $0.id == link.target }) else {
                linkError = Strings.linkUnknownTarget
                return nil
            }
            guard link.cell.isEmpty || LaunchLink.cell(link.cell, isIn: target.image) else {
                linkError = Strings.linkInvalid
                return nil
            }
            platform = target.platform
            desktopID = target.desktop
            baseID = target.base
            request = link.cell.isEmpty
                ? .target(target)
                : .cell(target: target, ref: link.cell, digest: link.digest)
            pendingErase = nil
            outcome = nil
            job = nil
            notice = nil
            step = .destination

        case .linkRejected:
            linkError = Strings.linkInvalid

        case .linkBusy:
            linkError = Strings.linkBusy

        case .bootablesRefused(let message):
            linkError = message

        case .systemsLoaded(let list):
            systems = list.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }

        case .listingsLoaded(let list):
            listings = list
            listingsError = nil

        case .listingsFailed(let failure):
            listingsError = failure

        case .selectListing(let id):
            guard step == .choose else { return nil }
            let picked = id.flatMap { id in listings.first { $0.id == id } }
            selectedListing = picked?.id
            // Another version keeps the choice only if it has that build.
            listingChoice = listingChoice.flatMap { picked?.platforms.contains($0) == true ? $0 : nil }

        case .selectListingPlatform(let platform):
            guard step == .choose,
                  listings.first(where: { $0.id == selectedListing })?.platforms.contains(platform) == true
            else { return nil }
            listingChoice = platform

        case .openSystem(let system):
            guard step != .progress else {
                linkError = Strings.linkBusy
                return nil
            }
            request = .system(system)
            pendingErase = nil
            outcome = nil
            job = nil
            notice = nil
            step = .destination

        case .openImage(let source):
            guard step == .choose, case .image = source else { return nil }
            request = source
            pendingErase = nil
            outcome = nil
            job = nil
            notice = nil
            step = .destination

        case .openBootables(let listing, let displayName, let signedBy, let platform, let installer):
            // Like a target link: select, open step 2, never start a job.
            guard step != .progress else {
                linkError = Strings.linkBusy
                return nil
            }
            selectedListing = listing
            listingChoice = platform
            request = .bootables(listing: listing, displayName: displayName, signedBy: signedBy, platform: platform,
                                 installer: installer)
            pendingErase = nil
            outcome = nil
            job = nil
            notice = nil
            step = .destination

        case .dismissLinkError:
            linkError = nil

        case .back:
            switch step {
            case .destination:
                step = .choose
                request = nil
                pendingErase = nil
            case .done:
                step = .choose
                request = nil
                outcome = nil
                job = nil
            case .choose, .progress:
                break
            }

        case .drivesUpdated(let list):
            drives = list
            drivesError = nil
            if let id = selectedDriveID, !list.contains(where: { $0.id == id }) {
                selectedDriveID = nil
            }
            if selectedDriveID == nil, list.count == 1 {
                selectedDriveID = list[0].id
            }
            if let pending = pendingErase, !list.contains(pending) {
                // Unplugged or changed while the confirmation was open.
                pendingErase = nil
            }

        case .drivesFailed(let message):
            drivesError = message

        case .selectDrive(let id):
            selectedDriveID = id.flatMap { id in drives.contains { $0.id == id } ? id : nil }

        case .requestErase:
            guard step == .destination, let drive = selectedDrive, source != nil, !isTooSmall(drive) else { return nil }
            pendingErase = drive

        case .dismissErase:
            pendingErase = nil

        case .confirmErase:
            guard step == .destination, let drive = pendingErase, let source else { return nil }
            pendingErase = nil
            return start(Job(source: source, destination: .drive(drive)))

        case .saveISO(let url):
            // A cell is a raw installer image for a stick, not an ISO file.
            guard step == .destination, let source, canSaveISO else { return nil }
            return start(Job(source: source, destination: .isoFile(url)))

        case .helperEvent(let event):
            guard step == .progress, let job else { return nil }
            switch event {
            case .progress(let progress):
                guard let phase = progress.knownPhase else { return nil }
                stage = ProgressStage(phase)
                if let value = OverallProgress.fraction(
                    progress, writesDrive: job.writesDrive, fetchesCell: job.source.isReadyMade) {
                    fraction = max(fraction ?? 0, value)
                }
                if progress.unit == "bytes" {
                    bytesDone = progress.current
                    bytesTotal = progress.total
                } else {
                    bytesDone = nil
                    bytesTotal = nil
                }
            case .log(let entry):
                log += "[\(entry.level ?? "info")] \(entry.message)\n"
            case .error(let error):
                log += "[error:\(error.kind)] \(error.message)\n"
                failureKind = error.kind
                failureStage = stage
            default:
                break
            }

        case .appendLog(let text):
            log += text

        case .awaitingPermission:
            guard step == .progress else { return nil }
            stage = .waitingForPermission
            bytesDone = nil
            bytesTotal = nil

        case .finished(let result):
            guard step == .progress else { return nil }
            outcome = result
            step = .done

        case .failed(let code, let message):
            guard step == .progress else { return nil }
            failureCode = code
            return reduce(.finished(.failed(message: message)))

        case .cancelled:
            guard step == .progress else { return nil }
            step = .destination
            job = nil
            notice = Strings.cancelledNotice

        case .tryAgain:
            guard step == .done else { return nil }
            step = .destination
            outcome = nil
            job = nil

        case .startOver:
            step = .choose
            request = nil
            selectedListing = nil
            listingChoice = nil
            outcome = nil
            job = nil
            notice = nil
        }
        return nil
    }

    private mutating func start(_ newJob: Job) -> FlowEffect {
        resetProgress()
        job = newJob
        step = .progress
        return .startJob(newJob)
    }
}

/// Reads just enough of a build-request.json to show what it builds. The
/// helper validates the full request.
public enum BuildRequestFile {
    private struct Summary: Decodable {
        var schemaVersion: Int
        var image: String
        var options: Options?
        struct Options: Decodable { var outputFilename: String? }
    }

    public static func load(_ url: URL) throws -> BuildSource {
        let data = try Data(contentsOf: url)
        guard let summary = try? JSONDecoder().decode(Summary.self, from: data),
              summary.schemaVersion == 1,
              !summary.image.trimmingCharacters(in: .whitespaces).isEmpty
        else {
            throw HelperFailure(message: Strings.requestUnreadable, details: url.path)
        }
        let image = summary.image.split(separator: "/").last.map(String.init) ?? summary.image
        return .request(url: url, summary: image, outputFilename: summary.options?.outputFilename)
    }
}

public enum Format {
    public static func bytes(_ count: Int64) -> String {
        let formatter = ByteCountFormatter()
        formatter.countStyle = .file
        formatter.allowsNonnumericFormatting = false // "0 KB", not "Zero KB"
        return formatter.string(fromByteCount: count)
    }
}
