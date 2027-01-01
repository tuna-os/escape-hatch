# Manual testing on a real machine

This protocol covers the legacy Wails path for native installation. It does not
prove a Linux desktop inside Windows or the WinUI journey. Those release gates
need their own tests on real hardware; see the [roadmap](../ROADMAP.md).

The VM matrix does not cover vendor firmware, OEM partitions or years of
changes to Windows. Use this protocol to collect evidence from a real machine.

Installation changes Windows startup settings and boot files on the ESP.
The BitLocker path may resize Windows and create a data partition.
Linux data can live on the selected data volume, outside `C:\wootc`.
Keep a backup before you test alpha boot software.

## Before you start

1. **Have a backup of anything you can't lose.** A successful VM test does
   not prove that your machine or files will survive an installation failure.
2. **Know your BitLocker recovery key** (Settings ▸ Privacy & security ▸
   Device encryption, or `manage-bde -protectors C: -get`). On the beta
   channel, BitLocker-encrypted systems are supported: the installer leaves
   `C:` fully encrypted and sets up Linux on an unencrypted partition (or
   another volume), capturing the numerical recovery key to unlock `C:`
   read-only during profile migration. If firmware boot order changes
   trigger BitLocker recovery when booting back to Windows, entering your
   48-digit numerical recovery key once unlocks the drive and restores normal
   Windows startup. Have the key *before* rebooting, not after.
