import AppKit
import MacMoveCore
import MediaWriterCore
import SwiftUI
import XCTest
@testable import Bootsahi

/// The move flow's first screen: each code has words (never pinned here),
/// Drive mode is the only way in, and each generation renders. The renders go
/// to BOOTSAHI_MOVE_CAPTURE_DIR when it is set (the macos-move workflow).
@MainActor
final class MoveWelcomeTests: XCTestCase {

    // ── profiles, one for each generation ─────────────────────────────────

    static func profile(arch: String, model: String, brand: String, bridge: MacProfile.BridgeChip,
                        virtual: Bool = false, macOS: String = "15.1", fileVault: Bool = false,
                        snapshots: Int = 0, broadcom: Bool = false, fusion: Bool = false) -> MacProfile {
        let gb: Int64 = 1_000_000_000
        return MacProfile(
            hardware: .init(arch: arch, model: model, cpuBrand: brand, bridge: bridge, virtualMachine: virtual),
            os: .init(productVersion: macOS, fileVault: fileVault, sip: .enabled),
            disk: .init(filesystem: "apfs", fusion: fusion, internal: true, solidState: true,
                        containerReference: "disk1", physicalStores: ["disk0s2"],
                        containerSize: 500 * gb, containerFree: 250 * gb,
                        resizeLimits: .init(currentSize: 500 * gb, minimumSize: 150 * gb,
                                            preferredMinimumSize: 160 * gb, maximumSize: 500 * gb),
                        localSnapshots: snapshots),
            wifi: broadcom ? .init(cardType: "Wi-Fi (0x14E4, 0x7BF)", vendor: "broadcom") : nil)
    }

    static let generations: [(name: String, profile: MacProfile)] = [
        ("move-intel-no-t2", profile(arch: "x86_64", model: "MacBookPro14,1",
                                     brand: "Intel(R) Core(TM) i5-7360U CPU @ 2.30GHz", bridge: .none,
                                     macOS: "13.6.9", broadcom: true)),
        ("move-intel-t2", profile(arch: "x86_64", model: "MacBookPro16,1",
                                  brand: "Intel(R) Core(TM) i9-9880H CPU @ 2.30GHz", bridge: .t2,
                                  fileVault: true, snapshots: 2, broadcom: true)),
        ("move-apple-m1", profile(arch: "arm64", model: "MacBookAir10,1", brand: "Apple M1", bridge: .none,
                                  macOS: "14.6.1", fileVault: true)),
        ("move-apple-m3-refused", profile(arch: "arm64", model: "Mac15,3", brand: "Apple M3", bridge: .none)),
        ("move-virtual-drive-mode", profile(arch: "x86_64", model: "iMacPro1,1",
                                            brand: "Intel(R) Xeon(R) CPU @ 2.20GHz", bridge: .none,
                                            virtual: true, macOS: "15.0")),
    ]

    // ── words for each code ───────────────────────────────────────────────

    func testEachCodeHasWords() {
        for code in MoveRefusal.allCases {
            XCTAssertFalse(MoveCopy.refusal(code).isEmpty, code.rawValue)
        }
        for code in MoveNote.allCases {
            let step = MoveCopy.step(code)
            let note = MoveCopy.note(code, generation: .unknown)
            XCTAssertTrue((step == nil) != (note == nil), "\(code.rawValue) must be one step or one note")
            XCTAssertFalse((step ?? note ?? "").isEmpty, code.rawValue)
        }
        for (_, profile) in Self.generations {
            let eligibility = MoveEligibility.evaluate(profile, driveMode: true)
            XCTAssertFalse(MoveCopy.headline(eligibility).isEmpty)
            XCTAssertFalse(MoveCopy.generationName(eligibility.macClass).isEmpty)
        }
    }

    /// Each generation gets its own headline; a refused Mac gets the refusal one.
    func testHeadlinesDifferByGeneration() {
        var seen: [String: String] = [:]
        for (name, profile) in Self.generations where !name.hasSuffix("refused") && !name.contains("virtual") {
            let headline = MoveCopy.headline(MoveEligibility.evaluate(profile, driveMode: false))
            XCTAssertNil(seen[headline], "\(name) shares its headline with \(seen[headline] ?? "")")
            seen[headline] = name
        }
        let refused = MoveEligibility.evaluate(Self.generations[3].profile, driveMode: false)
        XCTAssertFalse(refused.isEligible)
        XCTAssertNil(seen[MoveCopy.headline(refused)])
    }

