# Native Windows shell: status and cutover

WinUI 3 remains the chosen Windows UI. Linux keeps GTK4/libadwaita.
Main now contains native setup packaging; that does not prove a native release
has shipped or passed its release gates. The latest non-prerelease inspected
on 2026-11-02 was `v0.1.0-alpha.1`, with the older Wails executables.
See [getting started](getting-started.md) for the download distinction.

## Source and evidence boundaries, 2026-11-02

| Phase | Actual state | Remaining work |
|---|---|---|
| A: engine protocol | Go stdio RPC, generated DTOs, authenticated native sessions and one-shot operation grants exist | Full native acceptance is separate from protocol/component tests |
| B: scaffold (#343) | Native projects, authenticated assessment RPC, startup UI tests, and five branded preview packages pass hosted component checks. Each installed package shows its palette and logo and refuses Windows builds before 17763. Windows policy refuses elevation for a standard user, and the shell keeps the branded assessment and the retry ([run 38776425860](https://github.com/tuna-os/wootc/actions/runs/38776425860)) | Interactive UAC consent on the secure desktop, proof on build 17763, and preview release assets (#608). The native E2E now installs the real preview installer in the guest ([run 38888315334](https://github.com/tuna-os/wootc/actions/runs/38888315334)) |
| C: experience (#344) | A read-only startup view, a configuration form, a route for an interrupted install, an install route that needs an engine grant and a confirmation, progress and done views fed by that install session, manage and recovery views whose uninstall and boot repair need their own engine grant in an install session, Linux window views whose VM actions each need an engine grant, UI Automation controls, a screen gallery, and an E2E drive mode (`WOOTC_E2E_DRIVE=1`) that operates these views exist. The GUI E2E can install the native shell in the guest and drive it (`WOOTC_E2E_GUI_FRONTEND=native`, see [Native shell E2E](#native-shell-e2e)). [Run 38857241312](https://github.com/tuna-os/wootc/actions/runs/38857241312) drove a full Windows, deployer, Linux and Windows cycle through it | Consumer screens, VM and migration flows, interactive UAC consent, accessibility, persistence, and the full journey. An unelevated shell with an elevated install engine, installed by the real preview installer, drove a full cycle ([run 38923119161](https://github.com/tuna-os/wootc/actions/runs/38923119161)) |
| D: release (#345) | Issue closed 2026-10-31; source builds branded Inno native setup as the primary artifact; `v0.1.0-alpha.2` retained one legacy artifact | A workflow/package definition is not a clean published native release; inspect retained build, install and removal evidence |
| E: removal (#346) | Wails, its web frontend, the Linux dashboard build and the Playwright GUI tests are removed from source after `v0.1.0-alpha.2` | The shell is the only GUI; text and drive-mode pins now live in the shell tests and `tests/unit` |

This preview candidate retains [run 36328543336](https://github.com/tuna-os/wootc/actions/runs/36328543336).
It tested merge `68e6f452` from head `7aee354`.
The adapter passed 30 tests. Both tests for the UI passed at startup. No test skipped.
The [source and artifact record](experiments/evidence/2026-09-27-native-serving-readiness/hosted-7a/provenance.json) binds those checks.

The tests used the same elevated user. They do not prove interactive UAC or installation.

The UAC refusal test uses `ConsentPromptBehaviorUser=0` for a disposable standard user.
Windows then returns `ERROR_ACCESS_DISABLED_BY_POLICY`, not the `ERROR_CANCELLED` of a No click.
The shell shows both as a refusal. A No click on the secure desktop has no hosted test.
The older Wails assets remain the observed latest non-prerelease download;
main's native release packaging is a separate source fact.

The future preview and results follow the [migration extension plan](specs/migration-extensions.md). Those APIs do not exist in `serve` yet.
Phase 1 must run Linux inside Windows before native promotion.
Carry VM preparation, launch, stop, and resume through the shell.
The [VM-first correction](adr/0004-restore-vm-first-product.md) supersedes the earlier VM deferral.
The [enterprise proposal](specs/enterprise-migration.md) remains optional.

## Keep the engine contract stable

The Go engine owns install, storage, boot, recovery, and uninstall policy.
The shell owns presentation and the current person's choices.
Existing method names and DTO shapes remain stable unless a versioned change replaces them.
Generate C# DTOs from Go and retain protocol goldens.

Keep `wootc.exe install`, `status`, `uninstall`, `recover`, and stdio `serve`
for headless tools and tests. The native GUI uses the authenticated named-pipe
transport and session-scoped authorization described below, not an elevated
stdio child. Transport adapters must not duplicate install logic.

Source layout:

```text
shell/
  Wootc.Shell/                 WinUI application
    Engine/                   authenticated client, generated DTOs
    Branding/                 validated identity and XAML tokens
    ViewModels/               assessment, choices, progress, recovery
    Views/                    native controls and accessible labels
    Drive/                    E2E directives through view-model actions
  Wootc.Shell.Core/            testable state and protocol logic without WinUI
  Wootc.Shell.Tests/           unit/contract tests, including Linux CI
  Wootc.Shell.UiTests/         Windows UI Automation and screenshot evidence
```

## Build dependency and OS evidence

The source pins the Windows App SDK in the `Microsoft.WindowsAppSDK`
package reference of
[`Wootc.Shell.csproj`](../shell/Wootc.Shell/Wootc.Shell.csproj), and the
.NET SDK in `sdk.version` of [`global.json`](../shell/global.json), with
roll-forward disabled. Renovate updates both pins, so this page does not copy
the numbers. Install the exact .NET SDK that `global.json` names to reproduce
the build; another SDK version fails. The application still
targets `net8.0-windows10.0.19041.0`; SDK and target framework are different.
Older hosted runs on this page used earlier pins and do not certify the new
combination or the minimum OS.

The [SDK support contract](https://learn.microsoft.com/en-us/windows/apps/windows-app-sdk/support)
includes backward compatibility to Windows 10 1809, build 17763.
That does not prove wootc works on that OS.
The `net8.0-windows10.0.19041.0` compile target and the minimum runtime
OS are separate settings. Review `TargetPlatformMinVersion` and
`SupportedOSPlatformVersion`, then test the actual native package on the
claimed minimum OS before the user guide adopts that floor.

The completed stdio cleanup and console fixes have tests in
`app/serve_shutdown_test.go` and `app/console_windows_test.go`.
These tests do not supply authentication between native peers or shell acceptance.

## Correct elevation and transport

The old proposal combined `runas` with redirected child stdin/stdout.
That launch model is invalid: `runas` uses ShellExecute, while .NET stream
redirection needs `UseShellExecute=false`.
See [Microsoft's process contract](https://learn.microsoft.com/en-us/dotnet/api/system.diagnostics.processstartinfo.useshellexecute)
and [shell launch verbs](https://learn.microsoft.com/en-us/windows/win32/shell/launch).

The native transport follows this contract:

1. Start the shell without elevation. Show local brand assets and read-only assessment.
2. Request UAC only for an operation that needs it. Launch the engine from its trusted absolute path with `runas`.
3. Retain the engine process handle. Do not redirect its standard streams through ShellExecute.
4. Use a named pipe with a unique local name with explicit ACLs, first-instance protection, and no remote clients.
5. Authenticate both peers against their expected process handles and tokens before any RPC.
6. Derive the source SID and session from the authenticated shell token.
7. Exchange protocol version, build identity, brand identity, and capabilities. Reject incompatible pairs before any mutation.
8. Send existing JSON-RPC messages over that pipe, with bounded message sizes and connection deadlines.

A random pipe name is not authentication.
Do not grant pipe access to all local users to accommodate alternate-admin UAC.
The authenticated source token, elevated token, and selected profile have distinct roles.
If impersonation fails, stop the request; never continue under the privileged token.
See Microsoft's [pipe security](https://learn.microsoft.com/en-us/windows/win32/ipc/named-pipe-security-and-access-rights),
[client process identity](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-getnamedpipeclientprocessid),
and [impersonation contract](https://learn.microsoft.com/en-us/windows/win32/api/namedpipeapi/nf-namedpipeapi-impersonatenamedpipeclient).

On UAC refusal, keep the branded assessment visible with an Allow button.
Do not place passwords, tokens, or unlock keys in process arguments or rendezvous files.
Reject a replaced engine, wrong-session peer, stale endpoint, or replayed handshake.
These checks need native Windows tests before the transport becomes a release path.

## Preserve the original person's identity

The native transport captures and revalidates the original user's token.
Profile collection must use that authority, not a caller's path or username.
The legacy installer now refuses when interactive
identity is unavailable or differs after elevation. `USERPROFILE` or
`WOOTC_*` hints are not an alternate-admin fallback.

Keep user-specific collection in the original unelevated session where possible.
Bind exports to the source SID, profile identity, session, plan, and consent.
Resolve Known Folders through the verified user token when necessary.
Use a separate privileged engine only for operations that need machine access.
See [Known Folder resolution](https://learn.microsoft.com/en-us/windows/win32/api/shlobj_core/nf-shlobj_core-shgetknownfolderpath)
and [DPAPI's user context](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptunprotectdata).

Tests must include a standard user who supplies a different administrator's credentials.
The data preview and exported data must still belong to the original person.
Never use the administrator's browser profile as an automatic fallback.

Decision, 2026-10-16: the first native release refuses an alternative administrator.
A standard user who types another administrator's credentials gets the refusal, not an install.
Support comes after that release, and only with the identity tests above.

Decision, 2026-12-18: the native app installs from a standard account.
The rule is narrow. The engine serves another account's shell only when that
shell's token is a standard account: unsplit, with no Administrators group in
any form. An administrator's shell still refuses another administrator.
The person is captured from the shell's token through pipe impersonation
(`captureNativeOriginalUserFromPipe`) for both sessions. Profile, account name,
known folders and the HKCU program list come from that token or from
`HKEY_USERS\<sid>`. The look, signed-in apps and cloud drive collectors read
only the engine's own account, so they are skipped. The shell cannot open the
administrator's token. It checks the pipe server PID against its retained
runas handle, the session and the protected engine path; the engine checks
its own elevation. After the install, the startup task (SYSTEM) writes
`install\logon-status.json`. Only that account may read it, and nothing but
SYSTEM and Administrators may change it. It holds the verdict word, Continue,
whether the key request still waits for the blue screen, the time and the app
to open. The logon task that runs the engine cannot run in
a standard account, so the install registers one more task, `wootc-logon-open`.
It starts the installed app at that person's logon, as that person, without
elevation and with the argument `--logon-continue`. The app reads the status
before it makes a window, and shows the window only when this Windows start
offers Continue. It never acts by itself. Continue needs a new elevation.
E2E run 51432141609 failed at this reopen before the task existed; the reopen
with the task is unproven.
The prompt counts, the logon route that shows Continue from that file
without elevation, the rejected standing scheduled task and the one engine
process that serves the check and the install are in
[ADR 0006](adr/0006-standard-account-prompt-count.md).
The shell starts the assessment engine with `--then-install`, for a standard
account and for an administrator. That process also serves one new install
session, so the check and the first install cost one prompt by design. A
changed plan needs a new engine and a new prompt.
A standard-account install stages no BitLocker recovery key. With the key,
the Linux root the person gets could open all of drive C:, other accounts
included. Without it, Linux cannot open the Windows drive. The engine takes
this from `engineActsForAnotherPerson` and never from the plan. It removes any
key an earlier install left. It refuses Replace Windows on a BitLocker C:,
and it sends the sentence the confirmation shows in
`NativeInstallGrant.windowsDriveClosed` (`app/standard_account_bitlocker.go`).

## Disconnect, cancel, and recovery

EOF or a crash of the shell must request cancellation. It cannot mean immediate process exit.
The engine must wait for active work to reach a safe boundary and finish cleanup.
A BCD entry needs observed disarm or a persisted recovery result before exit.
A test of disconnect must start an armed operation to prove cleanup.

Keep RPC stdout separate from diagnostics. Logs go to stderr and the protected log directory.
Stdio mode must preserve its supplied handles. Do not attach a console over them.
Bound individual operations; a timeout must not kill a worker mid-mutation and report success.
A reconnect reads durable state and confirms the active run before another install starts.

## Consumer screens and migration

| Surface | Required behavior |
|---|---|
| Assessment | Hardware and space results, chosen distro, clear blocked reasons, help without UAC |
| Migration preview | What will move, what stays linked to Windows, what needs sign-in, space and consent |
| Preparation/install | Observed named stages, cancel behavior, honest errors and elapsed time |
| VM | Prepare the persistent image, open Linux inside Windows, stop/resume, and offer native promotion later |
| Ready | Next reboot, MOK instructions if applicable, Windows return path, migration still owed on Linux |
| Manage | Enter Linux, inspect outcomes, repair, uninstall with preservation choices |
| Recovery | Explain the last failed step and the safe next action from durable state |

The Linux GTK tools own first-login import, target verification, and sign-in guidance.
The Windows shell does not infer successful migration from a completed Linux install.
Expose details progressively; keep the default journey short for a casual user.

On the recovery screen, one click on the remove button opens the install session, then asks for the confirmation.
**Keep Windows only**, **Repair boot** and **Try again** stay disabled until the engine has read the boot configuration.
The screen never opens the session or asks for administrator permission on its own.
The boot check lines and the log lines are in a collapsed **Technical details** area.

The interrupted screen offers only the actions that `GetInstallRecovery` reports.
**Resume installation** goes back to the install form.
If the stopped attempt made a `root.disk` that no deployer used, the new install deletes that file first.
**Try again** and **Repair boot** need the installation details first. The remove button opens the install session itself.

### The steps of "Move This Computer"

The window shows one page at a time, in the order of the Linux and macOS apps.
`Wootc.Shell.Core/MigrateFlow.cs` selects the page and holds its words.
`MigrateFlowTests` tests them.

1. Mode: "Move This Computer to a New System" or "Write a USB Installer", on a
   page of its own, in the words of the Mac and Linux apps. A link that names a mode, and the E2E drive, start after it.
2. System: the list of systems from the engine, with stable systems first.
   The window does not choose a system. Only the `DefaultImage` policy can.
   On a channel that offers only tested systems, the engine also lists the
   brand's untested ones, marked `experimental` and not admitted (#313).
   The **Show untested systems** switch above the list appears only then and
   starts off. Turned on, it shows them with a warning that they have not
   passed an install test, and a plan for one sets `allowExperimental`. The
   engine binds such a plan only to an image it marked `experimental`, and
   `gateScenario` takes only the brand's own untested entries. A trusted
   `images.json`, an organization's image list or a bundled image offers no
   switch.
   A listed system that cannot move onto this PC shows its reason, and Next
   stays off. **Write a USB installer** below the reason opens the writer, with
   that system selected when the writer lists it (#945). When it does not, the
   writer selects nothing and says that the system is not available there. The
   button is absent where policy turns the writer off.
   The list is headed **For This Computer**. Below it, **For a Different
   Computer** leads to the writer, unless the blocked system's own button
   already shows.
3. Apps and appearance: the familiar Windows appearance, and the apps that
   the engine detected on this PC.
4. Account and disk: user name, password, computer name, drive, disk size
   and encryption. Next asks the engine to check the plan.
5. Review: the plan in plain words, the result of the check, and
   **Restart and install**. The confirmation dialog has the same button.
6. Progress: the engine steps, from its `install:progress` events.
7. Done: **Restart now** or **Restart later**, and the way back to Windows.
   If the restart fails, the page shows the error and how to restart Windows by hand.

The steps of a move are numbered 1 to 4, from the system to the review.

The window reads this PC by itself when the mode shows. The read goes on
behind the mode page, and Next shows its result. The read is one
elevation, then the startup status, then the list of systems for a new
installation. These are the calls of the old buttons, in the same order.
The E2E drive uses the same read.

The status page shows the read. When Windows refuses the elevation, the page
offers **Try again**. When the engine finds an installation, the manage page opens, also from the
mode page. **Back** on the status page, the manage page and the USB writer
returns to the mode page.

The **Details** area at the bottom starts closed. It holds the engine status
lines and the buttons **Read startup status**, **Disconnect engine** and
**Read Linux configuration**. The status lines are `ConnectionStatus`,
`StartupRoute`, `StartupObservations`, `WindowsReturnStatus`,
`ConfigurationObservation`, `ImageFacts` and `StorageFacts`. UI Automation
does not show the items of a closed area. The UI tests and the E2E observer
open the area with its expand action first (`Wootc.Shell.UiTests/DetailsArea.cs`).
Each control keeps its AutomationId.

## Write a USB installer

The first screen offers two modes: "Move This Computer to a New System" (the
migration flow above, selected at start) and "Write a USB Installer". Every
brand has both; the TunaOS build is named "Escape Hatch".

The writer's first step is headed **For a Different Computer** and says which
processor type the stick starts, this PC included. **For This Computer**, at the
end of the page, leads back to the move, where the move is allowed.

Under **For a Different Computer**, below the USB stick step, the writer lists
the desktops of the Bootables catalog, grouped by project, with a search box and
a desktop filter, as the Mac app does (#945). A picked system has a page with its
versions. The page stands alone, as on the Mac: the stick step, the list and
**For This Computer** are hidden while it is open, and link and refusal messages
stay. **Back** returns to the row. When **Continue** passes the signature check,
the page closes, with the system selected as the installer image. A failed check
keeps the page open. A USB stick offer also closes it. A `bootables` link's
page still to come does not open after **Continue** on the stick step.
The page has the content and words of the Mac page: the project, the
logo, the name, the summary, **For a Different Computer**, the tag, the version,
the computer type, the desktop, the base, the variant note and the link to the
screenshots. The computer type is a choice when the system has an Intel or AMD
build and an ARM build, and plain text when it has one. The default is Intel or
AMD when the system has it, on every PC. The choice goes as `--platform` to
`check-image` and `build`, and the name of the selected image says **ARM PC**.
A `bootables` link opened before the list has loaded checks the Intel or AMD
build, so it refuses a system with only an ARM build (#946). The
system's colour from its listing is on **Continue**, on the screenshots link and
on the tile behind the letter (`ImageLook.PageLook`). In light and dark, the
button label and the letter read at 4.5:1 on their shade. The link reads at 4.5:1
on the page's card, also while the pointer is over it. With no colour or a refused value, the button and the
link keep the window's colours and the letter's tile is grey. In high contrast,
the page keeps the window's colours and has no tile. Each row of the list has
the same tile behind its letter. **Good First Desktop** is green and **Preview**
is in the caution colour, as on the Mac. The page's **Back** is the only one:
the window's **Back** is hidden while the page is open. **Continue** checks who signed it, and only then makes it the installer
image. An organization or a brand that limits the systems gets no list.
If the Windows writer pictures in the tuna-os/docs install guide change, take
them again from the CI screenshots.

### Comparison with the Mac app (#945)

These pictures were opened and compared:

- Windows run 52980559203, `winui-native-gallery`: `usb-systems`,
  `usb-systems-rows`, `usb-system`, `usb-this-computer`, `system` (the Move list
  with **Show untested systems** off), `writer` and `writer-untested`.
- Mac run 52956783077, `gui-screenshots`: `writer-1-choose`, `writer-2-system`,
  `writer-9-untested-choose` and `writer-10-untested-destination`, with
  `SystemPickerView.swift` and `Brand.swift` for what they do not show.

**Proven** by these pictures: the list has the Mac's title, subtitle, search
words, desktop filter and project groups. Bazzite has the same name, desktop,
base and **Good First Desktop** tag in both lists, and **Preview** is the same
word. The page shows the project, name, summary, **For a Different Computer**,
the computer type, desktop, base and screenshots link, with the system's colour.
No text is cut off except where the window is scrolled. The fixtures differ, so
the summaries differ, and Bazzite has a logo only in the Mac pictures.

The pictures showed three differences, now changed. The look of each change is
**unproven**, because the pictures are older:

- The page had two **Back** buttons.
- A list row drew a bare letter, not a coloured tile.
- The tags had no colour, on the list, the page and the Move list.

Accepted platform differences: native control styling, button placement, tag
shape, no icon beside **For a Different Computer**, a status line instead of a
spinner, the list below the stick step, and the fixed computer type (#946).

Not in any picture, so **unproven**: **Show untested systems** turned on, the
version picker on the page, and a logo on Windows (the gallery loads none).

### A stick from a Bootables listing (#945)

**Proven**: `helper.yml` run 52976446925, job "Intel/AMD stick (Bootables
listing)", passed on `main` at 0c1b52c4 with the default listing
`almalinux/atomic-desktop-gnome`. It builds the installer, writes it to a
file-backed device and verifies the write. It does **not** boot the stick, and
it runs the helper on Linux, not through the Windows app.

The writer never writes anything itself. It runs `tunaos-media-helper.exe`
from beside `Wootc.Shell.exe` as [`helper/PROTOCOL.md`](../../helper/PROTOCOL.md) specifies, always
with `--events PATH --cancel-file PATH` in
`%LOCALAPPDATA%\Escape Hatch\runs`:

1. `catalog`, then `drives --exclude <cache>` (unelevated).
2. The person picks an image and a USB stick and confirms the erase. An
   image that no installation test covers has "not tested" in the list and a
   warning with the reason. An image that failed its test is never listed.
3. `medium --cell REF --out <cache>\staged.img` for a linked cell (the
   manifest must equal the link's `digest`), otherwise
   `build --target ID --out <cache>\staged.iso` (unelevated).
4. `write --iso <staged> --device ID`, elevated with ShellExecute `runas`.

A run succeeds only with a `done` event and exit code 0; `write` must also
report `"verified":true`. Exit 130 is a cancellation; an `error` event's
message is shown as the failure. Cancel creates the cancel file.

`tunaos-media-writer://build?target=…[&cell=…&digest=…]` and `--target ID`
select the writer mode and its image under the protocol's refusal rules.
The production setup (`shell/packaging/setup.iss`) registers the scheme under
`HKLM\Software\Classes\tunaos-media-writer` and removes it on uninstall while
it still names that package's shell. The setup refuses to compile unless the
package directory holds `tunaos-media-helper.exe` and the two engines it runs
from beside itself: `tunaos-media-engine.exe` (ISO builds) and
`tunaos-media-write-medium.exe` (prepared installer images). `build-msi.ps1`
and `build-msix.ps1` refuse the same package.

`tunaos-media-writer://build?bootables=OWNER/ID` runs
`check-image --bootables OWNER/ID` first. When the check passes, the window
selects the listing and names the repository that signed it. The build is
`build --bootables OWNER/ID`.
It also opens the system page that a pick in the list opens. If the check passes
before the list arrives, the page opens with the list, unless the person picked
another system first. A failed or replaced check opens no page. A newer link,
USB stick offer or image choice closes the page that a link opened. Without a
list, there is no page.

The image list ends with the systems that are not bootc images, such as
Vanilla OS (`systems`). `tunaos-media-writer://build?system=ID` selects one of
them (`system --id ID`). The app downloads the project's own installer with
`system --id ID --out PATH` and writes it only when the helper reports
`"verified":true`. The window says where the installer comes from. A stick that
is too small for it cannot be written.

**Use your own image** opens two fields: the image, and the GitHub repository
that must have signed it. They work as in the Linux app
([`linux/README.md`](../../linux/README.md#your-own-image)):
`check-image --image REF --signed-by SIGNER` must pass before the image is
selected, and `build --image REF --signed-by SIGNER` must report the same signer
and digest, or nothing is written. No link can fill in either field. A stick
made this way on a PC is **unproven**: the tests use a fake helper.
A brand with its own `catalog` hides the button. `hideCustomImage` alone does
not: in the released Escape Hatch brand (`tunaos`) it is only about a move of
this computer.

Testable logic lives in `Wootc.Shell.Core/MediaWriter`, with tests in
`Wootc.Shell.Tests` (`MediaHelperClientTests`, `MediaWriterFlowTests`,
`LaunchLinkTests`); the screens are `Wootc.Shell/MediaWriter/MediaWriterView`.

## Organization policy

The shell reads machine policy from `HKLM\SOFTWARE\Policies\<policyKey>`.
The `policyKey` field of the bundled `Branding/brand.json` names the key.
A brand without it uses `wootc`. The shell never reads HKCU.
The engine reads and enforces the same policy on its own. The shell only
changes what the window offers.

- `DisableMigrate` or `DisableWriteMedia` (any nonzero DWORD) disables that
  mode with the text "Turned off by your organization."
- With both set, the window shows only a page that says the organization
  turned off the app.
- With `DisableWriteMedia` set, the window refuses a `tunaos-media-writer://`
  link or `--target` with the same text and selects nothing.
- With `AllowedImages` set, the window refuses a `bootables` or `system`
  link and selects nothing. The writer shows no Bootables list, none of
  the other systems and no fields for an image of your own.
- A brand that names its own `catalog` also has no Bootables list and refuses
  a `bootables` link. A brand without one, such as `tunaos`, has both, also
  with `hideCustomImage`.
- With `hideCustomImage` in the brand, the window refuses a `system` link and
  has none of the other systems.
- The engine's configuration snapshot holds only the images that match
  `AllowedImages`. The shell shows that list and selects `DefaultImage` when
  the list holds it.
- `DiskSizeGB` replaces the size control with a line that states the size.
- Any policy shows the notice "Managed by your organization."

`Wootc.Shell.Core/OrganizationPolicy.cs` holds the parser and the mode
decision, with tests in `OrganizationPolicyTests`. The registry reader is
`Wootc.Shell/RegistryPolicySource.cs`.

## Native distro identity

The same brand config must reach the shell, engine, setup package, and Apps entry.
UAC names the engine's publisher, so shell-only identity is insufficient.
Bundle local assets for the brand after validation for startup and UAC refusal.
Translate palette, typeface, logos, title, and support links into native resources.
CSS is not a native theme contract; document which custom layouts lack support.

The preview translates the palette and the existing `logo.svg` into native resources.
Contrast must pass WCAG limits, and high contrast keeps the system palette.
Each brand supplies its font as WOFF2. XAML cannot load that format, so the preview uses the system font.

Decision, 2026-10-16: the native shell uses the Windows system font for every brand.
No brand ships a font licence that allows redistribution in a desktop package.
A brand can add a native font later only as TTF or OTF with its licence file.
Gradients and radii from `theme.css` have no native equivalent.
Use the distro config from the adoption work, with versioned extensions.

Use standard Windows controls, light/dark themes, and a high-contrast fallback.
Mica and animation are optional. They cannot be prerequisites on older GPUs.

### Vendor-neutral identity

Decision, 2026-12-18: Escape Hatch is vendor-neutral, so it can be the way anyone tries Linux.
The systems it offers come from the Bootables catalog. No system is the app's own.

A brand with no `catalog` of its own is vendor-neutral. The shipped `tunaos` build and `wootc` are.
`BrandIdentity` in the core library decides this, and the shell follows it.

- The header shows the app's name and a neutral mark in the Windows accent colour.
  The line under the name says what the app does until a person picks a system.
- After a pick, that line, the mark's letter and the title bar's subtitle name the picked system.
- On the USB writer's screens, the line says that the app is making a USB stick, and no system picked for a move shows.
- The install and done pages name the picked system, not the brand's distribution.
- The manage page, the virtual machine page and the done page's way back say "Linux".
  They may not know which system is installed, and the way back names the manage page's button.
  `BrandIdentity.ForScreens` gives these screens their text. The engine and the boot menu keep the brand as it is.
- A neutral brand's own palette is not applied. Until a person picks a system, the window keeps their Windows accent colour.
- After a pick, the accent follows the picked system's brand colour from its Bootables listing (`ImageLook`).
  The shade moves darker under white text in light mode and lighter under black text in dark mode, until the text reaches 4.5:1.
  A system with no colour keeps the Windows accent. High contrast keeps the system palette.
- Each system in the list has a tile with its official logo, loaded from the link in its Bootables listing.
  The header mark shows the picked system's logo the same way. The app ships no logo.
  A link must be https on raw.githubusercontent.com and end in `.svg` or `.png`. A file over 1 MB, an SVG with a script or an outside link, or a failed download leaves the tile with the first letter of the name.
  A listing's `logoDark` is used in dark mode. `catalog/README.md`, "Logos and colours", says where the fields come from.

A brand that names its own catalog, such as `bluefin`, is one vendor's installer.
It keeps its name, logo and palette on every screen, as before.

The window uses the WinUI `TitleBar` control with `ExtendsContentIntoTitleBar`.
Its title is the whole window title, because Windows names the window by what the title bar shows.
It is the brand's `productName`; the screen gallery build adds its own suffix.
The card is centred with a maximum width of 760 epx, and the main action of each step sits at the right.

- The window opens wide enough for the card at the display's scale, centred in the work area (`WindowPlacement`).
- `app.manifest` declares per-monitor DPI awareness (PerMonitorV2), so text stays sharp at 125% and other fractional scales.
- The executable, the window, the taskbar and the title bar show the app icon: the brand's `icon.ico`, else the app icon (`app/build/windows/icon.ico`).
- The list of systems scrolls inside its own box, at most 360 epx high, so the options and **Next** stay on screen.
- A wheel turn that no scrolling control takes scrolls the page, so the wheel keeps working wherever the pointer is.

### Fluent design rules

The shell follows the [design guidance for Windows apps](https://learn.microsoft.com/windows/apps/design/).
The audit of 2026-12-05 applied these rules. Keep them in new screens.

- Text uses a style of the type ramp, for example `SubtitleTextBlockStyle` for a page title.
  Do not set `FontSize` or `FontWeight` on a `TextBlock`.
- Secondary text uses the `TextFillColorSecondaryBrush` theme brush, not an opacity.
  A list item is the one exception, because a foreground breaks its selected state in high contrast.
- Each gap is on the 4 epx grid. Buttons in a row are 8 epx apart. Sections are 12 or 16 epx apart.
- The window uses Mica only where `MicaController.IsSupported()` is true.
  The card uses the `LayerFillColorDefaultBrush` and `CardStrokeColorDefaultBrush` theme brushes.
- A notice or a warning is an `InfoBar`. An error in a form stays as text next to the form.
- A `ContentDialog` made in code uses `DefaultContentDialogStyle`.
  Its primary button names the action. It never says "OK".
- Visible text is in sentence case and in plain words.
  Image names, checksums and engine states go in the Details area or in a tooltip.
Test keyboard-only use, screen readers, large text, DPI changes, and reduced motion.
Target 1366×768 and low-memory machines as explicit test cohorts.

## Packaging and offline proof

Phase D's **source workflow** makes native shell setup the primary artifact:
each eligible brand builds `<Product>-Installer-Setup.exe` through the Inno
wrapper; the generic name is `wootc-Installer-Setup.exe`. The first native
release also retains `wootc-legacy.exe` as a Wails download. These names
describe packages on main, not assets present in `v0.1.0-alpha.1`.

Keep the Go engine beside the shell and retain the standalone headless asset.
The native package embeds the public key for release verification. The package
workflow attaches `native-SHA256SUMS` beside the setup assets.
Package cleanup and Linux uninstall need separate, clearly named ownership.

The install does not depend on an external runtime after it arms.
Recovery tasks run the protected engine from the installed native bundle.
The Apps entry for the Linux install uses that bundle too. Shell removal does
not remove Linux data or silently change headless ownership.
The setup installer refuses an existing destination; an upgrade must remove
the prior native package first. Do not remove Linux data merely because a
user removes the shell.

Pin .NET, Windows App SDK, and build-tool versions before you change the package.
The self-contained settings for .NET and Windows App SDK are separate.

A guide from Microsoft describes support for single files in specific
configurations. Another guide still describes limitations. Do not make an
unconditional single-file promise.
Prove the chosen setup artifact on a clean offline VM with neither runtime
preinstalled.
See the [unpackaged guide](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/unpackage-winui-app)
and [self-contained deployment](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/self-contained-deploy/deploy-self-contained-apps).

Derive the Windows minimum from the chosen SDK, .NET runtime, and project configuration.
Do not infer it only from the minimum for Windows App SDK.
Test Windows 10 and 11 before a change to the product requirements.

MSIX still needs a proven distribution path. Code signatures need one too.
The checked-in winget manifest targets Inno setup; package review/publication
is a separate prerequisite, not proof that `winget install` works today.
A native UI does not remove SmartScreen or code-signature requirements.

In production, the native engine will use the exact shim bytes from the release for Secure Boot provenance.
It also uses the key that signed them and the matching source commit.
It uses `shell/packaging/release-metadata.py`, not an empty/handwritten authority list.
The package Publisher uses `packaging/brand.py`'s effective identity (including
unapproved-brand distributor identity); installed-package checks retain
`publisher-observations.json`. Component fixtures and package assertions still
do not prove firmware trust or how Apps appears on a fresh machine.

The native plan displays the complete Windows-directory → editable Linux-user
map and warnings. An edit discards an earlier grant and needs a new check.
Final confirmation repeats the map that the engine granted.
The UI no longer offers unsupported TPM encryption for root; the native default is `none`.
Hardware warnings remain visible during progress and on Done.

The dedicated `native-proof / native-shell GUI acceptance` E2E job will record
observations from UI Automation/CopyFromScreen before the confirmation button.
It independently compares displayed boot evidence with Linux QGA and the
current Windows boot identity. It retains
`native-gui-soak-proof-<run>-<attempt>` and
`native-shell-build-<run>-<attempt>` artifacts.

This source verification path does **not** prove a new native cycle passed.
It does not qualify an RC or start or complete a thirty-day soak.

## Screen gallery

The gallery is a separate build of the shell (`-p:NativeGallery=true`).
It uses recorded fixtures in `shell/Wootc.Shell.Gallery` in place of the engine, and it starts no engine process.
It cannot install, remove, repair, restart Windows, or run a VM.
A confirmed install in the gallery only replays a recorded `install:progress` stream: a success, or a failure in the `install-failed` scene.
The USB sticks in the gallery are recorded, and a USB write only replays progress: it touches no disk.
The `usb-` screens come from a second gallery build with the released brand
(`-p:NativeBrandId=tunaos`); the install guide takes its Windows USB writer
pictures from them.
The shipped preview never references the gallery project or its fixtures.

The `native-build` job drives the gallery with UI Automation through each screen.
The test reaches each screen and starts each action with the keyboard only.
Each control that gets focus must have an accessible name.
One screen is also shown with the Windows high-contrast setting on.
The screens are `startup` (the mode page), `system`, `apps`, `account`, `review`,
`install-confirm`, `progress`, `done-mok-guide`, `done`,
`done-restart-failed` (the gallery refuses the restart),
`install-failed` (the install stopped with an error, with ✖ at the failed step and Back in place of Cancel),
`install-failed-help` (its Get Help dialog: the draft, Make a Report, Open on GitHub and Save Draft),
`install-failed-report` (the report preview that Make a Report opens: the text, Save… and Open on GitHub),
`writer` and `writer-untested` (the USB installer, with a tested and an untested
image), `usb-start`, `usb-choose`, `usb-own-image` (the fields for an image that you name), `usb-this-computer`, `usb-systems` (the top of
the Bootables list), `usb-systems-rows` (its project groups, with a preview),
`usb-system` (the page of one system), `usb-confirm`, `usb-building`,
`usb-writing` and `usb-done` (a whole USB write), `interrupted` (with Details open),
`manage`, `manage-uninstall-confirm`, `linux-window` (the manage page with
`WOOTC_EXPERIMENTAL_VM=1`), `recovery`,
`recovery-help` (its Get Help dialog, as on `install-failed-help`) and
`startup-high-contrast` (the system step).
The screenshots and `gallery.json` are in the `winui-native-gallery` artifact, not in git.

**Make a Report** (#1136). The Get Help dialog, the install failure page and
the USB writer's failure screens (catalog not read, write failed) offer a
scrubbed report. `DiagnosticReport` in `Wootc.Shell.Core` builds it for the three
paths: a live install, a stopped installation or failed action found at startup,
and the USB writer. It holds the app version, Windows version and architecture,
the mode (`move`, `maintenance` or `write-usb`), the step reached, the preflight,
grant and boot-check results (`not-run` when there are none), error codes and
messages, and the last detail lines. The window shows the exact text, the person
reads it, and **Save…** writes it as `escape-hatch-report.txt`. Nothing is sent
from the app: the person attaches the file to the public issue that **Open on
GitHub** opens. `DiagnosticReport.Scrub` mirrors `app/bundle_scrub.go` and the
Linux report. It redacts passwords, tokens, keys, session cookies, BitLocker
recovery keys, URL credentials (whatever characters the password holds), queries
and fragments, SIDs, MAC and IP addresses, UUIDs, email addresses, profile paths,
and the names of the person and the computer: the Windows and Linux account and
computer names the person typed, the full name and the names in the deployer's
log lines. For an image that the person typed (**Use your own image**), the USB writer
report shows `own image (name not shown)`, and removes the image, the signer
repository and their parts from the error and the detail lines. `DiagnosticReportTests` plant
fake secrets and check that none survives. These tests are unproven until CI's
`Core startup contract` job runs them. The dialogs and the
`install-failed-report` screenshot are unproven until the gallery runs in CI.
After a failed run, `failure.png` in the same artifact shows the window at the failure.

## Native shell E2E

`run-e2e.sh --gui-install` with `WOOTC_E2E_GUI_FRONTEND=native` drives the native shell instead of the Wails app.
`e2e-hosted.yml` takes it as `gui_frontend: native`. `e2e-gui.yml` and `e2e-nightly.yml` offer it as a dispatch input.

1. A Windows job publishes the shell with the run's commit as `NativeBuildId` and the image's brand as `NativeBrandId`.
   It is the preview build. Each step refuses the gallery build (`-p:NativeGallery=true`).
2. At the same time, a Linux job (`native-engine`) builds `wootc-engine.exe` with the same build and brand identity.
   The engine also carries the public half of the run's manifest key.
   The job builds the boot artifacts, signs their `SHA256SUMS` with that key, and deletes the seed (`tests/e2e/build-boot-artifacts.sh`).
   Thus the seed of the manifest key stays in this job.
3. A second Windows job (`native-installer`) puts the shell and the engine together.
   `tests/e2e/native-package.py` writes `native-package.json`, as `shell/packaging/write-manifest.ps1` does for the preview installer.
   The job then compiles both Inno packages around them.
   The production `setup.iss` output is `<Product>-Installer-Setup.exe`.
   The `preview.iss` output remains the disposable GUI-package proof. It uses
   the pinned compiler through `shell/packaging/compile-preview.ps1`, the same
   script that `winui-preview.yml` uses.
   The E2E job starts after these three jobs (`needs:`), so no job holds a runner while it waits.
   It checks its copy of the package against the manifest, and the signature of the boot artifacts.
4. Before reboot, `setup-wootc.ps1` silently runs the production setup from
   the OEM payload. It stages the protected engine for recovery and status.
   The GUI path copies the preview installer separately. It compares the digest
   and runs the installer with `/VERYSILENT /SUPPRESSMSGBOXES`.
   It installs to `Program Files\wootc Native Preview\<brand>\bundle` with
   the Program Files ACLs that the shell and the engine need. The check needs
   the manifest file count, both binary digests, the Inno uninstall entry, and
   one uninstaller.
   `WOOTC_E2E_NATIVE_INSTALLER=robocopy` copies the preview package instead.
   The workflow selects this fallback if the runner cannot download the pinned
   compiler. We do not claim the production setup in that fallback. The run
   then shows a warning and names the method.
5. `WOOTC_E2E_DRIVE=1` and `WOOTC_PRELOAD=0` are set machine-wide, because the engine starts through `runas` and need not inherit the shell's environment.
   `ConsentPromptBehaviorAdmin=0` makes each engine elevation non-interactive: startup, whose engine also serves the first plan check and install, then one for each later plan check.
6. The shell starts unelevated: from a `/RL LIMITED` task as the autologged administrator (`WOOTC_E2E_NATIVE_UNELEVATED=1`, the default; `0` restores `/RL HIGHEST`).
   A guest probe reads each token's integrity level and elevation.
   The ledger then needs `native-shell-unelevated` (shell at medium, 0x2000, not elevated, from the package).
   It also needs `native-engine-elevated` (the engine that serves, or can serve, the install session: `--then-install` or `--purpose install`, at high, 0x3000, elevated, for the shell's own user, from the package).
   The single-instance check must find exactly one `Wootc.Shell.exe` from that package directory and no Wails app.
   A native run also needs a `native-shell` assertion, so the ledger never records a native green as a Wails one.

`ConsentPromptBehaviorAdmin=0` elevates an administrator without a prompt.
So this E2E does not prove interactive consent on the secure desktop, a No click, or a standard user who types an administrator's credentials.
The alternative-administrator flow stays refused (decision above).

[Run 38888315334](https://github.com/tuna-os/wootc/actions/runs/38888315334) ran the real installer for bluefin in the guest.
It passed the handoff, the compile, the silent install and every check in step 4.
Its unelevated launch then never started the shell.
The task read its launcher from `C:\wootc`, whose state ACL allows only SYSTEM and Administrators, and a limited token holds Administrators deny-only.
The unelevated launcher now lives in `C:\ProgramData\wootc-e2e-launch`, which Users can read and only SYSTEM and Administrators can change.

[Run 38902999307](https://github.com/tuna-os/wootc/actions/runs/38902999307) proved the unelevated split for bluefin.
The shell ran unelevated at medium integrity (0x2000).
The configuration engine and the install engine ran at high integrity (0x3000), elevated through `runas`, for the same user.
The plan check then refused the plan. The form kept the 40 GB default on a drive with 58 GB free, beside a 22 GB reserve.
The form now reads that reserve with `GetNativeInstallSpace` and lowers the disk size to fit, as the Wails launchpad does.

[Run 38923119161](https://github.com/tuna-os/wootc/actions/runs/38923119161) passed a full Windows, deployer, Linux and Windows cycle for bluefin with all three proofs.
The shell came from the real preview installer and started unelevated from a `/RL LIMITED` task.
The install engine ran elevated through `runas` for the same user.
[Run 38931058878](https://github.com/tuna-os/wootc/actions/runs/38931058878) passed the same cycle for bazzite, with the same three proofs.
MokManager enrolled the key, and the form chose a 35 GB disk on 59 GB free.
The form lowered the 40 GB default to 35 GB beside the 22 GB reserve on a drive with 58 GB free.

The plan check has a known time risk.
The shell waits 110 seconds for `PrepareNativeInstall`.
In that time the engine reads the system once and observes the storage twice, with a limit of 40 seconds for each observation.
The second observation also selects the state root again, and the grant contract needs it, so the check keeps both.
For an image with a GPU warning rule, the engine then lists the Plug and Play devices for `graphicsWarnings`.
This read has a limit of 10 seconds, and then the engine ends its PowerShell process.
If the list is not complete, the grant warns that the graphics card was not checked, and the plan stays valid.
The time of this read on Windows is not measured.
Run 38857241312 passed, but it did not record the margin.
If a slow disk causes a timeout, measure each part before you change a limit.

The shell waits 110 seconds for `ConfirmNativeInstall`.
In that time the engine observes the storage again, and `StartInstall` validates the plan again.
This validation reads only the plan facts and does not analyze the defragmentation of C:.
In native gate probe 44764569187, the plan check took about 85 seconds.
A wait of 60 seconds for the confirmation then stopped the install with a cancellation error.

### Drive reports during the plan check

In runs 38923119161 and 38931058878 the harness read no drive report for about two minutes.
The silence started when the directive arrived and stopped at the progress screen (126 seconds for bluefin, 86 seconds for bazzite).
The state file did not exist in that time, so the shell wrote no report at all.
The engine and the window were not at fault:

- The tick that clicked Install waited for the whole plan check, which is a second elevation and then `PrepareNativeInstall`.
  The window starts no tick while one runs, so no tick reported until the install started.
- Before the click, the drive channel does not wait behind `GetNativeInstallSpace`.
  The configuration engine answers one request at a time, so the shell dropped the reports of those ticks.
  This read is limited to 20 seconds for the registry.

The drive loop now starts the click and does not wait for it.
Each tick reports the form while the check runs, and the next tick after the answer records the outcome.
During the check, `installBtnDisabled` is null: the engine has not accepted or refused the clicked plan yet.
The hint gives the check's elapsed time, and the harness writes each new hint to the log.
`report-install-checking.json` holds this report for the shell, the engine and the harness.

A person also waits for the plan check.
The window shows a busy bar and the elapsed time of the check, once each second.
The shell now reads and hashes its package on a worker thread, not on the window thread, before each engine connection.

### Hosted plan check

On the hosted runner, the UI test of the installed preview tries each image on each volume that the engine observes.
A plan needs space for the Linux disk (20 GB at least) and for the image's unpack area (22 GB at least) on one drive.
The engine offers only an NTFS basic-data partition on a GPT disk.
The hosted runner had 28 GB free on C: (run 38908347372), and no other volume gave a plan.
So the test cannot check a plan with the engine there.
It checks the form's space refusal against the drive's real free space, and it logs the observed volumes.

`test-installed-preview.ps1` also logs each fixed volume with its file system, partition style and free space.

Only the native VM E2E (`gui_frontend: native`) exercises the engine plan check.
The test does not change the free space or the reserve.
If a runner gives a volume that holds a plan, the test checks that plan with the engine automatically.

The job does not free space on C:.
In a trial, the job removed the toolchains that it does not use. That took about seven minutes, and C: then had 49 GB free.
That time is too much for each branded package job.
## Evidence before cutover

| Gate | Evidence |
|---|---|
| Transport | Native authenticated-peer tests; refusal of wrong SID/session/process; cancellation during mutation |
| Build | Windows CI builds and packages every eligible brand; generated DTOs remain current |
| UI parity | Real controls, screenshots, accessible names, keyboard flow, truthful blocked reasons |
| Drive contract | Existing `e2e-drive.json` directives operate view-models; image mismatch fails closed; an install directive must name its target volume (`storageId`: an engine storage id or a drive letter such as `C:`), and a missing, unknown or ambiguous target is refused as a drive error. Optional `windowsLook` (boolean) sets the Windows look checkbox; absent keeps the engine default. Optional `flatpaks` (array of at most 64 Flatpak IDs) is the exact set of checked apps; absent keeps every detected app checked. An ID the engine did not detect, or an ID named two times, is refused as a drive error that names the ID. Optional `luksPassphrase` goes with `encryption` `luks-passphrase`; it is private, as `password` is |
| Migration | Same plan/result fixtures on native Windows and GTK; partial results and retry stay visible |
| Deployment | Shell-driven Windows → deployer → Linux → Windows cycle, including offline and BitLocker cohorts |
| Recovery | Kill shell at safe test points; cancel; restart; inspect durable state; repair; uninstall |
| Consumer hardware | Low memory, slow disk, older GPU, high DPI, no development tools or WebView2 |
| Distribution | Own metadata/icons, clean-machine setup and removal, retained matching boot artifacts |

Carry engine evidence only for unchanged code and contracts.
Native UI, transport, identity, setup, and accessibility need new evidence.
Do not mark a matrix cell green from a Wails run after the shell cutover.
Track this rule with #357 and the [release ladder](milestones.md).
Retain the legacy build until a native release passes its gates, before phase E removes it.

## Current stdio protocol reference

### Purpose, launch and connection

`wootc.exe serve` is a headless adapter to the same Go engine used by the
installer. It is a child-process **stdin/stdout** protocol, not an HTTP server:
there is no TCP port, URL, REST endpoint, or listener option. It does not open
the GUI. `serve` defines no command-specific flags; additional arguments are
not a supported configuration API. Use a trusted matching engine build.

For a read-only protocol probe in PowerShell:

```powershell
$requests = @(
  '{"jsonrpc":"2.0","id":1,"method":"GetStatus"}'
  '{"jsonrpc":"2.0","id":2,"method":"Shutdown"}'
)
$requests | & .\wootc.exe serve 2> .\serve-stderr.log
```

Use the engine executable's actual path/name if your package calls it
`wootc-engine.exe`. The child must inherit or have explicitly redirected
stdin/stdout; drain stdout and stderr independently. Do not use `runas`
with redirected standard streams. The consumer native shell uses the
authenticated named-pipe launcher, identity handshake, and configuration or
install sessions instead. A random pipe name, a supplied username, or a
successful stdio probe does not authorize a native session.

**Safety:** stdio is a trusted automation interface, not an untrusted local
service. `StartInstall`, reboot, uninstall, defrag and VM actions can change the
machine. Elevation, protected state and all engine preconditions still apply.
Do not use examples that change the machine on a development workstation.

### Framing, responses and lifetime

- Write one JSON object per line as UTF-8. End each line with LF; the reader also accepts CRLF.
  The reader will ignore blank lines. It does not support batches for JSON-RPC or `Content-Length`.
  The current reader limit is 10 MiB per line; use small requests.
- Request envelope:
  `{"jsonrpc":"2.0","id":1,"method":"GetStatus","params":null}`.
  Method names are case-sensitive. Use a unique string or integer `id`.
  Omit `params` for parameterless methods. Native read methods reject any
  non-null params, even `{}`.
- Success: `{"jsonrpc":"2.0","id":1,"result":...}`.
  Void methods return `result:null`. Errors have `error` instead of `result`:
  `{"jsonrpc":"2.0","id":1,"error":{"code":-32601,"message":"..."}}`.
  `error.data` is optional; configuration errors can carry diagnostic data.
- This adapter responds with `id:null` when the request has no `id`; do not
  rely on JSON-RPC client-notification silence. Malformed JSON uses `id:null`.
  Legacy calls will generally accept a property that they do not recognize in a JSON object.
  Native plan and confirmation decoders are deliberately stricter.
- `-32700`: JSON decode failed.
- `-32600`: missing/wrong `"2.0"` or empty method.
- `-32601`: unknown method or unavailable in this session.
- `-32602`: malformed params.
- `-32603`: engine failure, policy refusal, changed observations, or unavailable capability.
  Treat messages as display text, not stable machine-readable codes.
  An error is not a success receipt.
- Dispatch is sequential, but workers for installs and VMs can emit events asynchronously.
  Responses and events can alternate. Route responses by `id` and events
  by `method`, never by line position.
- `StartInstall`/`PrepareVM` acceptance does not mean work finished. Read
  `GetStatus` or VM state and events. `CancelInstall` requests cancellation;
  `null` does not prove cleanup has completed.
- `Shutdown` responds with `null` and ends the loop; EOF also ends it.
  When the transport closes, the engine shuts down VMs and cancels/cleans up installs.
  The engine waits for safe cleanup; its 30-second install warning is **not** a
  deadline after which it kills the worker. Drain stderr until process exit.

  Exit 0 means the loop in the server ended normally. It does not mean an install succeeded.
  A reader error returns exit 1.

### Session availability

The method list below is a union, not a promise that every transport accepts
every method:

| Session | Allowed surface |
|---|---|
| Legacy stdio `serve` | Legacy methods below; native configuration, grants, maintenance, `InspectBoot` and native VM methods are unavailable |
| Native assessment | `GetStatus`, `GetLastRun`, `GetRecoveryVerdict`, `GetInstallRecovery`; a configuration-capable session additionally permits `GetNativeConfiguration`, `GetNativeInstallSpace`, `GetManagedPolicy` and the three E2E drive methods |
| Native install-purpose | `GetStatus`, `CancelInstall`, `Shutdown`, grants/confirmations for install, maintenance and VM, plus `GetUninstallInfo`, `InspectBoot`, `GetNativeVMStatus`; `Reboot` only after this session's own successful completed install |

The trusted transport selects these capabilities. A field in JSON cannot
upgrade an assessment session. E2E drive calls remain inert unless the **engine's**
environment enables `WOOTC_E2E_DRIVE=1`; this is a test facility, not a
consumer automation API.

### Methods

| Method | Params | Result |
|---|---|---|
| `GetSupportPolicy` | — | `SupportPolicy` |
| `GetSystemInfo` | — | `SystemInfo` |
| `GetBranding` | — | `Branding` |
| `GetReleaseNotice` | — | `ReleaseNotice` (optional newer release) |
| `GetImages` | — | `[]Image` |
| `GetInstallSteps` | — | `[]StepDefinition` |
| `GetNativeConfiguration` | — | `NativeConfigurationSnapshot` |
| `GetNativeInstallSpace` | image and drive of the last configuration read | `InstallSpace` (configuration session only; the space the image needs beside its disk) |
| `GetManagedPolicy` | — | `ManagedPolicy` (the effective Group Policy, no secrets; see `docs/group-policy.md`) |
| `GetSessionCandidates` | — | `[]SessionCandidate` (detection/consent choices, no token material) |
| `StartInstall` | `InstallConfig` | `null` or error |
| `PrepareNativeInstall` | `InstallConfig` | `NativeInstallGrant` (install session only; one plan for each session) |
| `ConfirmNativeInstall` | intent confirmation | `null` or error (install session only; the first attempt uses the intent) |
| `CancelInstall` | — | `null` |
| `GetStatus` | — | `InstallStatus` |
| `DefragDrive` | — | `null` |
| `Reboot` | — | `null` |
| `ExistingInstallFound` | — | `bool` |
| `GetUninstallInfo` | — | `UninstallInfo` |
| `UninstallWith` | `UninstallOptions` | `null`, or a notice string for the person (an Apps entry that was kept) |
| `InspectBoot` | — | `BootRepairReport` (install session only; saves an evidence bundle, changes no boot entry) |
| `PrepareNativeMaintenance` | `NativeMaintenancePlan` | `NativeMaintenanceGrant` (install session only; one plan for each session) |
| `ConfirmNativeMaintenance` | intent confirmation | `null`, a notice string for the person, or error (install session only; the first attempt uses the intent) |
| `GetNativeVMStatus` | — | `NativeVMStatus` (install session only; no paths, process IDs or runtime hashes) |
| `PrepareNativeVMAction` | `NativeVMPlan` | `NativeVMGrant` (install session only; one pending VM action at a time) |
| `ConfirmNativeVMAction` | intent confirmation | `null` or error (install session only; the first attempt uses the intent) |
| `BootIntoLinux` | — | `null` |
| `GetLastRun` | — | `LifecycleState` |
| `GetRecoveryVerdict` | — | `RecoveryVerdict` |
| `GetInstallRecovery` | — | `InstallRecoverySummary` (class, safe actions and engine text; no evidence or step error) |
| `E2EDriveDirective` | — | `string` (empty unless the engine runs with `WOOTC_E2E_DRIVE=1`; native shell: configuration session only) |
| `E2EDriveReport` | `string` | `null` (written only when bound to the current directive; native shell: configuration session only) |
| `E2EDriveReady` | `string` | `null` (first-render marker, bound to no directive; native shell: configuration session only) |
| `GetVMCapability` | — | `VMCapability` (signed runtime and persistent disk availability) |
| `GetFreshVMCapability` | — | `VMCapability` (signed runtime and helper availability) |
| `GetVMState` | — | `VMState` (disk lifecycle, not desktop proof) |
| `TryInVMFresh` | image string | `null` or error; refuses preparation without account details |
| `InstallVMRuntime` | — | `null` or error; acquire this release's signed runtime, no replacement of an existing runtime |
| `PrepareVM` | `VMInstallConfig` | `null` or error; prepare the persistent account/disk, then launch |
| `BootInVM` | — | `null` or error; restart the verified stopped disk |
| `StopVM` | — | `null` or error; request guest shutdown, retain ownership until actual exit |
| `ForceStopVM` | — | `null` or error; forced stop requires recovery before reuse |
| `Shutdown` | — | `null`; stop the loop, then complete cleanup |

Notifications use `install:progress` and `vm:progress`.
The native shell uses the versioned VM contract (`NativeVMStatus`, `NativeVMPlan` and `NativeVMGrant`) in an install session.
Each VM action that changes state needs its own engine grant, and each grant is used once.
The legacy VM methods stay for the legacy app.
The shell hides its Linux window panel, because [Phase 1 is unproven](status.md#phase-1-linux-inside-windows).
To show the panel on the review page and for an existing installation, start the shell with `WOOTC_EXPERIMENTAL_VM=1` in its environment.
The recovery and interrupted screens never show it.

### Parameter schemas

Use JSON field names, not Go/C# property names. Integers must be JSON numbers,
booleans JSON booleans, and passwords strings. Never log request payloads.

| Type/call | JSON object fields and constraints |
|---|---|
| `InstallConfig` / `StartInstall` | `imageRef:string`, `diskSizeGB:integer`, `username:string`, `password:string`, `hostname:string`, `bootloader:string` (`auto`, `grub2`, `systemd-boot`), `composeFs:boolean`, `storageDrive:string` (letter without colon; legacy empty means C), `encryption:string` (`none`, `luks-passphrase`, or currently refused `tpm2-luks`), `luksPassphrase:string` (required for `luks-passphrase`; no control characters), `windowsLook:boolean`, `flatpaks:array<string>` (checked detected apps; each must be in the engine's own detection, no duplicates, at most 64; empty installs none); optional `replaceWindows:boolean` is the "Replace Windows" choice (absent means false: install beside Windows); optional `switchKeep:boolean` is **Switch now, keep the old system** (absent means false: Windows stays the default start), refused where `switchKeepOffered` is false, with BitLocker on drive C:, or with `replaceWindows`; optional `allowExperimental:boolean` is the **Show untested systems** choice (absent means false), and lets the plan name an image that the engine marked `experimental`; optional `sessionConsent:object<string,boolean>` is per-app opt-in, optional `profileAccounts:array<ProfileAccount>` is the reviewed complete mapping, optional `faultInject:string` is a test-only boundary |
| `PrepareNativeInstall` | Same install object **except** `sessionConsent` and `faultInject` are forbidden. Object only, at most 16 KiB; unknown/duplicate/null fields and values of the wrong type refused. The shell sends `replaceWindows`, `switchKeep` and `allowExperimental` only when true. Nonempty image, username, password and storage drive and positive disk size required. Admission further checks policy, image and physical storage observations |
| `ProfileAccount` | `{"windowsDir":"<observed raw profile directory>","linuxUser":"<reviewed account name>"}`; only Linux account names are editable, all discovered profiles must remain represented, and duplicates/invalid/reserved names refuse |
| `GetNativeInstallSpace` | `{"imageRef":"<observed ref>","storageDrive":"C"}`; must name one admitted image/drive from the last configuration read |
| `UninstallOptions` | `{"deleteRootDisk":false,"removePartition":false}`; destructive choices remain subject to engine ownership and safety checks |
| `NativeMaintenancePlan` | `action:string`: `uninstall`, `repair-boot`, `restore-windows-boot`, `try-again`, `boot-linux`, or `move-linux`; `deleteRootDisk:boolean`, `removePartition:boolean`, `removeLinux:boolean` apply only to uninstall; `removeLinux` needs `removePartition` and a Linux that moved into its own space (`linuxInRoom`) |
| `VMInstallConfig` / `PrepareVM` | `{"imageRef":"<ref>","username":"<Linux user>","password":"<secret>"}`; no implied encryption, Windows-look or session-migration options |
| `NativeVMPlan` | `action:string`: `install-runtime`, `prepare`, `boot`, `stop`, `force-stop`; only `prepare` includes `imageRef:string`, `username:string`, `password:string` |
| `TryInVMFresh`, `E2EDriveReport`, `E2EDriveReady` | String params; report/ready accept serialized report text, not an arbitrary JSON report object |

Legacy object parameters also accept `[object]`, using only the first element.
Legacy string params accept a string, `[string]`, or `{"state":"..."}` /
`{"report":"..."}`. New clients should send the direct object or string;
native plan/confirmation contracts do **not** accept positional arrays.

The native install grant returns `schemaVersion`, `session`, `brandId`,
`intentId`, admitted `imageRef`, `storageDrive`, `diskSizeGB`, `encryption`,
`bitLockerOn`, `bitLockerRecoveryKeyWarning`, `fastStartupOn`, and
`secureBootChainWarning`, `profileAccounts`, `profileWarnings` and
`graphicsWarnings` (GPU warnings for the image; they refuse nothing). It adds
`replaceWindows`, `switchKeep` and `windowsDriveClosed` only when they apply. Display the
engine's grant and mapping before confirmation; do not manufacture a grant
from the form. Confirmation is:

```json
{"jsonrpc":"2.0","id":12,"method":"ConfirmNativeInstall","params":{"kind":"confirm-install","protocolVersion":1,"session":"<grant.session>","brandId":"<grant.brandId>","intentId":"<grant.intentId>"}}
```

Maintenance/VM confirmations have the same fields that bind the grant, plus the granted
`action`. They use `kind:"confirm-maintenance"` / `"confirm-vm"` and their
respective method names. The engine issues session and intent IDs as lowercase
hex strings of 32 characters. The decoder needs every confirmation field.
It refuses unknown/duplicate fields and limits confirmations to 4096 bytes.
The first try consumes its intent even if the engine refuses it.

Install/maintenance preparation is one-shot per session, including a failed
prepare; a changed plan needs a new session. Each VM action needs a fresh
grant; a new VM prepare replaces an unconfirmed grant.
The engine checks its observations and the original user's identity again before mutation.

### Results, schemas and event payloads

The complete wire schema is the Go structs' **`json` tags**, with corresponding
`JsonPropertyName` attributes in the generated
[`Dto.cs`](../shell/Wootc.Shell/Engine/Dto.cs). `omitempty` fields may be absent;
do not interpret omission as proof of success. Go pointers can be `null`;
nil slices not explicitly normalized by a method can also be `null`.
`GetImages` and `GetSessionCandidates` explicitly normalize to `[]`.

This map covers every result and nested schema used by the methods above:

| Contract | Canonical definition / example |
|---|---|
| `SupportPolicy`, `SystemInfo`, `DataPartition`, `Branding`, `UninstallInfo`, `UninstallOptions` | [`app.go`](../app/app.go), [golden DTO JSON](../app/testdata/dto/) |
| `ReleaseNotice` (`version:string`, `url:string`; no notice has both strings empty) | [`release_notice.go`](../app/release_notice.go) |
| `Image`, `InstallConfig`, `InstallStatus`, `ProgressEvent`, `ProfileAccount` | [`install_contract.go`](../app/install_contract.go), [`profiles.go`](../app/profiles.go), [golden DTO JSON](../app/testdata/dto/) |
| `StepDefinition` (`id`, `owner`, `label`, all strings) | [`steps_gen.go`](../app/steps_gen.go); generated phase vocabulary, not prose matching |
| Step names in the maintenance Get Help draft (every owner's phases) | [`StepLabels.g.cs`](../shell/Wootc.Shell.Core/StepLabels.g.cs); generated from the same `steps.tsv`, so no engine call is needed |
| `SessionCandidate` (`app`, `kind`, `portable`, `recommend`, `note`, `consentRequired`) | [`session.go`](../app/session.go), [candidate example](../app/testdata/dto/session_candidate.json) |
| `NativeConfigurationSnapshot`, image/default/bundle/storage records, `DetectedApp` (`flatpak`, `name`, `displayName`; `detectedApps` is never null; `storageBlockedReason` says why the install cannot use any drive, also when `storage` lists one, else `""`) | [`native_configuration.go`](../app/native_configuration.go), [`app_flatpaks.go`](../app/app_flatpaks.go), [configuration fixture](../tests/unit/fixtures/native-gallery/configuration.json) |
| `InstallSpace` (`imageRef`, `compressedBytes`, `sizeSource`, `scratchGiB`, `bundleGiB`, `reserveGiB`) | [`install_space.go`](../app/install_space.go); reserve is space **beside** the Linux disk |
| `NativeInstallGrant` | [`native_install_session.go`](../app/native_install_session.go) |
| `NativeMaintenancePlan`, `NativeMaintenanceGrant` | [`native_maintenance.go`](../app/native_maintenance.go), [maintenance exchanges](../tests/unit/fixtures/native-maintenance/responses.ndjson) |
| `BootRepairReport` | [`boot_repair.go`](../app/boot_repair.go); observation includes saved evidence, not repair success |
| `NativeVMCapability`, `NativeVMStatus`, `NativeVMPlan`, `NativeVMGrant` | [`native_vm.go`](../app/native_vm.go), [VM exchanges](../tests/unit/fixtures/native-vm/responses.ndjson) |
| `LifecycleState` | [`state.go`](../app/state.go), [lifecycle example](../app/testdata/dto/lifecycle_state.json) |
| `RecoveryVerdict` | [`recovery.go`](../app/recovery.go) |
| `InstallRecoverySummary`, `InstallRecoveryActions` | [`status_install_recovery.go`](../app/status_install_recovery.go); native response is a safe summary, not raw journal evidence |
| `VMInstallConfig` | [`vm_account.go`](../app/vm_account.go) |
| `VMCapability` | [`vm_windows.go`](../app/vm_windows.go), [non-Windows definition](../app/vm_other.go) |
| `VMState`, `VMEvent` | [`vm_lifecycle.go`](../app/vm_lifecycle.go), [`app.go`](../app/app.go), [event example](../app/testdata/dto/vm_event.json) |

An illustrative status exchange (values vary with the engine's observation):

```json
{"jsonrpc":"2.0","id":1,"method":"GetStatus"}
{"jsonrpc":"2.0","id":1,"result":{"running":false,"done":false,"existing":false}}
```

Notifications omit `id`. Install progress carries `ProgressEvent`:

```json
{"jsonrpc":"2.0","method":"install:progress","params":{"phaseId":"image-pull","step":"Downloading Linux","message":"Downloading Linux…","percent":50,"done":false}}
```

`phaseId`, `error` and `hostChanges` may be absent. `hostChanges` names what the
install just changed, or began to change, outside the installation folder:
`disk`, `power`, `startup-files`, `startup-entry` or `apps-entry`. Such an event
repeats the step, the message and the percent on screen. The shell keeps every one, and a failed install
says that nothing outside the folder changed only when there was none. An event with an
`error` does not move the progress bar: it stays where the install stopped. The example is a shape illustration, not
an observed run. `vm:progress` carries `VMEvent` (`stage:string`,
`percent:number`, `message:string`). A progress
percentage, helper exit or active QEMU process does not establish login,
desktop readiness or successful migration. Read the durable lifecycle and
independent evidence before you report completion.

### Contributor testing patterns

- Protocol behavior: from `app`, run `go test ./...`.
  `serve_test.go`, `serve_assessment_test.go`, `serve_shutdown_test.go` and
  tests for native sessions will exercise JSON decode, dispatch, refusal, and cleanup.
  Add behavioral requests/responses, not source-text assertions.
- After an intentional Go DTO change, run `go generate ./...` from `app` and
  review the generated DTO changes. Validate compatibility through actual RPC
  requests and consumers, not raw JSON copies.
- Cross-platform shell logic: `dotnet test shell/Wootc.Shell.Tests/Wootc.Shell.Tests.csproj`
  and `dotnet test shell/Wootc.Shell.NativeTests/Wootc.Shell.NativeTests.csproj`.
  Recorded exchanges and the gallery are suitable for screen/blocked-state
  development, but do not prove Windows transport, elevation or installation.
- On an isolated Windows fixture, use the installed engine and native shell from the same build.
  Run the native E2E lane above. Include malformed
  and replayed grants, cancel/EOF during an armed operation, and restart/recovery.
  Observe cleanup and Windows return; a successful `Shutdown` response
  does not prove either result. Interactive UAC, minimum OS, offline setup, accessibility,
  consumer hardware and RC screenshots retain their own acceptance gates.
