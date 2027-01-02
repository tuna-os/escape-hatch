import Foundation
import MacMoveCore
import MediaWriterCore

/// The preflight result of this Mac, as in catalog/schema/preflight.v1.schema.json
/// (docs/adr/0003). Report only: nothing reads the verdict, and the app lets
/// the person do what it did before.
///
/// The app reads only the FileVault state, the hardware gate and the system
/// state before `asahi-installer` runs. Every other check is `unknown` and says
/// so; it is never a pass. No system starts from a USB stick on Apple silicon,
/// so no alternative is `usb-try`.
struct PreflightResult: Encodable, Equatable {
    enum Status: String, Encodable {
        case pass, warn, block, unknown
    }

    enum Action: String, Encodable {
        case stop
    }

    struct Alternative: Encodable, Equatable {
        var action: Action
        var text: String
    }

    struct Check: Encodable, Equatable {
        var id: String
        var status: Status
        var reason: String?
        var alternative: Alternative?
        var acknowledged: Bool?
    }

    struct Summary: Encodable, Equatable {
        var willChange: [String]
        var kept: [String]
        var goBack: [String]
        var powerLoss: String
    }

    enum Verdict: String, Encodable {
        case ready, blocked
    }

    static let requiredIDs = ["esp-space", "disk-space", "encryption", "secure-boot",
                              "architecture", "ram", "network", "wifi", "gpu"]

    var schemaVersion = 1
    var platform = "macos"
    var checks: [Check]
    var backup: BackupAnswer.Preflight
    var summary: Summary
    var verdict: Verdict

    init(checks: [Check], backup: BackupAnswer.Preflight, summary: Summary = .macMove) {
        self.checks = checks
        self.backup = backup
        self.summary = summary
        verdict = Self.verdict(checks: checks, backup: backup)
    }

    static func verdict(checks: [Check], backup: BackupAnswer.Preflight) -> Verdict {
        guard backup.state != .notAnswered else { return .blocked }
        let present = Set(checks.map(\.id))
        guard requiredIDs.allSatisfy(present.contains) else { return .blocked }
        for check in checks {
            switch check.status {
            case .pass, .warn: continue
            case .block: return .blocked
            case .unknown:
                let acknowledged = (check.id == "wifi" || check.id == "gpu") && check.acknowledged == true
                if !acknowledged { return .blocked }
            }
        }
        return .ready
    }

    // ── the checks ────────────────────────────────────────────────────────

    /// What to do when a check stops or cannot tell: nothing has changed yet.
    private static let stopText = String(localized: "Stop here. Nothing on this Mac has changed. You can start again when the reason is gone.")
    private static let notMeasuredReason = String(localized: "The app does not measure this before the installer runs.")
    private static let wifiGPUReason = String(localized: "The list of known Wi-Fi and graphics problems for this Mac and system is not published yet.")
    private static let notReadReason = String(localized: "The app did not read this Mac, so it cannot tell.")

    private static var stop: Alternative { Alternative(action: .stop, text: stopText) }

    private static func unknown(_ id: String, _ reason: String) -> Check {
        Check(id: id, status: .unknown, reason: reason, alternative: stop,
              acknowledged: id == "wifi" || id == "gpu" ? false : nil)
    }

    static func encryption(_ profile: MacProfile?) -> Check {
        switch profile?.os.fileVault {
        case .some(true):
            return Check(id: "encryption", status: .warn,
                         reason: MoveCopy.compatibilityStep(.fileVaultOn))
        case .some(false):
            return Check(id: "encryption", status: .pass)
        case .none:
            return unknown("encryption", MoveCopy.compatibilityStep(.fileVaultUnknown))
        }
    }

    static func architecture(_ hardware: HardwareGate.Status?) -> Check {
        switch hardware {
        case .supported:
            return Check(id: "architecture", status: .pass)
        case .unsupported(_, let reason):
            return Check(id: "architecture", status: .block, reason: reason, alternative: stop)
        case nil:
            return unknown("architecture", notReadReason)
        }
    }

    static func systemState(profile: MacProfile?, policy: ManagedPolicy, selectedEntry: CatalogEntry?,
                            hasInstallBackend: Bool, driveMode: Bool) -> Check {
        var reasons: [String] = []
        if policy.disableMigrate { reasons.append(ManagedPolicy.turnedOffText) }
        if !hasInstallBackend { reasons.append(MoveCopy.reason(.appCannotInstall)) }
        let eligibility = profile.map { MoveEligibility.evaluate($0, driveMode: driveMode) }
        reasons += (eligibility?.refusals ?? []).map(MoveCopy.refusal)
        if selectedEntry.map({ !$0.isOfferable || !policy.allows($0) }) ?? true {
            reasons.append(String(localized: "No system that this app offers and your organization allows is chosen."))
        }
        if !reasons.isEmpty {
            return Check(id: "system-state", status: .block,
                         reason: reasons.joined(separator: " "), alternative: stop)
        }
        guard let profile, let eligibility else {
            return unknown("system-state", notReadReason)
        }
        if (profile.disk.localSnapshots ?? 0) > 0,
           let note = MoveCopy.note(.localSnapshots, generation: eligibility.macClass.generation) {
            return Check(id: "system-state", status: .warn, reason: note)
        }
        return Check(id: "system-state", status: .pass)
    }

    static func build(profile: MacProfile?, hardware: HardwareGate.Status?, policy: ManagedPolicy,
                      selectedEntry: CatalogEntry?, hasInstallBackend: Bool, driveMode: Bool,
                      backup: BackupAnswer) -> PreflightResult {
        let checks = [
            unknown("esp-space", notMeasuredReason),
            unknown("disk-space", notMeasuredReason),
            encryption(profile),
            unknown("secure-boot", notMeasuredReason),
            architecture(hardware),
            unknown("ram", notMeasuredReason),
            unknown("network", notMeasuredReason),
            unknown("wifi", wifiGPUReason),
            unknown("gpu", wifiGPUReason),
            systemState(profile: profile, policy: policy, selectedEntry: selectedEntry,
                        hasInstallBackend: hasInstallBackend, driveMode: driveMode),
        ]
        return PreflightResult(checks: checks, backup: backup.preflight)
    }

    // ── the file ──────────────────────────────────────────────────────────

    /// `~/Library/Logs/Bootsahi`, where `InstallLogWriter` writes.
    static var defaultDirectory: URL {
        let library = FileManager.default.urls(for: .libraryDirectory, in: .userDomainMask).first
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library")
        return library.appendingPathComponent("Logs/Bootsahi", isDirectory: true)
    }

    /// Writes `preflight.json`. A failure is logged and never stops the install.
    @discardableResult
    static func tryWrite(to directory: URL = defaultDirectory, result: PreflightResult) -> Bool {
        do {
            let encoder = JSONEncoder()
            encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
            let data = try encoder.encode(result)
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            try data.write(to: directory.appendingPathComponent("preflight.json"), options: .atomic)
            return true
        } catch {
            NSLog("Bootsahi: could not write preflight.json: %@", String(describing: error))
            return false
        }
    }
}

extension PreflightResult.Summary {
    /// The summary of the move, in the words of the move plan.
    static var macMove: PreflightResult.Summary {
        PreflightResult.Summary(
            willChange: [Strings.movePlan[1], Strings.movePlan[2], Strings.movePlan[3]],
            kept: [Strings.movePlan[0]],
            goBack: [Strings.goBackToMacOS],
            powerLoss: Strings.moveRunningHint)
    }
}
