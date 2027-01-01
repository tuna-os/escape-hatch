import AppKit
import MediaWriterCore
import SwiftUI

// The page shapes of Escape Hatch, the same ones the Linux app uses
// (linux/tunaos_media_writer/window.py): a centred title over one narrow
// column, grouped rows that lead on, and a centred status page for progress,
// success and failure. Only the controls are the Mac's own.

// MARK: - Layout metrics

/// One source of truth for the numbers. Every screen that invents its own
/// margins reads as a different app.
enum Metrics {
    static let margin: CGFloat = 20
    static let sectionSpacing: CGFloat = 16
    static let rowSpacing: CGFloat = 8
    /// Between sibling controls and between an icon and its text. Every
    /// metric here is a multiple of 4 pt, like the system's own spacing.
    static let itemSpacing: CGFloat = 12
    static let cornerRadius: CGFloat = 12
    /// Between groups on a page.
    static let groupSpacing: CGFloat = 24
    /// The widest a page's column gets (the Linux app's clamp).
    static let columnWidth: CGFloat = 600
    /// The width of the icon at the start of a row.
    static let rowIconWidth: CGFloat = 32
}

// MARK: - Page scaffold

/// One step: a centred title and description over a column, with Back in the
/// window's toolbar and the call to action, if any, in a bar at the bottom.
///
/// The bar is a `safeAreaInset` so that long content scrolls under it and
/// never pushes the button off the window.
struct WizardPage<Content: View, Actions: View>: View {
    private let windowTitle: String
    private let windowSubtitle: String
    private let title: Text?
    private let subtitle: Text?
    private let scrolls: Bool
    private let back: (() -> Void)?
    private let content: Content
    private let actions: Actions

    /// `scrolls: false` for content that scrolls by itself, such as a `Form`.
    init(
        windowTitle: String = Strings.appName,
        windowSubtitle: String = "",
        title: Text? = nil,
        subtitle: Text? = nil,
        scrolls: Bool = true,
        back: (() -> Void)? = nil,
        @ViewBuilder content: () -> Content,
        @ViewBuilder actions: () -> Actions
    ) {
        self.windowTitle = windowTitle
        self.windowSubtitle = windowSubtitle
        self.title = title
        self.subtitle = subtitle
        self.scrolls = scrolls
        self.back = back
        self.content = content()
        self.actions = actions()
    }

    private var hasActions: Bool { Actions.self != EmptyView.self }

    var body: some View {
        Group {
            if scrolls {
                ScrollView { column }
            } else {
                column.frame(maxHeight: .infinity, alignment: .top)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .modifier(ActionBar(actions: hasActions ? AnyView(actions) : nil))
        .wizardWindow(title: windowTitle, subtitle: windowSubtitle, back: back)
    }

    private var column: some View {
        VStack(spacing: Metrics.groupSpacing) {
            if title != nil || subtitle != nil { header }
            content
                .frame(maxWidth: .infinity, alignment: .topLeading)
        }
        .frame(maxWidth: Metrics.columnWidth)
        .padding(.horizontal, Metrics.margin)
        .padding(.vertical, Metrics.groupSpacing)
        .frame(maxWidth: .infinity)
    }

    private var header: some View {
        VStack(spacing: Metrics.rowSpacing) {
            title?.font(.title.weight(.bold))
            subtitle?
                .font(.body)
                .foregroundStyle(.secondary)
        }
        .multilineTextAlignment(.center)
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .combine)
        // VoiceOver's rotor jumps between headings; the page title is one.
        .accessibilityAddTraits(.isHeader)
    }
}

/// The bottom bar. On macOS 26 and later the button floats on glass and the
/// page fades out under it; before that it is a bar with a line above.
///
/// Two gates. `#if compiler(>=6.2)`: these controls need the macOS 26 SDK to
/// compile, and CI also builds with Xcode 16. `#available`: the app runs on
/// macOS 13.
private struct ActionBar: ViewModifier {
    let actions: AnyView?

    func body(content: Content) -> some View {
        #if compiler(>=6.2)
        if #available(macOS 26.0, *) {
            content.safeAreaBar(edge: .bottom, spacing: 0) { row }
        } else {
            classic(content)
        }
        #else
        classic(content)
        #endif
    }

    private func classic(_ content: Content) -> some View {
        content.safeAreaInset(edge: .bottom, spacing: 0) {
            if actions != nil {
                VStack(spacing: 0) {
                    Divider()
                    row
                }
                .background(.bar)
            }
        }
    }

