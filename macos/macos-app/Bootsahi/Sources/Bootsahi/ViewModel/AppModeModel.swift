import Foundation
import MacMoveCore
import MediaWriterCore

/// Which half of Escape Hatch is on screen: the start page (the mode
/// chooser), the check of this Mac, the Mac install (InstallFlowViewModel) or
/// the USB installer writer (MediaWriterCore's FlowController).
///
/// The two flows keep their own state; this only decides which one the
/// window shows, and routes tunaos-media-writer:// links into the writer or
/// the Mac install.
@MainActor
final class AppModeModel: ObservableObject {
    struct ListPlace: Equatable {
        var search = ""
        var desktop = ""
        /// The system they opened last; the list scrolls back to it.
        var opened: String?
    }

    enum Screen: Equatable {
        /// The start page.
        case chooser
        /// Can this Mac do it, and what will happen (InstallCheckView).
        case installCheck
        /// Can this Mac try Linux in a window (TryCheckView).
        case tryCheck
        /// Which system, folders and apps the Try VM gets (TrySetupView).
        case trySetup
        /// The Try VM's window (TryVMView).
        case tryVM
        case install
        case write
        /// The organization's policy turns off both modes.
        case turnedOff
    }

    /// Whether a mode on the chooser can be picked.
    enum Choice: Equatable {
        case available
        /// The organization's policy turns the mode off.
        case turnedOff
        /// This copy of the app has no installer backend it can start (install
        /// only).
        case missingBackend
        /// The hardware gate refuses this Mac (install only).
        case unsupportedHardware
    }

    @Published private(set) var screen: Screen
    /// A link the app refused before it reached the writer. Shown as an
    /// alert on any screen; the writer shows its own refusals.
    @Published var linkRefusal: String?
    /// Where the person is in the list of systems, kept while they look at one
    /// and come back. Leaving the USB writer forgets it.
    @Published var listPlace = ListPlace()
    /// The writer's file picker is open (File menu).
    @Published var openingRequest = false
    /// The organization's managed preferences, read once at launch.
    let policy: ManagedPolicy
    /// Whether this copy of the app has the backend that installs, and can
    /// start it (InstallBackend.canStart). Without
    /// it, every install ends in a failure after the whole form, so the app
    /// says so on the check page instead.
    let hasInstallBackend: Bool
    /// What the probes read on this Mac (`checkThisMac`). nil until they end.
    @Published private(set) var macProfile: MacProfile?
    private let collectProfile: @Sendable () -> MacProfile
    /// What the host probe read for the Try check. nil until `checkThisMac` ends.
    @Published private(set) var tryHost: TryVMHostProbe?
    private let collectTryHost: @Sendable () -> TryVMHostProbe
    /// The plan and folder bookmarks the Try window starts from. Set when the
    /// setup leads on, nil otherwise.
    @Published private(set) var tryVM: TryVMSession?
    /// Runs the Try VM. It lives here, not in the window, so a VM that is on
    /// keeps the screen (`tryVMIsOn`).
    private(set) var tryVMRunner: TryVMRunner?
    /// The opt-in step counts (docs/funnel.md). Off until the person says yes.
    let funnel: Funnel
    @Published private(set) var sharesStepCounts: Bool

    /// A start screen the policy turns off falls back to the chooser; with
    /// both modes off, the app shows only the turned-off screen.
    init(screen: Screen = .chooser, policy: ManagedPolicy = ManagedPolicy(),
         hasInstallBackend: Bool = true,
         macProfile: MacProfile? = nil,
         tryHost: TryVMHostProbe? = nil,
         tryVM: TryVMSession? = nil,
         funnel: Funnel = .unavailable,
         collectProfile: @escaping @Sendable () -> MacProfile = { MacProfileCollector.live().collect() },
         collectTryHost: @escaping @Sendable () -> TryVMHostProbe = { TryVMHostProbe.live() }) {
        self.macProfile = macProfile
        self.tryHost = tryHost
        self.tryVM = tryVM
        if let tryVM { tryVMRunner = TryVMRunner(session: tryVM) }
        self.collectTryHost = collectTryHost
        self.funnel = funnel
        sharesStepCounts = funnel.enabled
        self.collectProfile = collectProfile
        self.policy = policy
        self.hasInstallBackend = hasInstallBackend
        switch screen {
        case _ where policy.turnsOffApp:
            self.screen = .turnedOff
        case .install where policy.disableMigrate, .installCheck where policy.disableMigrate,
             .tryCheck where policy.disableMigrate, .trySetup where policy.disableMigrate,
             .tryVM where policy.disableMigrate || tryVM == nil,
             .write where policy.disableWriteMedia:
            self.screen = .chooser
        default:
            self.screen = screen
        }
    }

