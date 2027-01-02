# Escape Hatch — Linux

GTK4 + libadwaita app (Python 3 + PyGObject), shipped as a Flatpak bundle
`TunaOS-Media-Writer-Linux-<arch>.flatpak` with app id `org.tunaos.MediaWriter`.
Its start page offers two modes:

- **Write a USB Installer**: a front end for `tunaos-media-helper`
  ([`../helper/PROTOCOL.md`](../helper/PROTOCOL.md)), which the Flatpak bundles
  together with its sibling engines `tunaos-media-engine` and
  `tunaos-media-write-medium`.
- **Move This Computer to a New System**: re-bases a running bootc system onto
  the image of the system that the user picks, with `bootc-rebase` from
  [`../bootc-migrate/`](../bootc-migrate/), run on the host.

Each list of systems says which computer it is for and leads to the other: the
move list is **For This Computer**, and the USB writer's is **For a Different
Computer**.

The general screens name no system. TunaOS appears where it names a system that
the app offers, or that the user picked (`tests/test_strings.py`).

## Screenshots

<img src="https://raw.githubusercontent.com/tuna-os/media-writer/refs/heads/screenshots/linux/7-start.png" width="320" alt="The start page"> <img src="https://raw.githubusercontent.com/tuna-os/media-writer/refs/heads/screenshots/linux/1-choose.png" width="320" alt="Try a new desktop">