    @ViewBuilder private var row: some View {
        if let actions {
            HStack(spacing: Metrics.itemSpacing) { actions }
                .frame(maxWidth: .infinity)
                .padding(.horizontal, Metrics.margin)
                .padding(.vertical, Metrics.itemSpacing)
        }
    }
}

extension WizardPage where Actions == EmptyView {
    /// A page whose rows lead on, so it needs no button.
    init(
        windowTitle: String = Strings.appName,
        windowSubtitle: String = "",
        title: Text? = nil,
        subtitle: Text? = nil,
        scrolls: Bool = true,
        back: (() -> Void)? = nil,
        @ViewBuilder content: () -> Content
    ) {
        self.init(windowTitle: windowTitle, windowSubtitle: windowSubtitle, title: title, subtitle: subtitle,
                  scrolls: scrolls, back: back, content: content, actions: { EmptyView() })
    }
}

/// A page that says one thing in the middle of the window: done, failed, or
/// not possible. Its buttons stand under the text, the main one first.
struct StatusPage<Buttons: View>: View {
    var windowTitle: String = Strings.appName
    /// Shows the picked system's logo above the symbol.
    var branded = false
    let symbol: String
    var tint: Color = .secondary
    let title: Text
    var message: Text?
    var back: (() -> Void)?
    @ViewBuilder let buttons: Buttons

    var body: some View {
        // Scrolls only when the window is too small for the text.
        ViewThatFits(in: .vertical) {
            page
            ScrollView { page }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .wizardWindow(title: windowTitle, subtitle: "", back: back)
    }

    private var page: some View {
        VStack(spacing: Metrics.groupSpacing) {
            if branded { BrandLogo(size: 72) }
            Image(systemName: symbol)
                .font(.system(size: branded ? 40 : 64, weight: .medium))
                .foregroundStyle(tint)
                .accessibilityHidden(true)
            VStack(spacing: Metrics.itemSpacing) {
                title
                    .font(.title.weight(.bold))
                    .accessibilityAddTraits(.isHeader)
                message?
                    .font(.body)
                    .textSelection(.enabled)
            }
            .multilineTextAlignment(.center)
            .fixedSize(horizontal: false, vertical: true)
            VStack(spacing: Metrics.itemSpacing) { buttons }
        }
        .frame(maxWidth: 460)
        .padding(Metrics.groupSpacing)
    }
}

/// The page while something is being read.
struct LoadingPage: View {
    var windowTitle: String = Strings.appName
    let title: Text
    var back: (() -> Void)?

