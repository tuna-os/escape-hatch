import Foundation
import Combine
import MacMoveCore
import MediaWriterCore

/// Drives the wizard flow from DESIGN.md: welcome -> catalog -> disk-space
/// slider -> options (user/Wi-Fi/LUKS) -> run backend with progress ->
/// guided recoveryOS walkthrough.
///
/// Catalog/options selection happens entirely in this app, before the
/// backend process is even started — the forked asahi-installer only ever
/// installs the single "bootsahi-boot" bootstrap OS (per DESIGN.md's core
/// idea: one bootstrap payload per architecture, not per variant), so it
/// has no reason to know about variant/desktop/stream at all. Those choices
/// only matter for install-config.json. The backend owns partition facts; the
/// Linux agent resolves them from PARTUUIDs recorded in stub_info.json, so the
/// app deliberately emits no macOS device-node guesses.
@MainActor
final class InstallFlowViewModel: ObservableObject {
    enum Step: Equatable {
        case welcome
        case catalog
        case options
        case diskSlider
        case installing
        case recoveryWalkthrough
        case done
        case failed(String)
    }

    @Published private(set) var step: Step = .welcome {
        // Names that waited for a review or an install to end.
        didSet { applyMoves() }
    }
    /// The code of the failure and the step it came in, for the diagnostic
    /// report: `.failed` holds only a sentence.
    private(set) var failureCode: InstallFailureCode?
    private(set) var failureStep: Step?
    @Published private(set) var log: [BackendMessage] = []
    @Published private(set) var pendingAsk: BackendAsk?
    /// The backend's terminal result, if it sent one. nil after a run means the
    /// backend died without reporting — which must be read as failure, never as
    /// success. See json-mode.md's terminal-result section.
    @Published private(set) var backendResult: BackendResult?
    @Published var catalog: Catalog? {
        didSet { applyMoves() }
    }
    /// The helper's `moves`, and what they change about each entry's look.
    private var moves: [MoveListing] = []
    @Published private var moveLooks: [CatalogEntry.ID: MoveLook] = [:]
    @Published var selectedEntry: CatalogEntry? {
        didSet {
            // The user picked another system: the link no longer marks one.
            if let linked = linkedEntry, selectedEntry != linked {
                clearLink()
            }
        }
    }
    /// The entry a migrate link named, once the catalog is known. The
    /// catalog view marks it "From a link".
    @Published private(set) var linkedEntry: CatalogEntry?
    /// The exact ref the install pulls for the linked entry ("" with no link).
    private(set) var linkedImgref = ""
    /// The link's switch mode, recorded; this flow shows no switch mode, so
    /// it is accepted and kept, not applied.
    private(set) var linkedSwitch = "keep"
    /// A migrate link the catalog does not offer, shown on the catalog step.
    @Published var linkNotice: String?
    /// A migrate link that arrived before the catalog; resolved when it loads.
    private var pendingMigrateLink: LaunchLink.MigrateLink?
    @Published var config = InstallConfig(
        targetImgref: "", rootPartition: nil, espPartition: nil,
        filesystem: "btrfs", hostname: "")
    /// The disk page's answer. The backend does not start without one.
    @Published var backup = BackupAnswer()

    /// The organization's policy (ManagedPolicy): AllowedImages narrows the
    /// entries on offer, and DefaultImage preselects one.
    let policy: ManagedPolicy

    /// What the check of this Mac found, for the preflight result. nil in
    /// Drive mode and in tests that skip the check page.
    private(set) var checkedProfile: MacProfile?
    private(set) var checkedHardware: HardwareGate.Status?

    /// Records the check page's findings before the install flow starts.
    func recordCheck(profile: MacProfile?, hardware: HardwareGate.Status?) {
        checkedProfile = profile
        checkedHardware = hardware
    }

    /// Where `start` writes preflight.json; fixtures point it at a temporary
    /// directory so tests never write to the real Logs folder.
    var preflightDirectory: URL = PreflightResult.defaultDirectory

