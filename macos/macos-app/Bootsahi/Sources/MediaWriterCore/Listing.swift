import Foundation

/// A system of the signed Bootables catalog (bootables.org), as `listings`
/// reports it (helper/PROTOCOL.md item 8). Its name, words, logo and colour
/// are the project's own.
public struct Listing: Decodable, Equatable, Identifiable, Sendable {
    /// OWNER/ID.
    public var listing: String
    public var name: String
    /// "" for the standard version.
    public var variant: String
    public var displayName: String
    public var summary: String
    /// Who this version is for; may be "".
    public var variantNote: String
    public var desktop: String
    public var desktopName: String
    public var base: String
    public var family: String
    public var familyName: String
    public var familySummary: String
    public var experimental: Bool
    /// Bootables suggests it as a first desktop.
    public var recommended: Bool
    public var logo: String
    public var logoDark: String
    /// #rrggbb, or "".
    public var color: String
    /// The builds it has: "amd64", "arm64" or both. Nil from a helper that
    /// does not say, which lists only systems with an amd64 build.
    public var architectures: [String]?

    public var id: String { listing }

    /// The computers that a stick of it can be for, as `--platform` values.
    /// The first one is the default. The Mac's own processor plays no part.
    public var platforms: [String] {
        let found = ["amd64", "arm64"].filter { architectures?.contains($0) == true }
        return (found.isEmpty ? ["amd64"] : found).map { "linux/\($0)" }
    }

    /// Its page on bootables.org.
    public var page: URL? {
        listing.split(separator: "/").last.flatMap { URL(string: "https://bootables.org/image.html?id=\($0)") }
    }

    public init(listing: String, name: String, variant: String = "", displayName: String? = nil, summary: String = "",
                variantNote: String = "", desktop: String = "", desktopName: String = "", base: String = "",
                family: String = "", familyName: String = "", familySummary: String = "", experimental: Bool = false,
                recommended: Bool = false, logo: String = "", logoDark: String = "", color: String = "",
                architectures: [String]? = nil) {
        self.listing = listing
        self.name = name
        self.variant = variant
        self.displayName = displayName ?? (variant.isEmpty ? name : "\(name) \(variant)")
        self.summary = summary
        self.variantNote = variantNote
        self.desktop = desktop
        self.desktopName = desktopName
        self.base = base
        self.family = family
        self.familyName = familyName
        self.familySummary = familySummary
        self.experimental = experimental
        self.recommended = recommended
        self.logo = logo
        self.logoDark = logoDark
        self.color = color
        self.architectures = architectures
    }
}

/// One system with its versions: Bazzite, with GNOME, NVIDIA and so on.
public struct SystemGroup: Equatable, Identifiable, Sendable {
    /// The standard version first.
    public var versions: [Listing]
    public var first: Listing { versions[0] }
    public var id: String { first.id }
}

/// A project and its systems, as bootables.org groups them.
public struct SystemFamily: Equatable, Identifiable, Sendable {
    public var id: String
    public var name: String
    public var summary: String
    public var systems: [SystemGroup]
}

public enum SystemList {
    /// The desktops to show, project by project. `desktop` is an id or "",
    /// `search` words that must all occur. Servers and base images are not
    /// desktops and stay out, as on the site's front page.
    public static func families(_ listings: [Listing], desktop: String = "", search: String = "") -> [SystemFamily] {
        let words = search.split(separator: " ")
        var families: [SystemFamily] = []
        for listing in listings where listing.desktop != "none" && (desktop.isEmpty || listing.desktop == desktop) {
            let text = [listing.displayName, listing.familyName, listing.desktopName, listing.base, listing.summary]
                .joined(separator: " ")
            guard words.allSatisfy({ text.localizedCaseInsensitiveContains($0) }) else { continue }
            let at = families.firstIndex { $0.id == listing.family } ?? families.endIndex
            if at == families.endIndex {
                families.append(SystemFamily(id: listing.family, name: listing.familyName,
                                             summary: listing.familySummary, systems: []))
            }
            if let group = families[at].systems.firstIndex(where: { $0.first.name == listing.name }) {
                families[at].systems[group].versions.append(listing)
            } else {
                families[at].systems.append(SystemGroup(versions: [listing]))
            }
        }
        for at in families.indices {
            for group in families[at].systems.indices {
                families[at].systems[group].versions.sort { rank($0) < rank($1) }
            }
            families[at].systems.sort { a, b in
                let ranks = (rank(a.first).0, rank(b.first).0)
                return ranks.0 != ranks.1 ? ranks.0 < ranks.1
                    : a.first.name.localizedCaseInsensitiveCompare(b.first.name) == .orderedAscending
            }
        }
        return families
    }

    /// Every version of the system that this listing belongs to.
    public static func versions(of id: String, in listings: [Listing]) -> [Listing] {
        guard let one = listings.first(where: { $0.id == id }) else { return [] }
        return listings.filter { $0.family == one.family && $0.name == one.name }.sorted { rank($0) < rank($1) }
    }

    /// The desktops to filter by, by name.
    public static func desktops(_ listings: [Listing]) -> [(id: String, name: String)] {
        var names: [String: String] = [:]
        for listing in listings where listing.desktop != "none" && !listing.desktop.isEmpty {
            names[listing.desktop] = names[listing.desktop] ?? listing.desktopName
        }
        return names.map { (id: $0.key, name: $0.value) }
            .sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
    }

    /// Suggested first, previews last; the standard version, then the one
    /// Bootables says to start with, before the rest.
    private static func rank(_ l: Listing) -> (Int, Int, String) {
        (l.recommended ? 0 : l.experimental ? 2 : 1,
         l.variant.isEmpty ? 0 : l.variantNote.hasPrefix("Start here") ? 1 : 2, l.variant)
    }
}