    var body: some View {
        VStack(spacing: Metrics.sectionSpacing) {
            ProgressView()
            title.font(.title2.weight(.bold))
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .wizardWindow(title: windowTitle, subtitle: "", back: back)
    }
}

extension View {
    /// The window's title and its Back button. The button stays in the
    /// toolbar, dimmed, on a page with no way back: a toolbar that comes and
    /// goes changes the height of the window's title bar.
    func wizardWindow(title: String, subtitle: String, back: (() -> Void)?) -> some View {
        self
            .navigationTitle(title)
            .navigationSubtitle(subtitle)
            .toolbar {
                ToolbarItem(placement: .navigation) {
                    Button { back?() } label: {
                        Label(Strings.backButton, systemImage: "chevron.backward")
                    }
                    .help(Strings.backButton)
                    .keyboardShortcut("[", modifiers: .command)
                    .disabled(back == nil)
                }
            }
    }
}

// MARK: - Rows

/// A titled group of rows on one card.
struct RowGroup<Content: View>: View {
    var title: Text?
    var description: Text?
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: Metrics.rowSpacing) {
            if title != nil || description != nil {
                VStack(alignment: .leading, spacing: 4) {
                    title?.font(.headline).accessibilityAddTraits(.isHeader)
                    description?
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                }
            }
            VStack(spacing: 0) { content }
                .frame(maxWidth: .infinity)
                .cardSurface()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// The content of one row: an icon, a title and lines of small print.
struct RowLabel<Icon: View, Trailing: View>: View {
    let title: Text
    var lines: [String] = []
    @ViewBuilder let icon: Icon
    @ViewBuilder let trailing: Trailing

    var body: some View {
        HStack(spacing: Metrics.itemSpacing) {
            icon
            VStack(alignment: .leading, spacing: 2) {
                title
                ForEach(lines.filter { !$0.isEmpty }, id: \.self) { line in
                    Text(line)
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
            }
            .multilineTextAlignment(.leading)
            .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
            trailing
        }
        .padding(.horizontal, Metrics.sectionSpacing)
        .padding(.vertical, Metrics.itemSpacing)
        .frame(maxWidth: .infinity, minHeight: 52, alignment: .leading)
        .contentShape(Rectangle())
    }
}

/// The symbol at the start of a row.
struct RowIcon: View {
    let symbol: String
    var tint: Color = .primary

    var body: some View {
        Image(systemName: symbol)
            .font(.title2)
            .foregroundStyle(tint)
            .frame(width: Metrics.rowIconWidth)
            .accessibilityHidden(true)
    }
}

/// A row that leads on: one click opens the next step, as in the Linux app.
struct NavigationRow<Icon: View, Badge: View>: View {
    let title: Text
    var lines: [String] = []
    let action: () -> Void
    @ViewBuilder let icon: Icon
    @ViewBuilder let badge: Badge

    @Environment(\.isEnabled) private var isEnabled
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            RowLabel(title: title, lines: lines) { icon } trailing: {
                badge
                Image(systemName: "chevron.forward")
                    .font(.body.weight(.semibold))
                    .foregroundStyle(.secondary)
                    .accessibilityHidden(true)
            }
            .background(Color.primary.opacity(hovering && isEnabled ? 0.06 : 0))
            .opacity(isEnabled ? 1 : 0.5)
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
    }
}

extension NavigationRow where Badge == EmptyView {
    init(title: Text, lines: [String] = [], action: @escaping () -> Void, @ViewBuilder icon: () -> Icon) {
        self.init(title: title, lines: lines, action: action, icon: icon, badge: { EmptyView() })
    }
}

/// A quiet capsule: "Experimental", "From a link".
struct Tag: View {
    let text: Text
    var tint: Color = .secondary

    var body: some View {
        text
            .font(.caption.weight(.medium))
            .padding(.horizontal, 8)
            .padding(.vertical, 2)
            .background(tint.opacity(0.15), in: Capsule())
            .foregroundStyle(tint)
    }
}

/// Tool output, one click away and easy to copy into a bug report.
struct DetailsButton: View {
    let text: String
    @State private var shown = false

    var body: some View {
        Button(Strings.showDetails) { shown = true }
            .secondaryAction()
            .sheet(isPresented: $shown) {
                VStack(spacing: 0) {
                    ScrollView {
                        Text(text.isEmpty ? Strings.noDetails : text)
                            .font(.callout.monospaced())
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(Metrics.sectionSpacing)
                    }
                    Divider()
                    HStack {
                        Button(Strings.copyButton) {
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(text, forType: .string)
                        }
                        .disabled(text.isEmpty)
                        Spacer()
                        Button(Strings.closeButton) { shown = false }
                            .keyboardShortcut(.cancelAction)
                    }
                    .padding(Metrics.itemSpacing)
                }
                .frame(width: 560, height: 380)
            }
    }
}

extension View {
    /// The card that groups rows. Opaque on purpose: Liquid Glass is for
    /// controls that float over content, and this is the content.
    func cardSurface(selected: Bool = false) -> some View {
        let shape = RoundedRectangle(cornerRadius: Metrics.cornerRadius, style: .continuous)
        return self
            .background(shape.fill(Color(nsColor: .controlBackgroundColor)))
            .clipShape(shape)
            .overlay(shape.strokeBorder(selected ? AnyShapeStyle(.tint) : AnyShapeStyle(Color(nsColor: .separatorColor)),
                                        lineWidth: selected ? 2 : 1))
    }
}

// MARK: - Buttons

extension View {
    /// The one call to action on a screen. Return presses it.
    func primaryAction() -> some View {
        modifier(ActionStyle(prominent: true)).keyboardShortcut(.defaultAction)
    }

    func secondaryAction() -> some View { modifier(ActionStyle(prominent: false)) }
}

/// The system's glass buttons on macOS 26 and later, its bordered ones before.
private struct ActionStyle: ViewModifier {
    let prominent: Bool

    func body(content: Content) -> some View {
        #if compiler(>=6.2)
        if #available(macOS 26.0, *) {
            if prominent {
                content.buttonStyle(.glassProminent).controlSize(.large)
            } else {
                // Clear glass: only the main button has the accent color.
                content.buttonStyle(.glass).controlSize(.large).tint(.clear)
            }
        } else {
            bordered(content)
        }
        #else
        bordered(content)
        #endif
    }

    @ViewBuilder private func bordered(_ content: Content) -> some View {
        if prominent {
            content.buttonStyle(.borderedProminent).controlSize(.large)
        } else {
            content.buttonStyle(.bordered).controlSize(.large)
        }
    }
}
