# ADR 0003: Can the Mac App Store carry Escape Hatch?

Date: 2026-12-31
Status: **Proposed**
Issue: [#1139](https://github.com/tuna-os/escape-hatch/issues/1139), part of #1138

## Verdict

**The full app is not feasible in the Mac App Store.** Writing a USB stick and
installing on the Mac both need root. An App Store app must not ask for it.

**Do not make a reduced edition either.** Ship the Developer ID signed and
notarized DMG. No page may promise a Mac App Store download.

This rests on Apple's documents and this repository's code. No sandboxed
prototype was built and nothing was run on a Mac. Every claim about what the
sandbox does at run time is **unproven**. No app was submitted to App Review.

## Apple's rules

The [App Review Guidelines](https://developer.apple.com/app-store/review/guidelines/)
(last updated October 16, 2026; read on 2026-12-31) say of Mac App Store apps
(2.4.4 and 2.5.2 also cover other apps):

- 2.4.4: "Apps should never suggest or require a restart of the device or
  modifications to system settings unrelated to the core functionality of the
  app."
- 2.4.5(i): they "must be appropriately sandboxed".
- 2.4.5(iv): they "may not download or install standalone apps, kexts,
  additional code, or resources to add functionality or significantly change
  the app from what we see during the review process."
- 2.4.5(v): they "may not request escalation to root privileges or use setuid
  attributes."
- 2.4.5(vii): updates come only through the Mac App Store.
- 2.5.2: apps may not "read or write data outside the designated container
  area, nor may they download, install, or execute code which introduces or
  changes features or functionality of the app, including other apps."

The sandbox also forbids the
[authorization-services API](https://developer.apple.com/documentation/security/protecting-user-data-with-app-sandbox)
and Apple events to arbitrary apps.
[Authorization Services](https://developer.apple.com/documentation/security/authorization-services)
"is not supported within an App Sandbox because the API allows privilege
escalation."

## Golden-path operations

"Prohibited" means that a rule above forbids it. No entitlement changes that.
"Review risk" means that App Review decides. "Unproven" means that neither a
cited rule nor a test settles it. Paths that start with `MacMove` or
`MediaWriterCore` are under `macos/macos-app/`. The export, the snapshot
thinning and the resize in `MacMoveCore` run from the `tunaos-mac-move` command
line tool today, not from a screen of the app.

| Operation | Where it is done | In the Mac App Store |
|---|---|---|
| List drives (`diskutil`) | `helper/internal/drives/enumerate_darwin.go` | Unproven. A child process inherits the sandbox. |
| Download images | `helper/`, `macos/macos-app/Bootsahi/Sources/MediaWriterCore/` | Entitlement: [`network.client`](https://developer.apple.com/documentation/bundleresources/entitlements/com.apple.security.network.client). Review risk, see below. |
| Build the image with the bundled engine | `macos/scripts/build-media-helper.sh` | Unproven. The tools need [sandbox inheritance](https://developer.apple.com/documentation/xcode/embedding-a-helper-tool-in-a-sandboxed-app). |
| Save an image to a file that the person picks | `saveISO()` in `Views/WriteFlowView.swift`, offered when `canSaveISO` in `MediaWriterCore/FlowState.swift` is true (not for cell links, nor for other systems whose file is not an `.iso`). `MediaWriterCore/FlowController.swift` passes the path to a spawned helper. | Entitlement: [`files.user-selected.read-write`](https://developer.apple.com/documentation/bundleresources/entitlements/com.apple.security.files.user-selected.read-write). Unproven whether the save-panel grant reaches the child process under the sandbox. |
| Raw USB write to `/dev/rdiskN` | `helper/internal/writer/open_darwin.go` | **Prohibited**: it runs as root. |
| Ask for root through `osascript` | `HelperClient.swift` in `MediaWriterCore` | **Prohibited**: 2.4.5(v). |
| Root daemon through `SMAppService` | proposed in [ADR 0002](0002-elevated-install-backend.md), not built | **Prohibited** as a way to get root: 2.4.5(v). |
| Preflight probes: `system_profiler`, `diskutil info`, `fdesetup status`, `csrutil status`, `tmutil listlocalsnapshots`, `diskutil apfs resizeContainer ... limits` | `MacMove/Sources/MacMoveCore/MacProfileCollector.swift`. The app runs them only in drive mode (`MoveWelcomeView.swift`). | Unproven in a sandbox. |
| Export the person's files and settings. It reads Desktop, Documents, Downloads, Pictures, Music and Movies; Firefox `profiles.ini`, `installs.ini` and whole profiles; Chrome and Edge bookmarks and history; `~/Library/Fonts`; the wallpaper file; and the `Info.plist` of apps in the folders it is given. The caller gives it the look, identity and Wi-Fi settings, with the Wi-Fi password. | `MacMove/Sources/MacMoveCore/BoxExporter.swift` | Folders that the person picks: `files.user-selected.read-write` can cover them (unproven for this flow). User-selected access does not cover silent reads of other apps' data, such as the browser profiles: **prohibited** (2.5.2). |
| Thin local Time Machine snapshots (`tmutil thinlocalsnapshots`). This deletes snapshots and is a system change separate from the resize. | `MacMove/Sources/MacMoveCore/ContainerShrinker.swift` | Unproven. It changes data outside the container, so 2.5.2 is a risk. |
| APFS resize and new partitions | `macos/macos-app/MacMove/Sources/MacMoveCore/ContainerShrinker.swift`, and the pinned asahi-installer | **Prohibited** on the startup disk: root, and data outside the container (2.5.2). |
| Write `install-config.json` to the new EFI partition | `InstallConfigWriter.swift` in `Bootsahi/Backend` | **Prohibited**: data outside the container (2.5.2). |
| `bputil`, `bless`, `systemsetup` | the pinned asahi-installer (`InstallBackend.swift` starts it), `StartupDisk.swift` | **Prohibited**: root. |
| Bundled Python backend | `macos/scripts/build-install-backend.sh` | Bundled code is permitted. The backend's work is not (rows above). |
| Download the system that gets installed | the pinned asahi-installer and `macos/components/bootsahi-agent/` | **Prohibited**: it installs another system (2.5.2). |
| Shut down and start in Recovery | `RecoveryWalkthroughView.swift` asks the person to do it | Review risk (2.4.4). A restart is arguably core to an installer, but App Review decides. |

## Can a helper or a user approval cover the gap?

No.

- **Privileged helper or XPC service.** A helper that runs as root is the
  escalation that 2.4.5(v) forbids. An XPC service without root cannot write a
  raw disk. Apple DTS
  [suggests an `SMAppService` daemon](https://developer.apple.com/forums/thread/777577)
  for raw disk writes in an app that is widely distributed. That answer is not
  about the Mac App Store.
- **Removable-volume access.** The
  [permission](https://developer.apple.com/documentation/bundleresources/information-property-list/nsremovablevolumesusagedescription)
  is for files on a volume. It does not give the right to write the device.
- **[USB entitlement](https://developer.apple.com/documentation/bundleresources/entitlements/com.apple.security.device.usb).**
  It is for USB device access APIs. It does not give root or `/dev/rdiskN`.
- **Full Disk Access.** It
  [does not bypass the sandbox](https://developer.apple.com/forums/thread/807142).
- **[Temporary exceptions](https://developer.apple.com/library/archive/documentation/Miscellaneous/Reference/EntitlementKeyReference/Chapters/AppSandboxTemporaryExceptionEntitlements.html).**
  Each one needs a reason that App Review accepts. None of them gives root.

## App Review risk

- **Images are executable code.** Writing a stick with a system that the person
  picks is not clearly a change to the app. 2.4.5(iv) and 2.5.2 can be read to
  forbid it. Only App Review can answer.
- **An installer or migrator changes the system.** 2.4.5 and 2.5.2 rule out the
  install and the move.
- **License.** `macos/` is GPL-3.0. The FSF holds that
  [App Store terms conflict with the GPL](https://www.fsf.org/blogs/licensing/more-about-the-app-store-gpl-enforcement)
  (a 2010 text on the terms of that time). Today's terms were not checked. A
  Mac App Store submission would need a legal answer from the copyright holders.

## Reduced edition against the DMG

| Choice | What a newcomer gets | Judgment |
|---|---|---|
| Picker and preflight | Advice, then a second download | Dead end. It also depends on the preflight probes, which are unproven in a sandbox. |
| Picker and download to a file | An image, then another tool to write it | Not worth it. This is today's "Save as ISO File" path, without the direct USB write, and that path is not offered for every source. It takes more steps than the direct USB write. The bundled engine, the child process's file access and the reading of 2.4.5(iv) and 2.5.2 are unproven. |
| USB only | Not possible: the write needs root | Not feasible |
| Launcher that hands off to the DMG | Two installs for one app | Review risk: 4.2.3(i) says an app should work without another app. |
| **Developer ID notarized DMG** | The full app in one download | **Recommended** |

[Notarization](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution)
is an automated check for malware and signing faults. It is not App Review and
it needs no sandbox. It does not prove that an install is safe. The hardware
gates in [`ROADMAP.md`](../../ROADMAP.md) still apply.

## Accounts, signing, review and updates

Both routes need the
[Apple Developer Program](https://developer.apple.com/programs/whats-included/):
99 USD each year. An organization needs a legal entity and a
[D-U-N-S number](https://developer.apple.com/programs/enroll/).

| Item | Developer ID DMG (chosen) | Mac App Store (rejected) | Owner |
|---|---|---|---|
| Account, agreement, fee | Yes | Yes, plus an App Store Connect record | Repository owner |
| Certificates | [Developer ID Application](https://developer.apple.com/help/account/certificates/create-developer-id-certificates/), made by the Account Holder | [Mac App Distribution or Apple Distribution, and Mac Installer Distribution](https://developer.apple.com/help/account/certificates/certificates-overview) | Account Holder |
| Provisioning | No profile for what the app does today | Sandbox entitlements and a distribution profile | Maintainers |
| Review | Notary service, automated | [App Review](https://developer.apple.com/distribute/app-review/): 90% in less than 48 hours, by Apple's figure | Maintainers answer it |
| Secrets | `MACOS_CERT_P12`, `MACOS_CERT_PASSWORD`, `MACOS_SIGN_IDENTITY`, `AC_API_KEY`, `AC_API_KEY_ID`, `AC_API_ISSUER_ID` | A second certificate set and upload key | Repository owner |
| Updates | A new DMG in GitHub Releases | Only through the store | Maintainers |

## The DMG path

The code is there. `macos/scripts/build-app.sh` signs with the hardened runtime
and `macos/scripts/make-dmg.sh` makes the disk image.
`.github/workflows/macos-bootsahi-app-build.yml` notarizes and staples it when
the secrets above exist. What remains:

1. The repository owner joins the program and sets the secrets.
2. A release run must report `developer-id-notarized` in `signing-macos.json`.
3. The DMG must open on a clean Mac without a Gatekeeper override (**not run**).
4. Root for the install backend is still the decision in ADR 0002.

## When to look again

Look again if Apple changes 2.4.5(v), or gives sandboxed apps a public API that
writes a removable disk without root.