The UI smoke test takes a screenshot of every step of both modes. The
[screenshots branch](https://github.com/tuna-os/media-writer/tree/screenshots#linux-app-gtk)
has the newest set from `main`.

## Layout

| Path | What |
|---|---|
| `tunaos_media_writer/protocol.py` | JSONL event parser (protocol v1) |
| `tunaos_media_writer/catalog.py` | `catalog` event model, host-arch standard/generic defaults |
| `tunaos_media_writer/flow.py` | the four-step write flow as a pure state machine |
| `tunaos_media_writer/kvm.py` | can this computer run the "Try first" VM; used only by the opt-in `TUNAOS_TRY_VM=1` screens ([ADR 0004](../docs/adr/0004-linux-try-vm.md)) |
| `tunaos_media_writer/try_vm.py` | the "Try first" VM's sparse disk, its list of shared folders, the `virtiofsd` and QEMU command lines, and `start_vm`, which runs them (waits for each `virtiofsd`, starts QEMU, stops all on failure); CI boots its plan (see [Tests](#tests)) |
| `tunaos_media_writer/try_vm_controller.py` | the opt-in (`TUNAOS_TRY_VM=1`, off by default) "Try first" controller: the KVM check, shared folders (add, read-only, revoke) and one VM session on a worker thread. QEMU, `virtiofsd`, firmware and the guest disk come from `TUNAOS_TRY_VM_{QEMU,VIRTIOFSD,FIRMWARE,DISK}`; none ships in the released app yet ([ADR 0004](../docs/adr/0004-linux-try-vm.md)) |
| `tunaos_media_writer/listing.py` | the Bootables list: grouping, order, search and filter, as in the macOS app |
| `tunaos_media_writer/launch.py` | `--target ID` / `tunaos-media-writer://build?target=ID` / `?bootables=OWNER/ID` / `?system=ID` parsing |
| `tunaos_media_writer/custom_image.py` | the form of a typed image and of the repository that must have signed it |
| `tunaos_media_writer/helper.py` | `Gio.Subprocess` line reader; `HelperProcess`: events from stdout, stderr kept for "Show Details" |
| `tunaos_media_writer/udisks.py` | udisks2 over GDBus: hotplug, unmount/lock, `Block.OpenDevice` |
| `tunaos_media_writer/controller.py` | runs helper subcommands and udisks2 calls, feeds the flow |
| `tunaos_media_writer/modes.py` | the start page's choice: write or migrate |
| `tunaos_media_writer/migrate.py` | the migrate flow as a pure state machine, catalog offers, `bootc status`/`scan`/`--plan` parsers |
| `tunaos_media_writer/help_request.py` | the "Get Help" draft of a failed move and the link to the GitHub issue form |
| `tunaos_media_writer/funnel.py` | the opt-in counts of the steps that people reach ([`../docs/funnel.md`](../docs/funnel.md)) |
| `tunaos_media_writer/host.py` | host command lines: `flatpak-spawn --host`, `pkexec`, the bundled `bootc-rebase` path |
| `tunaos_media_writer/diagnostics.py` | the scrubbed diagnostic report that the person previews and saves |
| `tunaos_media_writer/policy.py` | reads an organization's settings from the root-owned `/etc/tunaos-media-writer/policy.json` on the host ([`docs/managed-preferences.md`](docs/managed-preferences.md)) |
| `tunaos_media_writer/rules.py` | what those settings mean for the app: which modes are off, which images are allowed, which one comes first |
| `tunaos_media_writer/router.py` | sends links and command-line arguments on, after the policy has loaded |
| `tunaos_media_writer/logos.py` | each system's official logo and brand colour: checks the link and the file, loads, stores and draws it |
| `tunaos_media_writer/migrate_controller.py` | runs `bootc status`, `bootc-rebase` and `systemctl reboot` on the host, feeds the migrate flow |
| `tunaos_media_writer/window.py` | `AdwApplicationWindow`: start page, then one `AdwNavigationView` per mode, one page per step |
| `tunaos_media_writer/strings.py` | every user-visible string (gettext-ready) |
| `tunaos_media_writer/data/catalog.json` | copy of the repository's [`catalog/catalog.json`](../catalog/catalog.json) (the Migrate offers) |
| `org.tunaos.MediaWriter.yml` | Flatpak manifest (GNOME 51 runtime, Go SDK extension for the helper, static `bootc-rebase`) |
| `data/` | desktop file (also the `x-scheme-handler/tunaos-media-writer` handler), AppStream metainfo, icon |
| `tests/` | pytest suite, `fake_helper.py`, `fake_host.py`, UI smoke, loop-device write test |

## The list of systems

Step 1 of the USB writer lists the desktops of
[Bootables](https://bootables.org), from `helper listings --all-platforms`,
with the grouping, search, desktop filter and words of the macOS app. A row
opens the system's page: version, computer type, desktop, base and
**Continue**. Continue runs `check-image --bootables`, then comes the
USB-stick step. Nothing is built before the user picks a stick or a file.

The helper does not build an image of its TunaOS catalog from a listing. So
a listing of the image of a catalog target is built as that target
(`build --target`), with its installer and its "Not tested" warning. The app
refuses a listing after the check when its image is withheld, or is in the
helper's catalog with no target (`withheld` and `unoffered` of the `catalog`
event).

The list has every system, on every computer: the stick is for a different one.
The page of a system asks which kind of computer that is when the system has an
Intel or AMD build and an ARM build. The default is Intel or AMD when the
system has it. The choice goes as `--platform` to `check-image` and `build`. A
link to a system that the list does not have opens no page. An ARM computer
then checks the ARM build, and any other computer the helper's default.

Step 1 shows the TunaOS desktop cards and base row instead of the list when
`listings` fails or is empty (no network, an older helper), and when
`AllowedImages` sets a limit: a listing names no image before its check, so
the app cannot tell which listings the limit allows.

## How writing works (no access to disk devices in the sandbox)

1. The ISO is built first (`helper build … --out ~/.var/app/org.tunaos.MediaWriter/cache/tunaos-media-writer/<name>.iso`); no prompt.
2. Only then, for the write step: every mounted filesystem on the chosen disk
   (and unlocked LUKS cleartext devices) is unmounted through udisks2
   (`Filesystem.Unmount`, `Encrypted.Lock`).
3. `Block.OpenDevice("rw", {flags: O_EXCL})` — this is the polkit prompt
   (`org.freedesktop.udisks2.open-device`). `"rw"`, not `"w"`, because the
   helper reads back through the same fd for its verify phase; `O_EXCL` fails
   if anything still holds the disk.
4. The fd is handed to the helper with `Gio.SubprocessLauncher.take_fd` as
   fd 3: `tunaos-media-helper write --iso … --device <id> --fd 3`.

Drives come from the helper's `drives` (the safety filter), cross-checked
with udisks2: a drive is offered only if udisks2 knows its block device and
does not flag it `HintSystem`. The list refreshes on udisks2 hotplug signals
and every 2 s while the destination page is open. Inside the sandbox `lsblk`
sees `/sys` but not `/run/udev`, so model/serial can be empty there; the name
then comes from udisks2 (`Drive.Vendor`/`Model`).

Each drive row and the "Erase?" prompt say what is on the stick. Thus the
user can see the difference between two sticks: "KINGSTON — contains Photos
2019 and 1 other item". The labels are `Block.IdLabel` of the disk's volumes
(partitions and unlocked LUKS devices). The items are the top-level names of
their mounted filesystems (`Filesystem.MountPoints`), folders first. The app
lists names only and never opens a file. It skips hidden names and system
folders (`lost+found`, `System Volume Information`, `$RECYCLE.BIN`).

The Flatpak reads `/run/media` and `/media` read-only for this.

## Progress and errors

The progress page lists the stages Download, Build, Write and Check, and
marks the current one. Saving a file has no Write or Check. A prepared
installer image (a cell) has no Build. The helper's `progress.phase` picks
the stage: `download` is Download; `unpack`, `overlay`, `erofs`, `esp` and
`iso` are Build; `write` is Write; `verify` is Check.

- Download shows the percentage, the bytes and, after a few seconds, the
  time left.
- Build shows the number and the name of the phase (`strings.BUILD_PHASES`)
  and no percentage.
- The bar pulses when `total` is 0, and when a phase is at 100 % but the next
  event has not come. So the page never stays at "99 %" or "100 %" while
  the helper still works.

A `storage` error with `requiredBytes` and `availableBytes` gives the two
amounts in GB. An `image-mismatch` error shows the helper's sentence and
"Try again later, or choose a different system". Then "Choose a Different
System" is the main button.

A built ISO is kept for the session so "Try Again" after a failed write does
not rebuild; it is deleted on quit or when a different system is built.

## Diagnostic report

"Show Details" on a failure page has **Make a Report**, and so has "Get Help"
after a failed move. It shows one text, and
**Save…** writes exactly that text to a file that you choose. The app sends
nothing.

The report holds the app version, the system name and version, the processor
type, whether the app runs as a Flatpak, the mode, the step that was reached,
the error, the results of the checks, and the Details log. The app removes
passwords, keys, tokens, Wi-Fi names, email addresses, user and computer names,
file names and drive labels, serial numbers, network addresses and disk ids.
It also removes the build request that the helper prints, with its custom
commands, and the folder of each file that you chose, unless that folder is a
general one such as `/mnt` or `/tmp`.
Where it cannot know where a file name ends, it removes the rest of the line.
In the lists of files that the move tool compares, only the top folder stays.
The same is true of other paths in `/var`.

The scrubber can miss things. Read the whole report before you attach it to an
issue at [tuna-os/escape-hatch](https://github.com/tuna-os/escape-hatch/issues).
Beside the report, say:

- what you wanted to do, and what happened instead;
- the computer model, and for a USB stick its make and size;
- whether the failure repeats.

## Step counts

The app asks at the first start whether it may count the steps that the person
reaches. It is off until they say yes, and a switch on the start page turns it
off again. [`../docs/funnel.md`](../docs/funnel.md) lists what is sent.

## Get Help

The page of a failed move has **Get Help**. It shows a draft of a GitHub issue:
where the move stopped, the app's own failure sentence, what it knows about the
old system, and the old and new system. **Open on GitHub** opens the
[issue form](../.github/ISSUE_TEMPLATE/newcomer-help.yml) with these fields
filled in; nothing is published until the person submits it. **Save Draft…**
writes the draft to a file, to send later or from another device. The dialog
also says how to make a GitHub account. Its **Make a Report** opens the
diagnostic report of this move; **Save…** there writes the file, and the dialog
says how to attach it to the issue.

The draft holds no log, error text, computer or user name, path or image
reference. A system that is not in the catalog is "a custom image". The app
does not attach the diagnostic report or the Technical Details: the person does.
No newcomer has used it, and attaching the file on GitHub is unproven.

## How moving this computer works

Everything runs on the host: inside the Flatpak (`/.flatpak-info` exists)
through `flatpak-spawn --host` (finish-arg `--talk-name=org.freedesktop.Flatpak`),
directly otherwise. Privileged commands are prefixed with `pkexec`, so the
host's polkit agent asks for the administrator password.

1. **Probe**: `bootc status --json`. bootc needs root on a booted bootc
   system, so a failure is retried as `pkexec bootc status --json`; a host
   without bootc fails both without a prompt, and a package host whose bootc
   answers unprivileged with no `status.booted` gets no prompt either.
   Without a booted deployment, the app asks the engine about the host:
   `bootc-rebase rebase --target-image IMAGE --plan-json`, unprivileged and
   offline. `"from": "package"` marks a package host (Fedora, Ubuntu,
   Debian, Arch). It switches directly and keeps its old system as "Previous
   system" ([`docs/migrators.md`](../docs/migrators.md), "Switch now,
   keep"). Any other host shows "This computer runs a system that cannot
   switch to a new one directly. Make a USB installer instead." with a button
   to the write mode. A dismissed password prompt shows "Try Again"
   instead.
2. **Choose**: every entry of `tunaos_media_writer/data/catalog.json` with a
   `linux` platform block and no `held` field, minus the one whose
   `imageRef` is the booted image.
   The entries that a run from this app proved for this kind of computer
   (bootc or package, `platforms.linux.proven`) come first. Results on Windows
   or macOS do not count. The rest are in a separate group at the end, and
   each one has a "Not tested" tag: no move from this app to it is proven for
   this kind of computer. A package host sees the
   entries with `"backend": "ostree"` only: the engine has no direct route
   from a package host to composefs. On a computer with an NVIDIA card (read
   from `/sys/bus/pci/devices`), Ohio has a warning, here and on the next
   page: it has no NVIDIA driver. The warning names Ohio (NVIDIA), and the
   list puts that system before Ohio, only when the app offers it and the card is
   RTX 20, GTX 16 or newer. With an older card, Ohio (NVIDIA) has the
   warning too. The user can go on in each case.
   A link (`tunaos-media-writer://migrate?image=ID`, from the Bootables
   site) puts its system on top, in a group of its own. When this computer
   already runs that system, or cannot move to it directly, a message says
   so. In the second case, and after an "incompatible" check, the page says
   why and offers "Make a USB Installer". A link that arrives on the check, review or confirm page of another
   system goes back to the list.
3. **Check**, unprivileged and side by side: `bootc-rebase scan --json IMAGE`
   and `bootc-rebase rebase --target-image IMAGE --target-backend BACKEND
   --plan`. BACKEND is the `backend` of the catalog entry. Without it the
   engine takes composefs for every bootc host, and an ostree image such as
   Aurora goes the wrong route. The scan reads the whole image, so the page
   shows how much it has read (`[scan] 42%` on stderr).
   The page shows the verdict as a plain sentence. When the move can go
   ahead, a "What Will Happen" list follows. Its first two lines point to
   "What Is Kept": one for files, settings and accounts, one to check before
   counting on an app. It also tells that a restart finishes the move, and
   that the current system stays.
   "What Is Different" shows what the scan found for this computer:
   - `desktop_change`: the desktop changes, for example from GNOME to KDE
     Plasma. A switch puts the settings of the old desktop aside
     (`--de-migrate`). It is off at first, because the settings are then also
     missing after a way back. The route from composefs to ostree cannot do
     it, so the switch does not show there.
   - `base_change`: the system has another base. The move then gets
     `--accept-cross-base`; the engine refuses without it.
   - A `blocking` hardware finding: a part of this computer that works now
     has no driver in the new system. Continue stays off until the user turns
     on "Move Anyway" (`--accept-hardware-gaps`).

   On a bootc host, the app also runs `bootc-rebase preflight --json`, without
   root, and the page waits for it. "This Computer" shows the distribution, the
   bootc type, the root filesystem, LUKS, LVM, the EFI system partition and
   every warning. A value that could not be read shows as "Unknown". A
   `refused` decision shows the reasons and keeps Continue off; `warning` does
   not block. If the command fails or prints no report, the page says so, the
   error is under "Technical Details", and only the checks above decide; the
   engine still runs its own checks at move time. This part of the screen is
   **unproven** in a VM and on real hardware. A package host keeps its
   readiness report instead.

   "What Is Kept" lists each class of data of
   [`docs/data-contract.json`](../docs/data-contract.json) as kept, not kept or
   not proven. Under "not kept" it also names layered rpm-ostree packages or,
   on a package host, programs from the package manager of that system. It
   says that no result comes from real hardware. A class shows as kept only in the
   case that the "Linux, keep" evidence covers: Bluefin (not Bluefin LTS) to
   Dakota, starting from ostree, btrfs on LUKS. In every other case (package
   hosts and unread values too) every class is not proven, and the page says to
   back up first. It does not block Continue, and a refused move hides it. The
   app keeps a copy of the column (`LINUX_KEEP` in `migrate.py`); a test fails
   when it differs. This group is **unproven** in a VM and on real hardware.

   The scan reasons and the plan text are under "Technical Details".
   Continue is disabled unless `compatible` is true, the plan's `Route:`
   is implemented and the computer check did not refuse. On a package host, the dry run `rebase --target-image
   IMAGE --target-backend ostree --dry-run --accept-cross-base` takes the
   place of the scan. Its `Package host decision:` line gives the verdict,
   its REFUSED or WARNING lines give the reasons, and its `[BLOCKING]` lines
   give the hardware. The second line of the "What Will Happen" list then
   says that programs from the package manager do not move over.
4. **Confirm**: the user types the system's name or `migrate`, and answers the
   backup question. A backup is highly recommended and never required. The page
   warns what can be lost and gives a short checklist. Then the user picks
   "I have a copy" (with where the copy is, and that a file from it opened) or
   "Continue without a backup". Neither is picked at first. The move does not
   start without an answer, and a newly picked system asks again. The page also
   says that a power loss during the move is not proven safe
   ([`docs/interruption-matrix.md`](../docs/interruption-matrix.md)). This step
   is unproven with a real user and on real hardware.
   Before the move, the confirm page offers **Save Go-Back Instructions…**. It
   writes a plain-text sheet through the file chooser portal, to print or to copy
   to another device; saving is not required. `go_back_sheet.py` makes the text
   for the same four routes as the way back on the last page: a package host,
   ostree to composefs, composefs to ostree, and every other move. From
   composefs to ostree, the new system starts once (`BootNext`) and "Linux Boot
   Manager" stays first until the move is committed, so the old system starts by
   default. The exception is `/boot` on an encrypted root: both systems start
   through "Linux Boot Manager", the new one is the default in its menu, and the
   user must pick the old one there. So the sheet says to turn the computer off
   and on again and to pick the old system if a menu shows. The sheet links
   [`docs/support.md`](../docs/support.md). It is unproven with a real user, and
   no run has followed its steps for a new system that does not start.
5. **Migrate**: `pkexec bootc-rebase rebase --target-image IMAGE
   --target-backend BACKEND`, stdin `/dev/null`, with the flags from the
   review. A package host always adds `--accept-cross-base`. No package moves
   over on that route, so Ubuntu to Fedora loses nothing more. A progress
   bar shows four stages (check, download, install, boot menu), which the
   app reads from the tool's output markers (`Pulling`, `[phaseN]`,
   `[deploy]`, `Bootloader:`, and `=== Step N/8` on a package host). stdout and stderr
   stream into a log under "Show Details". Exit 0 offers "Restart Now" and
   "Restart Later" (`systemctl reboot` on the host, unprivileged through
   logind). The page also says that the current system stays in the boot
   menu as the previous entry. Any other exit shows a plain reason and the
   next step. The app knows these reasons: no space ("Free up space and try
   again"), network, a missing or unknown signature, and a dismissed password
   prompt. "Try Again" checks the same system again. The page also says
   whether the old system still starts. It says so only when nothing shows that
   another system may start next. Else it promises nothing and says to copy
   important files before a restart. That is the case after any of these: a move
   reached the install stage (`INSTALL_STAGE` in `migrate.py`); `bootc switch`
   started; the tool reports a pending OSTree transaction or an earlier boot
   transaction; "Go back" or "Remove" ran and failed; the app closed while a
   move or one of these ran; a move or "Go back" finished and the computer has
   not restarted; `bootc status` shows a queued rollback or a staged system
   with another image; or `bootc-rebase status` shows a move whose new system
   does not run (its report stays, so this also holds after you went back from
   such a move), reports unfinished work on stderr, fails or cannot start. The
   app reads the `bootc status` and `bootc-rebase status` cases from the tools
   when it starts. One move is not detected: on an ostree host that still has
   an older install report, `status` prints that old route and hides a newer
   staged composefs move with a copied `/var`. It
   keeps the others in `move-unfinished` in its state directory. After a
   finished move or "Go back" the record holds until the computer restarts.
   After a move or a change that did not finish, it holds until a later move
   finishes and the computer restarts. The report of the tool,
   from its last `Error:` line on, is under "Technical Details". When the user quits during the move, the app asks first.
6. **Go back**: after a package host switched, the app on the new system
   offers the old system again. The probe runs `bootc-rebase status`,
   unprivileged, on a booted bootc system. A `Rollback entry:` line means
   that a "Previous system" entry exists, and `Migrated from:` gives its
   name. The choose page then shows "Go back to NAME" above the offers.
   The user confirms in a dialog, and the app runs `pkexec bootc-rebase
   undo --reboot`. That command makes "Previous system" the default boot
   entry and puts back the old firmware boot order. Then it restarts the
   computer. The files in `/home` stay, because both systems use the same
   `/home`. If the command fails, a message tells the user to pick "Previous
   system" in the boot menu. When `undo` refuses because the rollback entry
   or the files it boots are missing (it changed nothing), the message says
   instead that the start entry is missing or incomplete, that nothing was
   changed, that the old system's files were not checked, and to keep the
   old system and the drive as they are and ask for help.
   After a move from ostree to composefs, the app offers "Go back" too. It
   runs `pkexec bootc-rebase rollback --reboot`, which puts the old system
   first in the boot order of the firmware. The app does not offer to remove
   the old system there. When `rollback` refuses before it changes the boot
   order because the old boot entry is missing, its `/boot` partition cannot
   be read, or the firmware did not keep the entry, the message is the same
   "start entry is missing or incomplete" one as for `undo`. When it refuses
   because the old system was already removed (`/sysroot/ostree` is gone),
   the message says that the old system is no longer on this computer, that
   nothing was changed, and to ask for help. When it refuses because the
   computer did not start in UEFI mode, the message says so and that nothing
   was changed. When it refuses because the computer already started the old
   system, the message says that Go Back is not needed. Any other failure,
   and a refused password, keep their own messages.
   After a move from ostree to ostree, the app offers "Go back" when `bootc
   status --json` (already read for the probe) lists a previous deployment
   of another image than the running one. The row names the old system when
   an offer of the catalog has that image, and is otherwise unnamed. The row
   is absent when there is no previous deployment, when it is the same image
   as the running one (a later update replaced the old system), when a
   rollback is already queued, when bootc-rebase reports a move that has not
   started, and when the status cannot be read. The app runs `pkexec bootc
   rollback`, which makes that deployment the next start and changes nothing
   else, and then `systemctl reboot`. The dialog and the go-back sheet say
   that `/etc` belongs to each deployment, so changes to it in the new system
   do not come along, and that `/var` is shared. If `bootc rollback` fails,
   the message says that the system that runs now starts again. If only the
   restart fails, it names the old system as the one that starts next. The
   app cannot tell a first move from a later switch between two images:
   after going back, the new system is the previous deployment, and the row
   names it. There is no "Remove" row there. Unproven: unit tests with
   hand-written `bootc status --json` files only, no VM run.
   Under it, "Remove NAME" deletes the old system permanently. The app first
   runs `pkexec bootc-rebase commit --plan-json`, which changes nothing. A
   dialog then shows the old system, each folder that is deleted and its size,
   the space to be freed, the folders that stay and why, and the firmware boot
   entries. It warns that the apps of the old system and everything in the
   deleted folders are lost, also data outside `/home`, and that "Go back"
   ends. "Remove" stays off until the user accepts the loss and either says
   that they have a backup or skips it. When the tool refuses or fails, or
   the app cannot read the plan, nothing is deleted and the dialog says
   why. Then the app runs `pkexec bootc-rebase commit --apply --yes`. That
   command deletes the old system's own folders and its "Previous system"
   boot entry. It keeps `/home` and every folder that the new system still
   uses. Then the two rows go away.

`bootc-rebase` is bundled as `/app/libexec/bootc-rebase` and run as
`<app-path>/libexec/bootc-rebase`, `app-path` being the `[Instance]` key of
`/.flatpak-info` (the host path of `/app`). Outside the Flatpak it is
`$TUNAOS_BOOTC_REBASE`, else `bootc-rebase` on `$PATH`. A user (`--user`)
installation keeps that binary in the user's home, writable by the user,
and `pkexec` runs it as root; a system installation keeps it root-owned.

The `data/catalog.json` copy must equal `../catalog/catalog.json` byte for
byte (`tests/test_migrate.py` fails otherwise; `cp ../catalog/catalog.json
tunaos_media_writer/data/catalog.json` after a catalog change). The Flatpak
installs `../catalog/catalog.json` itself.

## Run from source

```bash
cd linux
python3 -m tunaos_media_writer --fake-helper tests/fake_helper.py   # fake helper, no udisks2
TUNAOS_MEDIA_HELPER=/path/to/tunaos-media-helper python3 -m tunaos_media_writer
TUNAOS_BOOTC_REBASE=/path/to/bootc-rebase python3 -m tunaos_media_writer   # migrate with that binary
```

Needs GTK ≥ 4.10 and libadwaita ≥ 1.5 (Ubuntu 24.04 works; the Flatpak ships
GNOME 51). `--fake-helper PATH` runs that executable instead of the helper
and skips udisks2; the fake helper's "drives" are image files under
`$FAKE_HELPER_DIR`. The migrate mode has no fake switch in the app: the tests
put `tests/fake_host.py` first on `PATH` as `flatpak-spawn`, `pkexec`,
`bootc` and `systemctl`, and as `bootc-rebase` under a fake `app-path`.

## Your own image

"Use Your Own Image…" in the menu of the first USB step makes a USB stick
from an image that somebody else built. The user types two things:

- The image: `ghcr.io/owner/name:tag` or `quay.io/owner/name:tag`. Without a
  tag it is `latest`. A digest is not accepted.
- The GitHub repository that must have signed it: `owner/name`, or
  `owner/name@branch` for a branch other than `main`. For
  `ghcr.io/owner/name` the app fills in `owner/name`. For quay.io or a longer
  path the user must type it.

The app runs `check-image --image REF --signed-by SIGNER`. It shows the
USB-stick step only when a keyless signature of that repository passes. A
refusal shows the helper's message and selects nothing. Then the step and the
"Erase?" prompt say which
repository built and signed the system. The signature shows only who built the image,
not that it is safe or that it starts.

The helper says in its check whether it adds an installer to such an image or
to a Bootables listing (`installer`, [`helper/PROTOCOL.md`](../helper/PROTOCOL.md)).
It adds one for Intel and AMD PCs, and none for ARM. When it adds none, the app says from the USB-stick step to the last page that the stick
or file starts the system to try it and may have no installer
(`Source.may_lack_installer`, `strings.TRY_TEXT`).

`build --image REF --signed-by SIGNER` checks the signature again. If the
signer or the digest is not the one of the first check, the app deletes the
ISO, writes nothing and asks for a new check.

No link and no command-line argument of the app can name an image or a
signer. An image signed with a key needs the helper on the command line
(`--signed-by-key`, [`../helper/PROTOCOL.md`](../helper/PROTOCOL.md)).

The tests use a fake helper. An ISO of a real custom image, built and written
with this app, is unproven (#212).

## Tested and untested images

Step 1 labels an image that no installation test covers "Not tested", with
the reason, and repeats it before it erases a USB stick. An image that failed
its test is never listed. The helper's `catalog`
event has the results; see [`../helper/PROTOCOL.md`](../helper/PROTOCOL.md).

## Links from iso.tunaos.org

`tunaos-media-writer://build?target=ID` (the desktop file registers the
scheme; `Exec=tunaos-media-writer %u`) and `--target ID` open the app on that
catalog target and wait on the USB-stick step; see
[`../helper/PROTOCOL.md`](../helper/PROTOCOL.md#opening-the-app-on-a-target). The app is a
unique `GApplication` with `HANDLES_COMMAND_LINE`, so a link opened while it
runs is forwarded to the running window and the second process exits.

```bash
python3 -m tunaos_media_writer --fake-helper tests/fake_helper.py --target yellowfin:kde:linux/amd64
python3 -m tunaos_media_writer 'tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64'  # to the running one
```

`tunaos-media-writer://build?bootables=OWNER/ID` opens a listing of the
[Bootables](https://github.com/tuna-os/bootables) catalog, on the same page as
a row of the list. **Continue** runs `check-image --bootables OWNER/ID`. The
helper verifies the signed catalog and the image signature. Then the app shows
the USB-stick step, and says who signed the image. A listing of a TunaOS
catalog image is built as that catalog target instead, as described in
[The list of systems](#the-list-of-systems). A refusal shows a message and
selects nothing. When the list does not have the listing,
or there is no list, the app runs the check at once.

`tunaos-media-writer://build?system=ID` opens a system that is not a bootc
image, such as Vanilla OS or Ubuntu Core Desktop. "Other Image-Based Systems"
on the first USB step lists all of them. The app writes the project's own
installer to the stick: the helper downloads it and compares it with the
project's checksum. The app says where the installer comes from. "Move this computer" does not offer these
systems, because bootc cannot install them.

## Tests

```bash
cd linux
python3 -m pytest                      # protocol, catalog, flow, controller (fake helper), migrate (fake host), real GLib loop
xvfb-run -a dbus-run-session -- python3 tests/ui_smoke.py --out /tmp/shots   # walks all steps of both modes, PNG per step
sudo python3 tests/loop_e2e.py         # udisks2 loop device: unmount → OpenDevice → write --fd → verify
python3 tests/try_vm_boot_e2e.py       # needs KVM: boot the "Try first" plan, check its shared folders
```

`try_vm_boot_e2e.py` downloads a Fedora Cloud image as a test guest and uses
temporary `HOME` and data folders. It needs `/dev/kvm`, QEMU, `qemu-img`,
`virtiofsd`, OVMF and `genisoimage`, and fails when one is missing. It can run
as an ordinary user with access to `/dev/kvm`. As root in a container it also
needs `--cap-add=DAC_READ_SEARCH`, or `virtiofsd` does not start. The
`try-vm-boot` CI job runs it with system programs and no window.

The `linux-try-vm.yml` workflow runs the same script inside the Flatpak
sandbox (`--qemu`, `--virtiofsd`, `--firmware`, `--display gtk`,
`--genisoimage` and `--work-dir` choose the programs and the display). It
builds `org.tunaos.MediaWriter.TryVMTest.yml`, a test-only manifest that
includes `try-vm-modules.yml` (QEMU 11.1.4, virtiofsd 1.15.0) and the app's
Python code, under Xvfb. `org.tunaos.MediaWriter.yml` does not include the
modules, so the released bundle is unchanged. The job is not in the merge gate
and no release calls it. The test folders reach the sandbox with
`flatpak run --filesystem=`, which is not the portal path. The job summary
lists what the modules add to the bundle (in the job summary of run
[53199162734](https://github.com/tuna-os/escape-hatch/actions/runs/53199162734),
which passed: QEMU, `qemu-img` and `virtiofsd` ran inside the sandbox with
`-display gtk` under Xvfb and two vhost-user-fs folders). Neither job checks
portal folders, the screens, a person's own host, aarch64 or the direct start
([ADR 0004](../docs/adr/0004-linux-try-vm.md#the-boot-check-in-ci)).

`loop_e2e.py` never touches a real disk: it creates a file-backed loop
device, mounts a FAT filesystem on it, and runs the controller's write step.
With `TUNAOS_MEDIA_HELPER` set it uses the real helper, which must be built
with `-tags testdevices` (it then accepts the loop device through
`TUNAOS_MEDIA_HELPER_TEST_DEVICES`; release builds ignore that variable).

## Build the Flatpak

```bash
flatpak-builder --user --install-deps-from=flathub --force-clean \
  --repo=repo build linux/org.tunaos.MediaWriter.yml
flatpak build-bundle --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo \
  repo TunaOS-Media-Writer-Linux-x86_64.flatpak org.tunaos.MediaWriter
```

The helper module downloads Go modules, so it builds with `--share=network`
(fine for our own bundle; Flathub would need vendored sources).

The `bootc-rebase` module builds [`../bootc-migrate/`](../bootc-migrate/)
from this repository (a `dir` source). Thus each bundle carries the
`bootc-rebase` of its own commit, and no pin needs an update.
The binary runs on the host, not on the GNOME runtime. It is a fully static
musl binary with vendored OpenSSL. The module pins Rust 1.100.1 (`rustc`,
`cargo`, `rust-std` for the GNU and musl targets) and musl 1.2.6 by URL and
sha256. The build fails if the result has a dynamic loader.
Crates download with `--share=network`.

CI: [`.github/workflows/linux.yml`](../.github/workflows/linux.yml)
(also triggered by `catalog/**` for the embedded copy check, by
`bootc-migrate/**` for `bootc-rebase`, and by `iso-builder/safedrives/**` for the helper)
builds x86_64 and aarch64 bundles in `ghcr.io/flathub-infra/flatpak-github-actions:gnome-51`,
then installs each bundle on a clean runner and runs, inside the sandbox, the
helper (`version`, `drives`, `catalog`), the pytest suite against the
installed code, and the UI smoke (screenshots uploaded as
`media-writer-linux-screenshots-<arch>`). It also runs as `workflow_call` for
the release workflow.

## Signing

The bundle is unsigned; integrity comes from the release's `SHA256SUMS`
(see the job summary of each build).

## Not covered automatically

- The polkit prompt itself (CI and the loop test run with root authority).
- Writing a physical USB stick.
- A real `bootc-rebase rebase` (run it only on a disposable bootc VM) and the
  host's polkit prompt for it; the tests run the real command lines against
  `tests/fake_host.py`.