    /// The answer to the consent question or the switch on the start page.
    /// A "no" stops counting at once.
    func setSharesStepCounts(_ share: Bool) {
        funnel.setEnabled(share)
        sharesStepCounts = funnel.enabled
    }

    /// The count for a step of the Mac install, nil for a step that has none.
    static func funnelName(for step: InstallFlowViewModel.Step) -> String? {
        switch step {
        case .options: return "app_image_chosen"
        case .installing: return "app_keep_chosen" // every move keeps macOS
        case .recoveryWalkthrough, .done: return "app_move_finished"
        case .failed: return "app_move_failed"
        case .welcome, .catalog, .diskSlider: return nil
        }
    }

    func count(_ step: InstallFlowViewModel.Step) {
        if let name = Self.funnelName(for: step) { funnel.send(name: name) }
    }

    /// The check of this Mac lets the move go on, or it does not. nil while
    /// the check runs.
    func preflightFunnelName(hardware: HardwareGate.Status) -> String? {
        guard let check = compatibility(hardware: hardware) else { return nil }
        let passes = installChoice(hardware: hardware) == .available && check.beside.verdict != .noGo
        return passes ? "app_preflight_pass" : "app_preflight_fail"
    }

    func countCheck(hardware: HardwareGate.Status) {
        if let name = preflightFunnelName(hardware: hardware) { funnel.send(name: name) }
    }

    /// The install choice. The policy wins over the hardware gate, so a Mac
    /// both refuse shows the organization's text. A missing backend comes
    /// next: no Mac can install with this copy of the app.
    func installChoice(hardware: HardwareGate.Status) -> Choice {
        if policy.disableMigrate { return .turnedOff }
        if !hasInstallBackend { return .missingBackend }
        if case .supported = hardware { return .available }
        return .unsupportedHardware
    }

    var writeChoice: Choice {
        policy.disableWriteMedia ? .turnedOff : .available
    }

    /// The start page's first row. The check page says whether this Mac can.
    func openInstallCheck() {
        guard screen == .chooser, !policy.disableMigrate else { return }
        screen = .installCheck
    }

    func backToStart() {
        guard screen == .installCheck || screen == .tryCheck else { return }
        screen = .chooser
    }

    /// From the check page: can this Mac try Linux in a window?
    func openTryCheck() {
        guard screen == .installCheck, !policy.disableMigrate else { return }
        screen = .tryCheck
    }

    func leaveTryCheck() {
        guard screen == .tryCheck else { return }
        screen = .installCheck
    }

    /// From the Try check, only for a Mac that can try.
    func openTrySetup(hardware: HardwareGate.Status = HardwareGate.current()) {
        guard screen == .tryCheck, !policy.disableMigrate,
              tryEligibility(hardware: hardware)?.canTry == true else { return }
        screen = .trySetup
    }

    func leaveTrySetup() {
        guard screen == .trySetup else { return }
        screen = .tryCheck
    }

    /// From the setup, with the plan the person made. The window starts nothing
    /// by itself.
    func openTryVM(plan: TryVMPlan, bookmarks: [String: Data],
                   makeRunner: (@MainActor (TryVMSession) -> TryVMRunner)? = nil) {
        guard screen == .trySetup, !policy.disableMigrate else { return }
        let session = TryVMSession(plan: plan, bookmarks: bookmarks)
        tryVM = session
        tryVMRunner = makeRunner?(session) ?? TryVMRunner(session: session)
        screen = .tryVM
    }

    /// Whether a Try VM is on. Its window must stay, so that the person can
    /// stop it and its folders get closed.
    var tryVMIsOn: Bool { tryVMRunner?.status.isActive == true }

    /// Back to the setup, never while a VM is on (the window says so).
    func leaveTryVM() {
        guard screen == .tryVM, !tryVMIsOn else { return }
        tryVM = nil
        tryVMRunner = nil
        screen = .trySetup
    }

