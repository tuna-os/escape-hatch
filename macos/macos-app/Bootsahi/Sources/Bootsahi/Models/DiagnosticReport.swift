import Foundation
import MacMoveCore
import MediaWriterCore

/// Why the Mac install failed, as a stable code for the report.
enum InstallFailureCode: String {
    case backendMissing = "backend-missing"
    case noAdministrator = "no-administrator"
    case workingDirectory = "working-directory"
    case backendLaunch = "backend-launch"
    case exitAfterSuccess = "exit-after-success"
    case backendFailure = "backend-failure"
    case backendAborted = "backend-aborted"
    case noResult = "no-result"
    case noEFIUUID = "no-efi-uuid"
    case configWrite = "config-write"
}

/// The diagnostic report (#1136). People post it on public issues.
///
/// It is built from an allowlist, never by scrubbing free text: each value
/// comes from an enum of this code, or is a system value of a checked shape.
/// Do not add backend or helper text, log lines, reasons, error descriptions,
/// paths, names or identifiers. Anything else prints as `unknown`.
struct DiagnosticReport: Identifiable {
    enum Architecture: String {
        case arm64, x86_64
    }

    struct SystemFacts {
        var appVersion: String?
        var macOSVersion: String?
        var architecture: Architecture?
        var model: String?

        static func current() -> SystemFacts {
            let os = ProcessInfo.processInfo.operatingSystemVersion
            var arm64 = Int32(0)
            var size = MemoryLayout<Int32>.size
            let isARM = sysctlbyname("hw.optional.arm64", &arm64, &size, nil, 0) == 0 && arm64 != 0
            var length = 0
            var model: String?
            if sysctlbyname("hw.model", nil, &length, nil, 0) == 0, length > 1 {
                var bytes = [UInt8](repeating: 0, count: length)
                if sysctlbyname("hw.model", &bytes, &length, nil, 0) == 0 {
                    model = String(decoding: bytes.prefix { $0 != 0 }, as: UTF8.self)
                }
            }
            return SystemFacts(
                appVersion: Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String,
                macOSVersion: "\(os.majorVersion).\(os.minorVersion).\(os.patchVersion)",
                architecture: isARM ? .arm64 : .x86_64,
                model: model)
        }
    }

    /// Opens an empty issue. The person attaches the saved file.
    static let issueURL = URL(string: "https://github.com/tuna-os/escape-hatch/issues/new")!
    static let filename = "escape-hatch-report.txt"

    /// What the preview shows and what `save` writes.
    let text: String
    var id: String { text }

    func save(to url: URL) throws {
        try Data(text.utf8).write(to: url, options: .atomic)
    }

    @MainActor
    static func install(_ flow: InstallFlowViewModel, check: MacCompatibility?, hardware: HardwareGate.Status,
                        system: SystemFacts = .current()) -> DiagnosticReport {
        let kind: String?
        switch flow.backendResult?.kind {
        case nil: kind = "none"
        case "process"?: kind = "process"
        case "exception"?: kind = "exception"
        case "interrupted"?: kind = "interrupted"
        case "internal"?: kind = "internal"
        default: kind = nil
        }
        return make(system: system, mode: "install", step: flow.failureStep.flatMap(name(of:)),
                    phase: InstallStage.phase(in: flow.log)?.rawValue,
                    status: flow.backendResult?.status.rawValue ?? "none", kind: kind,
                    code: flow.failureCode?.rawValue, check: check, hardware: hardware)
    }

