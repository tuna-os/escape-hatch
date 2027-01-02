import Foundation

/// One system of the helper's `moves` event (helper/PROTOCOL.md item 8): the
/// Move catalog joined with the signed Bootables catalog. It holds only what
/// this app matches and shows.
public struct MoveListing: Decodable, Equatable, Sendable {
    public var id: String
    /// OWNER/ID, or "".
    public var listing: String
    /// The `macos-arm64` image, or nil when the system has none.
    public var macImageRef: String?
    /// The `linux` image, or nil when the system has none.
    public var linuxImageRef: String?
    /// What the Bootables catalog says, or nil.
    public var listed: Listed?

    public struct Listed: Decodable, Equatable, Sendable {
        public var displayName: String
        public var logo: String
        public var logoDark: String
        public var color: String
        public var preview: Bool
        /// The architectures the image's index lists ("amd64", "arm64").
        public var architectures: [String]

        public init(displayName: String, logo: String, logoDark: String, color: String, preview: Bool,
                    architectures: [String] = []) {
            self.displayName = displayName
            self.logo = logo
            self.logoDark = logoDark
            self.color = color
            self.preview = preview
            self.architectures = architectures
        }

        private enum CodingKeys: String, CodingKey {
            case displayName, logo, logoDark, color, preview, architectures
        }

        public init(from decoder: Decoder) throws {
            let values = try decoder.container(keyedBy: CodingKeys.self)
            displayName = try values.decode(String.self, forKey: .displayName)
            logo = try values.decode(String.self, forKey: .logo)
            logoDark = try values.decode(String.self, forKey: .logoDark)
            color = try values.decode(String.self, forKey: .color)
            preview = try values.decode(Bool.self, forKey: .preview)
            architectures = try values.decodeIfPresent([String].self, forKey: .architectures) ?? []
        }
    }

    public init(id: String, listing: String, macImageRef: String?, linuxImageRef: String? = nil, listed: Listed?) {
        self.id = id
        self.listing = listing
        self.macImageRef = macImageRef
        self.linuxImageRef = linuxImageRef
        self.listed = listed
    }

    private enum CodingKeys: String, CodingKey { case id, listing, platforms, listed }
    private struct Platforms: Decodable {
        struct Platform: Decodable { var imageRef: String }
        var mac: Platform?
        var linux: Platform?
        enum CodingKeys: String, CodingKey { case mac = "macos-arm64", linux }
    }

    public init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        id = try values.decode(String.self, forKey: .id)
        listing = try values.decode(String.self, forKey: .listing)
        let platforms = try values.decode(Platforms.self, forKey: .platforms)
        macImageRef = platforms.mac?.imageRef
        linuxImageRef = platforms.linux?.imageRef
        listed = try values.decodeIfPresent(Listed.self, forKey: .listed)
    }
}