    init(policy: ManagedPolicy = ManagedPolicy()) {
        self.policy = policy
    }

    private var process: InstallerProcess?
    private var e2eTimer: Timer?
    private var logWriter: InstallLogWriter?

    /// Starts polling for drive-mode directives (issue #6 §2). No-op
    /// unless BOOTSAHI_E2E_DRIVE=1 — see E2EDrive's doc comment. Call once,
    /// e.g. from the app's init.
    func startE2EDriveIfEnabled() {
        guard E2EDrive.isEnabled else { return }
        // The mode chooser loads the catalog for a user. Drive mode starts
        // past it, so without this no directive could select a system.
        if catalog == nil, let url = AppResources.url(forResource: "catalog", withExtension: "json") {
            loadCatalog(from: url)
        }
        reportE2EState()
        e2eTimer = Timer.scheduledTimer(withTimeInterval: 0.2, repeats: true) { [weak self] _ in
            guard let self else { return }
            Task { @MainActor in self.pollE2EDirective() }
        }
    }

    private func pollE2EDirective() {
        guard let directive = E2EDrive.nextDirective() else { return }
        // apply() reports; a second call here would just rewrite the same file.
        apply(directive)
    }

    /// Applies one directive to the live view model — the same mutations a
    /// click performs, which is the whole point of the seam (see E2EDrive's
    /// doc comment on why this drives the real ViewModel rather than a UI
    /// automation framework).
    ///
    /// Split out of `pollE2EDirective` and left internal rather than private
    /// so tests can drive it without a BOOTSAHI_E2E_DRIVE=1 run and the /tmp
    /// file dance — the same reasoning that made `terminalStep` a pure static.
    /// Previously the only coverage was of the decoder, so nothing checked
    /// that a decoded directive did anything.
    func apply(_ directive: E2EDrive.Directive) {
        switch directive {
        case .selectCatalogEntry(let imgref):
            // Same filter as CatalogView: drive mode must not reach an entry
            // a user could not click.
            selectedEntry = offeredEntries.first { $0.imgref == imgref }
        case .setHostname(let value):
            config.hostname = value
        case .setUser(let username, let fullname, let password):
            applyUser(username: username, fullname: fullname, password: password)
        case .setWifi(let ssid):
            // Empty SSID clears it, matching OptionsView's `if !wifiSSID.isEmpty`
            // guard — otherwise a harness could not test the no-Wi-Fi config.
            config.wifi = ssid.isEmpty ? nil : .init(ssid: ssid)
        case .setEncryption(let type):
            config.encryption = .init(type: type)
        case .setFilesystem(let value):
            config.filesystem = value
        case .startBackend:
            startBundledBackend()
        case .setBackup(let answer):
            backup = answer
        case .advance:
            switch step {
            case .welcome: advanceToCatalog()
            case .catalog: advanceToOptions()
            case .options: advanceToDiskSlider()
            case .recoveryWalkthrough: confirmRecoveryOSComplete()
            default: break
            }
        case .answerAsk(let value):
            answer(value)
        }
        reportE2EState()
    }

    /// Applies a user exactly the way OptionsView's Continue button does:
    /// hash first, and let only the hash reach `config`.
    ///
    /// The drive seam deliberately takes the password as typed rather than a
    /// pre-hashed value. Accepting a hash would let the harness pass a config
    /// the real UI could never produce, so the one property most worth
    /// covering — that plaintext never reaches the model, #21 — would be
    /// asserted about a code path no user crosses. `ConfigContractTests`
    /// already refuses a config whose password is not `$6$`-shaped, so a
    /// regression here fails the suite rather than reaching a disk.
    private func applyUser(username: String, fullname: String?, password: String) {
        config.user = InstallConfig.UserSpec(
            username: username,
            fullname: fullname,
            password: PasswordHash.hash(password),
            groups: config.user?.groups ?? ["wheel"])
    }