    /// Reads this Mac once. The probes run commands, so off the main thread.
    func checkThisMac() async {
        if macProfile == nil {
            let collect = collectProfile
            macProfile = await Task.detached(priority: .userInitiated) { collect() }.value
        }
        if tryHost == nil {
            let collect = collectTryHost
            tryHost = await Task.detached(priority: .userInitiated) { collect() }.value
        }
    }

    /// Whether this Mac can try Linux in a window, and what to offer when it
    /// can't. nil while the check runs.
    func tryEligibility(hardware: HardwareGate.Status) -> TryVMEligibility? {
        guard let profile = macProfile, let host = tryHost,
              let check = compatibility(hardware: hardware) else { return nil }
        return TryVMEligibility.evaluate(profile, virtualizationSupported: host.virtualizationSupported,
                                         memoryBytes: host.memoryBytes, freeDiskBytes: host.freeDiskBytes,
                                         compatibility: check)
    }

    /// What the check page says: whether and how Linux will work on this
    /// Mac with this copy of the app and its policy. nil while the check runs.
    func compatibility(hardware: HardwareGate.Status) -> MacCompatibility? {
        let installBlock: MacCompatibility.Reason?
        switch installChoice(hardware: hardware) {
        case .turnedOff: installBlock = .installTurnedOff
        case .missingBackend: installBlock = .appCannotInstall
        case .available, .unsupportedHardware: installBlock = nil
        }
        return macCheck(hardware: hardware, installBlock: installBlock,
                        canWrite: writeChoice == .available)
    }

    /// `MacCompatibility` for this Mac; by default the Mac alone.
    private func macCheck(hardware: HardwareGate.Status, installBlock: MacCompatibility.Reason? = nil,
                          canWrite: Bool = true) -> MacCompatibility? {
        var modelListed = false
        if case .supported = hardware { modelListed = true }
        return macProfile.map {
            MacCompatibility.evaluate($0, modelListed: modelListed,
                                      installBlock: installBlock, canWrite: canWrite)
        }
    }

    /// Enters the Mac install, only through the hardware gate: a listed Apple
    /// Silicon model whose caution the user acknowledged. The check of this
    /// Mac must also be done and must not refuse an install beside macOS.
    /// Returns whether the install flow is now showing.
    @discardableResult
    func chooseInstall(gate: HardwareGate.Status, acknowledged: Bool) -> Bool {
        guard screen == .installCheck, installChoice(hardware: gate) == .available,
              let check = macCheck(hardware: gate), check.beside.verdict != .noGo,
              HardwareGate.canContinue(gate, acknowledged: acknowledged) else {
            return false
        }
        screen = .install
        return true
    }

    /// Back from the Mac install's first step to the check. The install flow
    /// keeps the user's choices.
    func leaveInstall(flow: InstallFlowViewModel) {
        guard screen == .install, flow.backToStart() else { return }
        screen = .installCheck
    }

    /// The writer needs no hardware gate: it runs on any Mac this app runs
    /// on. Only the organization's policy can turn it off.
    func chooseWrite() {
        guard screen == .chooser || screen == .installCheck || screen == .tryCheck, writeChoice == .available else { return }
        screen = .write
    }

    /// Back from the writer's first step. Never while a job runs or a drive
    /// is being chosen: those steps have their own Back.
    func leaveWrite(writer: FlowController) {
        guard screen == .write, writer.state.step == .choose else { return }
        listPlace = ListPlace()
        screen = .chooser
    }

    /// Steps of the Mac install a link must not interrupt: the backend is
    /// repartitioning, or the user still has to finish in recoveryOS.
    nonisolated static func installIsBusy(_ step: InstallFlowViewModel.Step) -> Bool {
        switch step {
        case .diskSlider, .installing, .recoveryWalkthrough:
            return true
        case .welcome, .catalog, .options, .done, .failed:
            return false
        }
    }