    /// No install engine exists for Intel Macs, so an eligible one stops here.
    func testAnEligibleIntelMacCannotContinue() {
        for (index, canContinue) in [(0, false), (1, false), (2, true), (4, false)] {
            let (name, profile) = Self.generations[index]
            let eligibility = MoveEligibility.evaluate(profile, driveMode: true)
            XCTAssertTrue(eligibility.isEligible, name)
            XCTAssertEqual(eligibility.canContinue, canContinue, name)
        }
        let refused = MoveEligibility.evaluate(Self.generations[3].profile, driveMode: true)
        XCTAssertFalse(refused.canContinue)
    }

    /// A Mac that can't continue shows no note about the move itself.
    func testNotesAboutTheMoveNeedAMacThatCanContinue() {
        let refusedM3 = Self.profile(arch: "arm64", model: "Mac15,3", brand: "Apple M3", bridge: .none,
                                     fileVault: true, snapshots: 2)
        let movingM1 = Self.profile(arch: "arm64", model: "MacBookAir10,1", brand: "Apple M1", bridge: .none,
                                    fileVault: true, snapshots: 2)
        let expected: [(String, MacProfile, [MoveNote])] = [
            ("intel-no-t2", Self.generations[0].profile, [.broadcomWifi]),
            ("intel-t2", Self.generations[1].profile, [.broadcomWifi]),
            ("virtual", Self.generations[4].profile, [.virtualDriveMode]),
            ("m3-refused", refusedM3, []),
            ("m1", movingM1, [.fileVaultOn, .localSnapshots]),
        ]
        for (name, profile, notes) in expected {
            XCTAssertEqual(MoveEligibility.evaluate(profile, driveMode: true).shownNotes, notes, name)
        }
    }

    /// A T2 Mac needs firmware, not the driver that an older Intel Mac can need.
    func testTheWifiNoteDiffersOnAT2Mac() {
        let t2 = MoveCopy.note(.broadcomWifi, generation: .intelT2)
        XCTAssertFalse((t2 ?? "").isEmpty)
        XCTAssertNotEqual(t2, MoveCopy.note(.broadcomWifi, generation: .intelNoT2))
    }

    /// The plan page gives each line one icon, so a copy change must keep the count.
    func testThePlanKeepsOneNonEmptyLinePerIcon() {
        XCTAssertEqual(Strings.movePlan.count, 5)
        XCTAssertFalse(Strings.movePlan.contains { $0.isEmpty })
    }

    // ── Drive mode is the only way in ─────────────────────────────────────

    func testLaunchNeedsDriveMode() throws {
        let file = FileManager.default.temporaryDirectory.appendingPathComponent("move-\(UUID().uuidString).json")
        defer { try? FileManager.default.removeItem(at: file) }
        try Self.generations[4].profile.jsonData().write(to: file)

        XCTAssertNil(MoveLaunch.current(environment: ["BOOTSAHI_MOVE_PROFILE": file.path]))
        XCTAssertNil(MoveLaunch.current(environment: ["BOOTSAHI_E2E_DRIVE": "1"]))
        let launched = try XCTUnwrap(MoveLaunch.current(
            environment: ["BOOTSAHI_E2E_DRIVE": "1", "BOOTSAHI_MOVE_PROFILE": file.path]))
        XCTAssertEqual(launched.0.hardware.model, "iMacPro1,1")
        // Drive mode accepts the VM, and says so.
        XCTAssertTrue(launched.1.isEligible)
        XCTAssertTrue(launched.1.notes.contains(.virtualDriveMode))
        XCTAssertNil(MoveLaunch.current(environment: ["BOOTSAHI_E2E_DRIVE": "1",
                                                      "BOOTSAHI_MOVE_PROFILE": "/nonexistent.json"]))
    }

    func testUnusableProfileIsReported() throws {
        let missing = "/nonexistent-\(UUID().uuidString).json"
        let broken = FileManager.default.temporaryDirectory.appendingPathComponent("move-\(UUID().uuidString).json")
        defer { try? FileManager.default.removeItem(at: broken) }
        try Data("not json".utf8).write(to: broken)

        for path in [missing, broken.path] {
            var reports: [String] = []
            XCTAssertNil(MoveLaunch.current(
                environment: ["BOOTSAHI_E2E_DRIVE": "1", "BOOTSAHI_MOVE_PROFILE": path],
                report: { reports.append($0) }))
            XCTAssertEqual(reports.count, 1)
            XCTAssertEqual(reports.first?.components(separatedBy: path).count, 2,
                           "the report names \(path) once")
        }
    }