    private func reportE2EState() {
        var state: [String: Any] = ["step": "\(step)"]
        if let entry = selectedEntry { state["selectedEntry"] = entry.imgref }
        state["hostname"] = config.hostname
        state["pendingAskKind"] = pendingAsk?.kind.rawValue ?? NSNull()
        state["logCount"] = log.count
        // Enough of the config for a harness to assert the handoff actually
        // carries what the wizard collected — the audit's complaint was that
        // drive mode could not observe user/Wi-Fi/LUKS at all.
        state["username"] = config.user?.username ?? NSNull()
        // The SHAPE of the stored password, never the value. A harness needs to
        // prove hashing happened; writing the hash itself into a world-readable
        // /tmp file would be a new place for a credential to rest, which is the
        // same objection #21 makes about the ESP.
        state["passwordIsHashed"] = (config.user?.password ?? "").hasPrefix("$6$")
        state["wifiSsid"] = config.wifi?.ssid ?? NSNull()
        state["encryptionType"] = config.encryption?.type ?? NSNull()
        state["filesystem"] = config.filesystem
        // The verified-completion half of the slice (#25): a harness must be
        // able to tell "backend said success" from "the app decided it was
        // done", which is exactly the distinction terminalStep exists to make.
        state["backendStatus"] = backendResult?.status.rawValue ?? NSNull()
        state["backendHasEfiPartUuid"] = backendResult?.efiPartUuid != nil
        // The state only, never the person's words for the place.
        state["backup"] = backup.preflight.state.rawValue
        E2EDrive.report(state)
    }

    func loadCatalog(from url: URL) {
        guard let data = try? Data(contentsOf: url) else { return }
        catalog = try? JSONDecoder().decode(Catalog.self, from: data)
        if pendingMigrateLink != nil, resolveLink() { return }
        if let selected = selectedEntry, offeredEntries.contains(selected) { return }
        selectedEntry = policy.preselection(in: offeredEntries)
    }

    /// A migrate link: remember the image, and resolve it to an offered
    /// entry once the catalog is known. Returns whether the catalog already
    /// names the image (false only when the catalog is loaded and offers no
    /// such system); a link that arrives before the catalog resolves when
    /// it loads. Never starts anything: the user still picks, checks and
    /// confirms, and can pick another system instead.
    @discardableResult
    func open(migrate link: LaunchLink.MigrateLink) -> Bool {
        pendingMigrateLink = link
        linkedEntry = nil
        linkedImgref = ""
        linkedSwitch = "keep"
        linkNotice = nil
        guard catalog != nil else { return true }
        return resolveLink()
    }

    private func resolveLink() -> Bool {
        guard let link = pendingMigrateLink else { return true }
        pendingMigrateLink = nil
        let offers = offeredEntries.map { (id: $0.catalogId ?? "", imgref: $0.imgref) }
        guard let resolved = link.resolve(in: offers),
              let entry = offeredEntries.first(where: { $0.imgref == resolved.imgref }) else {
            linkNotice = Strings.linkUnknownTarget
            return false
        }
        linkedEntry = entry
        linkedImgref = resolved.effectiveRef
        linkedSwitch = link.switchMode
        selectedEntry = entry
        return true
    }

    /// The user picked another system: the link no longer marks one.
    private func clearLink() {
        pendingMigrateLink = nil
        linkedEntry = nil
        linkedImgref = ""
        linkedSwitch = "keep"
    }

    /// The ref the install pulls for this entry: the catalog's own ref. A
    /// link only marks an entry (`MigrateLink.resolve` never changes it).
    func effectiveImgref(for entry: CatalogEntry) -> String {
        if let linked = linkedEntry, linked == entry { return linkedImgref }
        return entry.imgref
    }

    /// The entries a user may pick: harness-verified, signed by a trusted
    /// signer, and allowed by the organization's policy. The organization's
    /// default comes first: the list has no selection to show it with.
    var offeredEntries: [CatalogEntry] {
        let offered = (catalog?.entries ?? []).filter { $0.isOfferable && policy.allows($0) }
        guard let first = policy.preselection(in: offered) else { return offered }
        return [first] + offered.filter { $0 != first }
    }

