// SPDX-License-Identifier: Apache-2.0
// Copyright TunaOS contributors.
//
// Copied from tuna-os/iso-builder desktop/macos/Sources/MediaWriterCore/LaunchLink.swift
// (b7774cf) under the Apache License, Version 2.0 (see LICENSE-APACHE-2.0 at
// the root of this Swift package). Modified in Bootsahi: the target id check
// needs no regular expression, and `parse` returns target, cell and digest.
// Distributed as part of Bootsahi (Escape Hatch for macOS, GPL-3.0).

import Foundation

/// Links from iso.tunaos.org that open the app on a catalog target
/// (helper/PROTOCOL.md, "Opening the app on a target"), and migrate links
/// that open it on "Move this computer" (helper/PROTOCOL.md, "Migrating
/// this computer from a link"):
///
///     Bootsahi --target yellowfin:gnome:linux/amd64
///     tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64
///     tunaos-media-writer://build?target=…&cell=REF&digest=sha256:…
///     tunaos-media-writer://build?system=vanilla-os
///     Bootsahi --migrate ohio
///     tunaos-media-writer://migrate?image=ohio
///     tunaos-media-writer://migrate?image=…&switch=replace
///
/// Only the form is checked here; whether the catalog offers the target is
/// `FlowAction.openTarget`'s decision, and whether it offers the migrate
/// image is the install flow's.
public enum LaunchLink {
    public static let scheme = "tunaos-media-writer"
    public static let action = "build"
    public static let migrateAction = "migrate"
    /// The `switch=` values a migrate link may carry.
    public static let switchModes: Set<String> = ["keep", "replace", "try"]

    public enum Failure: Error, Equatable {
        case notALink
        case unknownAction
        case missingTarget
        case invalidTargetID
        case invalidCell
        case invalidDigest
        case digestWithoutCell
        case missingImage
        case invalidImage
        /// A migrate link names a system, never a digest: the catalog
        /// decides which build is installed.
        case migrateDigest
        case invalidSwitch
        /// `bootables` with a `target`, `cell` or `digest`.
        case bootablesWithOther
        /// `system` with a `target`, `cell`, `digest` or `bootables`.
        case systemWithOther
        /// Not exactly one `system`, or one that is not an id.
        case invalidSystem
        /// Not exactly one `bootables`, or one that is not OWNER/ID.
        case invalidBootables
    }

    /// A parsed build link: a catalog target (with the optional `cell` and
    /// `digest`, "" when absent) or a Bootables listing (`bootables`
    /// OWNER/ID, with `target` ""), or a system that is not a bootc image
    /// (`system`, its id). Never two of them.
    public struct Link: Equatable, Sendable {
        public var target: String
        public var cell: String
        public var digest: String
        public var bootables: String
        public var system = ""

        public init(target: String, cell: String = "", digest: String = "") {
            self.target = target
            self.cell = cell
            self.digest = digest
            self.bootables = ""
        }

        /// A link that names a Bootables listing, never an image.
        public init(bootables: String) {
            self.target = ""
            self.cell = ""
            self.digest = ""
            self.bootables = bootables
        }

        /// A link that names a system by its id, never an installer.
        public init(system: String) {
            self.init(target: "")
            self.system = system
        }
    }

    /// The whole link: a system, a Bootables listing, or the target with
    /// the optional cell and digest.
    public static func parse(_ url: URL) throws -> Link {
        if let id = try system(from: url) {
            return Link(system: id)
        }
        if let listing = try bootables(from: url) {
            return Link(bootables: listing)
        }
        let target = try targetID(from: url)
        let (cell, digest) = try cellAndDigest(from: url)
        return Link(target: target, cell: cell, digest: digest)
    }

    /// The action as the link spells it, in lower case: all of the text
    /// between `//` and the next `/`, `?` or `#`. `URLComponents.host` drops
    /// a user name and a port and decodes `b%75ild`; the Linux and Windows
    /// apps refuse such links, so this app does too.
    private static func spelledAction(of url: URL) -> String? {
        let rest = url.absoluteString.dropFirst(scheme.count)
        guard rest.hasPrefix("://") else { return nil }
        return rest.dropFirst(3).prefix { !"/?#".contains($0) }.lowercased()
    }

    /// `build` or `migrate`, from the action of a tunaos-media-writer://
    /// link; nil when it is not such a link, or the action is unknown.
    public static func action(from url: URL) -> String? {
        guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.scheme?.lowercased() == scheme,
              let host = spelledAction(of: url),
              host == action || host == migrateAction,
              parts.path.isEmpty || parts.path == "/"
        else { return nil }
        return host
    }

