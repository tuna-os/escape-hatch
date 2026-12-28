// SPDX-License-Identifier: Apache-2.0
// Copyright TunaOS contributors.
//
// Copied from tuna-os/iso-builder desktop/macos/Tests/MediaWriterCoreTests/LaunchLinkTests.swift
// (b7774cf) under the Apache License, Version 2.0 (see LICENSE-APACHE-2.0 at
// the root of this Swift package). Modified in Bootsahi: cell and digest links.
// Distributed as part of Bootsahi (Escape Hatch for macOS, GPL-3.0).

import Foundation
@testable import MediaWriterCore
import XCTest

final class LaunchLinkTests: XCTestCase {
    private func url(_ string: String) -> URL { URL(string: string)! }

    func testValidTargetIDs() throws {
        for id in ["yellowfin:gnome:linux/amd64", "albacore:gnome-hwe:linux/amd64/v2", "flounder-sid:xfce:linux/arm64"] {
            XCTAssertEqual(try LaunchLink.targetID(id), id)
        }
    }

    func testInvalidTargetIDs() {
        for id in ["", "yellowfin", "yellowfin:gnome", "yellowfin:gnome:linux", "Yellowfin:gnome:linux/amd64",
                   "yellowfin:gnome:linux/amd64 ", "yellowfin:gnome:linux/amd64\n", "--fake-helper",
                   "../../etc:passwd:linux/amd64", "a:b:c/d:e"] {
            XCTAssertThrowsError(try LaunchLink.targetID(id), id) {
                XCTAssertEqual($0 as? LaunchLink.Failure, .invalidTargetID, id)
            }
        }
    }

    func testURLEncodedLink() throws {
        XCTAssertEqual(
            try LaunchLink.targetID(from: url("tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64")),
            "yellowfin:gnome:linux/amd64")
        XCTAssertEqual(
            try LaunchLink.targetID(from: url("tunaos-media-writer://build?target=albacore%3Agnome-hwe%3Alinux%2Famd64%2Fv2")),
            "albacore:gnome-hwe:linux/amd64/v2")
    }

    func testUnencodedTrailingSlashAndCase() throws {
        for link in ["tunaos-media-writer://build?target=yellowfin:gnome:linux/amd64",
                     "tunaos-media-writer://build/?target=yellowfin%3Agnome%3Alinux%2Famd64",
                     "TUNAOS-MEDIA-WRITER://BUILD?target=yellowfin%3Agnome%3Alinux%2Famd64"] {
            XCTAssertEqual(try LaunchLink.targetID(from: url(link)), "yellowfin:gnome:linux/amd64", link)
        }
    }

    func testRefusedLinks() {
        let cases: [(String, LaunchLink.Failure)] = [
            ("https://iso.tunaos.org/?target=yellowfin%3Agnome%3Alinux%2Famd64", .notALink),
            ("file:///Users/u/build-request.json", .notALink),
            ("tunaos-media-writer://write?target=yellowfin%3Agnome%3Alinux%2Famd64", .unknownAction),
            ("tunaos-media-writer://build/extra?target=yellowfin%3Agnome%3Alinux%2Famd64", .unknownAction),
            ("tunaos-media-writer://build", .missingTarget),
            ("tunaos-media-writer://build?target=", .missingTarget),
            ("tunaos-media-writer://build?target=a%3Ab%3Alinux%2Famd64&target=c%3Ad%3Alinux%2Famd64", .missingTarget),
            ("tunaos-media-writer://build?target=not-a-target", .invalidTargetID),
            ("tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64%0A", .invalidTargetID),
        ]
        for (link, expected) in cases {
            XCTAssertThrowsError(try LaunchLink.targetID(from: url(link)), link) {
                XCTAssertEqual($0 as? LaunchLink.Failure, expected, link)
            }
        }
    }

    // MARK: Cell links (…&cell=REF&digest=sha256:…)

    private let digest = "sha256:" + String(repeating: "0123456789abcdef", count: 4)

