// SPDX-License-Identifier: Apache-2.0
// Copyright TunaOS contributors.
//
// Copied from tuna-os/iso-builder desktop/macos/Sources/MediaWriterCore/HelperEvents.swift
// (b7774cf) under the Apache License, Version 2.0 (see LICENSE-APACHE-2.0 at
// the root of this Swift package). Modified in Bootsahi: DoneEvent carries the `medium` manifest digest.
// Distributed as part of Bootsahi (Escape Hatch for macOS, GPL-3.0).

import Foundation

/// Protocol version this app speaks (helper/PROTOCOL.md). `version` must
/// report the same number or the app refuses to continue.
public let supportedHelperProtocol = 1

// MARK: - Event payloads

public struct ProgressEvent: Codable, Equatable, Sendable {
    public var phase: String
    public var current: Int64?
    public var total: Int64?
    public var unit: String?
    public var message: String?

    public init(phase: String, current: Int64? = nil, total: Int64? = nil, unit: String? = nil, message: String? = nil) {
        self.phase = phase
        self.current = current
        self.total = total
        self.unit = unit
        self.message = message
    }

    public var knownPhase: HelperPhase? { HelperPhase(rawValue: phase) }
}

public enum HelperPhase: String, Codable, CaseIterable, Sendable {
    case download, unpack, overlay, erofs, esp, iso, write, verify
}

public struct LogEvent: Codable, Equatable, Sendable {
    public var level: String?
    public var message: String
}

public struct ErrorEvent: Codable, Equatable, Sendable {
    public var kind: String
    public var message: String

    public init(kind: String, message: String) {
        self.kind = kind
        self.message = message
    }

    public var knownKind: ErrorKind? { ErrorKind(rawValue: kind) }
}

public enum ErrorKind: String, Codable, Sendable {
    case network, storage, permission
    case deviceChanged = "device-changed"
    case verifyMismatch = "verify-mismatch"
    case engine, cancelled, usage
    case imageMismatch = "image-mismatch"
    case signature
}

public struct VersionEvent: Codable, Equatable, Sendable {
    public var helper: String
    public var engine: String?
    public var protocolVersion: Int

    enum CodingKeys: String, CodingKey {
        case helper, engine
        case protocolVersion = "protocol"
    }
}

public struct Catalog: Codable, Equatable, Sendable {
    public var snapshotDigest: String?
    public var defaultTarget: String?
    public var desktops: [Desktop]
    public var bases: [Base]
    public var targets: [Target]
    /// When the test results of this catalog were read (ISO 8601).
    public var generatedAt: String?
    /// Targets that failed their test. Never offered.
    public var withheld: [Withheld]?

    public struct Withheld: Codable, Equatable, Hashable, Sendable {
        public var id: String
        /// The helper's sentence with the reason.
        public var note: String
    }

    public struct Desktop: Codable, Equatable, Hashable, Identifiable, Sendable {
        public var id: String
        public var label: String
        public var description: String?
    }

    public struct Base: Codable, Equatable, Hashable, Identifiable, Sendable {
        public var id: String
        public var label: String
    }

    public struct Target: Codable, Equatable, Hashable, Identifiable, Sendable {
        public var id: String
        public var base: String
        public var desktop: String
        public var platform: String
        public var edition: String?
        public var hardware: String?
        public var image: String?
        public var compressedSize: Int64?
        public var browserQualified: Bool?
        /// A pinned prepared installer image for this target, when the
        /// catalog carries one. The app fetches it with `medium` instead
        /// of building an ISO for the target. Absent when there is no pin.
        public var installer: InstallerPin?
        /// "passed" or "untested"; absent when the catalog says nothing
        /// about tests. A value this app does not know is not a pass.
        public var tested: String?
        /// The helper's sentence on what was tested, or why nothing was.
        public var testNote: String?
        /// What sets it apart from the standard image ("NVIDIA").
        public var variant: String?

        public var isUntested: Bool { tested != nil && tested != "passed" }

        public var isStandardGeneric: Bool {
            (edition ?? "standard") == "standard" && (hardware ?? "generic") == "generic"
        }
    }

    /// A pinned prepared installer image: the exact image CI qualified, by
    /// digest (the helper's catalog event carries the same six fields). The
    /// helper validates the pin; the app never guesses one.
    public struct InstallerPin: Codable, Equatable, Hashable, Sendable {
        public var ref: String
        public var manifestDigest: String
        public var sha256: String
        public var sizeBytes: Int64
        public var receiptDigest: String
        public var cosignIdentity: String
    }
}

public struct Drive: Codable, Equatable, Hashable, Identifiable, Sendable {
    public var id: String
    public var path: String
    public var name: String
    public var sizeBytes: Int64
    public var bus: String?
    public var removable: Bool?
    public var mounted: [String]?
    public var systemDisk: Bool?

    public init(id: String, path: String, name: String, sizeBytes: Int64, bus: String? = nil,
                removable: Bool? = nil, mounted: [String]? = nil, systemDisk: Bool? = nil) {
        self.id = id
        self.path = path
        self.name = name
        self.sizeBytes = sizeBytes
        self.bus = bus
        self.removable = removable
        self.mounted = mounted
        self.systemDisk = systemDisk
    }
}

