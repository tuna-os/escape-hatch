import Foundation
import MediaWriterCore

/// The "Get Help" draft of a failed move or USB write: a title, a text to save
/// and a link that opens the GitHub issue form with its fields filled in. The
/// twin of linux/tunaos_media_writer/help_request.py and
/// windows/shell/Wootc.Shell.Core/HelpRequest.cs.
///
/// Issues are public, so the draft is built from an allowlist: the app's own
/// sentences, step labels, names from the catalog and system values of a
/// checked shape. Do not add backend or helper text, log lines, paths, user,
/// host or Wi-Fi names, or image references.
struct HelpDraft: Equatable {
    let title: String
    /// What the person reads before anything leaves the computer.
    let text: String
    let url: URL

    /// The saved draft: it is also read without this app.
    var fileText: String { "\(text)\n\n\(HelpText.noAccount)\n" }
}

enum HelpRequest {
    static let issuesURL = "https://github.com/tuna-os/escape-hatch/issues/new"
    /// In .github/ISSUE_TEMPLATE/.
    static let template = "newcomer-help.yml"
    /// Short enough to type.
    static let formURL = "\(issuesURL)?template=\(template)"
    /// The ids of the form's fields, in its order.
    static let fieldIds = ["stopped", "app-said", "old-starts", "expected", "computer", "old-system", "new-system",
                           "diagnostics"]
    /// Browsers and GitHub refuse much longer links.
    static let urlLimit = 6000
    static let filename = "help-request.txt"

    @MainActor
    static func install(_ flow: InstallFlowViewModel, system: DiagnosticReport.SystemFacts = .current()) -> HelpDraft {
        let name = flow.selectedTitle ?? Strings.newSystem
        let stage = InstallStage.phase(in: flow.log).map(label(of:))
        let stopped = stage.map { "\(HelpText.installStopped) \($0)" } ?? HelpText.installStopped
        return assemble(title: Strings.moveFailedTitle(name: name), stopped: stopped,
                        oldStarts: installSafety(flow), oldSystem: HelpText.macOS, newSystem: name, system: system)
    }

    static func write(_ state: FlowState, system: DiagnosticReport.SystemFacts = .current()) -> HelpDraft {
        let name = systemName(of: state.job?.source)
        // A saved file is not a stick.
        let toFile = state.job.map { !$0.writesDrive } ?? false
        // `state.stage` is where the job was when it ended, as the report
        // says it. `failureStage` is set only by a helper error event, so it
        // is wrong for a helper that stopped or a refused permission.
        let stopped = toFile ? HelpText.saveStopped : HelpText.writeStopped
        return assemble(title: toFile ? HelpText.saveFailedTitle(name: name) : HelpText.writeFailedTitle(name: name),
                        stopped: "\(stopped) \(state.stage.label)",
                        oldStarts: toFile ? HelpText.saveSafety : HelpText.writeSafety, oldSystem: HelpText.macOS,
                        newSystem: name, system: system)
    }

    /// Whether the failed move came before anything on the disk or in the
    /// startup settings was changed. The whole log counts: the backend makes
    /// space on the disk before it downloads, so a failed download can follow
    /// a change.
    @MainActor
    static func installLeftDiskUntouched(_ flow: InstallFlowViewModel) -> Bool {
        switch flow.failureCode {
        case .backendMissing?, .noAdministrator?, .workingDirectory?, .backendLaunch?:
            return true
        case .exitAfterSuccess?, .noEFIUUID?, .configWrite?:
            // The installer finished its work on the disk.
            return false
        default:
            break
        }
        if flow.backendResult?.status == .success { return false }
        switch flow.failureStep {
        case .welcome?, .catalog?, .options?, .diskSlider?:
            return true
        case .recoveryWalkthrough?, .done?:
            return false
        default:
            break
        }
        return InstallStage.phases(in: flow.log).isSubset(of: [.checking, .downloading])
    }

    /// Whether macOS still starts, in the app's words.
    @MainActor
    static func installSafety(_ flow: InstallFlowViewModel) -> String {
        installLeftDiskUntouched(flow) ? HelpText.installUntouched : HelpText.installMayHaveChanged
    }

    private static func label(of phase: InstallStage.Phase) -> String {
        switch phase {
        case .checking: return HelpText.phaseChecking
        case .resizing: return HelpText.phaseResizing
        case .downloading: return HelpText.phaseDownloading
        case .bootloader: return HelpText.phaseBootloader
        case .firmware: return HelpText.phaseFirmware
        case .bootPolicy: return HelpText.phaseBootPolicy
        case .startupVolume: return HelpText.phaseStartupVolume
        case .partitioning: return HelpText.phasePartitioning
        case .copying: return HelpText.phaseCopying
        case .finishing: return HelpText.phaseFinishing
        }
    }

    /// A name from the catalog. A link's request and an image reference say
    /// more than the catalog does, so they never come out.
    private static func systemName(of source: BuildSource?) -> String {
        switch source {
        case .bootables(_, let displayName, _, _, _)?: return displayName
        case .system(let system)?: return system.name
        case .target?, .cell?: return Strings.tunaOS
        case .image?, .request?, nil: return Strings.newSystem
        }
    }

    private static func computer(_ system: DiagnosticReport.SystemFacts) -> String? {
        let version = "[0-9]{1,5}(\\.[0-9]{1,5}){0,3}"
        guard let model = DiagnosticReport.checked(system.model, "[A-Za-z]{1,20}[0-9]{1,3},[0-9]{1,3}") else {
            return nil
        }
        let macOS = DiagnosticReport.checked(system.macOSVersion, version).map { ", macOS \($0)" } ?? ""
        return "\(model)\(macOS)"
    }