    /// Takes the helper's `moves`. They can arrive at any time: the entries
    /// stay as they are, so a selected or linked one stays too.
    func show(moves: [MoveListing]) {
        self.moves = moves
        applyMoves()
    }

    /// Never during a review or an install: a name must not change there.
    private func applyMoves() {
        guard step == .welcome || step == .catalog else { return }
        let looks = MoveLook.looks(for: catalog?.entries ?? [], moves: moves)
        if looks != moveLooks { moveLooks = looks }
    }

    func title(for entry: CatalogEntry) -> String {
        moveLooks[entry.id]?.title ?? entry.title
    }

    var selectedTitle: String? {
        selectedEntry.map { title(for: $0) }
    }

    /// The letter for a system with no logo comes from this name.
    func logoName(for entry: CatalogEntry) -> String {
        moveLooks[entry.id]?.title ?? entry.name ?? entry.title
    }

    func isPreview(_ entry: CatalogEntry) -> Bool {
        moveLooks[entry.id]?.preview ?? false
    }

    /// The entry's logo and colour: the writer's listing of it, with what
    /// `moves` says on top. Nil when neither has any.
    func listing(for entry: CatalogEntry, in listings: [Listing]) -> Listing? {
        let found = entry.listing(in: listings)
        guard let look = moveLooks[entry.id],
              !(look.logo.isEmpty && look.logoDark.isEmpty && look.color.isEmpty) else { return found }
        var shown = found ?? Listing(listing: entry.listing ?? "", name: logoName(for: entry))
        if !look.logo.isEmpty { shown.logo = look.logo }
        if !look.logoDark.isEmpty { shown.logoDark = look.logoDark }
        if !look.color.isEmpty { shown.color = look.color }
        return shown
    }

    func advanceToCatalog() {
        guard step == .welcome else { return }
        step = .catalog
    }

    func advanceToOptions() {
        // CatalogView already hides entries that are not offered; this guard
        // keeps the config writer from ever naming a signer the compiled-in
        // policy (and so the bootstrap agent) does not trust (#193), or an
        // image the organization does not allow.
        guard step == .catalog, let entry = selectedEntry, entry.isOfferable, policy.allows(entry) else { return }
        config.targetImgref = effectiveImgref(for: entry)
        config.cosignIdentity = entry.cosignIdentity
        config.cosignIssuer = entry.cosignIssuer
        step = .options
    }

    /// Back from the catalog, before anything is collected. Returns whether
    /// it moved.
    @discardableResult
    func backToStart() -> Bool {
        guard step == .catalog else { return false }
        step = .welcome
        return true
    }

    func backToCatalog() {
        guard step == .options else { return }
        step = .catalog
    }

    /// Back from the start screen. Never once the backend has run: `step`
    /// stays `.diskSlider` only until then.
    func backToOptions() {
        guard step == .diskSlider, process == nil else { return }
        step = .options
    }

    func advanceToDiskSlider() {
        guard step == .options, !config.hostname.isEmpty else { return }
        backup = BackupAnswer()
        step = .diskSlider
    }

    /// Starts the backend in the app bundle, or the one an environment
    /// override names for local dry-runs and CI fixtures (InstallBackend).
    func startBundledBackend() {
        let environment = ProcessInfo.processInfo.environment
        start(InstallBackend.locate(environment: environment), environment: environment)
    }

