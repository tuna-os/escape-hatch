import Foundation
import MediaWriterCore

/// Which half of Escape Hatch is on screen: the welcome page, the mode
/// chooser, the Mac install (InstallFlowViewModel, unchanged) or the USB
/// installer writer (MediaWriterCore's FlowController).
///
/// The two flows keep their own state; this only decides which one the
/// window shows, and routes tunaos-media-writer:// links into the writer or
/// the Mac install.
@MainActor
final class AppModeModel: ObservableObject {
    enum Screen: Equatable {
        case welcome
        case chooser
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
    /// The organization's managed preferences, read once at launch.
    let policy: ManagedPolicy
    /// Whether this copy of the app has the backend that installs, and can
    /// start it (InstallBackend.canStart). Without
    /// it, every install ends in a failure after the whole form, so the app
    /// says so on the chooser instead.
    let hasInstallBackend: Bool
    /// A migrate link waits on the chooser for the user to pass the install
    /// gate. The chooser then selects the install choice.
    @Published private(set) var installLinkWaiting = false

    /// A start screen the policy turns off falls back to the chooser; with
    /// both modes off, the app shows only the turned-off screen.
    init(screen: Screen = .welcome, policy: ManagedPolicy = ManagedPolicy(),
         hasInstallBackend: Bool = true) {
        self.policy = policy
        self.hasInstallBackend = hasInstallBackend
        switch screen {
        case _ where policy.turnsOffApp:
            self.screen = .turnedOff
        case .install where policy.disableMigrate, .write where policy.disableWriteMedia:
            self.screen = .chooser
        default:
            self.screen = screen
        }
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

    func continueFromWelcome() {
        guard screen == .welcome else { return }
        screen = .chooser
    }

    func backToWelcome() {
        guard screen == .chooser else { return }
        screen = .welcome
    }

    /// Enters the Mac install, only through the same gate the welcome screen
    /// used to apply: a listed Apple Silicon model whose caution the user
    /// acknowledged. Returns whether the install flow is now showing.
    @discardableResult
    func chooseInstall(gate: HardwareGate.Status, acknowledged: Bool) -> Bool {
        guard screen == .chooser, installChoice(hardware: gate) == .available,
              HardwareGate.canContinue(gate, acknowledged: acknowledged) else {
            return false
        }
        installLinkWaiting = false
        screen = .install
        return true
    }

    /// The writer needs no hardware gate: it runs on any Mac this app runs
    /// on. Only the organization's policy can turn it off.
    func chooseWrite() {
        guard screen == .chooser, writeChoice == .available else { return }
        installLinkWaiting = false
        screen = .write
    }

    /// Back from the writer's first step. Never while a job runs or a drive
    /// is being chosen: those steps have their own Back.
    func leaveWrite(writer: FlowController) {
        guard screen == .write, writer.state.step == .choose else { return }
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
    /// USB-stick step; a migrate link selects the Mac install on the
    /// chooser, and the catalog step then has the linked system selected.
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
    /// chooser, because the hardware gate and this model's caution are there:
    /// a link must not skip them. An install that is already open keeps its
    /// screen. A copy of the app with no backend refuses the link. The
    /// install flow refuses on its own (with its notice on the catalog step)
    /// an image its catalog does not offer, and a link that arrives before
    /// the catalog loads resolves when it does.
    private func routeMigrate(_ link: LaunchLink.MigrateLink, install: InstallFlowViewModel,
                              installStep: InstallFlowViewModel.Step) {
        if screen == .install, Self.installIsBusy(installStep) {
            linkRefusal = Strings.linkBusyInstall
            return
        }
        guard hasInstallBackend else {
            linkRefusal = Self.missingBackendText
            return
        }
        install.open(migrate: link)
        guard screen != .install else { return }
        installLinkWaiting = true
        screen = .chooser
    }

    /// Shown on the chooser, and for a migrate link, when the app has no
    /// installer backend.
    static let missingBackendText = String(localized: "This version of the app can't install TunaOS on a Mac yet. You can still write a USB installer.")

    private func route(_ link: LaunchLink.Link, writer: FlowController, installStep: InstallFlowViewModel.Step) {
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