    func testCellAndDigestAreParsed() throws {
        let link = try LaunchLink.parse(url(
            "tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64"
                + "&cell=ghcr.io%2Ftuna-os%2Finstaller-medium%3Abonito-gnome&digest=\(digest)"))
        XCTAssertEqual(link, LaunchLink.Link(
            target: "bonito:gnome:linux/amd64", cell: "ghcr.io/tuna-os/installer-medium:bonito-gnome", digest: digest))
    }

    func testCellWithoutDigestAndPlainLink() throws {
        XCTAssertEqual(
            try LaunchLink.parse(url("tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64&cell=ghcr.io%2Fx%3Ay")),
            LaunchLink.Link(target: "bonito:gnome:linux/amd64", cell: "ghcr.io/x:y"))
        XCTAssertEqual(
            try LaunchLink.parse(url("tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64")),
            LaunchLink.Link(target: "bonito:gnome:linux/amd64"))
    }

    /// PROTOCOL.md's three extra refusals for cell links, plus a cell that is
    /// not a single reference. A refused link selects nothing.
    func testRefusedCellLinks() {
        let base = "tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64"
        let ref = "ghcr.io%2Ftuna-os%2Fx%3Ay"
        let cases: [(String, LaunchLink.Failure)] = [
            (base + "&cell=\(ref)&cell=\(ref)", .invalidCell),
            (base + "&cell=\(ref)&digest=\(digest)&digest=\(digest)", .invalidCell),
            (base + "&digest=\(digest)", .digestWithoutCell),
            (base + "&cell=\(ref)&digest=sha256:abc", .invalidDigest),
            (base + "&cell=\(ref)&digest=md5:" + String(repeating: "0", count: 64), .invalidDigest),
            (base + "&cell=\(ref)&digest=sha256:" + String(repeating: "g", count: 64), .invalidDigest),
            (base + "&cell=a%20b", .invalidCell),
            (base + "&cell=a%3Fb", .invalidCell),
            (base + "&cell=%2Ftmp%2Flayout", .invalidCell),
            (base + "&cell=--resume", .invalidCell),
            (base + "&cell=a", .invalidCell),
            ("tunaos-media-writer://build?cell=a", .missingTarget),
        ]
        for (link, expected) in cases {
            XCTAssertThrowsError(try LaunchLink.parse(url(link)), link) {
                XCTAssertEqual($0 as? LaunchLink.Failure, expected, link)
            }
        }
    }

    // MARK: Migrate links (tunaos-media-writer://migrate?image=…)

    func testValidMigrateImages() throws {
        for image in ["ohio", "bazzite", "yellowfin-gnome", "ghcr.io/tuna-os/ohio:stable",
                      "ghcr.io:443/tuna-os/ohio:stable"] {
            XCTAssertEqual(try LaunchLink.migrateImage(image), image, image)
        }
    }

    func testMigrateImagesNeverPinADigest() {
        let pinned = "ghcr.io/tuna-os/ohio@sha256:" + String(repeating: "0", count: 64)
        XCTAssertThrowsError(try LaunchLink.migrateImage(pinned)) {
            XCTAssertEqual($0 as? LaunchLink.Failure, .migrateDigest)
        }
    }

    func testInvalidMigrateImages() {
        for image in ["", "Ohio", "ohio gnome", "/home/u/ohio.iso", "https://iso.tunaos.org/ohio.iso",
                      "ghcr.io/tuna-os/ohio", "ghcr.io/tuna-os/../other:stable",
                      "user:pass@ghcr.io/tuna-os/ohio:stable", String(repeating: "x", count: 1025)] {
            XCTAssertThrowsError(try LaunchLink.migrateImage(image), image) {
                XCTAssertEqual($0 as? LaunchLink.Failure, .invalidImage, image)
            }
        }
    }