    // ── each generation renders ───────────────────────────────────────────

    /// Opt-in, like ScreenshotCaptureTests: a plain `swift test` opens no window.
    func testEachGenerationRenders() throws {
        guard let dir = ProcessInfo.processInfo.environment["BOOTSAHI_MOVE_CAPTURE_DIR"] else {
            throw XCTSkip("BOOTSAHI_MOVE_CAPTURE_DIR not set — capture is opt-in")
        }
        NSApplication.shared.setActivationPolicy(.regular)
        let out: URL? = URL(fileURLWithPath: dir, isDirectory: true)
        if let out { try FileManager.default.createDirectory(at: out, withIntermediateDirectories: true) }
        for (name, profile) in Self.generations {
            let drive = name.contains("virtual")
            let view = MoveWelcomeView(profile: profile,
                                       eligibility: MoveEligibility.evaluate(profile, driveMode: drive))
            let image = try XCTUnwrap(Self.render(AnyView(view)), name)
            XCTAssertGreaterThan(Self.ink(image), 0.01, "\(name) rendered blank")
            if let out {
                let rep = NSBitmapImageRep(cgImage: image)
                let data = try XCTUnwrap(rep.representation(using: .png, properties: [:]))
                try data.write(to: out.appendingPathComponent("\(name).png"))
            }
        }
    }

    // ── the check page in normal mode (#1130) ─────────────────────────────

    static let probeFailed = MacProfile(
        hardware: .init(arch: "x86_64", model: "", bridge: .unknown, virtualMachine: nil),
        os: .init(productVersion: "15.1", fileVault: nil, sip: .unknown),
        disk: .init(filesystem: nil))

    static let checkPages: [(name: String, profile: MacProfile)] = [
        ("check-intel-no-t2", generations[0].profile),
        ("check-intel-t2", generations[1].profile),
        ("check-apple-m1", generations[2].profile),
        ("check-apple-m2", profile(arch: "arm64", model: "Mac14,2", brand: "Apple M2", bridge: .none)),
        ("check-apple-m3", generations[3].profile),
        ("check-apple-m4", profile(arch: "arm64", model: "Mac16,12", brand: "Apple M4", bridge: .none)),
        ("check-probe-failed", probeFailed),
    ]

    private let listed = SupportedModel(
        model: "MacBookAir10,1", name: "MacBook Air (M1, 2020)",
        product: "J313AP", soc: "T8103", caution: "Read this.")

    func testEachCompatibilityCodeHasWords() {
        let verdicts: [MacCompatibility.Verdict] = [.go, .noGo, .notTested]
        var reasons: [MacCompatibility.Reason] = [.noUSBBoot, .noIntelInstaller, .modelNotListed,
                                                  .appCannotInstall, .installTurnedOff, .writeTurnedOff,
                                                  .modelUnknown]
        reasons += MoveRefusal.allCases.map { MacCompatibility.Reason.move($0) }
        let steps: [MacCompatibility.Step] = [.fileVaultOn, .fileVaultUnknown, .startupSecurityNone,
                                              .allowExternalBoot, .optionKeyBoot, .recoveryApproval]
        let support: [MacCompatibility.HardwareSupport] = [.notTested, .needsDriver, .mayNeedDriver,
                                                           .needsFirmware, .unfinished]
        let alternatives: [MacCompatibility.Alternative] = [.updateMacOS, .usbStickOnThisMac,
                                                            .writeForAnotherComputer, .keepMacOS]
        var words: [String] = verdicts.map { MoveCopy.verdict($0) }
        words += reasons.map { MoveCopy.reason($0) }
        words += steps.map { MoveCopy.compatibilityStep($0) }
        words += MacCompatibility.Part.allCases.map { MoveCopy.part($0) }
        words += support.map { MoveCopy.support($0) }
        words += alternatives.map { MoveCopy.alternative($0) }
        for (index, word) in words.enumerated() {
            XCTAssertFalse(word.isEmpty, "word \(index)")
        }
    }

    /// The gate is `.supported` here, so only the check of this Mac refuses.
    func testARefusedMacNeverEntersTheInstallAndCanStillWrite() {
        let refused = Self.checkPages.filter { !["check-apple-m1", "check-apple-m2"].contains($0.name) }
            + [(name: "virtual", profile: Self.generations[4].profile)]
        for (name, profile) in refused {
            let app = AppModeModel(screen: .installCheck, macProfile: profile)
            XCTAssertFalse(app.chooseInstall(gate: .supported(listed), acknowledged: true), name)
            XCTAssertEqual(app.screen, .installCheck, name)
            app.chooseWrite()
            XCTAssertEqual(app.screen, .write, name)
        }
    }