    private static func encode(_ value: String) -> String {
        value.addingPercentEncoding(withAllowedCharacters: unreserved) ?? ""
    }

    private static let unreserved = CharacterSet(charactersIn:
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")

    private static func link(title: String, values: [(String, String)], limit: Int) -> String {
        var query = ["template=\(template)", "title=\(encode(String(title.prefix(limit))))"]
        query += values.map { "\($0.0)=\(encode(String($0.1.prefix(limit))))" }
        return "\(issuesURL)?\(query.joined(separator: "&"))"
    }

    private static func assemble(title: String, stopped: String, oldStarts: String, oldSystem: String,
                                 newSystem: String, system: DiagnosticReport.SystemFacts) -> HelpDraft {
        var values = [("stopped", stopped), ("app-said", "\(title)\n\n\(stopped)"), ("old-starts", oldStarts),
                      ("old-system", oldSystem), ("new-system", newSystem)]
        if let computer = computer(system) { values.append(("computer", computer)) }
        // A catalog name has no fixed length: cut the values until the link fits.
        var limit = 1000
        var url = link(title: title, values: values, limit: limit)
        while url.count >= urlLimit, limit > 1 {
            limit /= 2
            url = link(title: title, values: values, limit: limit)
        }
        var shown = Dictionary(values, uniquingKeysWith: { first, _ in first })
        shown["diagnostics"] = HelpText.diagnostics
        let sections = fieldIds.map { "\(HelpText.headings[$0] ?? $0)\n\(shown[$0] ?? HelpText.fillIn)" }
        let text = ([title] + sections + [HelpText.link(url: formURL)]).joined(separator: "\n\n")
        return HelpDraft(title: title, text: text, url: URL(string: url) ?? URL(string: formURL)!)
    }
}

/// The words of the help surface.
enum HelpText {
    static let macOS = "macOS"
    static let fillIn = String(localized: "(fill this in)")

    static let installStopped = String(localized: "The move stopped.")
    static let writeStopped = String(localized: "Writing the USB stick stopped.")
    static func writeFailedTitle(name: String) -> String {
        String(localized: "Writing \(name) to a USB stick failed")
    }

    static let saveStopped = String(localized: "Saving the installer as a file stopped.")
    static func saveFailedTitle(name: String) -> String {
        String(localized: "Saving \(name) as a file failed")
    }
    static let saveSafety = String(localized: "Nothing on this Mac was changed. macOS starts as before. The saved file may be incomplete, so do not use it until it is saved again.")

    static let installUntouched = String(localized: "Nothing on the disk was changed. macOS starts as before.")
    static let installMayHaveChanged = String(localized: "The disk or the startup settings may have changed. macOS and your files are still on the disk. To start macOS, turn the Mac off, then press and hold the power button until startup options appear, choose Macintosh HD and choose Continue.")
    static let writeSafety = String(localized: "Nothing on this Mac was changed. macOS starts as before. Only the USB stick was written, so do not use it until it is written again.")

    static let phaseChecking = String(localized: "while checking this Mac.")
    static let phaseResizing = String(localized: "while making space on the disk.")
    static let phaseDownloading = String(localized: "while downloading files.")
    static let phaseBootloader = String(localized: "while installing the start-up software.")
    static let phaseFirmware = String(localized: "while copying the Mac's firmware.")
    static let phaseBootPolicy = String(localized: "while setting the Mac to start the new system.")
    static let phaseStartupVolume = String(localized: "while setting up the start-up volume.")
    static let phasePartitioning = String(localized: "while preparing the disk.")
    static let phaseCopying = String(localized: "while copying the new system to the disk.")
    static let phaseFinishing = String(localized: "while finishing.")

    static let headings: [String: String] = [
        "stopped": String(localized: "Where it stopped"),
        "app-said": String(localized: "What the app said"),
        "old-starts": String(localized: "Does the old system still start?"),
        "expected": String(localized: "What you expected"),
        "computer": String(localized: "Computer maker and model"),
        "old-system": String(localized: "Old system"),
        "new-system": String(localized: "New system"),
        "diagnostics": String(localized: "Diagnostics (optional)"),
    ]

    // The sheet
    static let button = String(localized: "Get Help")
    static let title = String(localized: "Get help with this problem")
    static let intro = String(localized: "This is a draft of a GitHub issue. Nothing is sent until you submit it on GitHub, and it is public after that. Read it first.")
    static let noAccountSteps = String(localized: "No GitHub account? You can make one, also on a phone:\n1. Open github.com/signup\n2. Enter your email address, a password and a user name.\n3. Enter the code that GitHub sends to your email address.")
    static let sendLater = String(localized: "To send it from a phone or later, save the draft and the report, and copy both to the other device.")
    static let openButton = String(localized: "Open on GitHub")
    static let saveButton = String(localized: "Save Draft…")
    static let saveFailed = String(localized: "Could not save the draft.")
    static let diagnostics = String(localized: "The app attaches nothing and adds no logs here. Choose “Make a Report”, read all of it, because private data can be missed, and save it as \(DiagnosticReport.filename). Then open the issue and drag the file into the Diagnostics box. From a phone, copy the file to the phone first.")

    static func link(url: String) -> String {
        String(localized: "To send it, from this computer or another device, open \(url), sign in and copy this text into the form.")
    }

    /// Said under the saved draft: the file is also read without this app.
    static let noAccount = String(localized: "\(sendLater)\n\nThis issue is public. Before you post text or a photo, remove passwords, recovery keys, names of people and of the computer, and serial numbers.")
}