    func testMigrateLinksAreParsed() throws {
        let cases: [(String, LaunchLink.MigrateLink)] = [
            ("tunaos-media-writer://migrate?image=ohio",
             LaunchLink.MigrateLink(image: "ohio")),
            ("tunaos-media-writer://migrate?image=ghcr.io%2Ftuna-os%2Fohio%3Astable",
             LaunchLink.MigrateLink(image: "ghcr.io/tuna-os/ohio:stable")),
            ("tunaos-media-writer://migrate?image=bazzite&switch=replace",
             LaunchLink.MigrateLink(image: "bazzite", switchMode: "replace")),
            ("tunaos-media-writer://migrate?image=ohio&switch=try",
             LaunchLink.MigrateLink(image: "ohio", switchMode: "try")),
            ("tunaos-media-writer://migrate/?image=ohio",
             LaunchLink.MigrateLink(image: "ohio")),
            ("TUNAOS-MEDIA-WRITER://MIGRATE?image=ohio",
             LaunchLink.MigrateLink(image: "ohio")),
        ]
        for (link, expected) in cases {
            XCTAssertEqual(try LaunchLink.migrate(from: url(link)), expected, link)
        }
    }

    func testRefusedMigrateLinks() {
        let cases: [(String, LaunchLink.Failure)] = [
            ("https://iso.tunaos.org/?image=ohio", .notALink),
            ("file:///home/u/ohio.iso", .notALink),
            ("tunaos-media-writer://build?image=ohio", .unknownAction),
            ("tunaos-media-writer://write?image=ohio", .unknownAction),
            ("tunaos-media-writer://migrate/extra?image=ohio", .unknownAction),
            ("tunaos-media-writer://migrate", .missingImage),
            ("tunaos-media-writer://migrate?image=", .missingImage),
            ("tunaos-media-writer://migrate?image=ohio&image=bazzite", .missingImage),
            ("tunaos-media-writer://migrate?image=Ohio", .invalidImage),
            ("tunaos-media-writer://migrate?image=ohio&digest=\(digest)", .migrateDigest),
            ("tunaos-media-writer://migrate?image=ghcr.io%2Ftuna-os%2Fohio%3Astable&digest=\(digest)", .migrateDigest),
            ("tunaos-media-writer://migrate?image=ghcr.io%2Ftuna-os%2Fohio%3Aanything&digest=\(digest)", .migrateDigest),
            ("tunaos-media-writer://migrate?image=ghcr.io%2Ftuna-os%2Fohio%40\(digest)", .migrateDigest),
            ("tunaos-media-writer://migrate?image=ohio&digest=sha256:xyz", .migrateDigest),
            ("tunaos-media-writer://migrate?image=ohio&digest=\(digest)&digest=\(digest)", .migrateDigest),
            ("tunaos-media-writer://migrate?image=ohio&switch=replace&switch=keep", .invalidSwitch),
            ("tunaos-media-writer://migrate?image=ohio&switch=whole", .invalidSwitch),
            ("tunaos-media-writer://migrate?image=/home/u/ohio.iso", .invalidImage),
            ("tunaos-media-writer://migrate?image=https%3A%2F%2Fiso.tunaos.org%2Fohio.iso", .invalidImage),
        ]
        for (link, expected) in cases {
            XCTAssertThrowsError(try LaunchLink.migrate(from: url(link)), link) {
                XCTAssertEqual($0 as? LaunchLink.Failure, expected, link)
            }
        }
    }

    func testActionFromURL() {
        XCTAssertEqual(LaunchLink.action(from: url("tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64")), "build")
        XCTAssertEqual(LaunchLink.action(from: url("tunaos-media-writer://migrate?image=ohio")), "migrate")
        XCTAssertEqual(LaunchLink.action(from: url("TUNAOS-MEDIA-WRITER://MIGRATE?image=ohio")), "migrate")
        XCTAssertNil(LaunchLink.action(from: url("https://iso.tunaos.org/?image=ohio")))
        XCTAssertNil(LaunchLink.action(from: url("tunaos-media-writer://write?image=ohio")))
        XCTAssertNil(LaunchLink.action(from: url("tunaos-media-writer://migrate/extra?image=ohio")))
    }

