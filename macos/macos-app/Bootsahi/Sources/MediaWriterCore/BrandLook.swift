import Foundation

/// How a picked system looks: its logo and its colour, both from its
/// Bootables listing. The rules are those of the Linux app
/// (linux/tunaos_media_writer/logos.py) and the Windows app (ImageLook.cs):
/// the app ships no logo, loads only links that pass these checks, and shows
/// a letter where there is none.
public enum BrandLook {
    public static let logoHost = "raw.githubusercontent.com"
    public static let maxLogoBytes = 1024 * 1024
    /// WCAG AA for text.
    static let textContrast = 4.5

    // MARK: Logo

    public static func safeLogo(_ link: String) -> URL? {
        guard !link.isEmpty, link.utf8.count <= 300, link.allSatisfy(\.isASCII), !link.contains("?"), !link.contains("#"),
              let parts = URLComponents(string: link), parts.scheme == "https", parts.host == logoHost,
              parts.port == nil, parts.user == nil, parts.password == nil,
              parts.path.hasSuffix(".svg") || parts.path.hasSuffix(".png")
        else { return nil }
        return parts.url
    }

    /// A PNG by its signature, or an SVG with no script, event handler or
    /// outside link.
    public static func looksLikeLogo(_ url: URL, _ body: Data) -> Bool {
        guard !body.isEmpty, body.count <= maxLogoBytes else { return false }
        if url.pathExtension == "png" { return body.starts(with: [0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]) }
        guard let text = String(data: body, encoding: .utf8)?.lowercased(), text.contains("<svg") else { return false }
        return !["<script", "<foreignobject", "javascript:", "<!entity"].contains { text.contains($0) }
            && text.range(of: #"\son[a-z]+\s*="#, options: .regularExpression) == nil
            && text.range(of: #"href\s*=\s*["']\s*(https?:|//|file:)"#, options: .regularExpression) == nil
    }

    // MARK: Colour

    public struct RGB: Equatable, Sendable {
        public var red, green, blue: Double // 0...1

        public init(red: Double, green: Double, blue: Double) {
            self.red = red
            self.green = green
            self.blue = blue
        }

        public init?(hex: String) {
            guard hex.range(of: "^#[0-9a-fA-F]{6}$", options: .regularExpression) != nil,
                  let value = Int(hex.dropFirst(), radix: 16) else { return nil }
            self.init(red: Double(value >> 16 & 255) / 255, green: Double(value >> 8 & 255) / 255, blue: Double(value & 255) / 255)
        }

        var luminance: Double {
            func linear(_ c: Double) -> Double { c <= 0.04045 ? c / 12.92 : pow((c + 0.055) / 1.055, 2.4) }
            return 0.2126 * linear(red) + 0.7152 * linear(green) + 0.0722 * linear(blue)
        }

        func mixed(with other: RGB, _ amount: Double) -> RGB {
            RGB(red: red + (other.red - red) * amount, green: green + (other.green - green) * amount,
                blue: blue + (other.blue - blue) * amount)
        }
    }

    static let white = RGB(red: 1, green: 1, blue: 1)
    static let black = RGB(red: 0, green: 0, blue: 0)
    /// The Mac's dark window.
    static let darkGround = RGB(red: 0.2, green: 0.2, blue: 0.2)

    public static func contrast(_ a: RGB, _ b: RGB) -> Double {
        let (low, high) = (min(a.luminance, b.luminance), max(a.luminance, b.luminance))
        return (high + 0.05) / (low + 0.05)
    }

    /// For buttons: white text on it reads.
    public static func fill(_ hex: String) -> RGB? {
        RGB(hex: hex).map { readable($0, against: white, toward: black) }
    }

    /// For text and thin lines on the window itself.
    public static func text(_ hex: String, dark: Bool) -> RGB? {
        guard dark else { return fill(hex) }
        return RGB(hex: hex).map { readable($0, against: darkGround, toward: white) }
    }

    /// The colour, moved toward black or white until it reads.
    private static func readable(_ color: RGB, against: RGB, toward: RGB) -> RGB {
        var shade = color
        for step in 1...20 where contrast(shade, against) < textContrast {
            shade = color.mixed(with: toward, Double(step) / 20)
        }
        return shade
    }
}