    /// The gate of a fixture Mac, as `HardwareGate.current()` derives it.
    static func gate(_ profile: MacProfile) -> HardwareGate.Status {
        HardwareGate.status(arch: profile.hardware.arch, model: profile.hardware.model,
                            in: SupportedModels.bundled())
    }

    func testAnIntelMacWithAnUnreadBridgeChipKeepsTheIntelReason() {
        XCTAssertTrue(Self.gate(Self.probeFailed).isIntel)
    }

    func testTheInstallWaitsForTheCheck() async {
        let m1 = Self.generations[2].profile
        let app = AppModeModel(screen: .installCheck, collectProfile: { m1 })
        XCTAssertNil(app.compatibility(hardware: .supported(listed)))
        XCTAssertFalse(app.chooseInstall(gate: .supported(listed), acknowledged: true))
        await app.checkThisMac()
        XCTAssertFalse(app.chooseInstall(gate: .supported(listed), acknowledged: false))
        XCTAssertTrue(app.chooseInstall(gate: .supported(listed), acknowledged: true))
    }

    func testAListedM2ContinuesAfterTheCaution() {
        let app = AppModeModel(screen: .installCheck, macProfile: Self.checkPages[3].profile)
        XCTAssertTrue(app.chooseInstall(gate: .supported(listed), acknowledged: true))
    }

    /// Opt-in, as `testEachGenerationRenders`. Tall, so the whole page shows.
    func testEachCheckPageRenders() throws {
        guard let dir = ProcessInfo.processInfo.environment["BOOTSAHI_MOVE_CAPTURE_DIR"] else {
            throw XCTSkip("BOOTSAHI_MOVE_CAPTURE_DIR not set — capture is opt-in")
        }
        NSApplication.shared.setActivationPolicy(.regular)
        let out = URL(fileURLWithPath: dir, isDirectory: true)
        try FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
        // A release build has no install backend: that is the page users get.
        let pages = Self.checkPages.map { (name: $0.name, profile: $0.profile, backend: true) }
            + [(name: "check-apple-m1-no-backend", profile: Self.generations[2].profile, backend: false)]
        for (name, profile, backend) in pages {
            let view = InstallCheckView(hardware: Self.gate(profile))
                .environmentObject(AppModeModel(screen: .installCheck, hasInstallBackend: backend,
                                                macProfile: profile))
                .environmentObject(InstallFlowViewModel())
            let image = try XCTUnwrap(Self.render(AnyView(view), height: 1500), name)
            XCTAssertGreaterThan(Self.ink(image), 0.01, "\(name) rendered blank")
            let rep = NSBitmapImageRep(cgImage: image)
            let data = try XCTUnwrap(rep.representation(using: .png, properties: [:]))
            try data.write(to: out.appendingPathComponent("\(name).png"))
        }
    }

    static func render(_ view: AnyView, height: CGFloat = 640) -> CGImage? {
        let size = CGSize(width: 860, height: height)
        let host = NSHostingView(rootView: AnyView(view
            .frame(width: size.width, height: size.height)
            .background(Color(nsColor: .windowBackgroundColor))))
        host.frame = NSRect(origin: .zero, size: size)
        // AppKit shrinks a titled window to the screen; not a borderless one.
        let window = NSWindow(contentRect: host.frame, styleMask: height > 640 ? [.borderless] : [.titled, .closable],
                              backing: .buffered, defer: false)
        window.contentView = host
        window.makeKeyAndOrderFront(nil)
        host.layoutSubtreeIfNeeded()
        window.displayIfNeeded()
        guard let rep = host.bitmapImageRepForCachingDisplay(in: host.bounds) else { return nil }
        host.cacheDisplay(in: host.bounds, to: rep)
        window.orderOut(nil)
        return rep.cgImage
    }

    /// The share of pixels that differ from the top-left (background) pixel.
    static func ink(_ image: CGImage) -> Double {
        let rep = NSBitmapImageRep(cgImage: image)
        guard let background = rep.colorAt(x: 0, y: 0) else { return 0 }
        var differ = 0, total = 0
        for y in stride(from: 0, to: rep.pixelsHigh, by: 4) {
            for x in stride(from: 0, to: rep.pixelsWide, by: 4) {
                total += 1
                if let color = rep.colorAt(x: x, y: y), color != background { differ += 1 }
            }
        }
        return total == 0 ? 0 : Double(differ) / Double(total)
    }
}
