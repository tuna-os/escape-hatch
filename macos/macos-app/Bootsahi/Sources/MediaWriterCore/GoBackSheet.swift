import Foundation

/// The go-back sheet: plain text the user saves before a move, to print or to
/// keep on another device. It needs no network to read or follow.
public enum GoBackSheet {
    public static let filename = "go-back-instructions.txt"
    public static let supportURL = URL(string: "https://github.com/tuna-os/escape-hatch/blob/main/docs/support.md")!

    public enum SaveResult: Equatable {
        case saved
        case cancelled
        case failed
    }

    public static func text(target: String, date: Date = Date()) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd"
        let day = formatter.string(from: date)
        let fail = Strings.goBackSheetFailSteps
            .enumerated()
            .map { "\($0.offset + 1). \($0.element)" }
            .joined(separator: "\n")
        return [
            "\(Strings.goBackSheetTitle)\n\(day) - \(target)",
            Strings.goBackSheetUnproven,
            "\(Strings.goBackSheetStarts)\n\(Strings.goBackToMacOS)",
            "\(Strings.goBackSheetFails)\n\(fail)",
            "- \(Strings.goBackSheetNever)",
            "\(Strings.goBackSheetHelp)\n\(Strings.macRecoveryURL.absoluteString)\n\(supportURL.absoluteString)",
        ].joined(separator: "\n\n") + "\n"
    }

    /// `pick` asks the user for a place (nil when canceled); `write` stores the text.
    public static func save(
        text: String,
        pick: () -> URL?,
        write: (String, URL) throws -> Void = { try $0.write(to: $1, atomically: true, encoding: .utf8) }
    ) -> SaveResult {
        guard let url = pick() else { return .cancelled }
        do {
            try write(text, url)
            return .saved
        } catch {
            return .failed
        }
    }
}