    /// `startBundledBackend` with what it found, so tests can reach each refusal.
    func start(_ backend: InstallBackend?, environment: [String: String], effectiveUserID: uid_t = geteuid(),
               preflightDirectory: URL? = nil) {
        // The button is disabled too; this covers every other way in.
        guard backup.isAnswered else { return }
        // Report only: a failed write never stops the install.
        PreflightResult.tryWrite(
            to: preflightDirectory ?? self.preflightDirectory,
            result: .build(profile: checkedProfile, hardware: checkedHardware, policy: policy,
                           selectedEntry: selectedEntry,
                           hasInstallBackend: backend?.canStart(effectiveUserID: effectiveUserID) ?? false,
                           driveMode: E2EDrive.isEnabled, backup: backup))
        guard let backend else {
            fail(.backendMissing, "The asahi-installer backend is not bundled. Set BOOTSAHI_BACKEND_MAIN for a development run.")
            return
        }
        guard backend.canStart(effectiveUserID: effectiveUserID) else {
            fail(.noAdministrator, "The installer needs administrator rights, and this version of the app cannot ask for them. Nothing was changed.")
            return
        }
        do {
            startBackend(pythonPath: backend.pythonPath, mainPyPath: backend.mainPath,
                         workingDirectory: try backend.makeWorkingDirectory(),
                         pythonArguments: backend.pythonArguments,
                         environment: backend.processEnvironment(from: environment))
        } catch {
            fail(.workingDirectory, "could not prepare a directory for the installer backend: \(error)")
        }
    }

    /// The production entry point from the options screen. The backend owns
    /// disk partitioning; this app owns only the install intent and starts the
    /// exact process session used by the real GUI flow.
    func startBackend(pythonPath: String, mainPyPath: String, workingDirectory: URL,
                      pythonArguments: [String] = [], environment: [String: String]? = nil) {
        let proc = InstallerProcess(pythonPath: pythonPath, mainPyPath: mainPyPath,
                                     workingDirectory: workingDirectory,
                                     pythonArguments: pythonArguments, environment: environment)
        logWriter = InstallLogWriter.makeDefault()
        proc.onEvent = { [weak self] event in self?.handle(event) }
        proc.onLog = { [weak self] text in
            let msg = BackendMessage(level: .plain, text: "[unparsed] \(text)")
            self?.log.append(msg)
            self?.logWriter?.append(level: msg.level, text: msg.text)
        }
        proc.onTerminate = { [weak self] code in
            guard let self else { return }
            self.logWriter?.appendTermination(exitCode: code)
            self.finishBackend(exitCode: code)
        }
        process = proc
        backendResult = nil
        step = .installing
        do {
            try proc.start()
        } catch {
            fail(.backendLaunch, "failed to launch installer backend: \(error)")
        }
    }

    /// Ends a backend run. Tests and dry runs give their own `writeConfig`, so
    /// that they exercise the handoff without diskutil on a real Mac.
    func finishBackend(exitCode: Int32, writeConfig: (InstallConfig, String) throws -> Void = {
        try InstallConfigWriter.write($0, efiPartUUID: $1)
    }) {
        let terminal = Self.terminalStep(exitCode: exitCode, result: backendResult)
        guard case .recoveryWalkthrough = terminal else { end(terminal, exitCode: exitCode); return }
        guard let uuid = backendResult?.efiPartUuid else {
            fail(.noEFIUUID, "installer reported success without an EFI partition UUID")
            return
        }
        do {
            try writeConfig(config, uuid)
            step = .recoveryWalkthrough
        } catch {
            fail(.configWrite, "installer completed, but the install configuration could not be written: \(error)")
        }
    }

    private func fail(_ code: InstallFailureCode, _ reason: String) {
        failureCode = code
        failureStep = step
        step = .failed(reason)
    }

    /// Ends a run that does not go on to recoveryOS.
    private func end(_ terminal: Step, exitCode: Int32) {
        guard case .failed(let reason) = terminal else { step = terminal; return }
        fail(Self.terminalCode(exitCode: exitCode, result: backendResult), reason)
    }

    /// The code that goes with `terminalStep`'s failure.
    nonisolated static func terminalCode(exitCode: Int32, result: BackendResult?) -> InstallFailureCode {
        switch result?.status {
        case .success: return .exitAfterSuccess
        case .failure: return .backendFailure
        case .aborted: return .backendAborted
        case nil: return .noResult
        }
    }

    /// Called by whichever view is currently rendering pendingAsk once the
    /// user (or an automatic default, e.g. the disk slider's initial value)
    /// has produced an answer.
    func answer(_ value: JSONValue?) {
        guard let ask = pendingAsk else { return }
        process?.send(answerId: ask.id, value: value)
        pendingAsk = nil
    }

