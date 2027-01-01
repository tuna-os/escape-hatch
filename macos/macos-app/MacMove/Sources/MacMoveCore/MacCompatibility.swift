import Foundation

/// Whether and how Linux will work on this Mac, to say before any download or
/// write. Like the rest of the core it returns codes only. The facts are those
/// of macos/docs/MIGRATION.md, and no real Mac has proven any of them. That
/// Apple silicon has no external boot is from macos/docs/DESIGN.md,
/// "Constraints to design around".
public struct MacCompatibility: Equatable {
    public enum Verdict: String, Equatable {
        case go
        case noGo = "no-go"
        /// Nothing rules it out, and nobody has tried it.
        case notTested = "not-tested"
    }

    public enum Reason: Equatable {
        /// Apple silicon cannot start a PC USB installer.
        case noUSBBoot
        /// No install engine exists for Intel Macs.
        case noIntelInstaller
        /// The app's list of supported models does not have this Mac.
        case modelNotListed
        /// The model could not be read, so the list cannot answer.
        case modelUnknown
        /// This copy of the app has no install backend.
        case appCannotInstall
        /// The organization's policy turns off the install.
        case installTurnedOff
        /// The organization's policy turns off writing a USB installer.
        case writeTurnedOff
        case move(MoveRefusal)
    }

    /// What the person does or must know before any change, in order.
    public enum Step: String, Equatable {
        case fileVaultOn = "filevault-on"
        case fileVaultUnknown = "filevault-unknown"
        /// Startup Security Utility: "No Security".
        case startupSecurityNone = "startup-security-none"
        case allowExternalBoot = "allow-external-boot"
        case optionKeyBoot = "option-key-boot"
        case recoveryApproval = "recovery-approval"
    }

    public struct Route: Equatable {
        public var verdict: Verdict
        /// Why the verdict is no-go.
        public var reasons: [Reason]
        public var steps: [Step]

        public init(_ verdict: Verdict, reasons: [Reason] = [], steps: [Step] = []) {
            self.verdict = verdict
            self.reasons = reasons
            self.steps = steps
        }
    }

    public enum Part: String, Equatable, CaseIterable {
        case wifi, trackpad, audio, gpu
    }

    /// There is no "works": that needs a run on a real Mac.
    public enum HardwareSupport: String, Equatable {
        case notTested = "not-tested"
        case needsDriver = "needs-driver"
        /// Some chips of this vendor need a driver that not every image has.
        case mayNeedDriver = "may-need-driver"
        /// The firmware must come from the macOS of this Mac.
        case needsFirmware = "needs-firmware"
        /// The Linux driver is unfinished.
        case unfinished
    }

    public enum Alternative: String, Equatable {
        case updateMacOS = "update-macos"
        case usbStickOnThisMac = "usb-stick-on-this-mac"
        case writeForAnotherComputer = "write-for-another-computer"
        case keepMacOS = "keep-macos"
    }

    /// A USB installer that this Mac starts from.
    public var usb: Route
    /// An install beside macOS.
    public var beside: Route
    public var hardware: [Part: HardwareSupport]
    /// What to offer when there is no install beside macOS.
    public var alternatives: [Alternative]

    /// - Parameters:
    ///   - modelListed: the app's model list has this Mac.
    ///   - installBlock: why the app itself cannot install beside macOS,
    ///     whatever the Mac is.
    ///   - canWrite: the app may write a USB installer.
    public static func evaluate(_ profile: MacProfile, modelListed: Bool,
                                installBlock: Reason? = nil, canWrite: Bool = true) -> MacCompatibility {
        let move = MoveEligibility.evaluate(profile, driveMode: false)
        let generation = move.macClass.generation

        var fileVault: [Step] = []
        if profile.os.fileVault == true { fileVault = [.fileVaultOn] }
        if profile.os.fileVault == nil { fileVault = [.fileVaultUnknown] }

        // A stick does not care about the macOS disk or version.
        var usbReasons: [Reason] = move.refusals
            .filter { [.virtualMac, .virtualUnknown, .generationUnknown].contains($0) }
            .map(Reason.move)
        if generation == .appleSilicon { usbReasons.append(.noUSBBoot) }
        if !canWrite { usbReasons.append(.writeTurnedOff) }
        let security: [Step] = generation == .intelT2 ? [.startupSecurityNone, .allowExternalBoot] : []
        let usb = usbReasons.isEmpty
            ? Route(.notTested, steps: fileVault + security + [.optionKeyBoot])
            : Route(.noGo, reasons: usbReasons)

        var besideReasons = move.refusals.map(Reason.move)
        if generation == .intelNoT2 || generation == .intelT2 {
            besideReasons.append(.noIntelInstaller)
        } else if [.m1, .m2].contains(move.macClass.chip), move.macClass.virtual != true, !modelListed {
            // Said next to every other refusal: fixing that one is no help here.
            besideReasons.append(profile.hardware.model.isEmpty ? .modelUnknown : .modelNotListed)
        }
        if let installBlock { besideReasons.insert(installBlock, at: 0) }
        let beside = besideReasons.isEmpty
            ? Route(.go, steps: fileVault + [.recoveryApproval])
            : Route(.noGo, reasons: besideReasons)

        var hardware = Dictionary(uniqueKeysWithValues: Part.allCases.map { ($0, HardwareSupport.notTested) })
        switch generation {
        case .intelNoT2:
            if profile.wifi?.vendor == "broadcom" { hardware[.wifi] = .mayNeedDriver }
        case .intelT2:
            hardware[.wifi] = .needsFirmware
            hardware[.trackpad] = .needsDriver
            hardware[.audio] = .needsDriver
        case .appleSilicon:
            if move.macClass.chip == .m3 { hardware[.gpu] = .unfinished }
        case .unknown:
            break
        }

        var alternatives: [Alternative] = []
        if beside.verdict == .noGo {
            if besideReasons == [.move(.macOSTooOld)] { alternatives.append(.updateMacOS) }
            if usb.verdict != .noGo { alternatives.append(.usbStickOnThisMac) }
            if canWrite { alternatives.append(.writeForAnotherComputer) }
            alternatives.append(.keepMacOS)
        }
        return MacCompatibility(usb: usb, beside: beside, hardware: hardware, alternatives: alternatives)
    }
}
