// SPDX-License-Identifier: Apache-2.0
// Copyright TunaOS contributors.
//
// Copied from tuna-os/iso-builder desktop/macos/Sources/MediaWriterCore/FlowController.swift
// (b7774cf) under the Apache License, Version 2.0 (see LICENSE-APACHE-2.0 at
// the root of this Swift package). Modified in Bootsahi: cells are staged with `medium`; success needs a `done` event.
// Distributed as part of Bootsahi (Escape Hatch for macOS, GPL-3.0).

import Foundation

/// Runs the side effects of `FlowState`: catalog loading, drive polling while
/// the Destination step is visible, and the build → (elevated) write job.
@MainActor
public final class FlowController: ObservableObject {
    @Published public private(set) var state: FlowState

    /// The `moves` of the helper, for the Move list. Empty until it answers.
    @Published public private(set) var moves: [MoveListing] = []
    private var movesLoad: Task<Void, Never>?

    public let client: HelperClient
    /// `.administrator` for the real helper; `.eventsFile` with the fake
    /// helper (same file-tailing path, no password prompt).
    public let writeMode: LaunchMode
    /// Where an ISO bound for a USB stick is staged (Caches).
    public let stagingDirectory: URL
    public var catalogBaseURL: String?
    /// False when an organization limits the systems this app offers.
    public var offersOtherSystems = true
    public var drivePollInterval: TimeInterval = 2

    private var currentRun: HelperRun?
    /// Set by Cancel; also covers the gaps between helper invocations.
    private var cancelRequested = false
    /// The `check-image --bootables` run of the newest Bootables link.
    private var bootablesCheck: HelperRun? {
        didSet { if checkingImage != (bootablesCheck != nil) { checkingImage = bootablesCheck != nil } }
    }
    /// The helper checks a picked system's signature, which takes a moment.
    @Published public private(set) var checkingImage = false
    private var bootablesGeneration = 0
    /// Why the typed image could not be used; "" otherwise.
    @Published public private(set) var imageProblem = ""
    /// The last `signature` event of the helper run that just ended.
    private var lastSignature: SignatureEvent?
    private var drivePoll: Task<Void, Never>?
    /// A successfully built ISO kept for "Try Again" after a failed write.
    private var staged: (source: BuildSource, url: URL)?

    public init(
        client: HelperClient,
        writeMode: LaunchMode,
        stagingDirectory: URL,
        state: FlowState = FlowState()
    ) {
        self.client = client
        self.writeMode = writeMode
        self.stagingDirectory = stagingDirectory
        self.state = state
    }

    /// Loads the catalog once; later calls (window re-appearing) are no-ops.
    public func start() {
        guard state.catalog == nil, !state.loadingCatalog else { return }
        send(.reloadCatalog)
    }

    /// Reads `moves` in the background, apart from the catalog of the writer.
    /// It is for display only, so `offersOtherSystems` does not turn it off,
    /// and a failure is not reported. A later call tries again.
    public func loadMoves() {
        guard moves.isEmpty, movesLoad == nil else { return }
        movesLoad = Task { [weak self, client] in
            let found = try? await client.moves()
            if let found { self?.moves = found }
            self?.movesLoad = nil
        }
    }

    /// Waits for the `moves` read in progress, if any.
    public func movesSettled() async {
        await movesLoad?.value
    }

    public func send(_ action: FlowAction) {
        let effect = state.reduce(action)
        switch effect {
        case .loadCatalog?:
            Task { await loadCatalog() }
        case .startJob(let job)?:
            Task { await run(job) }
        case nil:
            break
        }
        updateDrivePolling()
    }

    /// A tunaos-media-writer:// URL (SwiftUI `onOpenURL`).
    public func open(link url: URL) {
        if let link = try? LaunchLink.parse(url) {
            open(link)
        } else {
            send(.linkRejected)
        }
    }

    /// An already parsed link: selects its target (and cell) and waits on
    /// the USB-stick step. Never starts a job.
    public func open(_ link: LaunchLink.Link) {
        if !link.system.isEmpty {
            open(system: link.system)
        } else if link.bootables.isEmpty {
            send(.openTarget(link))
        } else {
            open(bootables: link.bootables)
        }
    }