3. **Plug in the power adapter.** The app opens on battery but will not let
   you start the install until you plug in ("Plug in the power adapter
   first"); the deploy boot can take 30–60 minutes on a slow connection. A
   desktop with no battery at all is never blocked by this.
4. **Check free disk**: 42 GB+ free on `C:` for the smallest image (20 GB
   minimum for Linux plus a 22 GB reserve for the install scratch space), and
   room for the download of the image. The reserve is larger for bigger images
   and is released when the install ends.
   The slider won't offer more than fits.
5. **Stay online until the download ends.** The app checks who signed the
   system and downloads all of it while still on Windows. The deploy boot
   then needs no network, so Wi-Fi is enough.
6. **Read the hardware check before you restart.** After the download, the
   installer reads the PCI and USB PnP IDs of this PC.
   It compares them with the module aliases of the target kernel. A missing
   driver for storage, network, wireless, display or USB controller stops
   the install. Some results show as warnings, and the install continues.
   A warning shows for degraded graphics (for example, NVIDIA on nouveau or
   simpledrm). A warning also shows for an incomplete list of image or device
   data. Some images do not list which hardware their built-in drivers support.
   On such an image, a device with no known Linux driver and no matching module
   shows a warning, because support could not be checked. Write the exact result in the test report.
7. **Let it manage Fast Startup and hibernation.** The app turns them off
   during install (and the uninstaller restores your original setting) —
   don't re-enable them mid-test.

## What a good run looks like

1. **Windows, in the app**: pick an image, set a password, Install. The
   progress list narrates every step; the shield strip tells you what has
   actually changed at any moment. Reboot when asked (save other work
   first — the restart is forced).
2. **The deploy boot**: a calm splash screen ("Your Windows and all of your
   files are safe"), progress bar, 5–15 minutes on a fast line (the splash
   says so honestly if it will be longer). No scrolling text — that only
   appears in debug/E2E runs. It ends with "All set!" and reboots.
3. **First Linux boot**: the boot menu shows your distribution *and*
   Windows. Linux starts, you log in with the password you set, a welcome
   opens the "Bring over from Windows" dashboard, and your Windows folders
   are bridged (look for the "Windows drive" bookmark in the file manager).
4. **The way back**: reboot → Windows starts by default. In Windows, the
   app's Manage screen offers "Restart into `<your distro>`" whenever you
   want Linux again. After uninstall, verify cleanup against the baseline below.

## If something goes wrong

Changes before reboot include files on the ESP, boot entries, registry records
and power settings. The BitLocker path can also change the partition layout.
A failure or cancel can leave partial state. A detected deploy failure records
diagnostics and requests a reboot. Confirm the Windows desktop after that request;
a reboot request does not prove a Windows return.

Collect, in this order, and attach to a GitHub issue. The
[real hardware test report form](../../.github/ISSUE_TEMPLATE/manual-test-report.yml)
asks for each item and records the machine details needed to triage it:

| What | Where |
|---|---|
| Installer log + state | `C:\wootc\logs\`, `C:\wootc\state.json` |
| Deployer log (the deploy boot writes it back) | `C:\wootc\logs\deployer.log` |
| Deployer journal snapshot | `C:\wootc\logs\deployer-last-journal.log` |
| What the screen said | a phone photo beats a memory |

Then run the uninstaller (Windows ▸ Settings ▸ Apps ▸ "TunaOS (wootc)", or
`wootc.exe uninstall`). Uninstall tries cleanup; it can leave files or boot state behind.
It tries to restore your recorded Fast Startup and hibernation settings.
It keeps `root.disk` unless you choose to delete Linux data. Check the results
below before you report restoration or retry installation.

## Proving the uninstall put everything back

"One uninstall puts everything back" is a v1.0 criterion ([#238]). On real
hardware, this is where machines are most different. Each vendor has its own
firmware boot entries. A dual-boot machine also has files on the ESP that
belong only to their owner.

The failures to find here are **silent**. Examples are an entry that stays,
hibernation that stays off, or an ESP file of a different owner that is gone. To see them,
you need a baseline, and **the uninstall itself deletes it**. So capture the
baseline first:

```powershell
# After the install completes, BEFORE uninstalling (run as Administrator):
.\tests\field\verify-uninstall.ps1 capture -Out C:\uninstall-proof
```

This command records:
- The firmware boot entries.
- Each ESP file, with its SHA-256.
- The ESP ownership manifest.
- Your live power settings.
- `C:\wootc` and the Add/Remove entry.

It also copies out `C:\wootc\install\prior-power.txt`. In this file, the
installer records the hibernation and Fast Startup values from *before* it
changed them.

Uninstall, reboot **two times**, then run:

```powershell
.\tests\field\verify-uninstall.ps1 verify -Baseline C:\uninstall-proof -RootDisk keep
```

The command shows a checklist and writes it to
`C:\uninstall-proof\checklist.md`. For each box, the checklist shows the
result *and the evidence for it*. The command **exits with a non-zero code if
a box fails**. Attach that file to your report. [#238] asks for this file.

The script does not change the machine under test. It writes only its own two
files into the folder that you name. The only other change is a temporary
drive letter for the ESP. The script removes that letter before it stops.

The checks:

| Box | How it is decided |
|---|---|
| Firmware boot entries clean | `bcdedit /enum firmware` no longer lists any wootc entry (the captured identifiers are named, so you can see what went) |
| ESP: every wootc-claimed file gone | each path in `EFI\wootc\wootc-owned.txt` is absent |
| ESP: nothing else touched | every other file is still there **and byte-identical** — a name-only diff would miss a rewrite |
| Hibernation / Fast Startup restored | current values match the recorded pre-install ones. A value that was *off* must still be off; restore is not "turn on" |
| `C:\wootc` state | judged against the choice you made — see below |
| Add/Remove Programs entry gone | the `Uninstall\wootc` key is unregistered |
| Windows booted clean twice | boot events since the capture, with no bugcheck or unexpected shutdown |

**`C:\wootc` is not always meant to disappear.** The default choice is to
keep it. The Apps entry and a bare `wootc.exe uninstall` both use this choice.
Then the folder stays with `disks\root.disk` and your logs, and the uninstall
removes only `install\`. Use `-RootDisk delete` only if you ticked *"Also
delete my Linux data"*. A correct keep run fails if you grade it against
"the folder is gone". Do not record that ✘, because it is not a real failure.

**The variant with orphaned leftovers.** On one machine, also test the path
where you delete `C:\wootc` by hand *before* the uninstall. Capture the
baseline first on this machine too. The power record is in the folder that you
delete, so the capture is the only way to grade the power box. Then add
`-Orphaned` to the verify run.

[#238]: https://github.com/tuna-os/wootc/issues/238

## The three-machine hardware set (M2.2)

Milestone [#210] needs evidence from real firmware, real scanners and real
Wi-Fi. [#216] asks for three runs of the full journey. Use three different
machines.

The set of three machines must include:

| Need | Why |
|---|---|
| Three different vendors | Each vendor has its own firmware and its own OEM partitions |
| One laptop with Wi-Fi only | The deploy boot has no Wi-Fi. Use a branded exe, or set `WOOTC_PRELOAD=1` before you start the generic `wootc.exe` |
| One machine with Secure Boot on | This proves the signed shim and GRUB chain on vendor firmware |

One machine can satisfy two needs. For example, a laptop with Wi-Fi only and
Secure Boot on satisfies both of the last two rows.

Do each step of the run in this order. Record a pass or a fail for each step:

1. Download the exe from the release page and run it. Do not copy files to
   the machine first.
2. Install, and let the app restart the machine.
3. Let the deploy boot complete.
4. Log in to Linux. Make sure that the welcome opens and that the file
   manager shows the "Windows drive" bookmark.
5. Restart. Make sure that Windows starts.
6. In Windows, open the Manage screen. Select "Restart into" your
   distribution, and make sure that Linux starts.
7. Restart into Windows again. Capture the baseline with
   `verify-uninstall.ps1 capture` (see above).
8. Uninstall. Restart two times, and then run `verify-uninstall.ps1 verify`.

File one report for each run with the
[real hardware test report form](../../.github/ISSUE_TEMPLATE/manual-test-report.yml).
File a report for a run that fails too. Attach `checklist.md` from step 8.

A maintainer then gives each report one of these results:

- **Green**: all eight steps passed, and the checklist has no failed box.
- **Fixed**: a step failed, a fix merged, and a new run on the same machine
  passed.
- **Filed**: a step failed because of a product defect. The defect has its
  own issue, and that issue links to [#210].

[#216] is done when three reports, one for each machine, have one of these
results.

[#210]: https://github.com/tuna-os/wootc/issues/210
[#216]: https://github.com/tuna-os/wootc/issues/216

## Real-PC passes for the Windows preflight (#1129)

**Tracking**: [#1129](https://github.com/tuna-os/escape-hatch/issues/1129)

**All four passes are "not run".** One PC can satisfy more than one pass.

| Pass | PC under test | Status |
|---|---|---|
| BitLocker on | Drive `C:` is encrypted. The released alpha refuses such a drive, so use a build that admits it. | not run |
| Secure Boot on | Vendor firmware with Secure Boot on. | not run |
| Small EFI system partition | An EFI system partition of 100 to 200 MiB. | not run |
| Standard account | You are signed in to Windows with a standard account, not an administrator. | not run |

Each pass needs all of these:

1. Linux reaches its first boot.
2. The PC returns to Windows.
3. A report through the
   [real hardware test report form](../../.github/ISSUE_TEMPLATE/manual-test-report.yml).
4. Screenshots or photos of the installer, the screens at restart, the Linux
   desktop and Windows after the return. Open each picture before you attach
   it. Remove account names and recovery keys.

**Small EFI system partition.** An image whose startup files do not fit must be
refused, with nothing changed: no new Linux disk file, no new file on the EFI
system partition and no new boot entry. A refusal does not reach first boot, so
this pass also needs an image that fits.

### Failure fixtures

A fixture passes when Windows still starts and the next step is clear.

| Fixture | Status | Evidence |
|---|---|---|
| Declined or missed MokManager screen | proven for `bazzite:stable` with the old boot order only; the Windows-first order is **unproven** | Run [50156899479](https://github.com/tuna-os/escape-hatch/actions/runs/50156899479) in [status](status.md). It is older than [#1188](https://github.com/tuna-os/escape-hatch/pull/1188). |
| The saved BitLocker key no longer opens the drive | **unproven** | Unit tests only (`tests/unit/bitlocker-key-lifecycle.bats`, `tests/unit/bitlocker-stale-key.bats`). VM run: not run. Real-PC run: not run. |

#### Dispatch the BitLocker stale-key VM fixture

The fixture is off by default. Scheduled and pull-request runs do not use it.
Dispatch **E2E nightly** (`windows-e2e-nightly.yml`) with `bitlocker_stale_key`
on and `bitlocker` set to `on`. Locally, run
`WOOTC_E2E_BITLOCKER=on tests/e2e/run-e2e.sh --bitlocker-stale-key`. The run
refuses to start without the BitLocker axis.

After the normal Linux boot has read the Windows file through the unlocked
drive, the run returns to Windows. In the throwaway VM it replaces the
recovery password protector of `C:` and checks that the protector ID changed
and `C:` is still protected. Then Linux must start without the Windows mount,
the journal of `wootc-passthrough.service` must show `bitlkOpen failed`, the
saved key file in `/etc/wootc` must be unchanged (by hash), and Windows must
start again. A fixture that could not be set up or observed is reported as a
failure, never as a pass. No recovery password is printed or saved.

## Games outside Steam on an installed system

**Tracking**: [#842](https://github.com/tuna-os/escape-hatch/issues/842)

This protocol collects the real-system proof that the Gaming row of the
[specification](SPEC.md) still lacks. **Nothing here is proven. All cases are
"not run".** The unit tests use stubs, and the E2E migration suite uses a mock
game. It does not open the **Your Games** window.

The cases are independent. Run only those for the games that you own. Leave the
others "not run".

### Rules for every case

- Use your own store account and games that you own. Never post or send an
  account name, e-mail address, password or token.
- Back up the Windows drive, or at least the game folder and its saves.
- You need an installed system: TunaOS installed next to Windows, with the
  **games** category on in the migration chooser. The game is installed on the
  Windows drive that was read (usually `C:`).
- Do not remove Windows during these tests.
- Never point a launcher at the Windows drive (`/run/wootc/host`, or
  `/run/wootc/bitlk-tmp` for BitLocker).
- Do not invent a result. If a name or step on screen differs from this text,
  write down what you saw.

**Check that Windows did not change.** Before you start Linux for the test, run
this in PowerShell. Set the paths first. Delete the second line if the game has
no save folder. The command must finish without an error.

```powershell
$paths = @('C:\path\to\the\game')
$paths += 'C:\path\to\its\saves'
Get-ChildItem -LiteralPath $paths -Recurse -File -Force |
  Sort-Object FullName |
  ForEach-Object { "$((Get-FileHash -LiteralPath $_.FullName).Hash)  $($_.FullName)" } |
  Set-Content "$env:USERPROFILE\Desktop\game-before.txt"
```

After the case, start Windows. Do not start the game or its launcher. Run the
same command with `game-after.txt` as the file name, then:

```powershell
Compare-Object (Get-Content "$env:USERPROFILE\Desktop\game-before.txt") `
  (Get-Content "$env:USERPROFILE\Desktop\game-after.txt")
```

No output means that no file was added, removed or changed. If there is output,
record it. It does not say what made the change.

**Evidence to keep for every case:**

- The date, the Windows version, and the output of `cat /etc/os-release` and
  `sudo bootc status`. On some images `bootc status` exits 1 on a `root.disk`
  install: keep the error output.
- The Heroic version from `flatpak info com.heroicgameslauncher.hgl`, and the
  name and version of the Wine or Proton runner that Heroic used for the game.
  Heroic shows the runner in the settings of the game (menu names unproven).
- The output of `wootc-games-report`.
- A screenshot of each window, question and message.
- The result of the Windows comparison.
- For a failure, also `sudo journalctl -b -u wootc-games-overlay.service`.
- If the game does not show your saves, the list of user folders in the prefix,
  from `find '<prefix folder>' -maxdepth 4 -path '*drive_c/users/*'`, and which
  of them holds the new or copied saves. A runner can use another user folder
  (often `steamuser`) or a prefix below `pfx/`.

### The save check (cases A and B1 to B3)

The app copies only some save folders. A folder is copied when it is directly in
`Saved Games`, `Documents\My Games` or `AppData\LocalLow` of your Windows
profile, and its name is the game title or the name of the game folder (upper
and lower case do not matter). Other places, such as `AppData\Local` or a
folder for the publisher in `LocalLow`, are not copied. If the game has no such
folder, record the save check as "not run" and skip the expected results about
Windows saves. That is not a failure.

**After Prepare and before the first start**, look in
`<prefix folder>/drive_c/users/<your Linux user>/` for the save folder, at the
same relative path as on Windows. *Expected:* it holds the same files as on
Windows. Do this before the first start, so that a cloud save cannot hide a
missing copy.

**Before you attach anything to the public issue**, remove account names, e-mail
addresses and tokens. Also check screenshots and paths for your user name. Do
not attach a configuration folder or log of Heroic, `legendary`, `nile` or
Lutris without reading it: it can hold sign-in tokens.

### Case A: a game that needs no store account

**Preconditions**, in addition to the rules above:

- One of these is installed on Windows:
  - A standalone game. It is listed only if a Start menu or desktop shortcut
    points at its `.exe`, and one of these is true: a folder in the path of the
    `.exe` has the word "games" in its name; the shortcut is in a subfolder
    named `Games`; or the folder of the `.exe` holds `UnityPlayer.dll`,
    `GameAssembly.dll`, `steam_api.dll`, `steam_api64.dll`, or an `engine` or
    `renpy` folder. A game below a launcher folder (for example `Steam` or
    `Epic Games`) is not listed as standalone.
  - An itch.io game that the itch app installed in its default location
    (`%APPDATA%\itch\apps`).
  - A game from a GOG offline installer, in a `GOG Games` folder at the top of
    the drive or in `Program Files`.
- The game has no anti-cheat. A game with anti-cheat is in another group.
- To run the save check, the game has a save folder that the app copies (see
  above).
- The Heroic Flatpak (`com.heroicgameslauncher.hgl`) is installed. The app does
  not install it.
- You have not yet given Heroic access to `~/.local/share/wootc/games`.
- Linux has free space for the game plus 10%.

**Steps and expected results:**

1. Open **Your Games** (`wootc-games-gui`). *Expected:* the game is listed with
   its launcher, size and a reason, and has a **Prepare** button. A standalone
   game is in "Found by a guess: confirm each game". The window also shows the
   free space, the size of a full copy and the note about saves.
2. Select **Prepare**, then **Prepare** in the question. Cancel the
   authorization prompt. *Expected:* the list stays as it was, and there is no
   new folder for the game in `~/.local/share/wootc/games`.
3. Do step 2 again and accept the prompt. *Expected:* the window shows the
   program, the prefix folder and any start arguments. If it did not find the
   program, it shows the game folder. The game has
   `~/.local/share/wootc/games/<id>/`, and
   `~/.config/wootc/heroic-sideload.json` lists it.
4. Do the save check above.
5. In the **Access for Heroic** row, select **Allow Access**, then **Cancel**.
   *Expected:* the row still says that access is needed.
6. Select **Allow Access** and confirm it. *Expected:* the row says that Heroic
   can use the prepared games. Keep the output of
   `flatpak override --user --show com.heroicgameslauncher.hgl`.
7. Close Heroic and open it again. Add the game by hand with the values from the
   window. The Heroic menu names for this are unproven: write down the names
   that you use. *Expected:* Heroic can open the game folder and the prefix
   folder.
8. Start the game. *Expected:* it starts. If the save check ran, it also shows
   your Windows saves.
9. Make a new save and close the game. *Expected:* the new save is in the
   per-game prefix, or in `upper/` if the game saves in its own folder.
10. Restart Linux, open the game again and load the new save. *Expected:* the
    game is mounted again (`findmnt -t overlay`) and the save loads. A real
    reboot with a prepared game is unproven.
11. Close the game and Heroic. In **Your Games**, select **Copy to Linux**, read
    the question, then select **Copy to Linux** again and accept the prompt.
    *Expected:* "The Games Were Copied", with a new folder that ends in
    `/native`. All prepared games are copied, not only this one.
12. In Heroic, change the game to the new folder (menu names unproven) and start
    it. *Expected:* it starts and loads the new save.

Then do the Windows comparison. The new save must not be on Windows.

### Cases B1 to B3: Epic, Amazon and GOG

**Preconditions** for each, in addition to the rules above: your own account of
that store, a game that you own installed on Windows by that store's launcher,
without anti-cheat that blocks it, the Heroic Flatpak and the network. To run
the save check, the game has a save folder that the app copies (see above).

#### Case B1: Epic

1. Open **Your Games**. *Expected:* the game has a **Prepare** button, and there
   is an **Epic Games Store** group with **Open Heroic**.
2. Select **Open Heroic** and sign in to Epic in Heroic. Let the library load.
3. Select **Prepare**, confirm and accept the authorization prompt. *Expected:*
   the window shows the prefix folder. Do the save check above now.
4. If the **Access for Heroic** row says that access is needed, select **Allow
   Access** and confirm. Close Heroic and open it again.
5. Select **Import**, then **Import** in the question. *Expected:* "`<title>`
   Was Imported". If it fails, keep the exact message. A game with DLC can
   report that the DLC may be missing: record it.
6. Open Heroic again. In the settings of this game, set the Wine prefix to the
   prefix folder, **before the first start**. Record whether Heroic applies it.
7. Start the game. *Expected:* it starts without a new download. If the save
   check ran, it also shows your Windows saves. Record whether cloud saves
   changed them.
8. Do the Windows comparison.

Unproven: the paths of `legendary` and its config in the Flatpak, the sign-in,
the import, the prefix and the start.

#### Case B2: Amazon

Do the steps of case B1 with Amazon: the group is **Amazon Games**, and you sign
in to Amazon in Heroic. The import uses `nile`. Unproven: the paths of `nile`
and its config in the Flatpak, the format of its record, the sign-in, the
import, the prefix and the start. Also record whether the game asks for the
Amazon launcher.

#### Case B3: GOG

There is no **Import** button for GOG. The app runs no import command.

1. Open **Your Games**. *Expected:* the game has a **Prepare** button, and there
   is a **GOG** group with **Open Heroic**.
2. Select **Open Heroic** and sign in to GOG.
3. Select **Prepare**, confirm and accept the authorization prompt. *Expected:*
   the program, prefix folder and start arguments, and below them "Or import it,
   if you sign in to GOG" with numbered steps. Do the save check above now.
4. If access is needed, select **Allow Access**, confirm, then close Heroic and
   open it again.
5. Use the import steps, not the add-by-hand way: open the game in your Heroic
   library, choose **Import Game**, select the prepared game folder, and set the
   Wine prefix to the prefix folder. These Heroic menu names are unproven: write
   down what you see. *Expected:* Heroic records the game at that folder and
   downloads nothing.
6. Start the game. *Expected:* it starts. If the save check ran, it also shows
   your Windows saves.
7. Do the Windows comparison.

### Cases C1 to C4: EA, Ubisoft Connect, Battle.net and Rockstar

The app has no import for these. It shows guided steps only, and none of them
gives the launcher the files of the game. **These cases only check the guided
steps** and record what the launcher offers in its own Lutris prefix. They
cannot show that a launcher can use the existing files, and they do not prove an
import path. That needs a path that the app does not have yet.

**Preconditions** for each, in addition to the rules above: your own account of
that launcher, a game that you own installed on Windows, Lutris on Linux (record
its version and how you installed it), and the network.

**Steps**, the same for C1 (EA), C2 (Ubisoft Connect), C3 (Battle.net) and C4
(Rockstar):

1. Open **Your Games** and find the game. *Expected:* numbered steps below it,
   and no button. Steps show only for a game in "Can move with a guided setup"
   or "Might not run: check first". For another group, record the group and the
   reason, and stop.
2. Set up the launcher in Lutris, in its own prefix, and sign in there, as the
   first step says.
3. Look at the game in the launcher's library. Do not give the launcher any
   Windows folder. Battle.net's "Locate the game" and Ubisoft Connect's "Locate
   installed game" are not proven paths: do not use them on the Windows drive.
4. Record whether the guided steps worked as written, and one result: the
   launcher **must download** the game (it offers only a download), or
   **unclear** (say what you saw). A download is not required for this test.
5. Do the Windows comparison.

### Results

Change a row only after a real run, and link its evidence in #842. A screenshot
or a command output must support each result.

| Case | Game source | Result | Evidence |
|---|---|---|---|
| A | Standalone, itch.io or GOG offline installer | not run | |
| B1 | Epic | not run | |
| B2 | Amazon | not run | |
| B3 | GOG | not run | |
| C1 | EA | not run | |
| C2 | Ubisoft Connect | not run | |
| C3 | Battle.net | not run | |
| C4 | Rockstar | not run | |

---

## Debug mode

Choose the debug entry in the boot menu, or add `wootc.debug` to the
deployer's GRUB entry (press `e` in the boot menu). You then get verbose
consoles, and a shell instead of the auto-return on failure. Normal runs stay
calm on purpose.

The shell opens after the deployer has saved its logs to `C:\wootc\logs`,
recorded the failure and unmounted the Windows volume. If something still
holds the volume, the console says that `/mnt/ntfs` is still busy and names the
holder. Then stop the holder and run `umount /mnt/ntfs` before you turn the
machine off.

A successful install from a debug run also writes the verbose console
arguments (such as `console=ttyS0,115200`) into the boot entries of the
installed system. It keeps booting with them, where a normal install boots
with `quiet`.

`wootc.debug=1` does the same. It also takes the first key from
`C:\wootc\install\debug_authorized_keys` for root SSH on the installed system.
The bare flag and the debug entry ignore that file. Use `wootc.debug=1` only
on a test machine.

---

## Fresh-eyes usability protocol (Milestone M5.1 / 1.0 Criterion 1)

**Milestone**: [#213](https://github.com/tuna-os/wootc/issues/213) (v1.0.0) — criterion 1  
**Tracking**: [#236](https://github.com/tuna-os/wootc/issues/236)  
**Goal**: Prove a person who has never seen or used wootc completes download → install → Linux → files found → back to Windows using **only what is on screen**.

Automated E2E tests prove the software executes; developer runs prove it works for experts. This protocol proves that the user experience, copy, safety explanations, and visual affordances are self-explanatory to the target audience with zero external guidance.

### 1. Participant recruitment & target profile

- **Recruit**: $\ge$ 2 participants who have never used or seen wootc.
- **Target profile**: Curious, non-technical Windows users (everyday computer users; **not** software engineers, Linux sysadmins, or wootc contributors).
- **Test environment**: A real Windows machine (Windows 10 or 11) with a normal user profile, existing files on `C:`, and an active internet connection.

### 2. Facilitator rules (Zero instructions)

1. **The single briefing sentence**: Hand the participant the download URL and say only:
   > *"This installs Linux next to your Windows; try it."*
2. **Silent observation**: The facilitator must remain completely silent throughout the run.
3. **No coaching or prompting**:
   - Do **not** point at the screen, explain terms, or suggest what button to click.
   - If the participant asks for help (e.g. *"Is this safe?"*, *"What password do I enter?"*, *"How do I get back?"*), give only a neutral response: *"Do whatever you think makes sense based on what's on the screen."*
4. **Log every detail**: Note every hesitation ($\ge 5$ seconds), pause, confused expression, reread sentence, or misclick, paired with the exact screen where it occurred.

### 3. Core participant journey & tasks

The participant must attempt and complete four core tasks unaided:

1. **Install**: Download the binary, launch it, navigate settings (distribution choice, password, disk size), start installation, and initiate the reboot when prompted.
2. **Linux first boot & file access**: Boot into Linux, log in with the credentials they configured, encounter the welcome / migration dashboard, and locate and open a familiar file from their Windows profile (via the User Data Bridge / "Windows drive" bookmark).
3. **Return to Windows**: Restart the computer and successfully return to the Windows desktop.
4. **Removal discovery**: In Windows, find how they would remove wootc / uninstall Linux if they wanted to reclaim disk space (e.g. Windows Settings ▸ Installed apps, Start menu, or app Manage screen).

### 4. Observation ledger template

Record observations using the following structure and attach the results to [#236](https://github.com/tuna-os/wootc/issues/236):

| Stage / Screen | Target outcome | Observed action & hesitations | Finding type (Blocker / Friction / Note) |
|---|---|---|---|
| **Download & launch** | Downloads exe, navigates SmartScreen/UAC calmly | | |
| **Launchpad & settings** | Understands disk/safety guarantees, sets password, clicks Install | | |
| **Deploy boot splash** | Waits through reboot and progress screen without panic | | |
| **First Linux login** | Logs into Linux desktop, notices Welcome / migration guide | | |
| **Windows file access** | Finds and opens known file via Windows drive bookmark | | |
| **Return to Windows** | Reboots back to Windows desktop unaided | | |
| **Uninstall discovery** | Identifies how to uninstall / remove wootc | | |

### 5. Exit criteria & triage

The fresh-eyes usability gate is satisfied when:

1. **Two observed runs complete unaided** from download through Windows return and uninstall discovery.
2. **Zero blockers remain**: Any issue that prevents a participant from completing the journey without facilitator intervention is a 1.0 blocker and must be fixed.
3. **Every hesitation triaged**: Every noted hesitation, confusing copy passage, or awkward interaction has either:
   - a linked GitHub issue filed to refine copy or workflow; or
   - an explicit maintainer won't-fix note with justification recorded in [#236](https://github.com/tuna-os/wootc/issues/236).

