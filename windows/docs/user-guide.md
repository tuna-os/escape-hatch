# wootc User Guide

wootc can install Linux in a disk file beside Windows.
The current installer prepares a native Linux boot after a restart.
The intended Phase 1 will run Linux inside Windows first.
That complete VM journey remains under development.

Windows remains the default boot choice during the native install path.
The installer changes boot entries, boot files, and Windows power settings.
Some storage choices also change partitions. Read the proposed plan before you continue.

This guide describes **current source**, not a guarantee that the latest
published tag contains every feature. On 2026-11-02 the observed latest
non-prerelease remained `v0.1.0-alpha.1`; main has newer native setup packages.
Follow the [download guide](getting-started.md) for actual download names and
[current status](status.md) for evidence and limits.

## Contents

1. [Is my PC ready?](#1-is-my-pc-ready)
2. [Install Linux](#2-install-linux)
3. [First boot into Linux](#3-first-boot-into-linux)
4. [Bring your stuff over](#4-bring-your-stuff-over)
5. [Try it first, commit later](#5-try-it-first-commit-later)
6. [Import from another disk or a backup](#6-import-from-another-disk-or-a-backup)
7. [Encryption & BitLocker](#7-encryption--bitlocker)
8. [Go Linux-only](#8-go-linux-only)
9. [Uninstall](#9-uninstall)
10. [Problems and recovery](#10-problems-and-recovery)

## 1. Is my PC ready?

The app checks your PC at startup. Its current requirements include:

- **Windows 10 or 11**, 64-bit, with UEFI firmware.
  The native preview installer needs Windows 10 version 1809 (build 17763) or
  later. On an older build, it stops before it makes a change.
- **Enough free space on an admitted storage volume.** The native plan needs a
  Linux disk of at least 20 GB. A large image needs more: its catalog entry
  gives the minimum (`minDiskGiB`). The app makes the disk at least that
  large. When the drive is too small, the app tells you how much to free. It
  does this before it makes a change. It also needs image-dependent scratch space,
  space for any offline image copy, and a safety reserve. The app reads the
  reserve for the selected image and lowers the offered disk size to fit.
  A blanket "35 GB is enough" is not valid for every current image or frontend.

  VM preparation has a separate conservative gate: 88 GiB of free space on the
  host. See [managed VM](managed-vm.md).
- **Enough free space on the EFI system partition.** The files that start Linux
  go there. Some images, such as Bluefin (`dakota`), need about 285 MiB, and many
  PCs have a partition of only 100 to 200 MiB. For these images the app compares
  the two sizes after the image download. If the files do not fit, it stops
  before it changes the startup files or the boot entry, and it tells you the
  space that is necessary and the space that is available. Then choose another
  image. For other images, the app checks only the files of the installer.
- **Secure Boot can remain on.** The installer checks whether your firmware trusts its Microsoft-signed loader before it changes boot configuration.
  It stops if it cannot confirm that trust.
- **BitLocker off for the alpha install path.** The released alpha refuses an encrypted Windows drive.
  You can wait for support; the installer does not decrypt Windows for you.
  See [§7](#7-encryption--bitlocker) for the experimental design.

You do not need a bootable USB for this path.

### Hardware warnings are not compatibility certificates

Current source will check aliases for Linux PCI modules in a staged image before
disk or boot changes. A proven lack of an important PCI driver can stop the plan.
This refusal needs complete inventories from Windows and from one target kernel.
Nouveau-only graphics or firmware-framebuffer support gives a warning, not a
promise of an accelerated desktop.

On a PC with an NVIDIA card, Bluefin, Bluefin Classic, Aurora, Bazzite and Ohio
images that do not fit the card give a warning. The warning names a better image
only when you can choose that image in this installer.

Bluefin (NVIDIA) and Ohio (NVIDIA) have a known limit. With Secure Boot on,
the installed system starts with the installer's kernel, not the kernel of the
image. After "Replace Windows", it starts with the installer's kernel too, also
with Secure Boot off. The NVIDIA driver in the image is built for the image's
kernel, so it may not load. The installer shows a warning for these images on a PC with an NVIDIA card, and it
does not recommend them. Bluefin Classic, Aurora and Bazzite do not have this
limit.

If Secure Boot is already off, the boot menu has one more entry for these
systems: "(own kernel, experimental)". It starts the image's own kernel. It is
the default, but not after "Replace Windows". If Linux stops early in a start
with it, the next start uses the installer's kernel. If the screen stays still, turn the PC off and start it
again.

This does not catch every failure. A start can count as good although the screen
is black or the desktop hangs. Then the next start uses the image's own kernel
again. In that case, choose the entry without "(own kernel, experimental)" in the
boot menu. The menu waits 5 seconds. Choose that entry at every start.

The own-kernel entry is missing if the EFI partition has too little space. This
entry is experimental. It started the image's own kernel in a test VM with
Secure Boot off, also as the automatic start. The fallback has not run in a
test. No one has tested it on an NVIDIA PC, so we do not know if the
NVIDIA driver works with it. Do not turn off Secure Boot for this
entry.

Missing declared firmware also warns: Windows cannot establish which Linux
firmware variant the device uses. USB PnP identifiers do not supply a complete
Linux modalias. Partial or unknown inventory gives a warning, not a fabricated
match. Without a local/preloaded image the assessment may be unknown.
Neither unknown nor warning means green.

The installer shows each warning in its progress view; include them with a
compatibility report.

<a id="2-install-linux-phase-1"></a>

## 2. Install Linux

Use an artifact present in the chosen release. The older published executable
for the generic build is `wootc.exe`. Current source uses native setup packages:
`wootc-Installer-Setup.exe` (or a distribution-specific setup). These install
the WinUI shell and protected engine. `v0.1.0-alpha.2` has
`wootc-legacy.exe`.

The native shell does not need WebView2.
These artifact generations are not interchangeable.

![Launchpad](screenshots/01-launchpad.png)

*Historical Wails/mock illustration, not a screenshot of the RC/native package.
This guide asserts no RC SHA for the retained image.*

1. **Pick a desktop.** The catalog has GNOME, KDE Plasma, Niri, and XFCE entries across several Linux bases.
   The selected brand and release channel determine the offered subset and
   default; a branded build need not default to Bluefin. See the
   [release policy](RELEASING.md#alpha-now).
2. **Set a password.** The app proposes your username, computer name, disk size, and encryption choice.
   Review them under **Advanced**. You can also change the Windows look option there.
   Your Linux account gets the full name of your Windows account, also when the
   Windows look option is off. The account keeps this name when you move to a native
   disk. The app removes colons, commas and control characters from the name and cuts
   it to 256 bytes. If Windows has no full name for the account, the Linux account has none.
3. **Review “Make it feel like Windows.”** Defaults differ between frontends;
   do not assume the frontend selects this box. On supported Wayland desktops, the
   helpers transfer your selected wallpaper, accent, keyboard layout, and shortcuts.
   The other wallpapers that you added on Windows go into the Linux wallpaper list.
   The app takes JPEG, PNG, BMP and WebP images, at most 200 images and 512 MiB.
   It does not take HEIC, AVIF, GIF, TIFF or JPEG XR images, or Spotlight images.
   Saved Wi-Fi networks use a separate path.
4. **Review “Apps.”** The app lists the Windows apps that have a Linux version on
   Flathub, for example GIMP or Audacity. All of them start checked. Clear a box
   to not install that app. The section is not shown when no app is found.
   [SPEC §4.3](SPEC.md#43-app-detection) has the list and the rules.
5. Click **Install**. The app creates the Linux disk file and stages boot files.
   It also configures a one-time boot into the deployer and disables Fast Startup and hibernation.

![Install progress](screenshots/03-progress.png)

*Historical Wails/mock progress illustration; current native controls and RC
screenshots need their own retained evidence.*

If the app warns you about BitLocker when you confirm the install, save your recovery key first.
Then check **I have saved my BitLocker recovery key**. The install button stays unavailable until you do.

The confirmation also asks about a backup. Choose **I have a copy** or **Continue without a backup**.
A backup is highly recommended, but not required. For a copy, say where it is and check that a file from it opens.
The install button stays unavailable until you answer.

On the final screen, **Save these instructions** saves the recovery steps as a text file.
Print it, or keep a photo or a copy on your phone, for the case that Linux does not start.
It is optional.

Before **Restart now**, the final screen tells you what to expect:

- **At the restart:** the PC starts the installer by itself. Keep the PC plugged in and do not turn it off.
  After the installation, the PC restarts again, into Linux or into Windows.
- **To go back to Windows:** Windows stays the default system, unless you chose to keep Linux first.
  Restart the PC. If a startup menu appears, choose **Windows**. It waits only a few seconds.
  During the first setup, Linux can restart and start Linux again.
  If Linux starts instead, restart, open your PC's boot menu and choose **Windows Boot Manager**.
  After Linux is set up, you can also open **Go Back to Windows** from your apps there.
- **If Linux does not appear:** if Windows starts, open the app and follow what it shows.
  If the PC stops on a black or frozen screen, turn it off and on again.
  If Windows does not start, open your PC's boot menu and choose **Windows Boot Manager**.

Restart when you are ready. The one-time boot starts the deployer.
Windows remains the default after that entry expires.
If the install fails, the app names the step that stopped and what it changed outside the installation folder.
The step list marks that step with ✖.
**Back** returns to the review page, where you can check the plan again.
If a cancel does not finish, the install may still run. The page then keeps **Cancel** and shows no **Back** until the install stops.
A failed install can need recovery or cleanup. A one-time entry does not guarantee every failure returns safely.

<a id="3-first-boot-into-linux-phase-2"></a>

## 3. First boot into Linux

The deployer installs the chosen image into the disk file.
Windows normally returns after that one-time boot.
Before the first Linux boot, the app opens when you sign in to Windows. The Manage screen shows **Continue**. Click it to start Linux one time.
For an image that needs the [blue screen](#7-encryption--bitlocker), the first **Continue** shows that screen.
After the first Linux boot, choose **Read installation details** on the Manage screen. It then shows **Restart into &lt;distro&gt; →** for the same thing.

Linux then boots directly from the disk file on the Windows drive.
Its bootc image provides the installed system and update mechanism.
The boot files on the Windows ESP also need their own update checks.

The boot menu includes Windows. Native installation does not remove Windows.
On the KVM E2E rig, tests passed for some native cycles. See [current status](status.md) for their limits.

### Before you restart: what to do if something is wrong

Print this part, or keep it on your phone.
On the first login, **Check Your New System** opens. You can open it again from your apps.
It says what it found that came across, and it shows only what needs a look.
It checks the internet, your Windows folders, the apps that you chose, sound, the Windows boot
entry and updates. **Go Back** on that page shows the steps to go back to Windows.
It works without the internet and keeps its result on your PC.
It sends nothing unless you turn on **Share whether this check found a problem**.
If you turn it on, it sends only ok or problem, once for each start of the computer, and the server sees your IP address.

- **Linux does not start:** hold the power button until the PC is off, then turn it on.
  Press your PC's boot menu key while it starts (often F12, F11, F9 or Esc) and choose **Windows Boot Manager**.
  In Windows, open wootc. To try Linux again, choose **Continue** if it shows.
  If not, choose **Read installation details**, allow the administrator prompt, then **Restart into &lt;distro&gt; →**.
  To remove Linux instead, choose **Read installation details**, then **Uninstall &lt;distro&gt;**.
  Your Linux files stay unless you tick **Also delete my Linux data**.
  If the app offers to delete Linux and give its space back to Windows, removing it deletes your Linux files. Ask for help first.
  If wootc says that it could not finish setting up, choose **Read installation details**, then **Keep Windows only**.
- **Go back to Windows:** open **Go Back to Windows** from your apps. After you confirm and
  give your password, the PC restarts into Windows. It works without the internet. Your files
  and apps in Linux stay. It does not restart if it finds no Windows drive or no working startup
  entry for Windows, or cannot set the restart. It then tells you what to do. It goes away when **Remove Windows** deletes Windows. The round trip is unproven:
  it has not run on a real PC or a test VM.
  If that does not work, or the entry is not there, restart, press your PC's boot menu key
  while it starts (often F12, F11, F9 or Esc) and choose **Windows Boot Manager**.
- **Come back to Linux:** Windows stays the default, unless you chose to keep Linux first.
  So each restart below can start Windows. Open wootc there and choose **Continue** if it shows.
  If not, choose **Read installation details**, allow the administrator prompt, then **Restart into &lt;distro&gt; →**.
  Do not choose **Reinstall**.
- **No internet or Wi-Fi:** open the menu in the corner of the screen, turn Wi-Fi on and choose your network.
  A network cable, or your phone's internet shared by USB, also works.
- **Files are missing:** do not delete or reinstall anything. Restart once.
  Then open the file manager, choose **Windows drive** and look in **Users**.
  If you do not see **Windows drive** or **Users**, for example with BitLocker, start Windows to see your files.
  A folder that you turned off in **Bring Over From Windows** is not connected, and that is expected.
- **An app is missing or does not open:** connect to the internet and open **Software** or
  **Discover**. Search for the app and install it. If it is listed but does not open,
  remove it there, then install it again.
- **No sound:** check that the speakers or headphones are plugged in and turned on.
  Open **Settings**, then **Sound**, and look at the output devices. Restart once.
  If there is still no output, try USB headphones or speakers, and ask for help.
- **Password refused:** check Caps Lock and the keyboard language on the sign-in screen.
  Your Windows files are not affected, and you can go back to Windows.
- **Windows is not on the startup list:** do not erase any drive.
  Restart. If a menu shows, choose **Windows**.
  If Windows does not start, try **Windows Boot Manager** in the boot menu of the PC.
  If neither is there, ask for help before you change anything.
- **Updates fail:** connect to the internet, leave the PC on for a while, restart and check again.

After **Remove Windows**, the steps that start Windows no longer apply. **Check Your New System** leaves them out.
**Remove Windows** copies only the folders that are connected at that time.
A folder that was turned off or not connected then is not copied.

## 4. Bring your stuff over

Open **Bring Over From Windows** to review migration categories.
Some preferences can transfer automatically. Other imports need your choice.
Review each category's source, destination, and limits before you import it.

The helpers cover these categories:

- **Files:** Documents, Desktop, Pictures, Downloads, Music, and Videos.
  A folder can initially share its Windows contents. Conversion makes a separate Linux copy.
- **Browsers:** imported at the first Linux start, each into its own Linux
  browser profile. Firefox imports a complete profile, which can include saved
  passwords. Chrome and Edge import bookmarks and history. Their encrypted Windows
  stores and login tokens have separate consent, keyring and service-specific
  limits; see [session migration](session-migration.md). A copied or rewritten
  database is not proof that the browser opens signed in.
- **Steam:** your Windows games play in place, without another download.
  Open Steam on Linux once. Then add each Windows library in Steam
  **Settings → Storage → Add Library**. The migration chooser shows this step.
- **Other games:** open **Your Games** to see the games from Epic, GOG, Amazon
  and other launchers that were found on your Windows drive. It shows which ones
  can move to Linux, and why the others cannot. A game that needs no store
  sign-in, and an Epic or Amazon game, has a **Prepare** button when it can
  move. You prepare one game at a time. Linux asks
  for an administrator password, copies the saves of that game, and makes a
  folder where the game can write. For a game that is not from Epic or Amazon,
  the window then shows the program, the prefix folder and the start arguments.
  Add the game in Heroic by hand with these values. If the window says that
  Heroic needs access to the prepared games,
  select **Allow Access**. Then close Heroic and open it again. Heroic can then
  read and change the prepared games and their saves, in
  `~/.local/share/wootc/games` only. To take the access back, use Flatseal or run
  `flatpak override --user --nofilesystem=~/.local/share/wootc/games com.heroicgameslauncher.hgl`.
  For an Epic or Amazon game, first select **Open Heroic** and sign in to that
  store. Then select **Prepare**, and then **Import**. Set the prefix folder that
  the window shows as the Wine prefix of the game in Heroic. The Epic and Amazon
  imports are unproven with a real account.
  A GOG game needs no sign-in. If you want updates and cloud saves from GOG,
  select **Open Heroic** in the **GOG** group and sign in there. You can then use
  Heroic's **Import Game** instead of adding the game by hand: follow the steps
  that the window shows below the prepared game. Use one of the two ways, not
  both. The GOG sign-in, the import and the Heroic menu names are unproven.
  For EA, Ubisoft Connect, Battle.net and Rockstar games, the window shows a
  list of steps below the game. You set up that launcher in Lutris and sign in
  there. Use of the files on your Windows drive by these launchers is unproven,
  and the app cannot prepare these games yet. If you do not want to download a
  game again, you can wait. Never point a launcher at the Windows drive. The
  steps were not seen in the window on a real installed system.
  The window itself never signs in to a store. These parts are unproven:
  the window and the password prompt on a real installed system, **Allow Access**
  with the real Heroic Flatpak (it was tested only with a stub), and the start of
  a real game.
  Nothing is prepared automatically. Prepared games are mounted again at each
  Linux start. You cannot remove Windows until each prepared game is copied to
  Linux. The Windows game folder is not changed. To copy the games, close
  the games and launchers, open **Your Games** and select **Copy to Linux**.
  Each user with prepared games must do this after signing in.
  **Copy to Linux** cannot copy every game, and a game that was reset has no
  button. For a game that Windows changed after you prepared it, or a game with
  a damaged record, close the game and run these commands. Run them only if the
  game is still installed in Windows and can run on Linux. If not, install it
  again in Windows, or delete its folder to give it up.
  `sudo wootc-games-overlay umount <user>`, then
  `sudo wootc-games-overlay fresh <user> <game-id>`, then
  `sudo wootc-games-overlay prepare <user> <game-id>`. Then select
  **Copy to Linux**. Always give the game-id to `prepare`. Without it, `prepare`
  also prepares every other game that can move, and each one must then be
  copied. The
  game-id is the name of the game's folder in `~/.local/share/wootc/games`. For
  a game that you already reset, run only the `prepare` command. The reset does
  not use the changes that Linux made to the game. It keeps them in folders
  with `.old-` in the name. The button and these steps are unproven on a real
  installed system.
- **Games with Easy Anti-Cheat on Bazzite:** some games, for example Fortnite,
  need kernel settings that Bazzite does not turn on by default. If
  `ujust check-anticheat` says **Kexec disabled** or **Kernel lockdown integrity
  mode** failed, keep Secure Boot on. Run `ujust check-anticheat --set-kargs`,
  answer `y`, and restart into Bazzite. Then run `ujust check-anticheat` again.
  These settings turn off hibernation and block some undervolting and fan
  control tools. `ujust check-anticheat --unset-kargs` and a restart undo them.
  We tested this step on Bazzite installed by Escape Hatch, in a virtual
  machine with Secure Boot on: all 10 checks passed after the restart (test run
  51605902372). We have not tested it on a physical PC, or compared it with a
  Bazzite installed the usual way. On your PC, other checks can still fail, and
  a passed check does not prove that a game runs.
- **Office:** the helper copies your selected styles, dictionaries, and preferences for LibreOffice.
- **Apps:** the Windows installer lists your Windows programs that have a
  Linux Flatpak. The installer installs the apps that you keep selected
  from Flathub before the first boot. This step needs a network
  connection. If one app fails, the other apps and the install continue.
  The result is in `/etc/wootc/flatpak-install.json`. The dashboard shows
  which apps are installed.
- **WSL:** selected dotfiles and package lists can help rebuild tools, not clone
  an entire WSL system or transfer its accounts. Follow the
  [WSL migration guide](wsl-migration.md) and keep a separate export/backup.
- **Developer setup:** from your Windows `C:\Users\<you>\.ssh` folder, Linux
  copies your public keys (`*.pub`), `config`, `known_hosts` and
  `authorized_keys` into `~/.ssh`. The copies are byte for byte, private to
  your account, and have the permissions OpenSSH expects. Linux does **not**
  copy your private keys. They stay on Windows, and
  `~/.config/wootc/bridge-developer.json` gives each one with its reason under
  `leftOnWindows`. To use one
  on Linux, copy it yourself or create a new key with `ssh-keygen`. From
  `C:\Users\<you>\.gitconfig`, Linux takes only your Git name, email, commit
  signature key and default branch name, and writes them to `~/.gitconfig`. It does
  this only if you have no `~/.gitconfig` or `~/.config/git/config` yet.
  Linux does not copy credential helpers, `core.autocrlf`, `core.sshCommand`,
  included files or Windows paths; the same file gives them under `notCarried`. The copy runs on
  each Windows-backed boot and never overwrites a file you changed on Linux.
  To turn it off, uncheck **Developer setup** in **Bring Over From Windows**.
  Files already copied stay until you delete them. The copied files, with
  their permissions and SELinux labels, move with `/home` when you move to
  Linux only.
- **Wi-Fi:** the helper creates NetworkManager connections from saved networks.
  Enterprise networks can need a fresh sign-in.
- **Printers:** the installer records the name and connection of each Windows
  printer, but never its driver. At every start-up, Linux sets up each network
  printer as a driverless queue at `ipp://<address>:631/ipp/print`. A network
  printer uses a Standard TCP/IP port or an IPP web address in Windows. Your
  Windows default printer becomes the Linux default if Linux has no default.
  If a printer does not answer, its status is `waiting`. This can occur when
  you are away from the office. Linux tries again at the next start-up. A
  printer without driverless support also stays `waiting`. Add it in
  **Settings → Printers**. Linux does not set up these printers:
  - Printers on a USB, parallel or serial cable. Plug in a driverless USB
    printer and Linux sets it up. The other printers need their Linux driver.
  - Printers that Windows found through WSD. If one of them has driverless
    support, Settings → Printers shows it.
  - Windows-only virtual printers, for example Microsoft Print to PDF.

  **Bring Over From Windows** shows each printer with its status and the
  reason. If you turn printers off there, Linux adds no new queue. It removes
  no queue. If you remove or change a queue that wootc set up, wootc does not
  change it again. The report is in `/var/lib/wootc/printers.json`.
- **Windows look:** the helpers transfer your selected preferences and shortcuts on supported desktops.

A category's presence does not prove every account or application will transfer.
Check your files and application state on Linux before you remove any source data.
Keep your own backup. Do not assume a repeat import will preserve your later edits.

### Existing Linux files and repeat imports

Import is not permission to replace work already made on Linux. For standard
copies of external files, the helper will publish complete new files.
It will not overwrite an existing destination and will refuse unsafe
symlinks/special files. For Office templates, fonts, autocorrect and defaults,
the helper will preserve native content that differs. It will not count that
content as migrated.

Dictionary append uses a recovery journal. It refuses if the state of an
unfinished append changes. Read each category's result. A selected category that fails,
partly completes or lacks verification makes external import return nonzero,
even if others completed. The GUI must show the item's error and the action
needed, not “All set.”

A plan for desktop-look changes counts as partial until the helper applies it,
not as a completed preference import.

Browser import uses safe source traversal and exclusive publication.
If the directory for Firefox import exists, the helper refuses a repeat copy to
preserve Linux edits. The helper does not rewrite existing Firefox `profiles.ini`.
A copied profile may need manual registration. That case reports failure/advice,
not a false complete result.

Failed copies can retain private `.wootc-*.partial` directories for inspection.
Do not delete source data or assume a retry will overwrite/repair the target
automatically.

The Steam bridge keeps an existing library VDF byte-for-byte. If Steam has not
registered the Windows library, use Steam's **Add Library** UI. The bridge does not
silently rewrite the configuration of native libraries. WSL dotfiles, `.ssh`
files and Brewfile imports will also preserve bytes that differ from those at the source.
Manually merge the configuration/formulae you want; do not assume a retry
replaces them.

Per-item `copied`, `alreadyPresent`, `preserved` and `failed` outcomes describe
what happened. None proves a live account has signed in.

VS Code, Telegram, Signal, Thunderbird and OBS file/profile imports also
preserve existing destinations. They publish new files or complete new profiles
exclusively as the target user. The helper does not recursively take ownership
of unrelated native content. The helper creates metadata for Thunderbird only
inside its new bundle. The one exception is a VS Code `settings.json` or
`keybindings.json` that is identical to the image's `/etc/skel` copy. That file
is a default from the image, not a Linux edit, so the Windows file replaces it.

Read per-app copied, preserved and failed outcomes in `bridge-apps.json`;
failed imports return nonzero. A copy of a messenger profile or a synthetic
fixture is not a verified login. It does not replace the app's own re-link
procedure.

## 5. Try it first, commit later

The RC needs Linux-inside-Windows first, as
[#596's Option A decision](https://github.com/tuna-os/wootc/issues/596#issuecomment-6514382140)
states. Current source can prepare a persistent VM disk with a selected Linux
account, then stop/start that disk through the managed QEMU/WHPX runtime.
It does not yet establish the complete desktop journey for consumers:
`desktopReady` remains false without independent guest evidence.
The app hides this path. To test it, start the app with the environment
variable `WOOTC_EXPERIMENTAL_VM=1`. On the review page of a first installation,
the panel has the heading "Try first". There, if the PC cannot run the VM, it
says why and offers a trial with a restart instead; Windows stays the default. This is unproven (unit tests
only, no Windows run).

Use only a matching signed runtime and an explicitly admitted image.
See [managed VM requirements and lifecycle](managed-vm.md) before you try it.
A helper receipt or QEMU process is not proof of graphical login, persistence,
or native promotion. Current promotion of a managed disk can try to export
verified boot inputs through read-only access. It still reports **not armed**.

It does not silently redeploy, discard the existing system or write BCD/ESP.
[ADR 0004](adr/0004-restore-vm-first-product.md) needs the same installed
system and data to survive eventual native boot; that positive gate remains open.

## 6. Import from another disk or a backup

On Linux, **Bring Your Windows Over** can import from another Windows drive.
The source can be a second internal disk, a USB drive, or a backup.

1. **Scan** for Windows drives.
2. **Unlock** an encrypted source with your password or 48-digit recovery key.
   This import path mounts the source read-only. It does not decrypt the drive in place.
3. **Pick the user** whose files you want.
4. **Choose the categories** to import and review their destinations.

This separate import path does not open the alpha's encrypted-PC install gate.

## 7. Encryption & BitLocker

**Not yet available in the alpha:** installation on an encrypted Windows drive.

The alpha refuses to install on a BitLocker-protected Windows drive. **Editable Documents: not proven green yet.**
Experimental code and VM results do not change that release policy.
The editable Documents candidate still needs its own complete acceptance run.
See [current status](status.md) and [issue #34](https://github.com/tuna-os/wootc/issues/34).

The experimental storage plan can put Linux on an unencrypted volume while Windows retains BitLocker.
It can use another volume or propose a new partition.
A partition change needs a separate safety review; it does not have the same scope as a disk-file install.

**Your BitLocker recovery key.** Linux uses your recovery key to open the Windows drive on each start.
It needs the key to show your Windows folders until you convert them to Linux folders.
The installer writes a copy to the installer folder, which only administrators can read.
The Linux installer puts the key on the Linux disk.
It erases the copy on the Windows side at the end, when the installation is finished.
If the installation fails before that, the copy stays, so that **Try again** can use it.
The copy also stays if it could not be put on the Linux disk, because Linux then reads it from the installer folder.
In rare cases, such as a power loss at the very end, a copy can stay that Linux does not need.
When you remove the installation, the app erases any copy that is left.

The TPM path tries to seal the copy to this PC. On a TPM machine, it refuses
a downgrade to default PCRs. It keeps root-only plaintext for a retry and does
not claim that the weaker seal met the requirement.

Only without a usable TPM can the host-only fallback keep a local key for the
seal beside the encrypted recovery key. That fallback does **not** protect
against an attacker who can read the entire Linux disk without encryption.
The helpers try to erase the retained key after conversion of the last linked
Windows folder or deletion of the Linux disk. Deletion does not prove that no
storage remnants or backups remain.

If the sealed copy fails, for example after a TPM clear, Linux writes a message to the system log.
Your Windows folders stay on the Windows drive.
To show them again, save your recovery key as `/etc/wootc/bitlocker-key`, readable only by root, and restart.

The saved key can also stop opening the Windows drive, for example if the key changes after the installation.
Linux then starts without the linked Windows folders, and the system log says that the unlock failed.
A failed unlock does not prove that the key is wrong.
Your files stay on the Windows drive, and Windows still starts.
To reach them from Linux, get the current 48-digit recovery key in Windows.
Save it as `/etc/wootc/bitlocker-key`, readable only by root, and restart.

Linux disk encryption is a separate choice:

- **TPM auto-unlock:** a planned LUKS/TPM path; current install admission refuses
  `tpm2-luks` until it meets all safety gates. A UI default or option does not
  prove that encryption works.
- **Passphrase:** Linux disk encryption that needs a password at boot.
  It cannot contain a line break, a tab or another control character;
  verify qualification of the selected image/path.
- **None:** anyone with access to the disk can read its contents.

**One-time MOK enrollment.** Some distributions sign their kernel or drivers with their own key.
Universal Blue images such as Bazzite, Bluefin Classic and Aurora do, so Secure Boot rejects those drivers until you enroll the key.
In the list of systems, these images have a note about a blue screen at the first start.
Choose an image without this note if you do not want this step.

For these images, the final screen of the installer shows the steps before you restart.
It shows a picture of each blue **MOK management** screen, the keys to press and the password.
**Restart now** is available after you check **I'm ready**.
The same steps are at [tuna-os.github.io/escape-hatch/mok](https://tuna-os.github.io/escape-hatch/mok/), for your phone.
The final screen has a QR code for that page.

1. The install restart installs the system. Then Windows starts again and the installer opens. Click **Continue**.
2. The PC restarts and shows a blue screen. You have about 10 seconds to press a key.
3. The mouse does not work there. Use the arrow keys and Enter: **Enroll MOK**, **Continue**, **Yes**.
4. Type the password and press Enter. For the Universal Blue images in the catalog, the password is `universalblue`.
5. Select **Reboot** and press Enter.

Secure Boot stays on, but a later key change can need another enrollment.

**If you miss the blue screen.** Your files and Windows are safe.
The PC did not enroll the key, so the new system cannot start yet.
A black screen says so, and after a few seconds Windows starts.
When the installer opens, click **Continue**, and the blue screen comes back.

**If you miss the blue screen on Bluefin Classic or Aurora.** These systems start anyway, but some drivers wait for the key, for example a virtual camera, an Xbox controller or an NVIDIA graphics card.
After you sign in, a message says that one more restart finishes setting up drivers.
Click **Restart now** in the message, or restart the PC. The blue screen comes back; do the steps above.
After **Reboot**, Windows starts. Open the installer and click **Restart into** your system.
The message comes back at each start until the key is enrolled, and then it goes away for good.

**If Windows starts after the enrollment.** After the enrollment, your PC can start Windows and not the new system.
Your files and the new system are safe.
When you sign in to Windows, the installer opens and shows **Continue**. Click **Continue**.
If the installer does not open, open it from the Start menu.
The PC restarts into the new system one time, and Windows stays your default system.

After three tries that do not start the new system, the installer does not show **Continue** again.
Then use **Uninstall** or **Reinstall**.
From a command prompt, `wootc.exe recover --continue` does the same steps.

<a id="8-go-linux-only-phase-3"></a>

## 8. Go Linux-only

Native graduation and Windows removal are different operations.
The current execution path can graduate Linux onto a separate disk that the harness verifies as blank in the test harness.
It retains Windows and the original `root.disk`.
This proof does not establish an install onto free space on the same disk.
The native disk keeps the name, time zone, language, keyboard layout and
saved Wi-Fi networks of the Linux system that you graduate.
It also keeps the system Flatpak apps, which include your Windows apps.

The native disk also keeps the printer queues that wootc set up. A `waiting`
printer stays `waiting`, because the native system does not read the Windows
drive. Add it in Settings → Printers.

The helper also prints plans for an in-place move and Windows removal.
The app cannot execute those plans for normal use.
Do not treat a plan, a converted-folder marker, or a snapshot check as proof that all your data has moved.
The required safety and recovery gates remain open on the [roadmap](../ROADMAP.md).

Keep both systems until you have verified your work and a separate backup.

<a id="9-uninstall--put-everything-back"></a>

## 9. Uninstall

Open **Settings → Apps → Installed apps** and find the matching product.
The older generic build registers **TunaOS (wootc)**; branded/native setup
names follow their package identity. Check their appearance in the real Settings UI.
Open that app and choose **Uninstall** on Manage for the engine's data choices.

The uninstaller tries to:

- Remove wootc's boot entries and owned files from the boot partition.
- Remove installer files.
- Restore the recorded Fast Startup and hibernation settings.

It keeps `root.disk` by default. Default cleanup removes known installer
subtrees and only empty disk/root directories. Unfamiliar saved data and VM
metadata remain even when a known root-disk filename is absent.

Select **Also delete my Linux data** only to delete the product tree recursively,
including retained product data. This is more than app removal.
A dedicated volume needs additional ownership and content checks before the app offers to return its space to Windows.
If ownership or contents remain uncertain, the app preserves the partition and gives a reason.

Current-source cleanup must confirm BCD rollback before it removes recovery
tasks, EFI files or state. Boot cleanup, file removal, secret sanitization or
restoration of power settings can fail. Cleanup then reports the error and
retains recovery/retry authority where possible. A request for deletion does
not mean complete cleanup.

A corrupt/unreadable journal or orphaned armed/deployer marker means
**needs repair**, not “no installation.” Removal keeps the Linux disk unless
you explicitly choose otherwise.

The Add/Remove registry entry must carry the engine's ownership marker before
reuse or removal. The engine refuses an unmarked or foreign same-name entry
before it downloads anything. It never adopts or deletes that entry.

An older installer, such as `TunaOS-Installer.exe`, can have left the entry.
The error message names the full registry key. If you are sure that the key is
from such an installer, an administrator can delete that one key in Registry
Editor. Then check the PC again. If you do not know where the key came from,
keep it and ask for help. Do not edit the values in the key.

An incomplete cleanup can leave files or boot state behind.
Read any reported errors before you retry.
Uninstall does not undo work that you made on a graduated native disk.

<a id="10-troubleshooting"></a>

## 10. Problems and recovery

- **“Boot Windows once and shut down fully.”** Fast Startup or hibernation can leave the drive locked.
  Boot Windows and use a full shutdown before you retry.
- **Stuck at the boot menu:** choose **Windows Boot Manager**.
  If Windows does not start, use the recovery instructions for that failure.
- **Setup stopped and Windows started again:** open wootc.
  The recovery screen shows the boot configuration that wootc reads now.
  **Keep Windows only** removes the wootc entries from the boot order. It keeps the files, so you can try again later.
  **Repair boot** writes the installer boot files again and sets the next restart to the installer.
  It keeps the disk encryption, computer name and signed-image choices of the install.
  An install started by an older version did not record these choices. For it, **Repair boot** stops and changes nothing.
  Use **Keep Windows only**, or remove the installation and start again.
  wootc disables a button when it cannot prove that it owns the boot entries or files.
  Select **Read installation details** first to make these two buttons available.
  The button that removes Linux needs no such step. It asks for administrator permission and then for your confirmation.
  wootc also disables **Try again** and **Repair boot** when the account details for Linux are no longer on the PC.
  Then remove the installation and install again.
  From a command prompt, `wootc.exe recover --inspect` shows the same report and changes nothing.
  Each check saves its evidence in `C:\wootc\install\repair\`, in a folder named after the date and time.
  Attach the newest folder to a bug report. See [Check the folder before you attach it](#check-the-folder-before-you-attach-it).
- **An import asks you to sign in:** authenticate again in the destination app.
  Browser profile transfer and account credentials have different limits.
- **No TPM:** review the passphrase and unencrypted choices under **Advanced**.
  An encryption choice does not remove the UEFI requirement.
- **Setup stopped before it finished:** open wootc again.
  It shows how the last install ended (cancelled, closed, or failed) and the last step that finished.
  **Continue setup** keeps the checked part of the download and asks for your password again.

  If setup stopped during startup-file changes, it offers repair/removal guidance.
  It also offers that guidance for a damaged or ambiguous journal/marker.
  It does not assume there is no installation.
  Removal will retain Linux data by default.
  Inspect reported errors before you try another install.
  To see the same result in a terminal, run `wootc.exe recover --classify`.
- **Windows asks to scan a drive:** a power cut or forced shutdown can leave it unclean.
  Complete the Windows check and inspect its result. Do not assume every file survived a failed shutdown.

### Check the folder before you attach it

Nothing is sent from your PC. You attach the folder yourself.

wootc replaces these with `<redacted>` in the copies: passwords and password hashes,
BitLocker recovery keys, tokens and private keys, Wi-Fi names and keys, email addresses,
user names, the computer name and the names in user-profile paths. Your own files do not change.
The removal looks for known shapes and names, so it can miss one.

1. Open the newest folder in `C:\wootc\install\repair\`.
2. Open each file in Notepad. Look for your name, your passwords and anything else that you do not want to publish.
3. Delete what you find, or do not attach that file.
4. Compress the folder to a ZIP file and attach it to the [issue](https://github.com/tuna-os/escape-hatch/issues).

`diagnostics.json` holds the app version, the preflight results, the phase that setup reached and the error.
`index.txt` lists the files that were copied or missing. Say in the issue what you did and what you saw.

For support, retain the exact release/build SHA, frontend, selected image,
`C:\wootc\state.json` (or the selected drive's install root) and relevant
`logs\` / `install\` evidence. Review it before you share it: logs and profile paths
can contain personal data. Never attach passwords, recovery keys, cookies,
session envelopes or a complete browser profile to a public issue.

Current-source engine diagnostics include JSON lines on **stderr** with
`timestamp`, `attemptId`, stable `phase`, `event`, `duration_ms` and optional
`error_code`. Events are `phase_start`, `phase_complete`, `phase_error` and
`phase_cancelled`; error codes are coarse `operation_failed` / `cancelled`,
not raw failure text. The protected journal will retain errors for diagnosis.
Do not mix stderr diagnostics into stdout for stdio JSON-RPC.

For a Windows profile mapping, review the complete account plan and edit it
before you continue. Secondary generated names use `user1`, `user2`, and so on.
A collision with your selected primary name is not permission to drop a profile.
The engine refuses duplicate, invalid or reserved Linux names.
The reviewed set of Windows profiles must still match what the engine discovers.

The legacy installer refuses if it cannot establish the original interactive user.
It also refuses if alternate-admin elevation changes that identity.
Environment hints are not authority to collect another user's secrets.

### Install from a standard account

On many family PCs, the person who uses the PC has a standard account.
Whoever set the PC up has an administrator account.
Start the app in your own standard account.
When the app must read or change this PC, Windows will ask for the password of an administrator on this PC (the person who set it up).
That person types the password, and the app moves your files, not theirs.
One password covers the check of this PC and the install.
If you change your choices after the app checked them, Windows asks for the password again.
Your Windows look, signed-in apps and cloud drive settings are not copied from a standard account.
If drive C: uses BitLocker, Linux won't be able to open the Windows drive, because this was set up from a standard account.
The app does not save the BitLocker recovery key for Linux. Linux gets only what the app copies for you during setup.
The key would let Linux open all of drive C:, including other people's files, and the administrator's password was not given for that.
For the same reason, Replace Windows on a BitLocker PC needs the administrator's own account.
After the restart into Linux, Continue in Windows asks for the administrator's password once more.
This needs the native app; the legacy installer still refuses.

If a copy of Documents from encrypted Windows fails, the bridge preserves an
existing Documents directory on Linux. It does not hide native files behind a
read-only Windows bind. Inspect the logged source path and use it for manual
recovery; a fallback is not proof that the copy succeeded. Keep the Windows source.

wootc remains early software. The tests cover some scenarios for native installation in VMs.
It does not establish complete VM-first use or real-hardware acceptance.
See the [status](status.md), [verification ladder](milestones.md), and [roadmap](../ROADMAP.md).
