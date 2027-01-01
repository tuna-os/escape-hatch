import MacMoveCore
import SwiftUI

/// What the check of this Mac found, on the check page before any download or
/// write: a USB stick, an install beside macOS, the hardware and, when the
/// answer is no, what to do instead. nil shows that the check still runs.
struct MoveCompatibilityView: View {
    let check: MacCompatibility?

    var body: some View {
        if let check {
            VStack(spacing: Metrics.groupSpacing) {
                route(String(localized: "USB stick on this Mac"), check.usb, symbol: "externaldrive")
                route(String(localized: "Install beside macOS"), check.beside, symbol: "internaldrive")
                hardware(check)
                if !check.alternatives.isEmpty {
                    alternatives(check.alternatives)
                }
            }
        } else {
            HStack(spacing: Metrics.itemSpacing) {
                ProgressView().controlSize(.small)
                Text(String(localized: "Checking this Mac\u{2026}"))
            }
        }
    }

    private func route(_ title: String, _ route: MacCompatibility.Route, symbol: String) -> some View {
        RowGroup(title: Text(title)) {
            RowLabel(title: Text(MoveCopy.verdict(route.verdict)),
                     lines: route.reasons.map(MoveCopy.reason) + route.steps.map(MoveCopy.compatibilityStep)) {
                RowIcon(symbol: route.verdict == .noGo ? "xmark.octagon" : symbol)
            } trailing: { EmptyView() }
        }
    }

    private func hardware(_ check: MacCompatibility) -> some View {
        RowGroup(title: Text(String(localized: "Hardware in Linux"))) {
            ForEach(MacCompatibility.Part.allCases, id: \.self) { part in
                if part != MacCompatibility.Part.allCases.first { Divider() }
                RowLabel(title: Text(MoveCopy.part(part)),
                         lines: [MoveCopy.support(check.hardware[part] ?? .notTested)]) {
                    RowIcon(symbol: Self.symbol(part))
                } trailing: { EmptyView() }
            }
        }
    }

    private func alternatives(_ codes: [MacCompatibility.Alternative]) -> some View {
        RowGroup(title: Text(String(localized: "What you can do instead"))) {
            ForEach(codes, id: \.self) { code in
                if code != codes.first { Divider() }
                RowLabel(title: Text(MoveCopy.alternative(code))) {
                    RowIcon(symbol: "arrow.turn.down.right")
                } trailing: { EmptyView() }
            }
        }
    }

    private static func symbol(_ part: MacCompatibility.Part) -> String {
        switch part {
        case .wifi: return "wifi"
        case .trackpad: return "rectangle.and.hand.point.up.left"
        case .audio: return "speaker.wave.2"
        case .gpu: return "display"
        }
    }
}