    /// A Bootables link: the helper reads the listing from the signed
    /// Bootables catalog and checks the image signature
    /// (`check-image --bootables`). Only a passing check opens step 2, with
    /// the listing's name and signer. Nothing is built or written here, and
    /// a refusal selects nothing. A newer link replaces a check that still
    /// runs. Mirrors the Linux app's `Controller.open_bootables`.
    ///
    /// `platform` is the kind of computer chosen on the system's page. A link
    /// names none, and the helper then takes its default, linux/amd64.
    public func open(bootables listing: String, platform: String? = nil) {
        let seenListing = LockedValue<BootablesEvent?>(nil)
        let seenSignature = LockedValue<SignatureEvent?>(nil)
        let arguments = ["check-image", "--bootables", listing] + (platform.map { ["--platform", $0] } ?? [])
        checkLink(arguments) { event in
            switch event {
            case .bootables(let value): seenListing.set(value)
            case .signature(let value): seenSignature.set(value)
            default: break
            }
        } action: {
            guard let listed = seenListing.get(), let signed = seenSignature.get(),
                  listed.listing == listing, signed.image == listed.image, !signed.signedBy.isEmpty
            else { return nil }
            return .openBootables(listing: listing, displayName: listed.displayName, signedBy: signed.signedBy,
                                  platform: platform, installer: listed.installer == true)
        }
    }

    /// A link to a system that is not a bootc image: the helper reads it from
    /// the signed Bootables catalog (`system --id`). Then it goes on like a
    /// Bootables link.
    public func open(system id: String) {
        let seen = LockedValue<OtherSystem?>(nil)
        checkLink(["system", "--id", id]) { event in
            if case .system(let value) = event { seen.set(value) }
        } action: {
            guard let system = seen.get(), system.id == id, !system.from.isEmpty else { return nil }
            return .openSystem(system)
        }
    }

    /// An image that the person typed, and the GitHub repository that must
    /// have signed it. It goes on to step 2 only after the helper checked the
    /// signature. A field with the wrong form never reaches the helper, and
    /// no link fills in either field. Mirrors `Controller.open_image`.
    public func open(image typedImage: String, signer typedSigner: String) {
        guard offersOtherSystems, state.step == .choose else { return }
        let image = typedImage.trimmingCharacters(in: .whitespacesAndNewlines)
        let signer = typedSigner.trimmingCharacters(in: .whitespacesAndNewlines)
        guard CustomImage.isValidImage(image) else {
            imageProblem = Strings.imageForm
            return
        }
        guard CustomImage.isValidSigner(signer) else {
            imageProblem = Strings.imageSignerForm
            return
        }
        imageProblem = ""
        let seen = LockedValue<SignatureEvent?>(nil)
        checkLink(["check-image", "--image", image, "--signed-by", signer]) { event in
            if case .signature(let value) = event { seen.set(value) }
        } action: {
            guard let signed = seen.get(), CustomImage.accepts(signed, image: image, signer: signer) else { return nil }
            return .openImage(.image(reference: signed.image, signer: signer, signedBy: signed.signedBy,
                                     digest: signed.platformDigest ?? "", installer: signed.installer == true))
        } refused: { [weak self] message in
            let signedBy = CustomImage.signerRepository(signer)
            self?.imageProblem = message.isEmpty ? Strings.imageCheckFailed(signer: signedBy) : message
        }
    }

    /// The person closed the fields: nothing may be selected after that.
    public func closeImage() {
        if state.step == .choose { cancelCheck() }
        imageProblem = ""
    }

    /// Runs the helper check of a link; `action` gives what to do once it
    /// passed, or nil when its events do not agree. `refused` gets why it did
    /// not pass ("" = the helper did not say); without it that is an alert.
    private func checkLink(_ arguments: [String], onEvent: @escaping @Sendable (HelperEvent) -> Void,
                           action: @escaping @MainActor () -> FlowAction?,
                           refused: (@MainActor (String) -> Void)? = nil) {
        guard state.step != .progress else {
            send(.linkBusy)
            return
        }
        bootablesCheck?.cancel()
        bootablesGeneration += 1
        let generation = bootablesGeneration
        let run = client.start(arguments, mode: .direct, cancellable: true, onEvent: onEvent)
        bootablesCheck = run
        Task { @MainActor [weak self] in
            let result = await run.result()
            guard let self, self.bootablesGeneration == generation else { return } // replaced
            self.bootablesCheck = nil
            if result.succeeded, let next = action() {
                self.send(next)
            } else {
                let message = result.error?.message ?? ""
                if let refused {
                    refused(message)
                    return
                }
                self.send(.bootablesRefused(message.isEmpty ? Strings.linkBootablesFailed : message))
            }
        }
    }

