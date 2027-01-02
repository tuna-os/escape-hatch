import XCTest
@testable import Bootsahi
import MediaWriterCore

/// The Bootables names, logos, colour and Preview mark of the Move list
/// (helper/PROTOCOL.md `moves`). Display only: the bundled catalog decides
/// what is offered and installed.
final class MoveListingTests: XCTestCase {
    private let logo = "https://raw.githubusercontent.com/example/logos/main/logo.svg"
    private let dark = "https://raw.githubusercontent.com/example/logos/main/dark.png"

    private func entry(_ id: String, imgref: String, name: String, listing: String?) -> CatalogEntry {
        CatalogEntry(variant: name.lowercased(), desktop: "gnome", stream: "stable", imgref: imgref,
                     description: "fixture",
                     cosignIdentity: "https://github.com/tuna-os/tunaOS/.github/workflows/reusable-build-image.yml@refs/heads/main",
                     cosignIssuer: "https://token.actions.githubusercontent.com", verified: true,
                     catalogId: id, name: name, desktopName: "GNOME", base: "Fedora", listing: listing)
    }

    private var bluefin: CatalogEntry {
        entry("bluefin", imgref: "ghcr.io/projectbluefin/bluefin:stable", name: "Bluefin Classic", listing: "ublue-os/bluefin")
    }

    private var tuna: CatalogEntry {
        entry("bonito-gnome", imgref: "ghcr.io/tuna-os/bonito:gnome-asahi", name: "Bonito", listing: "tuna-os/bonito-gnome")
    }

    private func move(_ entry: CatalogEntry, id: String? = nil, listing: String? = nil, imageRef: String? = nil,
                      displayName: String = "Listed Name", logo: String = "", logoDark: String = "",
                      color: String = "", preview: Bool = false) -> MoveListing {
        MoveListing(id: id ?? entry.catalogId ?? "", listing: listing ?? entry.listing ?? "",
                    macImageRef: imageRef ?? entry.imgref,
                    listed: .init(displayName: displayName, logo: logo, logoDark: logoDark, color: color, preview: preview))
    }

    @MainActor
    private func flow(_ entries: [CatalogEntry], step: InstallFlowViewModel.Step = .catalog,
                      selected: CatalogEntry? = nil, policy: ManagedPolicy = ManagedPolicy()) -> InstallFlowViewModel {
        InstallFlowViewModel.fixture(step: step, catalog: Catalog(generatedAt: "test", entries: entries),
                                     selectedEntry: selected, policy: policy)
    }

    // MARK: Parsing

    func testParsesTheMovesEvent() throws {
        let line = ##"{"event":"moves","moves":[{"id":"bluefin","listing":"ublue-os/bluefin","noListing":"","name":"Bluefin Classic","platforms":{"macos-arm64":{"imageRef":"ghcr.io/x/y:z","verified":false},"linux":{"imageRef":"other"}},"listed":{"displayName":"Bluefin","logo":"https://raw.githubusercontent.com/a.svg","logoDark":"","color":"#3550ec","signer":"ublue-os/bluefin","architectures":["amd64"],"preview":true}},{"id":"other","listing":"","platforms":{"linux":{"imageRef":"l"}},"listed":null}]}"##
        guard case .moves(let moves) = try HelperEvent.parse(line: line) else { return XCTFail("not a moves event") }
        XCTAssertEqual(moves, [
            MoveListing(id: "bluefin", listing: "ublue-os/bluefin", macImageRef: "ghcr.io/x/y:z",
                        linuxImageRef: "other",
                        listed: .init(displayName: "Bluefin", logo: "https://raw.githubusercontent.com/a.svg",
                                      logoDark: "", color: "#3550ec", preview: true, architectures: ["amd64"])),
            MoveListing(id: "other", listing: "", macImageRef: nil, linuxImageRef: "l", listed: nil),
        ])
    }

    func testMalformedMovesEventsAreRefused() {
        for line in [#"{"event":"moves"}"#, #"{"event":"moves","moves":{}}"#,
                     #"{"event":"moves","moves":[{"id":"a","listing":"b/c","platforms":{},"listed":"yes"}]}"#,
                     #"{"event":"moves","moves":[{"id":"a","listing":"b/c","platforms":{},"listed":{"displayName":1}}]}"#] {
            XCTAssertThrowsError(try HelperEvent.parse(line: line), line)
        }
    }

    // MARK: Match and fields

