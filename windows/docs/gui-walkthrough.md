# GUI walkthrough

These are **mock images of the old Wails app**. They do not prove an installed native
shell, a real migration or the RC screenshot gate. #346 removed the suite that
made them. See the separate [evidence for the native shell](winui-shell.md).

## 1. Launchpad — choose a variant

![Launchpad](screenshots/01-launchpad.png)

The first screen. System-info chips reflect the host (free space, UEFI,
Secure Boot, a Fast-Startup warning). The variant grid comes from the
catalog (`GetImages`, overridable via `C:\wootc\images.json`). Disk size,
username, hostname and password are collected here.

## 2. Validation gates the install

![Validation](screenshots/02-validation.png)

The Install button stays disabled with an inline reason until the form is
valid — variant chosen, a valid Linux username, and matching passwords.
No install can start half-configured.

## 3. Installing

![Progress](screenshots/03-progress.png)

A live progress bar plus a step checklist driven by `install:progress`
events from the backend pipeline (the same pipeline the headless mode and
E2E exercise).

## 4. Done

![Done](screenshots/04-done.png)

Reboot to start the deployer. First boot deploys TunaOS; subsequent boots
are instant.

## 5. Control panel — managing an existing install

![Control panel](screenshots/05-control-panel.png)

When a `root.disk` already exists, the app opens here instead: reinstall,
uninstall (removes the boot entry, never the disk), or close.

## BitLocker — an unencrypted home for Linux (no forced decrypt)

![BitLocker chooser](screenshots/08-bitlocker.png)

When C: is BitLocker-encrypted, wootc never asks the user to decrypt.
Instead it offers to put Linux on an unencrypted volume — reuse an
existing one, or carve a new `wootc-data` partition from C: while C:
stays fully BitLocker-protected. `root.disk` + vault live on that
unencrypted volume so the installed system can mount them read-write
every boot without a decryption prompt (SPEC §3.5).

## 6. Branded re-skin

![Branded](screenshots/07-branded.png)

The same app re-skinned via `C:\wootc\brand.json` — partner name, logo,
accent color, and CTA verb ("Migrate"). See
[branding.md](branding.md).

## 7. Migration dashboard (installed Linux system)

![Migration dashboard](screenshots/06-migration-dashboard.png)

On the installed system the app becomes the migration dashboard
(`GetMode` returns `migration` when the Windows volume is bridged at
`/host`). Files and games show their live state (Connected to Windows /
On Linux) with reversible one-click conversion; apps show honest per-app
outcomes (signed in / sign in once / re-link needed); the MS Office →
LibreOffice summary lists what transferred. Everything reiterates the
North Star promise: nothing is ever deleted from Windows.

---

# Linux-side apps

The screens above are mocks of the old Windows installer. The apps below are the
GTK4/libadwaita tools that run **on the migrated Linux system**. #346 removed
the capture script, so these images are static and can drift from the code.

## 8. Choose what to bring over

![Migration chooser](screenshots/13-migration-chooser.png)

`wootc-manifest-gui`. It scans the mounted Windows volume and catalogs
everything migratable — files, browsers, Office documents, Steam, Wi-Fi,
WSL. **Everything discovered is on by default**; you switch off anything
you'd rather leave behind (an opt-out model, not a checklist you have to
fill in). Each row shows what was actually found — folder counts, which
browsers, how many Wi-Fi profiles. The choice is saved to
`~/.config/wootc/migration-selection.json` for the bridges to honor.

## 8b. Set up your account

`wootc-user-gui`. Your name, username, email and account picture are
carried over from Windows and already filled in — the screen asks for
exactly one thing you have to supply: a Linux password.

That is not an oversight, it is the one item wootc deliberately will not
migrate. Windows stores an NTLM hash and Linux a PAM/shadow crypt hash;
they are different algorithms, so there is nothing to copy. Copying
credential material would also breach the "never migrate secrets" rule
that keeps browser passwords and Wi-Fi enterprise credentials out of
scope. The screen says so plainly rather than leaving a blank field.

The password is handled as carefully as that framing implies: it is
never written to disk, never passed on a command line (where any process
could read it from `/proc`), and reaches `chpasswd` on stdin only. The
`~/.config/wootc/account.json` file it saves records the identity fields
and a `passwordSet` boolean — never the secret itself.

## 8c. Your Games

`wootc-games-gui`. It shows the games outside Steam that were found on the
Windows drive, in the groups of `wootc-games-report`: what can move, what needs
a check or a sign-in first, and what cannot move. Each game has its launcher,
its size and a reason. Below the list are the free space on Linux, the size of a
full copy, and a note that Windows and Linux keep separate saves.

A game that needs no store sign-in, and an Epic or Amazon game, has a **Prepare**
button when it can move. The window first asks
for a confirmation. It says that the Windows files do not change, that the saves
are copied and are then separate, and that Windows cannot be removed until the
game is copied to Linux. For a game with anti-cheat, it says that the game may not
run. Then `wootc-games-adopt <user> <id>` prepares only that game, after an
administrator password. If you cancel the password prompt, the list stays as it was.
If the command fails, the window shows the reason.