    /// Forgets the check that `open(bootables:)` runs: the person went back.
    public func cancelCheck() {
        bootablesCheck?.cancel()
        bootablesCheck = nil
        bootablesGeneration += 1
    }

    /// The `--target ID` launch argument.
    public func open(targetArgument value: String) {
        if let id = try? LaunchLink.targetID(value) {
            open(LaunchLink.Link(target: id))
        } else {
            send(.linkRejected)
        }
    }

    public func cancel() {
        cancelRequested = true
        currentRun?.cancel()
    }

    // MARK: Catalog

    private func loadCatalog() async {
        do {
            let version = try await client.version()
            guard version.protocolVersion == supportedHelperProtocol else {
                send(.catalogFailed(HelperFailure(
                    message: Strings.helperTooOld,
                    details: "helper \(version.helper) speaks protocol \(version.protocolVersion), app needs \(supportedHelperProtocol)",
                    code: .helperTooOld)))
                return
            }
            async let listed: Void = loadListings()
            do {
                send(.catalogLoaded(try await client.catalog(baseURL: catalogBaseURL)))
            } catch {
                await listed
                throw error
            }
            await listed
        } catch let failure as HelperFailure {
            send(.catalogFailed(failure))
        } catch {
            send(.catalogFailed(HelperFailure(message: error.localizedDescription, details: "")))
        }
        // Without this list the other systems still work, so a failure is not
        // reported; a link to one of these systems reports its own.
        if state.catalog != nil || !state.listings.isEmpty, offersOtherSystems, let systems = try? await client.systems() {
            send(.systemsLoaded(systems))
        }
    }

    private func loadListings() async {
        guard offersOtherSystems else { return }
        do {
            send(.listingsLoaded(try await client.listings()))
        } catch let failure as HelperFailure {
            send(.listingsFailed(failure))
        } catch {
            send(.listingsFailed(HelperFailure(message: error.localizedDescription, details: "")))
        }
    }

    // MARK: Drives

    private func updateDrivePolling() {
        if state.step == .destination {
            guard drivePoll == nil else { return }
            drivePoll = Task { [weak self] in
                while !Task.isCancelled {
                    guard let self else { return }
                    await self.refreshDrives()
                    let interval = self.drivePollInterval
                    try? await Task.sleep(nanoseconds: UInt64(interval * 1_000_000_000))
                }
            }
        } else if let poll = drivePoll {
            poll.cancel()
            drivePoll = nil
        }
    }

    public func refreshDrives() async {
        do {
            let drives = try await client.drives(exclude: stagingDirectory.path)
            guard !Task.isCancelled else { return }
            send(.drivesUpdated(drives))
        } catch {
            send(.drivesFailed(error.localizedDescription))
        }
    }

    // MARK: Job

    /// Runs one helper invocation, delivering its events to the reducer in
    /// order before returning.
    private func runHelper(_ args: [String], mode: LaunchMode) async -> HelperResult {
        var continuation: AsyncStream<HelperEvent>.Continuation!
        let events = AsyncStream<HelperEvent>(bufferingPolicy: .unbounded) { continuation = $0 }
        let sink = continuation!
        let run = client.start(args, mode: mode, cancellable: true) { sink.yield($0) }
        currentRun = run
        lastSignature = nil
        if cancelRequested { run.cancel() }
        let consumer = Task { @MainActor [weak self] in
            for await event in events {
                if case .signature(let signature) = event { self?.lastSignature = signature }
                self?.send(.helperEvent(event))
            }
        }
        let result = await run.result()
        sink.finish()
        await consumer.value
        currentRun = nil
        if !result.stderr.isEmpty { send(.appendLog(result.stderr)) }
        return result
    }