    func confirmRecoveryOSComplete() {
        guard step == .recoveryWalkthrough else { return }
        step = .done
    }

    /// Decides the terminal step from BOTH the exit code and the backend's
    /// result event. Requiring both is the whole point, not belt-and-braces:
    ///
    /// - Exit code alone missed the original bug. The backend caught every
    ///   exception, printed advice, and fell through to exit 0, so a failed
    ///   install looked finished and this app sent the user off to bless and
    ///   reboot an incomplete system.
    /// - A success result alone would miss a crash after the backend reported
    ///   success.
    /// - `aborted` exits 0 by design (the user left the flow cleanly), so it is
    ///   indistinguishable from success by exit code.
    /// - No result at all must be failure, not "probably fine": a SIGKILLed
    ///   backend emits nothing.
    ///
    /// Advancing to `.recoveryWalkthrough` is the consequential branch — it
    /// tells the user to bless and reboot — so it is the one that must be
    /// hardest to reach.
    /// Pure so it is directly testable: `backendResult` is `private(set)`, so a
    /// test cannot drive an instance-state version of this without a back door.
    /// `nonisolated` because it is pure: it touches no MainActor state, and the
    /// enclosing class is `@MainActor`, which would otherwise isolate this static
    /// method and make it unusable from a plain XCTestCase.
    nonisolated static func terminalStep(exitCode: Int32, result: BackendResult?) -> Step {
        switch result?.status {
        case .success where exitCode == 0:
            return .recoveryWalkthrough
        case .success:
            return .failed("installer reported success but exited with status \(exitCode); "
                           + "not advancing to the recoveryOS step")
        case .failure:
            let reason = result?.reason ?? "no reason given"
            return .failed("installer failed: \(reason)")
        case .aborted:
            let reason = result?.reason ?? "installer exited without installing"
            return .failed("installation did not complete: \(reason)")
        case nil:
            return .failed("installer backend exited with status \(exitCode) "
                           + "without reporting a result; treating as failure")
        }
    }

    /// Builds a view model parked in an arbitrary step, for SwiftUI previews and
    /// for the documentation screenshot capture.
    ///
    /// It lives here rather than in an extension because `step`, `log` and
    /// `pendingAsk` are `private(set)` — that restricts the setter to this
    /// *file*, so a factory anywhere else could not populate them without
    /// widening the access control for everyone. Widening it would mean any
    /// view could push the flow into `.done` without the backend agreeing,
    /// which is the property `terminalStep` exists to defend.
    ///
    /// Deliberately not `#if DEBUG`: the screenshots are built by the same
    /// release configuration users run, so a debug-only seam would document a
    /// binary nobody ships.
    static func fixture(
        step: Step,
        catalog: Catalog? = nil,
        selectedEntry: CatalogEntry? = nil,
        config: InstallConfig? = nil,
        log: [BackendMessage] = [],
        pendingAsk: BackendAsk? = nil,
        policy: ManagedPolicy = ManagedPolicy(),
        backup: BackupAnswer = BackupAnswer()
    ) -> InstallFlowViewModel {
        let vm = InstallFlowViewModel(policy: policy)
        vm.preflightDirectory = FileManager.default.temporaryDirectory
            .appendingPathComponent("bootsahi-fixture-\(UUID().uuidString)", isDirectory: true)
        vm.step = step
        vm.catalog = catalog
        vm.selectedEntry = selectedEntry
        if let config { vm.config = config }
        vm.log = log
        vm.pendingAsk = pendingAsk
        vm.backup = backup
        return vm
    }

    private func handle(_ event: BackendEvent) {
        switch event {
        case .message(let msg):
            log.append(msg)
            logWriter?.append(level: msg.level, text: msg.text)
        case .ask(let ask):
            pendingAsk = ask
        case .result(let result):
            backendResult = result
        }
        reportE2EState()
    }
}
