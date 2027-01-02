# One migration process for Windows, Linux and macOS

The three apps move a computer to TunaOS. This page sets one process and one
feature list for all three. Each app keeps its own engine. The person sees the
same steps, the same choices and the same words on every platform.

Status words follow `AGENTS.md`: **proven** has a run id, **unproven** has
code without a passed run, and **absent** has no code.

## The process

| Step | What the person sees | Rule for every app |
|---|---|---|
| 1. Check | "Can this computer move to TunaOS?" | Read only. Each refusal has a code and one plain sentence. |
| 2. Choose | System, account, and how to switch | Same catalog (`catalog/catalog.json`), same three switch modes. |
| 3. Prepare | Progress while the old system still runs | The old system stays the default. Cancel leaves no change. |
| 4. Switch | One restart | Mode decides the default after the restart. |
| 5. Settle in | The new system, with files and account | Undo works from both systems until step 6. |
| 6. Finish | "Free the space of the old system" | One-way. A separate, explicit confirmation. |

[`interruption-matrix.md`](interruption-matrix.md) says what happens when a
step stops part way, and which of those cases are proven.

## The three switch modes

| Mode | After the restart | Old system | Who picks it |
|---|---|---|---|
| Try first | A one-time start of TunaOS. The next restart returns to the old system. | Untouched; default | The default for a first-time user |
| Switch now, keep the old system | TunaOS is the default. | Kept, with a "Previous system" start entry | A person who does not want a trial |
| Switch now, replace the old system | TunaOS is the default. | Removed after the files move over | A person who wants no way back |

"Switch now, replace" is "Switch now, keep" plus step 6 right away. The
engines therefore need two parts: a direct switch, and a finish step.

The names and help texts that the apps use are in
[`brand/strings.json`](../brand/strings.json). After a change, run
`python3 brand/gen_strings.py`. The apps show these names on their screens:

- Windows: "Try first" and "Switch now, keep the old system" in the switch
  choice, which only E2E drive mode shows. The replace checkbox keeps its own
  label, "Replace Windows when I am sure", because it only prepares a later
  replacement.
- Linux: "Switch now, keep the old system" on the review page before a move.
- macOS: none of the three.

The Windows app also has an opt-in panel, "Try first", that runs Linux in a
window. On a PC that cannot run it, the panel says why and offers the restart
trial. This is unproven (unit tests only, no Windows run).

## Go back and Remove the old system

Where each control sits today, read from the code:

- Linux: the "Go back" and "Remove" rows (`MIGRATE_GO_BACK*` and
  `MIGRATE_REMOVE_PREVIOUS*` in `linux/tunaos_media_writer/strings.py`) sit on
  the app's page in the new system, after a move.
- Windows: the Manage page in Windows (`MaintenanceView` in
  `windows/shell/Wootc.Shell.Core/Maintenance.cs`). "Uninstall" and "Remove"
  take Linux away, so they act as the way back. The removal of Windows runs
  from Linux (`wootc-graduate remove-windows`).
- macOS: neither control.

The target, as the maintainer set it on 2026-12-31:

- Each app shows both controls on the one page it opens to after a move, in the
  same order: "Go back" first, then "Remove the old system".