    // MARK: Migrate resolution (which offered entry a link names)

    private var offers: [(id: String, imgref: String)] {
        [("bluefin", "ghcr.io/ublue-os/bluefin:stable"),
         ("dakota", "ghcr.io/projectbluefin/dakota:stable")]
    }

    func testMigrateLinkResolvesByEntryIDAndByImageRef() {
        let byID = LaunchLink.MigrateLink(image: "dakota").resolve(in: offers)
        XCTAssertEqual(byID?.imgref, "ghcr.io/projectbluefin/dakota:stable")
        XCTAssertEqual(byID?.effectiveRef, "ghcr.io/projectbluefin/dakota:stable")
        let byRef = LaunchLink.MigrateLink(image: "ghcr.io/projectbluefin/dakota:stable").resolve(in: offers)
        XCTAssertEqual(byRef?.imgref, "ghcr.io/projectbluefin/dakota:stable")
        XCTAssertEqual(byRef?.effectiveRef, "ghcr.io/projectbluefin/dakota:stable")
    }

    func testMigrateLinkNeverTakesADigest() {
        // The install follows the catalog's tag, so the Mac keeps its updates.
        XCTAssertNil(LaunchLink.MigrateLink(image: "ghcr.io/projectbluefin/dakota@\(digest)").resolve(in: offers))
    }

    func testMigrateLinkRefusesWhatNoOfferNames() {
        for image in ["ohio", "ghcr.io/tuna-os/ohio:stable", "ghcr.io/evil/dakota:stable",
                      "ghcr.io/projectbluefin/other:stable", "ghcr.io/projectbluefin/dakota:other"] {
            XCTAssertNil(LaunchLink.MigrateLink(image: image).resolve(in: offers), image)
        }
    }

    // MARK: The shared case table (helper/testdata/launch-links.json)