    /// A parsed migrate link. `switchMode` is "keep" when absent. It
    /// carries no digest: the install pulls the catalog's own ref, so the
    /// new system follows that tag for its updates.
    public struct MigrateLink: Equatable, Sendable {
        public var image: String
        public var switchMode: String

        public init(image: String, switchMode: String = "keep") {
            self.image = image
            self.switchMode = switchMode
        }

        /// The offered entry a link names and the ref the install pulls,
        /// or nil when no offered entry matches. An entry id names the
        /// entry; an OCI ref names the entry whose image it is, tag
        /// included. The install always pulls the entry's own catalog ref.
        /// A ref with a digest, or one that names no offered image, is
        /// refused: the catalog, not the link, decides what this Mac may
        /// install. `id` is "" for an entry without a catalog id.
        public func resolve(in offers: [(id: String, imgref: String)])
            -> (imgref: String, effectiveRef: String)? {
            let parts = LaunchLink.ociParts(image)
            for offer in offers {
                if !offer.id.isEmpty, offer.id == image {
                    return (offer.imgref, offer.imgref)
                }
                guard let parts, parts.digest.isEmpty, !parts.tag.isEmpty,
                      let offerParts = LaunchLink.ociParts(offer.imgref),
                      (parts.host, parts.path, parts.tag) == (offerParts.host, offerParts.path, offerParts.tag)
                else { continue }
                return (offer.imgref, offer.imgref)
            }
            return nil
        }
    }

    /// The `tunaos-media-writer://migrate?image=ID` link: the image to move
    /// to, with its optional switch mode. A `digest` is refused.
    public static func migrate(from url: URL) throws -> MigrateLink {
        guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.scheme?.lowercased() == scheme
        else { throw Failure.notALink }
        guard spelledAction(of: url) == migrateAction, parts.path.isEmpty || parts.path == "/" else {
            throw Failure.unknownAction
        }
        let items = parts.queryItems ?? []
        let images = items.filter { $0.name == "image" }.compactMap(\.value)
        let switches = items.filter { $0.name == "switch" }.compactMap(\.value)
        guard images.count == 1, !images[0].isEmpty else { throw Failure.missingImage }
        guard !items.contains(where: { $0.name == "digest" }) else { throw Failure.migrateDigest }
        guard switches.count <= 1 else { throw Failure.invalidSwitch }
        let image = try migrateImage(images[0])
        let switchMode = switches.first ?? "keep"
        guard switchModes.contains(switchMode) else { throw Failure.invalidSwitch }
        return MigrateLink(image: image, switchMode: switchMode)
    }

    /// The `--migrate` value: a migrate-catalog entry id or an OCI ref with
    /// a tag. A ref with @sha256: is refused: the catalog, not the link,
    /// decides which build is installed.
    public static func migrateImage(_ value: String) throws -> String {
        guard !value.isEmpty, value.count <= 1024 else { throw Failure.invalidImage }
        guard !value.contains("@sha256:") else { throw Failure.migrateDigest }
        guard isName(value[...]) || (ociParts(value).map { $0.digest.isEmpty } ?? false)
        else { throw Failure.invalidImage }
        return value
    }