A prepared game that is not from Epic or Amazon shows its program, its prefix
folder and its start arguments. You can select and copy them. Add the game in
Heroic by hand with these values. If the program was not found, the window shows
the game folder, and you pick the `.exe` there. A prepared Epic or Amazon game
shows only its prefix folder. After the import, set it as the Wine prefix of the
game in Heroic, before the first start.

When an Epic or Amazon game can be prepared or is prepared, the window has an
**Epic Games Store** or **Amazon Games** group above the list. **Open Heroic**
starts Heroic, and you sign in to the store there. Each prepared game of that
store has an **Import** button. It asks for a confirmation, with **Cancel** as
the default, and then runs the import command of Heroic's own `legendary` or
`nile`. The import needs the network and the access for Heroic (below). If it
fails, the window shows the reason. Without the Heroic Flatpak, the group says
so and has no button.

When a GOG game can be prepared or is prepared, also one in the check group, the
window has a **GOG** group with **Open Heroic**. Signing in to GOG is optional. It
is only needed for updates, cloud saves and Heroic's **Import Game**. GOG has no
**Import** button. Without the Heroic Flatpak, the group says so and has no
button.

A prepared GOG game also has optional numbered steps below its values: sign in to
GOG in Heroic, open the game in the library, choose **Import Game**, select the
prepared game folder, and set the Wine prefix to the prefix folder. The steps show
both folders, and you can select them. Use these steps instead of adding the game
by hand, not both. The Heroic menu names and these steps are unproven.

The window does not change Heroic's files itself, and it never signs in to a
store or asks for a password of a store. It starts Heroic only when you select
**Open Heroic**.

An EA, Ubisoft Connect, Battle.net or Rockstar game that needs a guided setup or
a check has numbered steps in rows below it. They say to set up the launcher in
Lutris, in its own prefix, and to sign in there. They say that use of the files on
the Windows drive is not proven, that the app cannot prepare the game yet, and
that you must never point the launcher at the Windows drive. These rows have no
button. The launcher paths, and these rows on a real system, are unproven.

When at least one game is prepared, the window has one **Access for Heroic** row
above the list. Without this access, the Heroic Flatpak probably cannot open the
folder of the prepared games. The row shows one of these states:

- Heroic needs access. The row has an **Allow Access** button.
- Heroic can use the prepared games.
- Heroic is not installed as a Flatpak. The window does not install it.
- The access could not be checked. The list of games still works.

**Allow Access** first asks for a confirmation, with **Cancel** as the default. It
says that Heroic will be able to read and change the prepared games and their
saves in `~/.local/share/wootc/games`, that the Windows files do not change, and
that you must close Heroic and open it again. It needs no administrator password.
If the access did not change, the window shows the reason. The window never gives
this access automatically. To take it back, use Flatseal or run:

```bash
flatpak override --user --nofilesystem=~/.local/share/wootc/games com.heroicgameslauncher.hgl
```

The window shows a different message when no games were found, when there is no
finished list yet, and when the list cannot be read. If a part of the Windows
drive could not be read, it says that the list may be incomplete.

There is no screenshot yet. These parts are unproven: the window and the
password prompt on a real installed system, **Allow Access** with the real Heroic
Flatpak (the tests use a stub `flatpak`), a store sign-in and a real Epic, Amazon
or GOG import, and the start of a real game.

## 9. Move fully to Linux (Phase 3)

![Move to Linux](screenshots/14-move-to-linux.png)

`wootc-go-native-gui` presents the intended move and observed safety inputs.
Current execution supports a harness path for a blank target disk, with separate gates.
It does not support a general in-place consumer move. It keeps the Windows source and
`root.disk`, but that does not guarantee rollback or preservation of later
native work. Managed-VM boot-input export is also not native arming; see
[managed VM](managed-vm.md#same-image-native-boot-input-export-is-not-promotion).

## 10. Reclaim the Windows space

![Reclaim Windows](screenshots/15-reclaim-windows.png)

When Linux runs from its own partition, the app can offer **Remove Windows…**.
The offer comes after 3 native boots and 24 hours, if the other checks pass.
A boot service writes it to `/run/wootc/remove-windows-offer.json`, and the app
reads that file when it runs without root. A dialog lists what is deleted and
what is copied, and asks for two confirmations before
`wootc-graduate remove-windows` starts. Each step of the removal is
recorded in `/var/lib/wootc/remove-windows.json`.

`Replace Windows` stage 4 (`wootc-graduate remove-windows` and the Linux
dialog) is merged and proven on one cell: `yellowfin:gnome`, with C: not
encrypted. The app hides the "Replace Windows" choice until the cancelled
removal and power loss runs pass (#949); both are not run.
BitLocker and other images remain unproven; see the
[stage 4 status](status.md#replace-windows-stage-4-remove-windows-proven-on-one-cell-2026-12-14)
for scope and limits.
This mock screenshot is not evidence of a qualifying run or support beyond
that cell.
Keep Windows and a separate backup.

## 11. Bring your Windows over (another disk / BitLocker)

![Bring Windows over](screenshots/16-bring-windows-over.png)

`wootc-import-gui`. For the case where Windows lives on a *different*
drive — a second internal disk, an external drive, or a backup. It finds
NTFS and BitLocker volumes (the running disk is never offered), unlocks
BitLocker read-only, and imports the same categories. Nothing on the
source drive is modified.