    /// The contract for the link grammar; the Linux and Windows suites run
    /// the same cases. A case with `platforms` that omits "macos" is not
    /// this app's.
    private func table() throws -> [String: Any] {
        var file = URL(fileURLWithPath: #filePath)
        for _ in 0..<6 { file.deleteLastPathComponent() } // up to the repository root
        let data = try Data(contentsOf: file.appendingPathComponent("helper/testdata/launch-links.json"))
        return try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    private func mine(_ table: [String: Any], _ key: String) throws -> [[String: Any]] {
        let cases = try XCTUnwrap(table[key] as? [[String: Any]])
        return cases.filter { ($0["platforms"] as? [String])?.contains("macos") ?? true }
    }

    func testSharedBuildLinkCases() throws {
        let cases = try mine(try table(), "build")
        XCTAssertFalse(cases.isEmpty)
        for entry in cases {
            let link = try XCTUnwrap(entry["link"] as? String)
            let parsed = URL(string: link).flatMap { try? LaunchLink.parse($0) }
            if entry["outcome"] as? String == "refuse" {
                XCTAssertNil(parsed, link)
                continue
            }
            if let system = entry["system"] as? String {
                XCTAssertEqual(parsed, LaunchLink.Link(system: system), link)
                continue
            }
            let listing = entry["bootables"] as? String ?? ""
            XCTAssertEqual(parsed, listing.isEmpty
                ? LaunchLink.Link(
                    target: entry["target"] as? String ?? "",
                    cell: entry["cell"] as? String ?? "",
                    digest: entry["digest"] as? String ?? "")
                : LaunchLink.Link(bootables: listing), link)
        }
    }

    func testSharedMigrateLinkCases() throws {
        let cases = try mine(try table(), "migrate")
        XCTAssertFalse(cases.isEmpty)
        for entry in cases {
            let link = try XCTUnwrap(entry["link"] as? String)
            let url = URL(string: link)
            let parsed = url.flatMap { LaunchLink.action(from: $0) == LaunchLink.migrateAction ? try? LaunchLink.migrate(from: $0) : nil }
            if entry["outcome"] as? String == "refuse" {
                XCTAssertNil(parsed, link)
                continue
            }
            XCTAssertEqual(parsed, LaunchLink.MigrateLink(
                image: entry["image"] as? String ?? "",
                switchMode: entry["switch"] as? String ?? ""), link)
        }
    }

    /// `action(from:)` and `migrate(from:)` each check the action. The table
    /// goes through both, so it does not notice when only one of them does.
    func testEachMigrateEntryPointChecksTheSpelledAction() {
        for action in ["user@migrate", "@migrate", "migrate:80", "migrate:", "m%69grate"] {
            let link = url("tunaos-media-writer://\(action)?image=ohio")
            XCTAssertNil(LaunchLink.action(from: link), action)
            XCTAssertThrowsError(try LaunchLink.migrate(from: link), action) {
                XCTAssertEqual($0 as? LaunchLink.Failure, .unknownAction, action)
            }
        }
    }

    func testSharedNamespaceCases() throws {
        let cases = try XCTUnwrap(try table()["namespace"] as? [[String: Any]])
        XCTAssertFalse(cases.isEmpty)
        for entry in cases {
            let cell = try XCTUnwrap(entry["cell"] as? String)
            let image = try XCTUnwrap(entry["image"] as? String)
            XCTAssertEqual(LaunchLink.cell(cell, isIn: image), entry["inside"] as? Bool, cell)
        }
    }

    // MARK: Bootables links (…build?bootables=OWNER%2FID)

    func testBootablesLinkIsParsed() throws {
        XCTAssertEqual(
            try LaunchLink.parse(url("tunaos-media-writer://build?bootables=ublue-os%2Fbazzite")),
            LaunchLink.Link(bootables: "ublue-os/bazzite"))
        XCTAssertEqual(
            try LaunchLink.parse(url("tunaos-media-writer://build?bootables=Some-Owner%2Fos-2")),
            LaunchLink.Link(bootables: "Some-Owner/os-2"))
        XCTAssertEqual(
            try LaunchLink.parse(url("tunaos-media-writer://build?bootables=a1%2Fb-c")).target, "")
    }

    func testRefusedBootablesLinks() {
        let cases: [(String, LaunchLink.Failure)] = [
            ("tunaos-media-writer://build?bootables=", .invalidBootables),
            ("tunaos-media-writer://build?bootables=bazzite", .invalidBootables),
            ("tunaos-media-writer://build?bootables=ublue-os%2Fbazzite%2Fx", .invalidBootables),
            ("tunaos-media-writer://build?bootables=ub--lue%2Fbazzite", .invalidBootables),
            ("tunaos-media-writer://build?bootables=ublue-os%2FBazzite", .invalidBootables),
            ("tunaos-media-writer://build?bootables=ublue-os%2F.bazzite", .invalidBootables),
            ("tunaos-media-writer://build?bootables=ublue-os%2Fbazzite%0A", .invalidBootables),
            ("tunaos-media-writer://build?bootables=%2Fbazzite", .invalidBootables),
            ("tunaos-media-writer://build?bootables=a%2Fb&bootables=c%2Fd", .invalidBootables),
            ("tunaos-media-writer://build?bootables=a%2Fb&target=x%3Ay%3Alinux%2Famd64", .bootablesWithOther),
            ("tunaos-media-writer://build?bootables=a%2Fb&cell=ghcr.io%2Fx%3Ay", .bootablesWithOther),
            ("tunaos-media-writer://build?bootables=a%2Fb&digest=sha256:" + String(repeating: "0", count: 64),
             .bootablesWithOther),
        ]
        for (link, expected) in cases {
            XCTAssertThrowsError(try LaunchLink.parse(url(link)), link) {
                XCTAssertEqual($0 as? LaunchLink.Failure, expected, link)
            }
        }
    }
}