    /// (host, path, tag, digest) of an OCI ref, or nil when it has no such
    /// shape. Exactly one of tag and digest is set. Mirrors the Linux app's
    /// `migrate._oci_parts`.
    static func ociParts(_ ref: String) -> (host: String, path: String, tag: String, digest: String)? {
        var rest = ref
        var digest = ""
        if let at = rest.firstIndex(of: "@") {
            let after = rest[rest.index(after: at)...]
            guard after.hasPrefix("sha256:"),
                  after.count == 7 + 64,
                  after.dropFirst(7).allSatisfy({ $0.isASCII && $0.isHexDigit })
            else { return nil }
            digest = String(after.dropFirst(7))
            rest = String(rest[..<at])
        }
        var tag = ""
        // A tag follows the last ":" after the last "/".
        if let slash = rest.lastIndex(of: "/"), let colon = rest.lastIndex(of: ":"),
           rest.distance(from: rest.startIndex, to: colon) > rest.distance(from: rest.startIndex, to: slash) {
            let after = rest[rest.index(after: colon)...]
            guard !after.isEmpty, after.count <= 128,
                  let first = after.first, first.isASCII,
                  first.isLetter || first.isNumber || first == "_",
                  after.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "_" || $0 == "." || $0 == "-") })
            else { return nil }
            tag = String(after)
            rest = String(rest[..<colon])
        }
        guard !digest.isEmpty || !tag.isEmpty else { return nil }
        let segments = rest.split(separator: "/", omittingEmptySubsequences: false)
        guard segments.count >= 2, segments.allSatisfy({ !$0.isEmpty }),
              isHost(String(segments[0])),
              segments.dropFirst().allSatisfy({ isPathSegment($0) })
        else { return nil }
        return (String(segments[0]), "/" + segments.dropFirst().joined(separator: "/"), tag, digest)
    }

    /// `[a-z0-9.-]+` with an optional `:port` of 1–5 digits.
    private static func isHost(_ value: String) -> Bool {
        let parts = value.split(separator: ":", omittingEmptySubsequences: false)
        guard parts.count <= 2, !parts[0].isEmpty,
              parts[0].unicodeScalars.allSatisfy({
                  isLowerAlnum($0) || $0.value == 0x2E || $0.value == 0x2D // . -
              })
        else { return false }
        if parts.count == 2 {
            guard !parts[1].isEmpty, parts[1].count <= 5,
                  parts[1].unicodeScalars.allSatisfy({ (0x30...0x39).contains($0.value) })
            else { return false }
        }
        return true
    }

    /// `[a-z0-9]+(?:[._-][a-z0-9]+)*` — one path segment of a registry ref.
    private static func isPathSegment(_ part: Substring) -> Bool {
        guard let first = part.unicodeScalars.first, isLowerAlnum(first) else { return false }
        var afterSeparator = false
        for scalar in part.unicodeScalars.dropFirst() {
            if isLowerAlnum(scalar) {
                afterSeparator = false
                continue
            }
            if (scalar.value == 0x2E || scalar.value == 0x5F || scalar.value == 0x2D), !afterSeparator {
                afterSeparator = true
                continue
            }
            return false
        }
        return !afterSeparator
    }

    /// The listing of a `tunaos-media-writer://build?bootables=OWNER%2FID`
    /// link, or nil when the link has no `bootables`. Exactly one is allowed,
    /// and none of `target`, `cell` or `digest` with it. Mirrors the Linux
    /// app's `launch.parse_link`.
    public static func bootables(from url: URL) throws -> String? {
        guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.scheme?.lowercased() == scheme
        else { throw Failure.notALink }
        let items = parts.queryItems ?? []
        let listings = items.filter { $0.name == "bootables" }
        guard !listings.isEmpty else { return nil }
        guard spelledAction(of: url) == action, parts.path.isEmpty || parts.path == "/" else {
            throw Failure.unknownAction
        }
        guard !items.contains(where: { ["target", "cell", "digest"].contains($0.name) }) else {
            throw Failure.bootablesWithOther
        }
        guard listings.count == 1, let value = listings[0].value else { throw Failure.invalidBootables }
        return try bootablesListing(value)
    }

    /// The id of a `tunaos-media-writer://build?system=ID` link, or nil when
    /// the link has no `system`. Exactly one is allowed, and nothing else
    /// that names what to write.
    public static func system(from url: URL) throws -> String? {
        guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.scheme?.lowercased() == scheme
        else { throw Failure.notALink }
        let items = parts.queryItems ?? []
        let systems = items.filter { $0.name == "system" }
        guard !systems.isEmpty else { return nil }
        guard spelledAction(of: url) == action, parts.path.isEmpty || parts.path == "/" else {
            throw Failure.unknownAction
        }
        guard !items.contains(where: { ["target", "cell", "digest", "bootables"].contains($0.name) }) else {
            throw Failure.systemWithOther
        }
        guard systems.count == 1, let value = systems[0].value, isBootablesID(value[...]) else {
            throw Failure.invalidSystem
        }
        return value
    }

    /// A Bootables listing `OWNER/ID`, matching the Linux and Windows grammar.
    public static func bootablesListing(_ value: String) throws -> String {
        let parts = value.split(separator: "/", omittingEmptySubsequences: false)
        guard value.count <= 200, parts.count == 2,
              isBootablesOwner(parts[0]), isBootablesID(parts[1]) else {
            throw Failure.invalidBootables
        }
        return value
    }

    private static func isBootablesOwner(_ value: Substring) -> Bool {
        let scalars = value.unicodeScalars
        guard let first = scalars.first, isASCIIAlnum(first), scalars.count <= 39 else { return false }
        var previousWasHyphen = false
        for scalar in scalars.dropFirst() {
            if isASCIIAlnum(scalar) {
                previousWasHyphen = false
            } else if scalar.value == 0x2D, !previousWasHyphen {
                previousWasHyphen = true
            } else {
                return false
            }
        }
        return true
    }

    private static func isBootablesID(_ value: Substring) -> Bool {
        let scalars = value.unicodeScalars
        guard let first = scalars.first, isLowerAlnum(first), (2...63).contains(scalars.count) else {
            return false
        }
        return scalars.dropFirst().allSatisfy { isLowerAlnum($0) || $0.value == 0x2D }
    }

    /// The `--target` value, checked for the shape of a catalog target id:
    /// `base:desktop:os/arch[/variant]`, lower-case `a-z 0-9 . _ -`.
    public static func targetID(_ value: String) throws -> String {
        guard isTargetID(value) else { throw Failure.invalidTargetID }
        return value
    }

    private static func isTargetID(_ value: String) -> Bool {
        let parts = value.split(separator: ":", omittingEmptySubsequences: false)
        guard parts.count == 3, isName(parts[0]), isName(parts[1]) else { return false }
        let platform = parts[2].split(separator: "/", omittingEmptySubsequences: false)
        guard platform.count >= 2,
              !platform[0].isEmpty,
              platform[0].unicodeScalars.allSatisfy(isLowerAlnum)
        else { return false }
        return platform.dropFirst().allSatisfy { part in
            !part.isEmpty && part.unicodeScalars.allSatisfy(isNameScalar)
        }
    }

    /// `[a-z0-9][a-z0-9._-]*`
    private static func isName(_ part: Substring) -> Bool {
        guard let first = part.unicodeScalars.first, isLowerAlnum(first) else { return false }
        return part.unicodeScalars.allSatisfy(isNameScalar)
    }

    private static func isLowerAlnum(_ scalar: Unicode.Scalar) -> Bool {
        (0x61...0x7A).contains(scalar.value) || (0x30...0x39).contains(scalar.value) // a-z 0-9
    }

    private static func isASCIIAlnum(_ scalar: Unicode.Scalar) -> Bool {
        isLowerAlnum(scalar) || (0x41...0x5A).contains(scalar.value) // A-Z
    }

    private static func isNameScalar(_ scalar: Unicode.Scalar) -> Bool {
        isLowerAlnum(scalar) || scalar.value == 0x2E || scalar.value == 0x5F || scalar.value == 0x2D // . _ -
    }

    /// The target id of a `tunaos-media-writer://build?target=ID` link.
    public static func targetID(from url: URL) throws -> String {
        guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.scheme?.lowercased() == scheme
        else { throw Failure.notALink }
        guard spelledAction(of: url) == action, parts.path.isEmpty || parts.path == "/" else {
            throw Failure.unknownAction
        }
        let values = (parts.queryItems ?? []).filter { $0.name == "target" }.compactMap(\.value)
        guard values.count == 1, !values[0].isEmpty else { throw Failure.missingTarget }
        return try targetID(values[0])
    }

    /// Is the value a registry reference, `host/path:tag` or `host/path@sha256:…`,
    /// of at most 1024 characters? A folder, an option of the engine and a
    /// path with ".." are not. Mirrors the Linux app's `_CELL_REF`.
    static func isCellReference(_ value: String) -> Bool {
        guard value.count <= 1024, let parts = ociParts(value),
              parts.tag.isEmpty != parts.digest.isEmpty,
              !parts.digest.contains(where: \.isUppercase)
        else { return false }
        return true
    }

    /// Is the cell in the registry and organization of the catalog image?
    /// A link is not a source of trust: the catalog is. So a link can name a
    /// prepared image only where the catalog's own image of that target comes
    /// from. Mirrors the Linux app's `launch.cell_in_namespace`.
    public static func cell(_ cell: String, isIn image: String?) -> Bool {
        guard let image else { return false }
        let parts = image.split(separator: "/", omittingEmptySubsequences: false)
        guard parts.count >= 3, !parts[0].isEmpty, !parts[1].isEmpty else { return false }
        return cell.hasPrefix("\(parts[0])/\(parts[1])/")
    }

    /// The optional `cell` and `digest` of a build link ("" when absent).
    ///
    /// A cell names the prepared installer image to fetch instead of
    /// building. A digest pins its manifest; the staged image is refused if
    /// its manifest differs. Mirrors the Linux app's `launch.cell_and_digest`.
    public static func cellAndDigest(from url: URL) throws -> (cell: String, digest: String) {
        guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.scheme?.lowercased() == scheme
        else { throw Failure.notALink }
        let cells = (parts.queryItems ?? []).filter { $0.name == "cell" }.compactMap(\.value)
        let digests = (parts.queryItems ?? []).filter { $0.name == "digest" }.compactMap(\.value)
        guard cells.count <= 1, digests.count <= 1 else { throw Failure.invalidCell }
        let cell = cells.first ?? "", digest = digests.first ?? ""
        if !cell.isEmpty, !isCellReference(cell) { throw Failure.invalidCell }
        if !digest.isEmpty {
            guard digest.hasPrefix("sha256:"),
                  digest.count == 7 + 64,
                  digest.dropFirst(7).allSatisfy({ $0.isASCII && $0.isHexDigit })
            else { throw Failure.invalidDigest }
            guard !cell.isEmpty else { throw Failure.digestWithoutCell }
        }
        return (cell, digest)
    }
}
