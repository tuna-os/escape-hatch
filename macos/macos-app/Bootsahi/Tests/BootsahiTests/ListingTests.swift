import Foundation
import XCTest
@testable import MediaWriterCore

final class ListingTests: XCTestCase {
    private func listing(_ id: String, _ name: String, _ variant: String = "", desktop: String = "kde", family: String = "f",
                         experimental: Bool = false, recommended: Bool = false, note: String = "", color: String = "") -> Listing {
        Listing(listing: id, name: name, variant: variant, variantNote: note, desktop: desktop, desktopName: desktop.uppercased(),
                base: "Fedora", family: family, familyName: "Family \(family)", experimental: experimental,
                recommended: recommended, color: color)
    }

    func testListGroupsVersionsUnderTheirSystemAndProject() {
        let list = [
            listing("a/x-gnome", "X", "GNOME", desktop: "gnome"), listing("a/x", "X"), listing("a/new", "A new one", experimental: true),
            listing("a/server", "Server", desktop: "none"), listing("b/y-nvidia", "Y", "NVIDIA", family: "g"),
            listing("b/y-start", "Y", "Start", family: "g", note: "Start here if you are new."),
        ]
        let families = SystemList.families(list)
        XCTAssertEqual(families.map(\.id), ["f", "g"])
        // The preview comes last although its name sorts first; no server.
        XCTAssertEqual(families[0].systems.map(\.first.id), ["a/x", "a/new"])
        XCTAssertEqual(families[0].systems[0].versions.map(\.id), ["a/x", "a/x-gnome"])
        XCTAssertEqual(families[1].systems[0].first.id, "b/y-start")
        XCTAssertEqual(SystemList.versions(of: "a/x-gnome", in: list).map(\.id), ["a/x", "a/x-gnome"])
        XCTAssertEqual(SystemList.desktops(list).map(\.id), ["gnome", "kde"])
    }

    func testListFilters() {
        let list = [listing("a/x", "Bazzite"), listing("a/z", "Bluefin", desktop: "gnome")]
        XCTAssertEqual(SystemList.families(list, desktop: "gnome").flatMap(\.systems).map(\.id), ["a/z"])
        XCTAssertEqual(SystemList.families(list, search: "fedora bazz").flatMap(\.systems).map(\.id), ["a/x"])
        XCTAssertTrue(SystemList.families(list, search: "arch").isEmpty)
    }

    // MARK: The picked system's look

    func testTheWindowIsNeutralUntilASystemIsPicked() {
        var state = FlowState()
        _ = state.reduce(.listingsLoaded([listing("a/x", "X"), listing("a/y", "Y")]))
        XCTAssertNil(state.brand)
        _ = state.reduce(.selectListing("a/y"))
        XCTAssertEqual(state.brand?.id, "a/y")
        XCTAssertNil(state.source.flatMap { if case .bootables = $0 { return $0 } else { return nil } }, "nothing is checked yet")
        _ = state.reduce(.openBootables(listing: "a/y", displayName: "Y", signedBy: "a/y"))
        XCTAssertEqual(state.brand?.id, "a/y")
        _ = state.reduce(.back)
        XCTAssertEqual(state.selectedListing, "a/y", "Back from the stick shows the system's page")
        _ = state.reduce(.selectListing(nil))
        XCTAssertNil(state.brand)
        _ = state.reduce(.selectListing("a/unknown"))
        XCTAssertNil(state.brand)
    }

    func testStartOverIsNeutralAgain() {
        var state = FlowState()
        _ = state.reduce(.listingsLoaded([listing("a/x", "X")]))
        _ = state.reduce(.openBootables(listing: "a/x", displayName: "X", signedBy: "a/x"))
        _ = state.reduce(.startOver)
        XCTAssertNil(state.brand)
    }

    func testColoursAlwaysRead() throws {
        for hex in ["#2f9e8f", "#8a2be2", "#3550ec", "#2eb9df", "#ffffff", "#000000", "#ffff00"] {
            let fill = try XCTUnwrap(BrandLook.fill(hex))
            XCTAssertGreaterThanOrEqual(BrandLook.contrast(fill, BrandLook.white), 4.5, hex)
            let text = try XCTUnwrap(BrandLook.text(hex, dark: true))
            XCTAssertGreaterThanOrEqual(BrandLook.contrast(text, BrandLook.darkGround), 4.5, hex)
        }
        // A colour that reads already stays as the project chose it.
        XCTAssertEqual(BrandLook.fill("#8a2be2"), BrandLook.RGB(hex: "#8a2be2"))
        for bad in ["", "red", "#fff", "#12345g", "8a2be2"] { XCTAssertNil(BrandLook.fill(bad), bad) }
    }