    /// The `done` event of a completed job, or nil after reporting why it
    /// did not complete. Success needs exit 0 AND a `done` event; exit 130
    /// (or a `cancelled` error, or a dismissed password prompt) is a cancel.
    private func finish(_ result: HelperResult) -> DoneEvent? {
        if result.completed, let done = result.done { return done }
        if result.cancelled {
            send(.cancelled)
        } else {
            send(.failed(result.appFailure ?? (result.error == nil ? .helperStopped : .helperError),
                         message: result.error?.message ?? Strings.helperStoppedUnexpectedly))
        }
        return nil
    }

    private func run(_ job: Job) async {
        cancelRequested = false
        // Keep the Mac awake for a 10–30 minute download/build/write.
        let activity = ProcessInfo.processInfo.beginActivity(
            options: [.userInitiated, .idleSystemSleepDisabled], reason: job.source.mediumText.jobName)
        defer { ProcessInfo.processInfo.endActivity(activity) }
        switch job.destination {
        case .isoFile(let url):
            let result = await runHelper(job.buildArguments(output: url.path), mode: .direct)
            if !result.completed { try? FileManager.default.removeItem(at: url) }
            guard let done = finish(result) else { return }
            if signerChanged(job.source) || installerNotChecked(job.source, done) {
                try? FileManager.default.removeItem(at: url)
                return
            }
            send(.finished(.savedISO(url)))

        case .drive(let drive):
            let iso: URL
            if let staged, staged.source == job.source, FileManager.default.fileExists(atPath: staged.url.path) {
                iso = staged.url
            } else {
                discardStagedISO()
                do {
                    try FileManager.default.createDirectory(at: stagingDirectory, withIntermediateDirectories: true)
                } catch {
                    send(.failed(.stagingDirectory, message: error.localizedDescription))
                    return
                }
                iso = stagingDirectory.appendingPathComponent(state.defaultISOFilename)
                let result = await runHelper(job.buildArguments(output: iso.path), mode: .direct)
                guard let done = finish(result) else {
                    try? FileManager.default.removeItem(at: iso)
                    return
                }
                if signerChanged(job.source) || installerNotChecked(job.source, done) {
                    try? FileManager.default.removeItem(at: iso)
                    return
                }
                if case .cell(_, _, let digest) = job.source, !digest.isEmpty,
                   done.manifest?.lowercased() != digest.lowercased() {
                    // The link pinned a manifest and the registry now serves
                    // another one: never write an image the link did not mean.
                    try? FileManager.default.removeItem(at: iso)
                    send(.failed(.digestChanged, message: Strings.cellDigestChanged))
                    return
                }
                staged = (job.source, iso)
            }

            if cancelRequested {
                send(.cancelled)
                return
            }
            if case .administrator = writeMode { send(.awaitingPermission) }
            let result = await runHelper(Job.writeArguments(iso: iso.path, drive: drive), mode: writeMode)
            if finish(result) != nil {
                discardStagedISO()
                send(.finished(.wroteDrive(drive)))
            }
        }
    }

    /// A Bootables build whose signer is not the one shown to the user: the
    /// catalog changed after the link was checked. Reports it and returns
    /// true; the caller writes nothing.
    private func signerChanged(_ source: BuildSource) -> Bool {
        if case .image(let reference, _, let shown, let digest, _) = source {
            // The tag can move after the check: this must still be the image
            // that the person agreed to.
            guard let signed = lastSignature, signed.image == reference, signed.signedBy == shown,
                  signed.platformDigest == digest
            else {
                send(.finished(.failed(message: Strings.imageChanged)))
                return true
            }
            return false
        }
        guard case .bootables(_, _, let shown, _, _) = source, lastSignature?.signedBy != shown else { return false }
        send(.failed(.signerChanged, message: Strings.bootablesSignerChanged(signer: shown)))
        return true
    }

    /// Another project's installer that the helper did not report as checked.
    /// Reports it and returns true; the caller writes nothing.
    private func installerNotChecked(_ source: BuildSource, _ done: DoneEvent) -> Bool {
        guard let system = source.otherSystem, done.verified != true else { return false }
        send(.failed(.installerNotChecked, message: Strings.systemNotChecked(name: system.name)))
        return true
    }

    private func discardStagedISO() {
        if let staged { try? FileManager.default.removeItem(at: staged.url) }
        staged = nil
    }
}
