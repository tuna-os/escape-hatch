import AppKit
import CryptoKit
import MediaWriterCore
import SwiftUI

// The window starts neutral and takes the look of the system a person picks:
// its logo, its name and its colour, all from its Bootables listing. A system
// without them shows a letter and the person's own accent colour.

private struct BrandKey: EnvironmentKey { static let defaultValue: Listing? = nil }
private struct ListingsKey: EnvironmentKey { static let defaultValue: [Listing] = [] }

extension EnvironmentValues {
    /// The picked system, or nil while the window is neutral.
    var brand: Listing? {
        get { self[BrandKey.self] }
        set { self[BrandKey.self] = newValue }
    }

    /// What the Bootables catalog says, for lists that come from elsewhere.
    var listings: [Listing] {
        get { self[ListingsKey.self] }
        set { self[ListingsKey.self] = newValue }
    }
}

extension Color {
    init(_ rgb: BrandLook.RGB) { self.init(.sRGB, red: rgb.red, green: rgb.green, blue: rgb.blue) }
}

private struct Branded: ViewModifier {
    let brand: Listing?
    @Environment(\.colorSchemeContrast) private var contrast

    func body(content: Content) -> some View {
        content
            .environment(\.brand, brand)
            // With increased contrast the person's own accent stays.
            .tint(contrast == .increased ? nil : brand.flatMap { BrandLook.fill($0.color) }.map { Color($0) })
            .animation(.easeInOut(duration: 0.25), value: brand)
    }
}

extension View {
    func branded(_ brand: Listing?) -> some View { modifier(Branded(brand: brand)) }

    /// Links in the picked system's colour, light enough for a dark window.
    func brandText() -> some View { modifier(BrandText()) }
}

private struct BrandText: ViewModifier {
    @Environment(\.brand) private var brand
    @Environment(\.colorScheme) private var scheme
    @Environment(\.colorSchemeContrast) private var contrast

    func body(content: Content) -> some View {
        if contrast != .increased, let color = brand.flatMap({ BrandLook.text($0.color, dark: scheme == .dark) }) {
            content.tint(Color(color)).foregroundStyle(Color(color))
        } else {
            content
        }
    }
}

// MARK: - Logos

/// Loads each logo once from its pinned link and keeps it in Caches. A logo
/// that fails to load or to pass the checks is never an error to the person.
@MainActor
final class LogoStore: ObservableObject {
    static let shared = LogoStore()

    @Published private(set) var images: [URL: NSImage] = [:]
    private var loading: Set<URL> = []

    func load(_ url: URL) {
        guard images[url] == nil, loading.insert(url).inserted else { return }
        Task {
            let body = await Self.read(url)
            loading.remove(url)
            if let body, let image = NSImage(data: body), image.isValid { images[url] = image }
        }
    }

    private nonisolated static func read(_ url: URL) async -> Data? {
        let name = SHA256.hash(data: Data(url.absoluteString.utf8)).map { String(format: "%02x", $0) }.joined()
        let folder = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first?
            .appendingPathComponent("org.tunaos.MediaWriter/logos", isDirectory: true)
        let file = folder?.appendingPathComponent(name)
        if let file, let body = try? Data(contentsOf: file), BrandLook.looksLikeLogo(url, body) { return body }
        var request = URLRequest(url: url, timeoutInterval: 15)
        request.httpShouldHandleCookies = false
        guard let (body, response) = try? await session.data(for: request),
              (response as? HTTPURLResponse)?.statusCode == 200, BrandLook.looksLikeLogo(url, body) else { return nil }
        if let folder, let file {
            try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try? body.write(to: file, options: .atomic)
        }
        return body
    }

    private nonisolated static let session = URLSession(configuration: .ephemeral, delegate: NoRedirects(), delegateQueue: nil)

    private final class NoRedirects: NSObject, URLSessionTaskDelegate {
        func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                        newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
            completionHandler(nil)
        }
    }
}

/// A system's logo, or the first letter of its name in its colour.
struct SystemLogo: View {
    let name: String
    var listing: Listing?
    var size: CGFloat = 32

    @ObservedObject private var store = LogoStore.shared
    @Environment(\.colorScheme) private var scheme

    private var url: URL? {
        guard let listing else { return nil }
        let dark = scheme == .dark && !listing.logoDark.isEmpty
        return BrandLook.safeLogo(dark ? listing.logoDark : listing.logo)
    }

    var body: some View {
        Group {
            if let url, let image = store.images[url] {
                Image(nsImage: image).resizable().interpolation(.high).scaledToFit()
            } else {
                Text(name.prefix(1).uppercased())
                    .font(.system(size: size * 0.5, weight: .semibold))
                    .foregroundStyle(.white)
                    .frame(width: size, height: size)
                    .background(Circle().fill(letterColor))
            }
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
        .onAppear { url.map(store.load) }
        .onChange(of: url) { $0.map(store.load) }
    }

    private var letterColor: AnyShapeStyle {
        listing.flatMap { BrandLook.fill($0.color) }.map { AnyShapeStyle(Color($0)) } ?? AnyShapeStyle(Color.gray)
    }
}

/// The picked system's logo above a page's title, once there is one.
struct BrandLogo: View {
    var size: CGFloat = 56
    @Environment(\.brand) private var brand

    var body: some View {
        if let brand { SystemLogo(name: brand.name, listing: brand, size: size) }
    }
}