    func testOnlySafeLogosLoad() throws {
        let good = "https://raw.githubusercontent.com/a/b/0123/logo.svg"
        let url = try XCTUnwrap(BrandLook.safeLogo(good))
        for bad in ["", "http://raw.githubusercontent.com/l.svg", "https://example.org/l.svg", good + "?x", good + "#x",
                    "https://u:p@raw.githubusercontent.com/l.svg", "https://raw.githubusercontent.com:8443/l.svg",
                    "https://raw.githubusercontent.com/l.gif", "file:///l.svg"] {
            XCTAssertNil(BrandLook.safeLogo(bad), bad)
        }
        XCTAssertTrue(BrandLook.looksLikeLogo(url, Data("<svg><path d='M0 0'/><use href='#a'/></svg>".utf8)))
        for bad in ["", "<html>", "<svg><script>x</script></svg>", "<svg onload='x'>", "<svg><image href='https://e.org/x'/></svg>",
                    "<!ENTITY x><svg/>", "<svg><foreignObject/></svg>"] {
            XCTAssertFalse(BrandLook.looksLikeLogo(url, Data(bad.utf8)), bad)
        }
        let png = try XCTUnwrap(BrandLook.safeLogo("https://raw.githubusercontent.com/a/b/0/l.png"))
        XCTAssertFalse(BrandLook.looksLikeLogo(png, Data("<svg/>".utf8)))
    }

    // MARK: The kind of computer the stick is for

    func testArchitecturesAreDecodedAndDefaultToAMD64() throws {
        func decode(_ extra: String) throws -> Listing {
            let json = """
            {"listing":"a/x","name":"X","variant":"","displayName":"X","summary":"","variantNote":"","desktop":"kde","desktopName":"KDE","base":"Fedora","family":"f","familyName":"F","familySummary":"","experimental":false,"recommended":false,"logo":"","logoDark":"","color":""\(extra)}
            """
            return try JSONDecoder().decode(Listing.self, from: Data(json.utf8))
        }
        XCTAssertEqual(try decode("").platforms, ["linux/amd64"])
        XCTAssertEqual(try decode(#","architectures":["arm64"]"#).platforms, ["linux/arm64"])
        XCTAssertEqual(try decode(#","architectures":["amd64","arm64"]"#).platforms, ["linux/amd64", "linux/arm64"])
    }

    func testTheChoiceStaysWithAVersionThatHasThatBuild() {
        let both = Listing(listing: "a/x", name: "X", architectures: ["amd64", "arm64"])
        let other = Listing(listing: "a/x-gnome", name: "X", variant: "GNOME", architectures: ["amd64", "arm64"])
        let pc = Listing(listing: "a/x-kde", name: "X", variant: "KDE", architectures: ["amd64"])
        let arm = Listing(listing: "a/x-arm", name: "X", variant: "ARM", architectures: ["arm64"])
        var state = FlowState()
        _ = state.reduce(.listingsLoaded([both, other, pc, arm]))
        _ = state.reduce(.selectListing(both.id))
        XCTAssertEqual(state.platform(for: both), "linux/amd64")
        XCTAssertEqual(state.platform(for: arm), "linux/arm64")

        _ = state.reduce(.selectListingPlatform("linux/arm64"))
        _ = state.reduce(.selectListing(other.id))
        XCTAssertEqual(state.platform(for: other), "linux/arm64", "kept")
        _ = state.reduce(.selectListing(pc.id))
        XCTAssertEqual(state.platform(for: pc), "linux/amd64", "it has no ARM build")
        _ = state.reduce(.selectListingPlatform("linux/arm64"))
        XCTAssertEqual(state.platform(for: pc), "linux/amd64", "a build it does not have is not taken")
        _ = state.reduce(.selectListing(both.id))
        XCTAssertEqual(state.platform(for: both), "linux/amd64", "the choice was reset")
    }

    func testListingsEventIsDecoded() throws {
        let line = """
        {"event":"listings","listings":[{"listing":"a/x","name":"X","variant":"","displayName":"X","summary":"s","variantNote":"","desktop":"kde","desktopName":"KDE Plasma","base":"Fedora","family":"f","familyName":"F","familySummary":"","experimental":false,"recommended":true,"logo":"","logoDark":"","color":"#112233"}]}
        """
        guard case .listings(let list) = try HelperEvent.parse(line: line) else { return XCTFail("not listings") }
        XCTAssertEqual(list.first?.displayName, "X")
        XCTAssertEqual(list.first?.color, "#112233")
    }
}