- Each app uses those shared names.
- "Remove the old system" carries the heavier confirmation, which lists what is
  lost. A backup is highly recommended but never required
  ([#1128](https://github.com/tuna-os/escape-hatch/issues/1128)).

The PRs that reach the target, in order:

1. Linux: rename the "Go back" and "Remove" rows to the shared names, and show
   both on the page the app opens to after a move.
2. Windows: show "Go back" and "Remove the old system" on the page Windows
   opens to after a move, in the same order. Blocked by
   [#1233](https://github.com/tuna-os/escape-hatch/issues/1233), which
   corrects the switch-and-keep texts.
3. Linux: the heavier confirmation before "Remove the old system", with the
   list of what is lost. Blocked by
   [#1134](https://github.com/tuna-os/escape-hatch/issues/1134), the
   interruption and rollback proof.
4. Windows: the same confirmation for "Remove the old system". Blocked by
   [#949](https://github.com/tuna-os/escape-hatch/issues/949), Windows replace.
5. macOS: both controls, after the undo in item 7 below exists.

## Where each app stands

| Part | Windows (`windows/`) | Linux (`linux/`, `bootc-migrate/`) | macOS (`macos/`) |
|---|---|---|---|
| Check | Proven. Refusal codes in `app/headless_managed.go`. | Proven in the app for a computer that passes (run 52837930881); a refusal is unproven in the app. `bootc-rebase scan --json` gives one verdict, the base and desktop changes, and the hardware that stops working. | Partial. Model gate only. FileVault and power checks absent. |
| Try first | Proven: VM, then a one-time native start. Hosted run 46935387773. | Absent in the app. For a link with `switch=try` or `switch=replace`, the app says that it keeps the old system. | Absent. |
| Switch now, keep | Proven: the one-time deployer start. Run 38844455285 in tuna-os/wootc. The Windows default stays. Proven in E2E drive mode (run 53074825523: a QEMU VM, GNOME, GRUB through shim, C: not encrypted): the app sends the choice, the Linux entry is first in BootOrder, Windows Boot Manager stays listed, and a restart starts Linux again. The policy offers the choice only in E2E drive mode, so people do not see it. Not run: the engine option `-switch-keep` from the command line. | Engine proven on `main`: Fedora Cloud and Ubuntu Cloud hosts to `fedora-bootc:43` (run 52616253091); ostree to composefs, ostree to ostree and niri to COSMIC (run 33891928677 in tuna-os/bootc-migrate); XFCE to GNOME with its system accounts (run 51270795525, #531); GNOME to KDE (Bluefin to Aurora, run 52616253091); Fedora Workstation to Bluefin, with Homebrew's SELinux mislabels allowed (run 52846261707, #972). Fails on `main`: `dakota` to `fedora-bootc` (composefs to ostree) and `dakota` to Utah (composefs to composefs), both in run 33891928677. Unproven, with green branch runs only: `dakota` to Bluefin Classic (composefs to ostree) and `dakota` to Ohio (composefs to composefs). Proven from the app, with a bootables.org link: Fedora Cloud to `bonito:gnome` (runs 52837887212 and 52837909269) and `bluefin:stable` to `dakota:stable` (run 52837930881). | Unproven: Bootsahi installs beside macOS. No run on a Mac yet. |
| Switch now, replace | Proven on one cell: yellowfin:gnome, C: not encrypted (run 49196929194). The app offers "Replace Windows when I am sure"; Windows is removed later, from Linux, after a separate confirmation. A cancelled removal and a power loss are not run. | The "Remove" row after the move runs `bootc-rebase commit`. Proven from the app for a package host (run 52837909269). The choice before the move is absent. | Absent. |
| Undo before step 6 | Proven: the one-time start returns to Windows. Manage page in the app. | "Go back" runs `bootc-rebase undo` for a package host and `bootc-rebase rollback` after ostree to composefs. Proven from the app for a package host (run 52837887212) and after ostree to composefs (run 52837930881), also with a separate `/boot` partition (run 52845984059) and on an encrypted disk (run 52845987681). | Absent. |
| Account | A new account, with name and full name from Windows | The existing accounts carry over | A new account |
| Files | Folders, browsers, Wi-Fi, Office, Steam and WSL | `/home` and `/var` stay in place | Absent |
| Secure Boot | Shim check; MOK request from Windows (run 46959737137) | Shim check; MOK absent | Apple boot policy, set by the person in recoveryOS |
| Admin rights | UAC for each change | `pkexec` | Absent in install mode; Asahi needs root. A design needs a decision ([ADR 0002](../macos/docs/adr/0002-elevated-install-backend.md)). |
| Progress | JSON-RPC events with percent | Text and `[scan] N%` lines, read with patterns | JSON lines |

## From older Universal Blue Bluefin systems

You can migrate from an older Universal Blue Bluefin system. These are the
systems that run a `ghcr.io/ublue-os/bluefin*` image. The engine in
`bootc-migrate/` does the work.

| Source image | Status |
|---|---|
| `bluefin:stable` (btrfs) and `bluefin:lts` (ext4, or XFS on LUKS), to today's Bluefin (`dakota:stable`) | Proven for the engine: run 33891928677 in tuna-os/bootc-migrate. |
| `bluefin:lts` with LVM on LUKS and a separate `/var` | Unproven: the cell failed in that run. |
| `bluefin:gts`, `bluefin:latest`, `bluefin-dx`, `bluefin-nvidia-open` and `bluefin-dx-nvidia-open` | Unproven: CI has cells for them, and this page has no passed run to name. |
| `bluefin:stable`, moved with the Linux app to `dakota:stable`, with "Go back" | Proven: run 52837930881. |
| The other images, moved with the Linux app | Unproven: no run from the app. |

[`bootc-migrate/docs/support-matrix.md`](../bootc-migrate/docs/support-matrix.md)
has the proof for each route.

## Work to align the apps

The list follows the order of the work. Each item is one PR.

1. Linux: offer "Switch now, replace" as a choice before the move.
2. Linux: prove composefs to composefs in the nightly run.
3. All: one format for progress events. The Linux engine gets JSON line events with
   `step`, `percent` and `message`, as the macOS backend already has.
4. All: show the three mode names and their help text from
   `brand/strings.json`, so the words match. Today Windows shows "Try first"
   and "Switch now, keep the old system" (E2E drive mode only), Linux shows
   "Switch now, keep the old system", and macOS shows none. "Switch now,
   replace the old system" is shown nowhere.
5. Windows: offer "Switch now, keep" next to "Try first" in the WinUI app. The
   app has the choice behind the policy of E2E drive mode. It is proven there
   for the setup of run 53074825523, and still not offered to people. The
   texts that say Windows stays the default must change before a channel
   offers it.
6. Windows: the finish step on the same disk (`wootc-graduate
   remove-windows`) exists. Still to prove: a cancelled removal (the E2E input
   `interrupt_removal=cancel`, not run) and a power loss (the E2E input
   `interrupt_removal=power-loss` exists, not run).
7. macOS: ask for admin rights before the Asahi backend starts. Add undo: the
   removal of the Linux partitions from macOS.
8. macOS: suggest the account name from the macOS user, as Windows does.

macOS keeps one step that no app can remove. Apple Silicon needs a person in
recoveryOS to allow a second system. The app shows each step and a QR code.
