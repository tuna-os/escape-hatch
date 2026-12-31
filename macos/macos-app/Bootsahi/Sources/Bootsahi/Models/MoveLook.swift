import MediaWriterCore

/// How the Bootables catalog makes one Move entry look. Display only: which
/// systems are offered, their order, ids, images, signers and the policy all
/// come from the bundled catalog.
struct MoveLook: Equatable {
    /// The listed name. Nil for a TunaOS system, which keeps the display
    /// rule's title (catalog/README.md "Display names").
    var title: String?
    var logo = ""
    var logoDark = ""
    var color = ""
    var preview = false

    /// The looks by entry. An item counts only when its id, listing and
    /// macOS image all match the entry.
    static func looks(for entries: [CatalogEntry], moves: [MoveListing]) -> [CatalogEntry.ID: MoveLook] {
        var looks: [CatalogEntry.ID: MoveLook] = [:]
        for entry in entries {
            guard let listing = entry.listing, !listing.isEmpty,
                  let listed = moves.first(where: {
                      $0.id == entry.catalogId && $0.listing == listing && $0.macImageRef == entry.imgref
                  })?.listed
            else { continue }
            var look = MoveLook(preview: listed.preview)
            if !entry.isTunaOS, !listed.displayName.isEmpty { look.title = listed.displayName }
            if BrandLook.safeLogo(listed.logo) != nil { look.logo = listed.logo }
            if BrandLook.safeLogo(listed.logoDark) != nil { look.logoDark = listed.logoDark }
            if BrandLook.RGB(hex: listed.color) != nil { look.color = listed.color }
            looks[entry.id] = look
        }
        // Two systems with one title both keep their catalog names. A name
        // that goes back can meet another listed name, so look again.
        while true {
            let titles = entries.map { looks[$0.id]?.title ?? $0.title }
            let shared = entries.indices.filter { at in
                looks[entries[at].id]?.title != nil && titles.filter { $0 == titles[at] }.count > 1
            }
            if shared.isEmpty { return looks }
            for at in shared { looks[entries[at].id]?.title = nil }
        }
    }
}