    @MainActor
    func testAMatchGivesTheListedNameLookAndPreview() async {
        let flow = flow([bluefin, tuna])
        flow.show(moves: [
            move(bluefin, displayName: "Bluefin", logo: logo, logoDark: dark, color: "#3550ec", preview: true),
            move(tuna, displayName: "Bonito GNOME", color: "#112233"),
        ])
        XCTAssertEqual(flow.title(for: bluefin), "Bluefin")
        XCTAssertTrue(flow.isPreview(bluefin))
        let look = flow.listing(for: bluefin, in: [])
        XCTAssertEqual(look?.logo, logo)
        XCTAssertEqual(look?.logoDark, dark)
        XCTAssertEqual(look?.color, "#3550ec")
        XCTAssertEqual(look?.name, "Bluefin")
        // A TunaOS system keeps the display rule's title.
        XCTAssertEqual(flow.title(for: tuna), tuna.title)
        XCTAssertFalse(flow.isPreview(tuna))
        XCTAssertEqual(flow.listing(for: tuna, in: [])?.color, "#112233")
    }

    @MainActor
    func testAnItemThatDoesNotMatchAllThreeChangesNothing() async {
        let cases = [
            move(bluefin, id: "aurora", logo: logo, preview: true),
            move(bluefin, listing: "ublue-os/aurora", logo: logo, preview: true),
            move(bluefin, imageRef: "ghcr.io/projectbluefin/bluefin:beta", logo: logo, preview: true),
            MoveListing(id: "bluefin", listing: "ublue-os/bluefin", macImageRef: nil,
                        listed: .init(displayName: "No Mac", logo: logo, logoDark: "", color: "", preview: true)),
            MoveListing(id: "bluefin", listing: "ublue-os/bluefin", macImageRef: bluefin.imgref, listed: nil),
        ]
        for item in cases {
            let flow = flow([bluefin])
            flow.show(moves: [item])
            XCTAssertEqual(flow.title(for: bluefin), "Bluefin Classic", "\(item)")
            XCTAssertNil(flow.listing(for: bluefin, in: []), "\(item)")
            XCTAssertFalse(flow.isPreview(bluefin), "\(item)")
        }
        // An entry with no listing matches nothing, an empty one included.
        let unlisted = entry("x", imgref: "ghcr.io/x/x:y", name: "X", listing: nil)
        let flow = flow([unlisted])
        flow.show(moves: [move(unlisted, preview: true)])
        XCTAssertEqual(flow.title(for: unlisted), "X")
        XCTAssertFalse(flow.isPreview(unlisted))
    }

    @MainActor
    func testEmptyOrUnsafeFieldsKeepTodaysLook() async {
        let today = Listing(listing: "tuna-os/bonito-gnome", name: "Bonito", logo: logo, logoDark: dark, color: "#445566")
        for bad in ["", "http://raw.githubusercontent.com/a.svg", "https://example.com/a.svg"] {
            let flow = flow([tuna, bluefin])
            flow.show(moves: [move(tuna, logo: bad, logoDark: bad, color: bad),
                              move(bluefin, displayName: "", logo: bad, logoDark: bad, color: bad)])
            XCTAssertEqual(flow.listing(for: tuna, in: [today]), today, bad)
            XCTAssertNil(flow.listing(for: bluefin, in: []), bad)
            XCTAssertEqual(flow.title(for: bluefin), "Bluefin Classic", bad)
        }
    }

    @MainActor
    func testSystemsThatWouldShareATitleKeepTheirCatalogNames() async {
        let aurora = entry("aurora", imgref: "ghcr.io/ublue-os/aurora:stable", name: "Aurora", listing: "ublue-os/aurora")
        var flow = flow([bluefin, aurora])
        flow.show(moves: [move(bluefin, displayName: "Same"), move(aurora, displayName: "Same")])
        XCTAssertEqual([bluefin, aurora].map { flow.title(for: $0) }, ["Bluefin Classic", "Aurora"])
        // A listed name that is another system's catalog name.
        flow = self.flow([bluefin, aurora])
        flow.show(moves: [move(bluefin, displayName: "Aurora")])
        XCTAssertEqual([bluefin, aurora].map { flow.title(for: $0) }, ["Bluefin Classic", "Aurora"])
    }

    // MARK: Late arrival

