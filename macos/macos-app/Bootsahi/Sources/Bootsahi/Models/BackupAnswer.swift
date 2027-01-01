import Foundation

/// The answer to the backup question, as in the preflight result
/// (catalog/schema/preflight.v1.schema.json, docs/adr/0003). A copy is
/// recommended and never required.
struct BackupAnswer: Equatable {
    enum State: String, Codable {
        case notAnswered = "not-answered"
        case confirmed, waived
    }

    /// The `backup` object of the preflight result.
    struct Preflight: Encodable, Equatable {
        var state: State
        var what: [String]?
        var location: String?
        var verification: String?
        var consequence: String?

        private enum CodingKeys: String, CodingKey {
            case state, what, verification, consequence
            case location = "where"
        }
    }

    var state = State.notAnswered
    /// The person's own words for the place of the copy.
    var location = ""
    /// Their statement that they opened a file from the copy.
    var opened = false

    var isAnswered: Bool { preflight.state != .notAnswered }

    /// An incomplete copy is not an answer.
    var preflight: Preflight {
        let place = location.trimmingCharacters(in: .whitespacesAndNewlines)
        switch state {
        case .waived:
            return Preflight(state: .waived, consequence: Self.consequence)
        case .confirmed where !place.isEmpty && opened:
            return Preflight(state: .confirmed,
                             what: ["Documents, pictures and other personal files"],
                             location: place,
                             verification: "The person says they opened a file from the copy.")
        case .confirmed, .notAnswered:
            return Preflight(state: .notAnswered)
        }
    }

    static let warning = String(localized: "If the install goes wrong, this Mac may not start, and you could lose the files on it. A backup is highly recommended, but not required.")
    static let checklist = [
        String(localized: "1. Copy what you cannot replace: documents, pictures, music, videos and other work, also in Downloads and on the desktop."),
        String(localized: "2. Put the copy on another drive or another device, not on this Mac's own disk."),
        String(localized: "3. Open one file from the copy, not the original."),
    ]
    static let question = String(localized: "Your backup")
    static let haveChoice = String(localized: "I have a copy")
    static let waiveChoice = String(localized: "Continue without a backup")
    static let locationQuestion = String(localized: "Where is the copy?")
    static let openedStatement = String(localized: "I opened a file from the copy")
    static let consequence = String(localized: "If the install goes wrong, files that exist only on this Mac may be lost for good.")
}
