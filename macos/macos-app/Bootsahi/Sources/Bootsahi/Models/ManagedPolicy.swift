import Foundation

/// Where managed preferences come from: `UserDefaults.standard` in the app,
/// a fixed table in tests.
protocol ManagedPreferenceSource {
    func objectIsForced(forKey key: String) -> Bool
    func object(forKey key: String) -> Any?
}

extension UserDefaults: ManagedPreferenceSource {}

/// What an organization forces through a configuration profile in the app's
/// own preference domain (its bundle ID). The names and meanings are the ones
/// the Windows Group Policy templates use; docs/managed-preferences.md lists
/// them for administrators.
///
/// Only a forced key counts (`objectIsForced(forKey:)`): a value the user
/// wrote with `defaults write` is not policy, and is ignored. A forced key of
/// the wrong type has no effect.
struct ManagedPolicy: Equatable {
    enum Key {
        static let disableMigrate = "DisableMigrate"
        static let disableWriteMedia = "DisableWriteMedia"
        static let allowedImages = "AllowedImages"
        static let defaultImage = "DefaultImage"
        static let all = [disableMigrate, disableWriteMedia, allowedImages, defaultImage]
    }

    // User-visible text. A mode the policy turns off says this beside it.
    static let turnedOffText = "Turned off by your organization."
    static let appTurnedOffTitle = "Your organization turned off this app"
    static let appTurnedOffDetail = "Installing a new system on this Mac and writing a USB installer "
                                  + "are both turned off. Ask your IT department for help."
    static let bootablesRefused = "This link cannot be opened. This app offers only the systems "
                                + "that your organization or the app's publisher chose."
    static let managedNote = "Managed by your organization"
    static let noAllowedImages = "Your organization allows none of the images that this Mac can install. "
                               + "Ask your IT department for help."

    /// "Install TunaOS on this Mac" is unavailable.
    var disableMigrate = false
    /// "Write a USB installer" is unavailable, and so are links into it.
    var disableWriteMedia = false
    /// Catalog IDs or exact image references. Empty: no restriction.
    var allowedImages: [String] = []
    /// The catalog ID to preselect, when the policy allows it.
    var defaultImage: String?
    /// At least one key is forced, whatever its value.
    var isManaged = false

    /// The policy in force for this app, read once at launch.
    static func read(from source: ManagedPreferenceSource = UserDefaults.standard) -> ManagedPolicy {
        func forced(_ key: String) -> Any? {
            source.objectIsForced(forKey: key) ? source.object(forKey: key) : nil
        }
        func text(_ value: String) -> String? {
            let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
            return trimmed.isEmpty ? nil : trimmed
        }
        var policy = ManagedPolicy()
        policy.isManaged = Key.all.contains { source.objectIsForced(forKey: $0) }
        policy.disableMigrate = forced(Key.disableMigrate) as? Bool ?? false
        policy.disableWriteMedia = forced(Key.disableWriteMedia) as? Bool ?? false
        policy.allowedImages = (forced(Key.allowedImages) as? [String] ?? []).compactMap(text)
        policy.defaultImage = (forced(Key.defaultImage) as? String).flatMap(text)
        return policy
    }

    /// Both modes are off: the app has nothing to offer.
    var turnsOffApp: Bool { disableMigrate && disableWriteMedia }

    /// Whether the allow-list admits an image, by catalog ID or exact
    /// reference.
    func allows(id: String?, imageRef: String) -> Bool {
        if allowedImages.isEmpty { return true }
        return allowedImages.contains(imageRef) || id.map { allowedImages.contains($0) } == true
    }

    func allows(_ entry: CatalogEntry) -> Bool {
        allows(id: entry.catalogId, imageRef: entry.imgref)
    }

    /// The entry `DefaultImage` names among `entries`, if the policy allows it.
    func preselection(in entries: [CatalogEntry]) -> CatalogEntry? {
        guard let defaultImage else { return nil }
        return entries.first { $0.catalogId == defaultImage && allows($0) }
    }
}