    @MainActor
    func testLateListingsKeepTheSelectedAndLinkedEntry() async {
        let flow = flow([tuna, bluefin])
        XCTAssertTrue(flow.open(migrate: .init(image: "bluefin")))
        flow.show(moves: [move(bluefin, displayName: "Bluefin")])
        XCTAssertEqual(flow.selectedEntry, bluefin)
        XCTAssertEqual(flow.linkedEntry, bluefin)
        XCTAssertEqual(flow.offeredEntries, [tuna, bluefin], "order and admission are the catalog's")
        XCTAssertEqual(flow.selectedTitle, "Bluefin")
    }

    @MainActor
    func testNamesDoNotChangeDuringAReviewOrAnInstall() async {
        for step: InstallFlowViewModel.Step in [.options, .diskSlider, .installing, .recoveryWalkthrough, .done, .failed("x")] {
            let flow = flow([bluefin], step: step, selected: bluefin)
            flow.show(moves: [move(bluefin, displayName: "Bluefin")])
            XCTAssertEqual(flow.selectedTitle, "Bluefin Classic", "\(step)")
        }
        // They show when the list shows again.
        let flow = flow([bluefin], step: .options, selected: bluefin)
        flow.show(moves: [move(bluefin, displayName: "Bluefin")])
        flow.backToCatalog()
        XCTAssertEqual(flow.selectedTitle, "Bluefin")
        flow.advanceToOptions()
        XCTAssertEqual(flow.selectedTitle, "Bluefin")
    }

    // MARK: Old ids

    @MainActor
    func testAnOldCatalogIdStillFindsItsSystemWithTheOverlay() async throws {
        let url = try XCTUnwrap(AppResources.url(forResource: "catalog", withExtension: "json"))
        let policy = ManagedPolicy(allowedImages: ["bonito-gnome", "grouper-gnome"], defaultImage: "grouper-gnome")
        let flow = InstallFlowViewModel(policy: policy)
        flow.loadCatalog(from: url)
        let entries = try XCTUnwrap(flow.catalog?.entries)
        flow.show(moves: entries.map { move($0, color: "#112233", preview: true) })
        XCTAssertEqual(flow.offeredEntries.map(\.catalogId), ["grouper-gnome", "bonito-gnome"])
        XCTAssertEqual(flow.selectedEntry?.catalogId, "grouper-gnome")
        XCTAssertTrue(flow.open(migrate: .init(image: "bonito-gnome")))
        XCTAssertEqual(flow.linkedEntry?.catalogId, "bonito-gnome")
        XCTAssertTrue(flow.offeredEntries.allSatisfy { flow.isPreview($0) })
    }

    // MARK: The helper query

    @MainActor
    func testTheFakeHelpersMovesMatchTheBundledCatalog() async throws {
        let url = try XCTUnwrap(AppResources.url(forResource: "catalog", withExtension: "json"))
        let flow = InstallFlowViewModel()
        flow.loadCatalog(from: url)
        flow.show(moves: try await Fixture.client().moves())
        let grouper = try XCTUnwrap(flow.offeredEntries.first { $0.catalogId == "grouper-gnome" })
        XCTAssertTrue(flow.isPreview(grouper))
    }

    /// An organization's AllowedImages turns off the other systems, not this.
    @MainActor
    func testTheWriterLoadsMovesAlsoWhenOtherSystemsAreOff() async throws {
        let writer = FlowController(client: Fixture.client(), writeMode: .eventsFile,
                                    stagingDirectory: try Fixture.temporaryDirectory())
        writer.offersOtherSystems = false
        writer.loadMoves()
        XCTAssertTrue(writer.moves.isEmpty, "loads in the background")
        await waitUntil("moves") { !writer.moves.isEmpty }
        XCTAssertNil(writer.state.catalog, "moves does not load the Write catalog")
    }

    @MainActor
    func testAFailedMovesLeavesTheListAsBundled() async throws {
        let clients = [Fixture.client(["FAKE_HELPER_FAIL": "moves"]),
                       HelperClient(executable: URL(fileURLWithPath: "/nonexistent/x"))]
        for client in clients {
            do {
                _ = try await client.moves()
                XCTFail("expected failure")
            } catch {}
            let writer = FlowController(client: client, writeMode: .eventsFile,
                                        stagingDirectory: try Fixture.temporaryDirectory())
            writer.loadMoves()
            await writer.movesSettled()
            XCTAssertTrue(writer.moves.isEmpty)
        }
    }
}