    static func write(_ state: FlowState, check: MacCompatibility?, hardware: HardwareGate.Status,
                      system: SystemFacts = .current()) -> DiagnosticReport {
        let step: String
        switch state.step {
        case .choose: step = "choose"
        case .destination: step = "destination"
        case .progress: step = "progress"
        case .done: step = "done"
        }
        var phase: String?
        var status = "none"
        var kind: String? = "none"
        var code = state.failureCode
        if case .failed? = state.outcome {
            status = "failure"
            switch state.stage {
            case .preparing: phase = "preparing"
            case .downloading: phase = "downloading"
            case .building: phase = "building"
            case .waitingForPermission: phase = "waiting-for-permission"
            case .writing: phase = "writing"
            case .verifying: phase = "verifying"
            }
            // Only this code has a kind the helper sent.
            if code == .helperError, let reported = state.failureKind { kind = ErrorKind(rawValue: reported)?.rawValue }
        } else if let failure = state.listingsError ?? state.catalogError {
            status = "failure"
            code = failure.code ?? (state.listingsError == nil ? .catalog : .listings)
            if let reported = failure.kind { kind = ErrorKind(rawValue: reported)?.rawValue }
        }
        return make(system: system, mode: "write-usb", step: step, phase: phase, status: status, kind: kind,
                    code: code?.rawValue, check: check, hardware: hardware)
    }

    private static func name(of step: InstallFlowViewModel.Step) -> String? {
        switch step {
        case .welcome: return "welcome"
        case .catalog: return "catalog"
        case .options: return "options"
        case .diskSlider: return "disk-space"
        case .installing: return "installing"
        case .recoveryWalkthrough: return "recovery"
        case .done: return "done"
        case .failed: return nil
        }
    }

    private static func name(of reason: MacCompatibility.Reason) -> String {
        switch reason {
        case .noUSBBoot: return "no-usb-boot"
        case .noIntelInstaller: return "no-intel-installer"
        case .modelNotListed: return "model-not-listed"
        case .modelUnknown: return "model-unknown"
        case .appCannotInstall: return "app-cannot-install"
        case .installTurnedOff: return "install-turned-off"
        case .writeTurnedOff: return "write-turned-off"
        case .move(let refusal): return refusal.rawValue
        }
    }

    /// `value` only when all of it has the shape `pattern`.
    private static func checked(_ value: String?, _ pattern: String) -> String? {
        value.flatMap { $0.range(of: "\\A(?:\(pattern))\\z", options: .regularExpression) == nil ? nil : $0 }
    }

    private static func make(system: SystemFacts, mode: String, step: String?, phase: String?, status: String,
                             kind: String?, code: String?, check: MacCompatibility?,
                             hardware: HardwareGate.Status) -> DiagnosticReport {
        let version = "[0-9]{1,5}(\\.[0-9]{1,5}){0,3}"
        let gate: String
        switch hardware {
        case .supported: gate = "supported"
        // `HardwareGate.status` says "unknown" for a model it could not read.
        case .unsupported("unknown", _): gate = "model-unknown"
        case .unsupported: gate = hardware.isIntel ? "not-apple-silicon" : "unsupported"
        }
        var fields: [(String, String?)] = [
            ("app-version", checked(system.appVersion, version)),
            ("macos-version", checked(system.macOSVersion, version)),
            ("architecture", system.architecture?.rawValue),
            ("mac-model", checked(system.model, "[A-Za-z]{1,20}[0-9]{1,3},[0-9]{1,3}")),
            ("mode", mode),
            ("step", step),
            ("phase", phase),
            ("result-status", status),
            ("result-kind", kind),
            ("error-code", code),
            ("hardware-gate", gate),
        ]
        if let check {
            for (route, value) in [("usb", check.usb), ("beside", check.beside)] {
                fields.append(("check-\(route)", value.verdict.rawValue))
                let reasons = value.reasons.map(name(of:)).joined(separator: ", ")
                fields.append(("check-\(route)-reasons", reasons.isEmpty ? "none" : reasons))
            }
            for part in MacCompatibility.Part.allCases {
                fields.append(("check-\(part.rawValue)", check.hardware[part]?.rawValue))
            }
        } else {
            fields.append(("check", "not-run"))
        }
        let lines = ["Escape Hatch diagnostic report"] + fields.map { "\($0.0): \($0.1 ?? "unknown")" }
        return DiagnosticReport(text: lines.joined(separator: "\n") + "\n")
    }
}