    /// A tunaos-media-writer:// link (helper/PROTOCOL.md "Opening the app on
    /// a target" and "Migrating this computer from a link"). A build link
    /// switches to the writer, which selects the target and waits on the
    /// USB-stick step; a migrate link opens the check of this Mac, and the
    /// catalog step then has the linked system selected.
    /// Neither starts a job. A malformed link changes nothing, and neither
    /// does any link while the Mac install is busy. Each action answers to its own policy:
    /// DisableWriteMedia refuses build links, DisableMigrate refuses
    /// migrate links.
    func open(link url: URL, writer: FlowController, install: InstallFlowViewModel,
              installStep: InstallFlowViewModel.Step) {
        guard let action = LaunchLink.action(from: url) else {
            linkRefusal = Strings.linkInvalid
            return
        }
        if refusedByPolicy(action: action) { return }
        if action == LaunchLink.migrateAction {
            guard let link = try? LaunchLink.migrate(from: url) else {
                linkRefusal = Strings.linkInvalid
                return
            }
            routeMigrate(link, install: install, installStep: installStep)
            return
        }
        guard let link = try? LaunchLink.parse(url) else {
            linkRefusal = Strings.linkInvalid
            return
        }
        // A Bootables listing is an image the catalog does not name, and
        // another system is no image at all, so an allow-list of images
        // cannot admit them.
        if !link.bootables.isEmpty || !link.system.isEmpty, !policy.allowedImages.isEmpty {
            linkRefusal = ManagedPolicy.bootablesRefused
            return
        }
        route(link, writer: writer, installStep: installStep)
    }

    /// The `--target ID` launch argument, handled exactly like a build link.
    func open(targetArgument value: String, writer: FlowController, install: InstallFlowViewModel,
              installStep: InstallFlowViewModel.Step) {
        if refusedByPolicy(action: LaunchLink.action) { return }
        guard let id = try? LaunchLink.targetID(value) else {
            linkRefusal = Strings.linkInvalid
            return
        }
        route(LaunchLink.Link(target: id), writer: writer, installStep: installStep)
    }

    /// The `--migrate IMAGE` launch argument, handled exactly like a migrate
    /// link.
    func open(migrateArgument value: String, install: InstallFlowViewModel,
              installStep: InstallFlowViewModel.Step) {
        if refusedByPolicy(action: LaunchLink.migrateAction) { return }
        guard let image = try? LaunchLink.migrateImage(value) else {
            linkRefusal = Strings.linkInvalid
            return
        }
        routeMigrate(LaunchLink.MigrateLink(image: image), install: install, installStep: installStep)
    }

    /// A link into a mode the policy turns off is refused with the
    /// organization's text, even a malformed one: the action is known before
    /// the rest of the link is read.
    private func refusedByPolicy(action: String) -> Bool {
        let disabled = action == LaunchLink.migrateAction ? policy.disableMigrate : policy.disableWriteMedia
        guard disabled else { return false }
        linkRefusal = ManagedPolicy.turnedOffText
        return true
    }

    /// A migrate link selects the Mac install and its system. It stops on the
    /// check page, because the hardware gate and this model's caution are there:
    /// a link must not skip them. An install that is already open keeps its
    /// screen. A copy of the app with no backend refuses the link. The
    /// install flow refuses on its own (with its notice on the catalog step)
    /// an image its catalog does not offer, and a link that arrives before
    /// the catalog loads resolves when it does.
    private func routeMigrate(_ link: LaunchLink.MigrateLink, install: InstallFlowViewModel,
                              installStep: InstallFlowViewModel.Step) {
        if tryVMIsOn {
            linkRefusal = Self.tryVMIsOnText
            return
        }
        if screen == .install, Self.installIsBusy(installStep) {
            linkRefusal = Strings.linkBusyInstall
            return
        }
        guard hasInstallBackend else {
            // Never offer a USB installer that the policy turns off.
            linkRefusal = writeChoice == .available
                ? Self.missingBackendText : MoveCopy.reason(.appCannotInstall)
            return
        }
        install.open(migrate: link)
        guard screen != .install else { return }
        screen = .installCheck
    }

    /// Shown in the writer, and for a migrate link, when the app has no
    /// installer backend and may write a USB installer.
    static let missingBackendText = String(localized: "This version of the app can't install a system on a Mac yet. Make a USB installer instead.")

    /// Shown for a link that arrives while the Try window has a VM on.
    static let tryVMIsOnText = String(localized: "Stop Linux in the Try window first, then open the link again.")

    private func route(_ link: LaunchLink.Link, writer: FlowController, installStep: InstallFlowViewModel.Step) {
        if tryVMIsOn {
            linkRefusal = Self.tryVMIsOnText
            return
        }
        if screen == .install, Self.installIsBusy(installStep) {
            linkRefusal = Strings.linkBusyInstall
            return
        }
        screen = .write
        // The writer refuses on its own (with its alert) a target its catalog
        // does not offer, and any link while its build or write runs.
        writer.open(link)
    }
}