/// `done` is shared by `build` (path/bytes/sha256), `medium`
/// (path/bytes/sha256/manifest/verified) and `write` (device/bytes/verified).
public struct DoneEvent: Codable, Equatable, Sendable {
    public var path: String?
    public var device: String?
    public var bytes: Int64?
    public var sha256: String?
    public var verified: Bool?
    /// `medium` only: the staged cell's manifest digest (`sha256:…`), checked
    /// against the link's `digest`.
    public var manifest: String?
}

/// A Bootables listing the helper read from its signed catalog
/// (`check-image --bootables`, `build --bootables`; helper/PROTOCOL.md item 8).
public struct BootablesEvent: Codable, Equatable, Sendable {
    public var listing: String
    public var displayName: String
    public var image: String
    public var digest: String?
    /// The helper puts an installer on the stick. A helper without the field
    /// adds none.
    public var installer: Bool?

    public init(listing: String, displayName: String, image: String, digest: String? = nil, installer: Bool? = nil) {
        self.listing = listing
        self.displayName = displayName
        self.image = image
        self.digest = digest
        self.installer = installer
    }
}

/// A system of the signed Bootables catalog that is not a bootc image: its
/// project's own installer goes on the stick (`system`, `systems`;
/// helper/PROTOCOL.md item 9). `from` is who serves that installer; `bytes`
/// is about its size, 0 when unknown.
public struct OtherSystem: Codable, Equatable, Identifiable, Sendable {
    public var id: String
    public var name: String
    public var note: String
    public var from: String
    public var file: String
    public var bytes: Int64
    /// The project's own logo links, or "".
    public var logo: String
    public var logoDark: String

    /// Its name and logo, as a list draws them.
    public var look: Listing { Listing(listing: id, name: name, logo: logo, logoDark: logoDark) }

    public init(id: String, name: String, note: String = "", from: String, file: String, bytes: Int64 = 0,
                logo: String = "", logoDark: String = "") {
        self.id = id
        self.name = name
        self.note = note
        self.from = from
        self.file = file
        self.bytes = bytes
        self.logo = logo
        self.logoDark = logoDark
    }
}

/// Who signed a custom image (`check-image`, `build --image|--bootables`).
public struct SignatureEvent: Codable, Equatable, Sendable {
    public var image: String
    public var signedBy: String
    /// "keyless" or "key".
    public var method: String?
    public var platformDigest: String?
    /// For a typed image: the helper puts an installer on the stick.
    public var installer: Bool?

    public init(image: String, signedBy: String, method: String? = nil, platformDigest: String? = nil,
                installer: Bool? = nil) {
        self.image = image
        self.signedBy = signedBy
        self.method = method
        self.platformDigest = platformDigest
        self.installer = installer
    }
}

// MARK: - Event envelope

public enum HelperEvent: Equatable, Sendable {
    case progress(ProgressEvent)
    case log(LogEvent)
    case error(ErrorEvent)
    case version(VersionEvent)
    case catalog(Catalog)
    case drives([Drive])
    case done(DoneEvent)
    case bootables(BootablesEvent)
    case signature(SignatureEvent)
    case system(OtherSystem)
    case systems([OtherSystem])
    case listings([Listing])
    case moves([MoveListing])
    /// An event name this app does not know. Ignored, so newer helpers can add
    /// events without breaking older apps.
    case unknown(String)
}

public enum HelperEventParseError: Error, Equatable {
    case notJSON(String)
    case missingEvent(String)
    case badPayload(event: String, line: String)
}

extension HelperEvent {
    private struct Envelope: Decodable { var event: String }
    private struct DrivesPayload: Decodable { var drives: [Drive] }
    private struct SystemsPayload: Decodable { var systems: [OtherSystem] }
    private struct ListingsPayload: Decodable { var listings: [Listing] }
    private struct MovesPayload: Decodable { var moves: [MoveListing] }

    /// Parses one JSON Lines record (without its trailing newline).
    public static func parse(line: String) throws -> HelperEvent {
        let data = Data(line.utf8)
        let decoder = JSONDecoder()
        let envelope: Envelope
        do {
            envelope = try decoder.decode(Envelope.self, from: data)
        } catch {
            if (try? JSONSerialization.jsonObject(with: data)) is [String: Any] {
                throw HelperEventParseError.missingEvent(line)
            }
            throw HelperEventParseError.notJSON(line)
        }
        do {
            switch envelope.event {
            case "progress": return .progress(try decoder.decode(ProgressEvent.self, from: data))
            case "log": return .log(try decoder.decode(LogEvent.self, from: data))
            case "error": return .error(try decoder.decode(ErrorEvent.self, from: data))
            case "version": return .version(try decoder.decode(VersionEvent.self, from: data))
            case "catalog": return .catalog(try decoder.decode(Catalog.self, from: data))
            case "drives": return .drives(try decoder.decode(DrivesPayload.self, from: data).drives)
            case "done": return .done(try decoder.decode(DoneEvent.self, from: data))
            case "bootables": return .bootables(try decoder.decode(BootablesEvent.self, from: data))
            case "signature": return .signature(try decoder.decode(SignatureEvent.self, from: data))
            case "system": return .system(try decoder.decode(OtherSystem.self, from: data))
            case "systems": return .systems(try decoder.decode(SystemsPayload.self, from: data).systems)
            case "listings": return .listings(try decoder.decode(ListingsPayload.self, from: data).listings)
            case "moves": return .moves(try decoder.decode(MovesPayload.self, from: data).moves)
            default: return .unknown(envelope.event)
            }
        } catch {
            throw HelperEventParseError.badPayload(event: envelope.event, line: line)
        }
    }
}
