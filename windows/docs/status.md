# Verification status — what is proven, on what evidence

This page carries the detailed red/green state that used to live in the
README: what has been proven end-to-end, on which rigs, with which caveats.
The [ROADMAP](../ROADMAP.md) says where the project is going; this page says
what the evidence supports today. The verification ladder itself is defined
in [milestones.md](milestones.md).

## Current release and acceptance boundary — 2026-11-02, release updated 2026-11-22

Update, 2026-12-04: the current release is
[TunaOS Media Writer 0.4.0](https://github.com/tuna-os/media-writer/releases/tag/media-writer-v0.4.0),
published from this repository. Its Windows download is
`TunaOS-Media-Writer-Windows-x64.msi`. The boundary below records the last
wootc-repository release; it does not by itself prove the MSI.

The latest full release in the wootc repository is
[`v0.1.0-alpha.2`](https://github.com/tuna-os/wootc/releases/tag/v0.1.0-alpha.2),
published on 2026-11-21. Its primary downloads are the native
`*-Installer-Setup.exe` setups and `native-SHA256SUMS`. `wootc-legacy.exe`, the
Wails build, is in this release only. Its gate run
([44935879205](https://github.com/tuna-os/wootc/actions/runs/44935879205))
installed the build from its GUI in a Windows 11 VM. The VM then booted Linux
from `root.disk` and then the graduated native disk. The earlier
`v0.1.0-alpha.1` (2026-08-22) has only the Wails executables.

The native package cutover (#345) merged and closed on 2026-10-31. The
`v0.1.0-alpha.2` gate does not prove the accessibility, hardware, offline,
soak and full-cycle gates. Issue #688 tracks the post-cutover
defects in authority and publisher policy.

The maintainer reaffirmed VM-first as an RC requirement on 2026-10-30 in
[#596](https://github.com/tuna-os/wootc/issues/596#issuecomment-6514382140).
Closure of #178 does not establish complete acceptance here.
That still needs a desktop on Windows, persistent work, and native promotion of the same system.
A CI fixture showed such a desktop on 2026-12-31 (see [Phase 1](#phase-1-linux-inside-windows)); the app's own path is unproven.
The soak has no recorded start; earlier native/Wails passes cannot count.

The following dated records remain historical evidence. References below to
#209 or #399 as open describe their old run context; both issues are now
closed. Neither closure upgrades an old matrix row to a candidate pass.

The native-cycle matrix below records Windows seed → deploy → native Linux boot
→ seeded file readable from Linux. It does not prove Phase 1 inside Windows.
[ADR 0004](adr/0004-restore-vm-first-product.md) needs a usable Linux VM,
with persistent user work, before native promotion. That gate remains open.

Update, 2027-01-02: the arrival page of the new system (`wootc-first-boot-check`,
[#1133](https://github.com/tuna-os/escape-hatch/issues/1133)) has an opt-in switch
to count its outcome (`app_first_boot_ok` or `app_first_boot_problem`, see
[funnel.md](../../docs/funnel.md)). Unit cases cover it with a stub sender. It is
unproven on a real system: no VM run or hardware run has seen the request.

## Development-worktree checks — 2026-11-02

These checks exercise the current source work. They are not a released artifact,
hosted matrix acceptance, or permission to open a support-policy gate.

| Check | Observed result and boundary |
|---|---|
| Full fast tier | Passed Bats, Python and Go modules, including catalog synchronization, recovery, import and session controls. |
| PowerShell | Repository syntax lint, the new native observer parser, and all 136 PowerShell unit checks passed on Linux; not Windows mutation proof. |
| Native shell components | All 195 portable shell tests passed. Native/UI test projects cross-built; actual WinUI execution/setup remains unproven. |
| Legacy frontend | All 65 mock-backed GUI cases passed. Browser interaction also exercised editable secondary profiles, duplicate refusal and corrected input contrast; not native Windows proof. |
| Mounted migration scripts | Isolated Corral Ubuntu VM running privileged Fedora containers: main suite 90/90, auxiliary folder/profile suites 6/6, 6/6 and 12/12. Actual ordinary-user Documents editing/reopen, preserved Windows originals, collisions and refusal paths were exercised on seeded files, not real BitLocker. |
| Linux credential backend | Actual isolated Secret Service creation/reopen and locked, missing-keyring and unavailable-service states exercised. This does not prove a real authenticated browser/application session. |

The fixture for nested Windows reached a Windows lock screen, but lacked a
usable control channel for QGA. This record claims no pass for a native Windows full-cycle,
real BitLocker/TPM, signed setup, firmware mutation or VM promotion of the same system.

## Phase 1: Linux inside Windows

| Gate | Status | Evidence as of 2026-12-31 |
|---|:--:|---|
| Windows-hosted VM readiness | 🟡 | Experimental helper preflight passed under nested WHPX: both disks, DHCP, scratch mounts, and matching serial/IPC marker. That preflight installed no target; the next row has the fixture desktop. The app's own path to a desktop is unproven |
| Persistent target preparation and first desktop | 🟡 | Fixture only, on a hosted Windows runner: runs `53007585997`, `53070015906`, `53101491067`, `53171617429`, `53198823022` and `53206875183` prepared the disk and showed its desktop in a QEMU window. The app's own launch path and the "Try first" screen are unproven |
| Guest work survives VM restart and native promotion | 🟡 | Runs `53007585997`, `53070015906` and `53101491067`: a marker file of the first boot is there in a second VM boot. The native boot export of a real prepared disk failed in `53070015906` (before its helper VM) and in `53101491067` (no NTFS driver in the image), and passed in `53171617429` (`export_outcome: passed`; the same run has both marker boots `written`/`present` and the window opened, with the desktop in the pictures). In `53198823022` the test also booted a copy of the disk from a temporary NTFS VHD with the exported kernel and native initramfs (Step A): `native_disk_outcome: passed`, `marker_native_disk: present`, shutdown `clean`; run `53206875183` (head `1c0f0c0d7`, with the `loop=` path and the short-read check) gave the same result. That is not a direct start. A direct start of that disk is not run ([plan](experiments/vm-direct-start-plan.md)). Migration acceptance remains open |

On the review page of a first installation, the opt-in panel
(`WOOTC_EXPERIMENTAL_VM=1`) has the heading "Try first". There, a PC that
cannot run the VM gets the engine's reason, in plain language, and buttons for
the ways on: the restart trial, "Switch now, keep the old system" and "Replace
Windows" (the last two only where the engine offers them). A button sets the
choice and runs the engine check again, so the review page follows it. Windows
stays the default for the restart trial. A PC below 6 GB RAM is not offered the
runtime setup. This fallback is unit-tested only (Go tests in `windows/app`, xUnit
in `Wootc.Shell.Tests`): a real Windows PC without virtualization is not run,
shared folders, app mapping in "Try first" and the direct start (Step B) are not run.
The source for the direct start now exists: the export carries the image's
target-signed shim and GRUB, and `InstallPreviewForReal` runs the host preflight,
stages the ESP and arms a one-time boot entry through `boot_txn.go`
(unit-tested on a temporary ESP and a simulated BCD store; not run on Windows;
no button calls it yet).

CI builds a test-signed VM runtime (`windows-vm-runtime.yml`) and keeps it as a
short-lived artifact. It also checks that runtime on a hosted Windows runner and
records whether WHPX works there. No release ships the runtime, so a released
build cannot set up the Linux window. A CI fixture has shown the desktop in a window
(run `53007585997`, below). The app's own path to that window is unproven.

Run `52854859887` recorded this on a hosted `windows-latest` runner:

| Observable | Result |
|---|---|
| WHPX boot sector probe (`whpx,kernel-irqchip=off`) | passed; no detail and no QEMU stderr |
| `HypervisorPlatform` feature | Enabled |
| RAM | 16 GiB |
| Free space | C: 24.4 GiB, D: 219.3 GiB |

The probe runs a 512-byte boot sector. It installs no Linux and shows no desktop,
so the probe does not prove a desktop. A second job in the same workflow has the real helper
prepare a persistent disk under WHPX on such a runner. Its result is report
only.

Run `52890298437` (attempt 1) passed the preparation. Its receipt and helper
logs record:

| Observable | Result |
|---|---|
| Outcome and detail | `passed`; detail empty |
| Accelerator | `whpx,kernel-irqchip=off` |
| Elapsed time | 442 seconds |
| Peak disk use | target 4,353,228,800 bytes (4.1 GiB), scratch 7,193,493,504 bytes (6.7 GiB); capacity 40 GiB each |
| Helper result | `success`, with the file system and EFI verified and the account created |
| QEMU stderr | `failed to get xsave state: No error`, twice |

That run did not boot the prepared disk. The job now boots it after a pass, with
the QEMU arguments the app uses but no display, and keeps pictures of the guest
screen for 10 minutes. Run `52929487946` is the first boot recorded here. Its
`captured` outcome says only that QEMU stayed up and wrote pictures. A picture
from a hidden VM is not proof of a desktop in a window on Windows, and no
desktop is claimed until someone has looked at one.

Run `52904176467` (attempt 1) is the first run of the job with the boot step.
Its preparation failed, so the boot did not run. The receipt and helper logs
record:

| Observable | Result |
|---|---|
| Outcome and detail | `failed`; `builder did not supply one completed, successful installation receipt` |
| Boot outcome and detail | `not run`; no detail |
| Elapsed time | preparation 138 seconds; no boot time |
| Boot pictures | 0 |
| Peak disk use | target 0 bytes, scratch 6,770,196,480 bytes |
| Serial log | the image was pulled; in `bootc install`: `Fatal glibc error: CPU does not support x86-64-v3` |

The passing run used the same image and accelerator. The logs of both runs do
not show the CPU of the runner or of the guest, so why one guest lacked
x86-64-v3 is unproven. The helper now writes the guest CPU and its missing
x86-64-v3 flags to the serial log, and the receipt names the runner CPU and that
guest report.

Run `52929487946` (attempt 1, head `9c751114`) ran these diagnostics, passed the
preparation and booted the prepared disk in a hidden VM on a hosted runner:

| Observable | Result |
|---|---|
| Outcome and detail | `passed`; detail empty |
| Boot outcome and detail | `captured`; detail empty |
| Host CPU | `AMD64 Family 25 Model 17 Stepping 1, AuthenticAMD` |
| Guest CPU | `AMD EPYC 9V74 80-Core Processor`, `x86-64-v3-missing=none` |
| Accelerator | `whpx,kernel-irqchip=off` |
| Elapsed time | preparation 379 seconds; boot 600 seconds |
| Peak disk use | target 4,354,408,448 bytes, scratch 6,811,746,304 bytes; capacity 40 GiB each |
| Boot pictures | 20, all the same file: 1280x800, black with a short text cursor at the top left |
| QEMU stderr | preparation: `failed to get xsave state` twice and a GLib `WaitForMultipleObjectsEx failed` warning twice; boot: empty |

The boot serial log shows the firmware, GRUB 2.12 and its entry
`Yellowfin (ostree:0)`, then the image's own install checks: 15 passed and 1
failed. The failed one is that the system has booted; its state was `starting`.
At that moment `gdm.service` was active, `graphical.target` was inactive and no
unit had failed. The log ends there. No picture shows a desktop or a login
screen, and these files do not show why. This guest had x86-64-v3, so the cause
of the failure in run `52904176467` stays unproven.

The fixture boot now also passes the guest a systemd unit as an SMBIOS
credential. Each minute for 8 minutes it writes the unit states, the sessions,
the display connectors and parts of the journal to the serial log. The installed
disk is not configured for it.

Run `52946361459` (attempt 1, head `f3a4a978`) is the first run with these boot
diagnostics:

| Observable | Result |
|---|---|
| Outcome and detail | `passed`; detail empty |
| Boot outcome and detail | `captured`; detail empty |
| Elapsed time | preparation 324 seconds; boot 600 seconds |
| Boot pictures | 20, all the same file: 1280x800, black with a short text cursor at the top left |
| QEMU stderr | preparation: `failed to get xsave state` twice; boot: empty |

The serial log holds 8 `WOOTC_DIAG` blocks, from 69 to 492 seconds of guest
uptime:

| Observable | Result |
|---|---|
| System state | `starting` in the first block, `running` in the other 7 |
| `graphical.target` | inactive in the first block, then active |
| Display manager (gdm) | active in all blocks; no entries in its own journal |
| Pending jobs | 6 in the first block, with `flatpak-preinstall.service` running; then none |
| Failed system units | none |
| Sessions | none |
| Display | `card0-Virtual-1` connected and enabled, `bochs-drm` |
| Journal errors | `gnome-shell`: `Settings schema 'org.gnome.shell' is not installed`, then a core dump and `Failed to start org.gnome.Shell@gdm.service` |

So the login screen stayed black because GNOME Shell aborted. The image of this
run has no `org.gnome.shell` schema: no layer holds
`org.gnome.shell.gschema.xml`, and its `gschemas.compiled` does not list the
schema. This was read from the image layers on 2026-12-31. The
[2026-09-26 helper experiment](experiments/vm-helper-2026-09-26.md) found the
same fault in this image: the `gnome-shell-common` package was absent. The
fixture now uses the `yellowfin:gnome` amd64 image of 2026-12-19
(`sha256:c979412420c81f31ceb9bc9737ca875f6d8537b0c321212b1746ea857d55f87f`),
which has both. The app's catalog uses the `yellowfin:gnome` tag, not the old
digest.

Run `52963431351` (attempt 1, head `c4c6b6ea`) boots that image:

| Observable | Result |
|---|---|
| Outcome and detail | `passed`; detail empty |
| Boot outcome and detail | `captured`; detail empty |
| Elapsed time | preparation 533 seconds; boot 600 seconds |
| Boot pictures | 20, of which 7 are distinct files, all 1280x800 |
| Pictures 1 to 10 | the GDM login screen: one user (the fixture account), "Not listed?", the Yellowfin logo and a clock |
| Pictures 11 to 20 | one and the same file, all black |
| QEMU stderr | preparation: `failed to get xsave state` twice; boot: empty |

The serial log holds 8 `WOOTC_DIAG` blocks, from 72 to 494 seconds of guest
uptime:

| Observable | Result |
|---|---|
| System state | `starting` in the first block, `degraded` in the other 7 |
| `graphical.target` | inactive in the first block, then active |
| Display manager (gdm) | active in all blocks |
| Pending jobs | 7 in the first block, with `flatpak-preinstall.service` running; then none |
| Failed system units | `mcelog.service` |
| Sessions | the `gdm-greeter` user only; idle from the sixth block |
| Display | `card0-Virtual-1` connected; enabled in the first 5 blocks, then disabled |
| Journal | GNOME Shell 50.0 runs; the excerpts hold no missing-schema error and no core dump, unlike run `52946361459` |

So in that run the prepared disk reaches a login screen, in a hidden VM
(`-display none`) on a hosted runner. The black pictures come after the greeter
went idle, so the screen blanking is the likely cause.

The fixture also checks whether a file stays on the disk. In the first boot, a
fixture unit writes a marker file, runs `sync` and turns on automatic login for
the fixture account. The test then asks the guest to shut down, and stops QEMU
if it does not. A second boot of the same disk reports on the serial log whether
the marker is there.

Run `52976300802` (attempt 1, head `0377ad87`) is the first run of this check.
Its job passed:

| Observable | Result |
|---|---|
| Preparation | `passed`, 774 seconds; detail empty |
| First boot | `captured`, 600 seconds; marker `written`; shutdown `clean` |
| Second boot | `captured`, 300 seconds; marker `present`; shutdown `clean` |
| Pictures | first boot 20, of which 7 are distinct files; second boot 10, of which 6 are distinct; all 1280x800; 12 distinct in total |
| First picture of each boot | one and the same file: the boot splash with the Yellowfin logo |
| First boot, pictures 2 to 11 | the GNOME desktop of the fixture session, in the overview: top bar, search field, wallpaper and dock. The dock holds more apps from picture 6 |
| First boot, pictures 12 to 20 | one and the same file, all black |
| Second boot, pictures 2 to 10 | the same desktop overview; none is black |
| QEMU stderr | empty for the preparation and both boots |

The serial logs hold 8 `WOOTC_DIAG` blocks in the first boot (79 to 503 seconds
of guest uptime) and 4 in the second (74 to 256 seconds):

| Observable | First boot | Second boot |
|---|---|---|
| System state | `starting` in blocks 1 and 2, then `running` | `running` |
| `graphical.target` | inactive in blocks 1 and 2, then active | active |
| Display manager (gdm) | active | active |
| Pending jobs | 7 in blocks 1 and 2, with `flatpak-preinstall.service` running; then none | none |
| Failed system units | none | none |
| Sessions | the fixture account only; idle from block 6 | the fixture account only; not idle |
| Display | connected; enabled in blocks 1 to 5, then disabled | connected and enabled |
| Journal | GNOME Shell 50.0 runs; the excerpts hold no core dump or missing-schema abort; one extension, `custom-command-list`, cannot open its schema | the same |

So the prepared disk reaches a desktop in a hidden VM on a hosted runner, and a
file of the first boot is there in a second boot of the same disk. This run did
not try a window on Windows or a direct start of the disk.

The job then boots the same disk a third time, for 3 minutes, with the display
that the app uses for its window. It takes pictures of the Windows screen and
records in the receipt whether QEMU opened a visible window, and why not if it
did not. The result is report only.

Run `52988004835` (attempt 1, head `296df430`) is the first run of the third
boot. Its job passed, but **no window opened**:

| Observable | Result |
|---|---|
| `window_outcome` | `not opened` |
| `window_detail` | `no visible window of the QEMU process; 12 hidden windows` |
| Screen capture error | none; 6 pictures of the Windows screen, 1024x768, of which 4 are distinct files |
| What the screen pictures show | the Windows Server 2025 desktop of the runner with the runner's own terminal window; no QEMU window |
| Elapsed time and stop | 180 seconds; shutdown `clean` |
| Guest pictures | 6, of which 4 are distinct: the boot splash, then the GNOME desktop overview; none is black |
| QEMU stderr | empty |

The other boots of that run:

| Observable | Result |
|---|---|
| Preparation | `passed`, 751 seconds; detail empty; QEMU stderr `failed to get xsave state` twice |
| First boot | `captured`, 600 seconds; marker `written`; shutdown `clean` |
| Second boot | `captured`, 300 seconds; marker `present`; shutdown `clean` |
| Pictures | first boot 20, of which 8 are distinct: splash, then the desktop overview in 2 to 11, black from 12; second boot 10, of which 6 are distinct: splash, then the desktop overview |
| Guest state | the fixture account only; no core dump or missing-schema abort; `mcelog.service` failed in every block of all three boots, so systemd reports `degraded` |

The app and the fixture build the desktop process with the same function, and it
set `HideWindow`. Windows then hides the first window that a process shows. That
is the likely cause of the hidden windows. The desktop launch no longer sets it.
It sets `CREATE_NO_WINDOW`, so that QEMU opens no console window. The helper VM
stays hidden.

Run `53007585997` (attempt 1, head `1f4c0843`) is the first run with that change.
Its job passed, and **a window opened**:

| Observable | Result |
|---|---|
| `window_outcome` | `opened` |
| `window_detail` | `gdkWindowToplevel, 1296x839` |
| Screen capture error | none; 6 pictures of the Windows screen, 1024x768, of which 3 are distinct files (`…-window-boot-screen-01.png`, `-03.png` and `-05.png`) |
| What the screen pictures show | a window titled `QEMU (TunaOS (VM))` on the runner's Windows desktop, with the GNOME desktop overview in it: clock, search field and wallpaper. The window is larger than the screen, so its right and lower parts are not in the pictures |
| Elapsed time and stop | 180 seconds; shutdown `clean` |
| Guest pictures | 6, of which 3 are distinct: the GNOME desktop overview; none is black |
| QEMU stderr | empty |

The other boots of that run:

| Observable | Result |
|---|---|
| Preparation | `passed`, 621 seconds; detail empty; QEMU stderr `failed to get xsave state` twice |
| First boot | `captured`, 600 seconds; marker `written`; shutdown `clean` |
| Second boot | `captured`, 300 seconds; marker `present`; shutdown `clean` |
| Pictures | first boot 20, of which 8 are distinct: the desktop overview in 1 to 10, black from 11; second boot 10, of which 6 are distinct: the desktop overview |
| Guest state | the fixture account only; no core dump or missing-schema abort; `mcelog.service` failed in every block of all three boots, so systemd reports `degraded` once startup ends |

So the first done-when item of #953, a Linux desktop in a window, is met on a
hosted Windows runner. The pictures are in the artifact
`wootc-vm-prepare-53007585997-1`, which GitHub keeps for 14 days. The fixture
does not go through the app's own launch path (`launchManagedDesktop`) or a "Try
first" screen, so those stay unproven. It also turns on automatic login, which
the app does not do. The second item, a file still there after a direct start,
is not run: see the [plan](experiments/vm-direct-start-plan.md).

Run `53070015906` (attempt 1) repeats those boots and is the first run that
tries the native boot export:

| Observable | Result |
|---|---|
| Preparation | `passed`, 440 seconds; detail empty |
| First boot | `captured`, 600 seconds; marker `written`; shutdown `clean`. Guest pictures 1 to 10: the GNOME desktop overview; 11 to 20: black |
| Second boot | `captured`, 300 seconds; marker `present`; shutdown `clean`. Guest pictures: the GNOME desktop overview |
| Window boot | `opened` (`gdkWindowToplevel, 1296x839`), 180 seconds; shutdown `clean`. The 6 pictures of the Windows screen show the window `QEMU (TunaOS (VM))` with the GNOME desktop overview in it, cut off at the right and lower screen edges |
| Native boot export | `failed`: `runtime file is not signed: %SystemDrive%/ProgramData/Microsoft/Windows/Caches/cversions.2.db` |

The export refused the runtime folder, which held a file that was not there when
the job verified it at the start. The likely cause: the app gave QEMU an
environment without `SystemDrive`, so Windows did not expand `%SystemDrive%`
and wrote its cache under QEMU's working directory, the runtime folder. The
environment now has `SystemDrive`, and the runtime check did not change. That
this removes the file is unproven (unit test only, no Windows run). The app runs
the same check before it uses the runtime. The app's own launch path and the
"Try first" screen stay unproven.

Run `53101491067` (attempt 1) repeats those boots and the native boot export:

| Observable | Result |
|---|---|
| Preparation | `passed`, 468 seconds; detail empty |
| First boot | `captured`, 600 seconds; marker `written`; shutdown `clean`. Guest pictures 1 to 10: the GNOME desktop overview; 11 to 20: black |
| Second boot | `captured`, 300 seconds; marker `present`; shutdown `clean`. Guest pictures: the GNOME desktop overview |
| Window boot | `opened` (`gdkWindowToplevel, 1296x839`), 180 seconds; shutdown `clean`. The 6 pictures of the Windows screen show the window `QEMU (TunaOS (VM))` with the GNOME desktop overview in it, cut off at the right and lower screen edges |
| Native boot export | `failed`: `builder failed: installed kernel and userspace have no NTFS driver` |
| Guest state | `mcelog.service` failed, so systemd reports `degraded`, in the first, second and window boots |

The runtime check of the export passed this time. The export reached the helper
VM and stopped before dracut: the image has no `ntfs3` module and no `ntfs-3g`.
The helper now carries its own `ntfs-3g` with its loader and libraries, and adds
it to the native initramfs of such an image. That the export then passes is
unproven (unit tests, and a local start of the driver from Alpine 3.21; no
Windows run). That the driver mounts the volume is not run.

Run `53171617429` (attempt 1, main at `8232e342`, with the NTFS driver fix):

| Observable | Result |
|---|---|
| Preparation | `passed`, 576 seconds; detail empty; peak use target 6,092,488,704 and scratch 9,622,519,808 bytes |
| First boot | `captured`, 600 seconds; marker `written`; shutdown `clean`; 20 guest pictures |
| Second boot | `captured`, 300 seconds; marker `present`; shutdown `clean`; 10 guest pictures. The last one shows the GNOME overview |
| Window boot | `opened` (`gdkWindowToplevel, 1296x839`), 180 seconds; shutdown `clean`. The window `QEMU (TunaOS (VM))` on the Windows screen holds the GNOME overview, cut off at the screen edges; guest picture 6 shows the full overview |
| Native boot export | `passed`; `export_detail` empty |

The export passes, so the NTFS driver fix works for this image. A boot of the
exported kernel and native initramfs on a copy of the disk is Step A of the
[plan](experiments/vm-direct-start-plan.md). Run `53198823022` ran it (below).

Run `53198823022` (attempt 1, head `b23c56aa`, the change of PR #1277 with Step
A), read from the receipt, the logs and the pictures of the artifact
`wootc-vm-prepare-53198823022-1`. `windows-vm-runtime / windows-prepare` was
green:

| Observable | Result |
|---|---|
| Preparation | `passed`, 546 seconds; detail empty; peak use target 6,088,032,256 and scratch 10,520,035,328 bytes |
| First boot | `captured`, 600 seconds; marker `written`; shutdown `clean`; 20 guest pictures |
| Second boot | `captured`, 300 seconds; marker `present`; shutdown `clean`; 10 guest pictures. The last one shows the GNOME overview with the tuna wallpaper |
| Window boot | `opened` (`gdkWindowToplevel, 1296x839`), 180 seconds; shutdown `clean`. The window `QEMU (TunaOS (VM))` on the Windows screen holds the GNOME overview, cut off at the screen edges |
| Native boot export | `passed`; `export_detail` empty |
| Step A: `native_disk_outcome`, `native_disk_detail` | `passed`, empty |
| Step A: `marker_native_disk` | `present` |
| Step A: `native_disk_elapsed_seconds`, `native_disk_shutdown` | 145, `clean` |

The two Step A pictures (`*-native-boot-01.png`, `-02.png`, identical files)
show only the SeaBIOS line "Booting from ROM..." on a black screen. They do not
show the desktop. What Step A proves comes from the serial log
(`*-native-boot-serial.log`) and the receipt: the native initramfs found the
host NTFS volume on `/dev/vda1`, mounted it with `ntfs-3g` after `ntfs3` was
missing ("unknown filesystem type"), attached `wootc/disks/root.disk` as
`/dev/loop0`, and confirmed the root UUID. The system then booted to the GNOME
desktop contract check (`TUNAOS_DESKTOP_CONTRACT_OK`), the log has the line
`WOOTC_MARKER=present`, and the shutdown unmounted the host NTFS and powered
off. The builder log of the first boot ends with `STATUS=SUCCESS`
(`filesystemVerified` and `efiVerified` true). The QEMU error logs hold only
`failed to get xsave state` lines and one GLib `WaitForMultipleObjectsEx`
warning; the error logs of the first boot, the second boot and the window boot
are empty.

Step A therefore passed: a copy of the prepared disk, on an NTFS volume of a
temporary VHD, is started by the exported kernel and native initramfs, and the
file of the first VM boot is there. **Step A is not a direct start.** No ESP,
firmware entry, Secure Boot or BCD was involved. A direct start of that disk is
not run and the second done-when item of #953 stays open.

Run `53198823022` was green under its 165-minute limit, so the job fit in it;
the duration is **not recorded**: the artifact holds no job timing. Run
`53206875183` (below) was green under the limits of 155 minutes for the job and
130 for `go test`, so the job fit in them; its duration is not recorded either. The receipt's own timers add up to 1,771
seconds (546 + 600 + 300 + 180 + 145), about 30 minutes. The 145 s of
`native_disk_elapsed_seconds` count from before the VHD is made, so they hold the
VHD creation, the sparse copy and the boot; only the export has no timer. Read the real duration on the run page before judging the limit.

Run `53206875183` (attempt 1, head `1c0f0c0d7`: the `loop=` path of the disk
copy, the short-read check of `copyNonZero` and the 130m/155m limits),
read from the receipt, the logs and the pictures of the artifact
`wootc-vm-prepare-53206875183-1`. `windows-vm-runtime / windows-prepare` was
green. Step A is report-only, so the green check alone proves nothing; the
receipt does:

| Observable | Result |
|---|---|
| Preparation | `passed`, 525 seconds; detail empty; peak use target 6,094,258,176 and scratch 9,554,558,976 bytes |
| First boot | `captured`, 600 seconds; marker `written`; shutdown `clean`; 20 guest pictures |
| Second boot | `captured`, 300 seconds; marker `present`; shutdown `clean`; 10 guest pictures |
| Window boot | `opened` (`gdkWindowToplevel, 1296x839`), 180 seconds; shutdown `clean`. Window picture 6 shows the window `QEMU (TunaOS (VM))` with the GNOME overview and the tuna wallpaper, cut off at the screen edge |
| Native boot export | `passed`; `export_detail` empty |
| Step A: `native_disk_outcome`, `native_disk_detail` | `passed`, empty |
| Step A: `marker_native_disk` | `present` |
| Step A: `native_disk_elapsed_seconds`, `native_disk_shutdown` | 147, `clean` |

The two Step A pictures (`*-native-boot-01.png`, `-02.png`) show only the
SeaBIOS line "Booting from ROM..." on a black screen (the first also has a
cursor); they do not show the desktop. The serial log shows: `ntfs3` unknown,
the host NTFS mounted via `fuse-ntfs-3g`, `root.disk` attached as `/dev/loop0`
with three partitions, `TUNAOS_DESKTOP_CONTRACT_OK`, `WOOTC_MARKER=present`, and
the host NTFS unmounted before power off. The builder log ends with
`STATUS=SUCCESS`. The error logs hold only `failed to get xsave state` lines.

So the `loop=` path and the short-read check ran in a passing Step A, and the
run fits the 130m/155m limits. The job's wall-clock time is **not in the
artifact**; the receipt's timers add up to 1,752 seconds (525 + 600 + 300 + 180
+ 147). **Step A is not a direct start**: no ESP, firmware entry, Secure Boot or
BCD was involved. A direct start is **not run**, and the second done-when item of
#953 stays open. Shared folders, app mapping and the virtualization-unavailable
paths are not run. This run needed no code change.

In run `52884018335`, that job stopped with a harness error: QEMU exited before
the guest started. The helper's arguments used `-drive serial=`, which QEMU no
longer accepts. A Linux QEMU 10.2.2 rejects that argument and starts with the
replacement. The run kept no QEMU stderr, so this cause is not confirmed on
Windows.

The [Windows preflight evidence](experiments/vm-first-2026-09-26.md#experiment-3-windows-hypervisor-prerequisites)
used a disposable target and scratch disk. It did not install a distro.
The 2 GiB helper reached its readiness marker in 396 seconds and powered off.
These nested-server timings do not measure performance on older PCs.
A helper result does not prove Phase 1.

## Installer-medium payload spike — blocked, 2026-11-28

The plan is to write the CI-qualified installer medium (tunaOS ADR 0018) into
`root.disk` with `tunaos-media-helper medium`, instead of the deployer's
`bootc install`. The spike has no code yet, because it has no input:

- tunaOS publishes no installer OCI image yet. `image-installer.yml` keeps the
  publish step off until the owner confirms the media types.
- The pass check is a `run-e2e.sh` run on the KVM rig. That run must boot the
  live session of the medium from `root.disk` under Secure Boot.

Start the spike when one installer image for `bonito:gnome` is on ghcr.io.
Until then, the deployer and fisherman stay the only payload.

## "Replace Windows", stage 1 — unproven, 2026-12-04

The plan in media-writer#35 is "keep, then reclaim". Stage 1 is in the source.
The app shows a new choice on the account page. When the person selects it,
the install shrinks C: and makes two empty partitions for Linux after C:. The
partitions are a 2 GiB `/boot` and a root of the same size as `root.disk`.
Windows stays, and `root.disk` stays on its drive.

- The receipt is `linux-room.json` in the protected receipt folder of
  ProgramData. A copy for Linux is at `<storage>\wootc\install\linux-room.json`. Stage 3
  reads the two partition GUIDs from this copy.
- Uninstall with "give the space back" deletes the two partitions and extends
  C: to its earlier size.
- Status: unproven. Only the tests ran, and they replace the storage commands
  with mocks. No `windows-e2e` cell has measured C: before and after on a real
  Windows VM.
- The proof cell is the `replace_windows` input of `windows-e2e-nightly.yml`,
  with `gui_install`. The cell does a full Windows install on a 160G disk. It
  checks C: and the two partitions after the install. Then it runs the
  uninstaller with `-remove-partition` and checks that C: has its earlier size.
  In this cell, the failed checks of the migration suite are warnings. A fresh
  install signs in to Windows as "Docker", but the account for Linux is
  "wootc". The GUI nightly on main checks the migration.

## "Replace Windows", stage 3 — proven on one cell, 2026-12-05

Stage 3 moves Linux from `root.disk` into the two partitions of stage 1. The
decision is in media-writer#35: copy the current system, block for block. The
first supported system is ostree on xfs. A composefs system has its own section
below.

- `wootc.exe graduate` arms the move. It checks the room, writes
  `wootc_graduate=<boot>,<root>` into `EFI\wootc\grubenv` and arms the one-time
  boot of the wootc entry. The Manage screen of the Windows app has the same
  step: "Move <name>…" (maintenance action `move-linux`). It shows after the
  first Linux start, while the room is empty. It asks once, then restarts.
  The E2E still uses `wootc.exe graduate`. Drive mode cannot use the Manage
  screen yet.
- GRUB clears the variable before the kernel starts, so the move runs once.
- In the Phase 2 initramfs, `wootc-graduate.service` runs after the attach of
  `root.disk` and before `sysroot.mount`. The static binary is
  `payload/graduate`. Before it writes, each partition must match the kernel
  command line and `linux-room.json`. It checks the GPT type, the size, the
  place after C: and the disk GUID. The partition must have no signature, or
  only its own recorded partial copy. Then it copies `/boot` and root. It
  reads both back and compares them. It updates the fstab and the boot
  entries of the copy. Then it gives each copy a new UUID. The record is
  `\wootc\install\linux-graduation.json`, with the state `copying`,
  "failed" or "graduated". The log is `linux-graduation.log`.
- Each copy keeps the filesystem of its source. Yellowfin has an ext4 `/boot`
  and an xfs root. For ext4, the Phase 2 overlay brings the e2fsprogs of the
  image. A missing UUID tool stops the move before it writes.
- Each file of the move in `\wootc\install` gets the security descriptor of
  `state.json`, which Windows made. Without it, Windows refuses the whole
  folder (run 47502546559).
- A refusal also goes into the record, with the state `refused` and the reason.
- After a power loss, the record stays at `copying`. The next Phase 2
  boot clears the partial copy before it mounts root.
- `wootc-esp-sync` adds a native entry (`EFI/wootc/native-*`, root on the
  partition, no `loop=`) and makes it the default of the wootc menu. The Phase
  2 entry and Windows stay on the menu. Windows Boot Manager stays the firmware
  default.
- A native boot mounts the Windows volume only, for the User Data Bridge.
- Every uninstall refuses with exit code 3 while the record says
  "graduated", also one without `-remove-partition`. A plain uninstall would
  delete the boot entry and `EFI\wootc`, so Linux would no longer start.
  `-remove-linux` is the explicit choice to delete Linux. The Manage screen
  has the same choice: a check box that deletes Linux and gives its space back
  to C:. It shows only after the move, and the confirmation names the deletion.
  Only tests ran for this check box. No run on a Windows PC has used it.
- Status: proven on one cell, yellowfin:gnome (ostree, ext4 `/boot`, xfs
  root), in run 47547302394 with 100 checks passed. That run graduated,
  booted natively from `/dev/sda5` and returned to Windows. Uninstall refused
  with exit code 3. Then the give-back gave C: its earlier size. No run has
  shown the refusal of a plain uninstall yet. Other images, btrfs and composefs are not run.
- The proof cell is the same `replace_windows` input of
  `windows-e2e-nightly.yml`. After the first Phase 2 boot it arms the move
  and checks the record. It returns to Windows and boots the native entry.
  It checks that root is the partition with no `loop=`. Then it checks that uninstall
  refuses and that the partitions stay. The last uninstall uses
  `-remove-partition -remove-linux`.

## "Replace Windows", stage 4 (Remove Windows): proven on one cell, 2026-12-14

Stage 4 deletes Windows and gives its space to Linux. The decisions are in
#35 (comments 7443807905 and 7443812991). The engine is
`wootc-graduate remove-windows`. The Linux app (`wootc-go-native-gui`) shows
"Remove Windows…". It opens an `AdwAlertDialog`. Its destructive button stays
off until the person ticks the box that says they understand that Windows
goes for good.

- The app offers it after 3 native boots and 24 hours. In E2E drive mode,
  there is no wait. `wootc-remove-windows.service` counts the boots.
- The person gets a notification when the offer is available (#231). At each
  boot, the service writes the offer to `/run/wootc/remove-windows-offer.json`.
  `wootc-remove-windows-offer.timer` writes it again every 15 minutes. Thus
  AC power or the end of the 24 hours can make the offer available in the
  same session. The timer runs `remove-windows offer`. That command only
  writes the offer. It does not count a boot or continue a removal.
  At each login, `wootc-remove-windows-notice` reads the offer and shows one
  notification to an administrator. A click opens the dialog. After two
  "Not now" answers, or after the removal starts, it shows no more
  notifications. If the offer is not available at login, the notice waits.
  It reads the file again every minute. The app also reads this file when it runs without root.
  The E2E cell checks that the notice is due before the removal and stops
  after it. A unit test checks the notification on a test D-Bus service. No
  run has seen it on a desktop yet.
- The app does not offer it, and the engine does not start it, in three
  cases. The computer runs on battery. The Linux root has less than 2 GiB
  free. Linux cannot read the Windows drive on this start (a locked
  BitLocker C:, or a failed host bind). In the last case, the copy step also
  stops. Without the drive, it sees no bridged folder and copies nothing.
  The next boot tries again.
- **Your Games** has a **Copy to Linux** button (#79). It runs
  `wootc-games-overlay copy <user>`, which unmounts the games, copies them,
  updates their launcher entries and mounts the others again. While it runs, a
  per-user lock makes a second copy, Prepare and `fresh` refuse. A later run
  updates an entry that an earlier run missed. Unit tests cover it. The window, the authorization prompt and a real copy on an installed
  system are unproven. No E2E run has tried it.
- It also refuses while an adopted game (#79) has no copy in Linux, or when
  it cannot search a home folder for games. The base files of such a game are
  only on the Windows drive. The message names the games. It tells the person
  to close the games and launchers, sign in as each user that it names, open
  **Your Games** and press **Copy to Linux**. The button cannot copy a game
  that was reset, that Windows changed or that has a damaged record. For a
  reset, stale or unreadable record, the message names the `umount`, `fresh`
  and `prepare` commands that the game needs. It also gives them for a game
  that the button says it cannot reset. `prepare` names the one game, and the
  commands apply only while Windows still has the game and it can run on Linux.
  A folder name that is not a game-id never goes into a command. The engine looks again
  at each step before it deletes the partitions. After the bridge is off, a
  game can no longer be copied. The message then says so. The person can only
  delete the folder of the game to give it up. No E2E run and no real
  installed system has tried this refusal or the button.
- Linux must have the Windows drive C: itself open. The host volume is not
  enough. On a BitLocker PC, the host volume is the unencrypted volume with
  `root.disk`, and C: can stay locked.
- On a BitLocker C:, Linux makes a copy of Documents at the first boot and
  does not update it. Before the removal, `wootc-copy-windows-documents
  --final` compares each Windows document with the copies in Linux. It
  copies each file that has no identical copy into a new folder of
  Documents. It does not change Linux files. If the copy fails,
  the removal stops, and Windows stays.
- After the confirmation, it copies each bridged folder into Linux. It turns
  off the bridge and the units that need it (the mounts of adopted games and
  the first-boot evidence), drops `wootc.host_uuid=` from the native entry, and
  puts the Linux firmware entry first. Then the computer restarts.
- On a boot without Windows, it deletes C: and the MSR in one GPT write. This
  is the commit point. It identifies each partition by the room receipt and
  by its GPT type. It refuses a partition that is in use.
- A new partition in the space of C: becomes `/var`. The next boot copies
  `/var` in the initramfs (`wootc-varmove.service`), compares the copy and
  adds it to the fstab.
- Then it deletes WinRE, and root grows into its space. Last, it removes the
  Windows Boot Manager entry, `EFI/Microsoft` and the Phase 2 files.
- Each step writes its stage to `/var/lib/wootc/remove-windows.json` on the
  Linux root. Until the commit point, Windows still starts after a refusal.
- Status: proven on one cell. The cell is yellowfin:gnome (ostree, ext4
  `/boot`, xfs root, C: not encrypted). The proof is E2E nightly 49196929194
  on main, with `gui_install`, `replace_windows` and `remove_windows`.
  Every stage passed, from the room to the removal. The seeded Documents
  file was in the Linux home folder. `/var` (135 GB) was the partition in
  the space of C:. The Files app showed that size. Linux started again by
  itself, with no `loop=` and no `wootc.host_uuid=`. No run has tried
  BitLocker, other images, btrfs or composefs.
  A cancelled removal and a power loss during it are not run (#949). The
  E2E input `interrupt_removal=cancel` is the check for the first. The input
  `interrupt_removal=power-loss` is the check for the second: it exists, and
  no run has tried it. It resets the VM between two steps, after the
  confirmation and before the first restart, not in the middle of a write.
  Run 52908160158 (main, 4e4e162a) stopped before both, at the stage 3
  Graduation boot: no agent identified itself within 45 minutes. The cause is
  unknown, and both removal checks remain unproven.
  Run 52968101581 (main) stopped at the same boot. Its six opened pictures
  show the same screen from 7 to 45 minutes: `wootc-attach` could not mount
  the Windows drive read-write (`ntfs3=0 ntfs-3g=yes`), and systemd then
  waited for the root device without a limit. Why ntfs-3g refused is unknown,
  because the initramfs discards its error. The E2E harness now asks for it
  in a debug shell and records what Windows sees after a reset; no run has
  tried that yet. The cancelled removal and the power loss remain unproven.
  Run 53022970060 asked (#949). In the debug shell of the same stuck boot,
  `ntfs-3g` failed with `libntfs-3g.so.93: cannot open shared object file`,
  and `ntfs3=0`: the initramfs had the program without its library. The
  cause of the missing library is not confirmed. The code had one defect that
  explains it: for an image with no ntfs-3g, the deployer copied only the
  library's symlink into the deployment. The first Phase 2 boot could still
  mount, because the overlay in front of that initramfs brings its own
  ntfs-3g. `wootc-esp-sync` then replaces the file with the `/boot` initramfs,
  which has no overlay. The deployer now copies the file contents, and it
  stops the deployment if the kernel has no ntfs3 (module or built in) and
  ntfs-3g cannot run there. The debug shell also records which ntfs-3g and
  libraries the initramfs has. No run has tried these changes. The cancelled
  removal and the power loss remain unproven.
- The app offers "Replace Windows" on every channel since that run. Before
  it takes space, it refuses the cases that no E2E has run:
  - BitLocker on C: (only the E2E cell can run it, see below);
  - root.disk on a drive other than C:, if C: does not use BitLocker;
  - an encrypted Linux root;
  - composefs or systemd-boot (see the next section). The app hides the
    choice when the person selects such a system. The engine also refuses
    it from the catalogue entry of the image.

### A composefs system: Bluefin Dakota (#232)

The code for `ghcr.io/projectbluefin/dakota:stable` is in place. No E2E run
has carried it through yet. Thus only E2E drive mode allows it, and the app
refuses it for real users. The design is in
[#232](https://github.com/tuna-os/escape-hatch/issues/232#issuecomment-7722788563).

- Dakota has no `/boot` filesystem. `root.disk` holds an ESP and one ext4
  root. The boot entries and the kernels of bootc are in the `/boot` folder of
  root. Thus stage 3 copies only root, when the command line has
  `composefs.digest=` (or `composefs=`). The 2 GiB `/boot` partition stays
  empty. The record has an empty `/boot` pair.
- The block copy keeps the composefs objects and their fs-verity data. Thus
  `composefs.digest=` does not change. The fix-ups edit the entries in
  `/boot/loader/entries` of the copy and the fstab of each deployment
  (`state/deploy/*/etc/fstab`).
- `wootc-cfs-boot sync` writes the menu. After the move it adds one native
  entry for each bootc entry, and the first one is the default. A native entry
  boots the deployer kernel with `phase2-overlay.cpio`, as Phase 2 does,
  because the Fedora shim trusts only that kernel. The Phase 2 entries stay as
  the way back. Each boot renders the entries of the system that it started.
  Thus a `bootc upgrade` on the native system gets to the menu.
- Stage 4 moves the stateroot `/var` (`state/os/default/var`). bootc does not
  mount a `/var` from fstab. Thus `wootc-cfs-var.service` in the overlay
  mounts the `/var` partition on the stateroot folder before
  `bootc-root-setup.service`. If this mount fails, the boot stops.
- The E2E cell records `bootc status` and `bootc upgrade` on the native boot
  (`linux-native-bootc.txt`). This record is not a gate.
- The Dakota E2E records bootc status and always runs `upgrade --check` plus
  `switch --check` when supported on the Phase-2 root.disk boot
  (`phase2-bootc.txt`), even when status succeeds. Each operation has a
  600-second timeout. Whether these check-only operations are read-only on
  Dakota's composefs backend is unverified. Non-zero check exits without an
  ESP-error marker produce an inconclusive verdict; the probe is not a gate.
  #417 remains unproven until a Dakota matrix run exposes a conclusive verdict.
- Refs #417; this does not close it. A live Dakota run must still determine
  whether real `bootc upgrade`/`bootc switch` hit the ESP error; an
  owner-approved upstream report/fix is still required if it appears.
- The hosted Dakota run now shows the verdict as a run annotation: a notice for
  `no_esp_error`, a warning for each other verdict. The verdict is also in the
  name of an artifact, `phase2-bootc-verdict-<verdict>-<case>-<run id>`.
  The probe is still not a gate. Run 50998827681 (`bluefin-dakota-win11pro`)
  showed the annotation with the verdict `esp_error_seen`. In that run,
  `bootc upgrade --check` exited 1, and `bootc switch --check` is unsupported
  on that image. Which command printed the ESP error is still unproven. The
  named artifact is also unproven until someone has looked at it.
- The annotation now also gives the ESP result of each command
  (`status_esp_error`, `upgrade_esp_error`, `switch_esp_error`) and, if the log
  sanitizer succeeded, one log line each from `bootc status` and
  `bootc upgrade --check`. No run has shown these fields yet (unproven).
- Not done: the native system keeps the deployer kernel. A kernel update of
  the image does not get to the native boot. Phase 2 has the same limit.
  Thus the NVIDIA driver of a composefs image may not load (#717). The installer
  warns about this before the installation. The native app also shows the
  warning on the review page and in the confirmation, before the person starts
  the install. If Windows does not give the device list in 10 seconds, the
  warning says that the graphics card was not checked. This has unit tests only,
  and no Windows run. With Secure Boot off and the GRUB
  chain, the warning says that the system is set to start the image's own kernel
  (the next item), and when it uses the deployer kernel instead. No run on an
  NVIDIA PC exists (not run).
- With Secure Boot off, the Phase 2 menu of a composefs system has one more
  entry, "(own kernel, experimental)" (#717). It starts the default deployment
  with its own kernel. It is now the default, with a fallback to the deployer
  kernel after a failed try. Run 51737720245 passed with the default (see below;
  pictures not looked at). The fallback is unproven (VM run not run). After
  "Replace Windows" the native entry is the default, with the installer's kernel.
  The native system also has an own-kernel entry, off by default and for testers
  only. A tester turns it on with the file `EFI\wootc\native-own-kernel` on the
  ESP ([steps](systemd-boot.md#the-own-kernel-entry-experimental)). With Secure
  Boot off, the next native sync then adds an entry that can be selected and is
  not the default. It has no fallback and gets no pending `/var` move. It has
  unit tests only, and no VM run has booted it. A VM run is necessary before it
  can be on by default. The own-kernel E2E knob now works with
  `--replace-windows`, and then it also tests this entry (not run). A weekly VM
  test run exists (`windows-e2e-own-kernel.yml`), and it can also be dispatched. Its
  runs up to 51674103839 tested a
  selected entry that was not the default. Its run 51558714042 proved the
  firmware seeding with the real VM image, and Secure Boot was off in Windows.
  Run 51560840500 completed the normal Phase 2 cycle up to this check. Both
  runs found no own-kernel entry: the 512 MiB ESP had 187781120 bytes (179 MiB)
  free, and the space rule asked for more than that. The rule now asks for the
  kernel and 16 MiB. The VM test now uses a 1024 MiB ESP and a full Windows
  install. Its runs 51584202281, 51605389387, 51586969563 and 51607343303
  failed at the Secure Boot check: Windows said that Secure Boot was on, so the
  boot of the entry was not tried. The test now mounts a firmware template with
  Secure Boot off, and turns Secure Boot off again after the install if it is
  still on. Run 51630944388 had the second step and no template mount. It got
  past the Secure Boot check, but the own-kernel boot check failed: the kernel
  file was `deployer-vmlinuz`, not the image's own. Run 51644592873 on main has
  both steps. It got past the Secure Boot check after a full Windows install,
  and the menu had the own-kernel entry, but the Linux that booted ran
  `deployer-vmlinuz` too. It is not recorded which step turned Secure Boot off.
  This run did not prove the boot of the entry, and the cause of its failure is
  unknown. Run 51646815457 failed: the harness selected the entry, and the check
  still did not get the image's own kernel. The entry then got the fixed id
  `wootc-own-kernel`, and the test selects it by that id instead of its title.
  Run 51674103839 passed: in a hosted VM with Secure Boot off, the entry
  selected by that id booted the image's own kernel, one of its modules loaded,
  the menu went back to `set default=0` and Windows returned. Windows said
  after the install that Secure Boot was off, before any second edit. The pass
  fits the title explanation of the failure in run 51646815457, but the cause
  was not confirmed. Run 51680274463 (`main` at `9f21eac8`, which still selected
  by title) failed. Its logs show that the menus had the title of this entry as
  the default, but GRUB started the entry "Bluefin". Fedora's GRUB matches such
  a title to an entry whose whole title is its first word. A choice by hand in
  the menu does not use the title. The test now also makes GRUB print the config
  file it read and the default it saw on the serial console. Run 51680274463 did
  not print them. The test also saves the serial of a boot of the wrong kernel
  (not run).
  Run 51737720245 (`main` at `83745647`) passed by its logs; pictures were not
  looked at. In a hosted VM with `dakota:stable`, Windows said that Secure Boot
  was off, before any second edit. GRUB highlighted the own-kernel entry as the
  default and started it after its countdown. Kernel 7.3.9 of the image ran, the
  module `dummy` loaded, the try was cleared, the menu went back to
  `set default=0` and Windows returned. The serial log of this run does not have
  the two GRUB lines that the test adds. The VM has no NVIDIA GPU, so the pass
  says nothing about the NVIDIA driver. Still open: Secure Boot on (not run), the
  native own-kernel entry (not run) and the check on an NVIDIA PC (not run).
- The fallback is unproven (unit tests only, no VM run). The entry records
  `wootc_own_try=<kernel copy>` in `EFI\wootc\grubenv` before it loads the
  kernel. The boot-time sync on a boot of that kernel clears it; the sync at
  shutdown does not. While it stays, the menu
  starts entry 0, the deployer kernel. A new kernel (update or rollback) gets one
  new try. If GRUB cannot write the file, entry 0 stays the default. A kernel
  that hangs needs a shutdown or a power cycle by the user; the fallback acts on the next
  start. If Secure Boot is turned on after a sync, the old menu starts entry 0
  (`lockdown=y` in GRUB; unit test only).
- Limit of the fallback: a good boot means only that the boot-time sync ran. It
  runs early in userspace, before startup has finished. A service that hangs
  after it, a black screen or a hung desktop does not trigger the fallback. The
  user must select the normal entry in the boot menu at each start.

### BitLocker on C: (#232)

Most Windows 11 laptops have device encryption on. The app still refuses
"Replace Windows" on these PCs. The code for this case is in place, but no
E2E run has carried it through yet. Only E2E drive mode allows it.

- Linux cannot start from a file in an encrypted C:. Thus `root.disk` is on
  an unencrypted volume, and C: stays encrypted. The app refuses "Replace
  Windows" with BitLocker on C: and Linux stored on C:. It also refuses
  while Windows encrypts or decrypts C:.
- Before it shrinks C:, the app stores the BitLocker recovery key, as for
  each BitLocker install. Linux needs the key to open C: and copy the files
  of the person. Without the key, the app takes no space from Windows.
- On a PC where C: is the only drive, the install first makes the new
  volume `wootc-data` for `root.disk` (see below). Then stage 1 shrinks C:
  again for the room. The order on the disk is C:, the room, `wootc-data`,
  then WinRE. Before the first change, the app makes sure that C: can give
  both and still keep 20 GB free.
- Stage 1 shrinks the encrypted C:. The room goes after C:. The volume with
  `root.disk` stays after the room. `wootc.exe graduate` finds the install
  on that volume.
- Stage 4 needs C: open in Linux, with the recovery key. It updates
  the copy of Documents first (see above).
- The alpha channel still refuses each BitLocker install (#34). The E2E
  cell uses the beta channel.
- After the removal, the volume that held `root.disk` stays on the disk.
  Linux does not use its space yet. This volume also stops the growth of
  root into the space of WinRE.
- Status: not proven. The E2E cell is the nightly with `bitlocker=on`,
  `gui_install`, `replace_windows` and `remove_windows`. It now uses the
  new volume that the installer makes (see below).
- Nightly 49257556657 (on the branch of #232) stopped before the install
  form, with a `StorageObservationFailure`. The cause was in the harness:
  it put `channel.txt` in `C:\wootc` and also in `F:\wootc`. Neither drive
  had an install, so the engine had two roots for its configuration. It
  refused them, and the shell showed this as a storage failure.

### Install beside Windows on a BitLocker C:

On a PC with only a BitLocker C:, the installer now offers a new drive for
Linux. It uses the method of `setup-wootc.ps1`, which the BitLocker cell of
the script path proves (`el10-gnome-win11pro-bitlocker`):

- The engine makes the offer only when BitLocker has fully encrypted C: and
  no other volume can hold Linux. The offer shows as drive C:, the drive that gives
  the space, with the words "create new Linux drive". Linux is never stored on C:.
- When the install cannot use any drive, the account page gives the reason
  above the drive list. The reason is BitLocker on C:, a BitLocker conversion
  that runs or is paused, too little free space, or no suitable drive. On the
  alpha channel, BitLocker on C: gives this reason also when a second drive is
  in the list. This text is not proven in a real install run.
- The engine keeps 20 GB free on C: for Windows. It refuses before any
  change when C: has less room.
- Before any change, the engine reads the recovery key of C: and stores it.
  Without the key, nothing changes.
- The engine shrinks C: and formats a new NTFS volume, `wootc-data`, from
  the free space. A receipt records the volume, so "give the space back"
  can remove it later. C: stays encrypted.
- Device encryption also encrypts new volumes. The engine turns it off on
  the new volume only. It continues after two readings in a row show no
  encryption on that volume.
- The install then runs on the new volume, as on any unencrypted volume.
- E2E nightly 49452507059 proved the new volume through the GUI. The beta
  and stable channels offer it. The alpha channel refuses each BitLocker
  install (#34).
- Status: proven. The E2E cell is the nightly with `bitlocker=on` and
  `gui_install`.
- Nightly 49416426220 restored the base image of Windows from the cache.
  For 30 minutes, the fixture script did not show the state of C:. The
  run stopped before the installer started. The harness now prints the raw
  state of C: when the fixture script shows no state.
- Nightly 49425534811 installed Windows on the default 80G disk. C: had
  56 GiB free, and the 30 GB disk of the test needs about 76 GiB. The
  engine correctly made no offer. This cell now uses a 160G disk. A
  restored base image keeps its small C:, so the cell always installs
  Windows in full.

## Historical native-cycle evidence (KVM E2E rig: Windows 11 + TPM 2.0 + Secure Boot)

These runs armed native installation from Windows. Earlier reports called that
step “Phase 1”; they did not run the installed Linux desktop inside Windows.

- ✅ **Arm (rung 1):** the real `wootc.exe` arms a virgin Windows VM over QGA —
  root disk, signed chain, one-shot BCD, `state.json = armed` (24/24).
- ✅ **Deploy:** the Secure Boot chain launches the deployer and fisherman lays
  down a full bootc image into `root.disk` — every post-deploy check passes
  (dracut hook, services, loop-root BLS args, ESP kernel-sync, `host-esp.conf`).
- ✅ **Native Phase-2 boot (rung 2):** the signed Windows BCD → shim → GRUB
  chain boots the installed Bluefin system from the NTFS-hosted `root.disk`.
  The initramfs mounts NTFS with the kernel driver, attaches the raw disk with
  `losetup`, resolves the root UUID, runs OSTree prepare-root, switches to the
  real deployment, reaches the graphical system, and exposes Linux QGA.
- ✅ **Graduate to native disk (Phase 3 / rung 3):** the VM boots Phase 2,
  independently verifies a blank `/dev/sdb`, runs the native `bootc install`,
  reboots into the graduated system, and confirms the file seeded in Windows
  survived onto the native disk — Windows and `root.disk` untouched (29/29).
- ✅ **GUI-driven native cycle:** native install → native Linux boot →
  graduation, armed by the **real `wootc.exe` GUI** (drive mode),
  green end-to-end on `bluefin:lts`. The timelapse on the
  [walkthrough page](https://tuna-os.github.io/wootc/e2e/latest/) is that run.
- ✅ **E2E-gated releases:** `v0.1.0-alpha.1` was published only after a fresh
  full GUI-driven run passed on the exact tagged commit; nightly green runs cut
  automatic pre-releases from the SHA they proved.

Native shell controls have UI Automation and xUnit tests. Migration bridges and the planner have
unit coverage. These component checks do not prove the VM desktop or that user
work survives a change from VM to native boot.

The GUI follow-up [run 36255744397](https://github.com/tuna-os/wootc/actions/runs/36255744397)
proved the expired-password repair, an interactive Windows session, and GUI launch.
It then timed out on the management screen without an Install click.
The app classified staged payload files as a previous installation. [Issue #399](https://github.com/tuna-os/wootc/issues/399)
remains open; this run did not reach the deployer or Linux.

The later [GUI run 36265248670](https://github.com/tuna-os/wootc/actions/runs/36265248670)
passed on `7e13b976651893e3079959c76e8314a83652a39e` (2026-09-26).
It restored Windows 11 with BitLocker off and repaired password expiry in the fixture.
It observed an interactive session and clicked Install through the real Wails GUI.
The deployer completed, then installed Bluefin `lts` booted.
The run graduated Linux to a blank disk that the harness had verified.
The graduated system booted from a non-loop root and retained this run's file from Windows Documents.

The failure ledger was empty and the publish job uploaded the timelapse.
The retained [provenance and pass marker](experiments/evidence/2026-09-26-gui-native-cycle/provenance.json)
bind that evidence to its source and artifact.
This was a branch dispatch; #399 requires three passes on the main schedule.
It ended in graduated Linux, so it does not prove a Windows return after graduation.

It does not prove the Windows-hosted VM journey, a GUI editor save, the new installed-boot record, or the WinUI shell.
Later candidates still need their own gates.

The full-install native follow-up [run 36290894695](https://github.com/tuna-os/wootc/actions/runs/36290894695)
passed on `b90e46b` (2026-09-27, #423). The firstboot service in Linux
succeeded and wrote `healthy`. After Windows returned,
`wootc.exe status` also reported `healthy`.
This was the scripted native cycle with BitLocker off. It does not resolve
the GUI failure in #399. An edit of Documents with BitLocker and Phase 1
inside Windows still need evidence.

## Native Windows preview components, 2026-09-27

[Run 36328543336](https://github.com/tuna-os/wootc/actions/runs/36328543336) passed all nine native jobs on head `7aee354`.
The tested merge and build identity was `68e6f452`.
It observed RPC at startup after peer authentication.
It did not create an installer root. ACLs stayed the same. It refused malformed records.

Each package passed the startup check for its brand.
These are component checks with the same elevated user.
Interactive UAC, original-user collection, the minimum OS, and the full native journey remain open.
[The source record](experiments/evidence/2026-09-27-native-serving-readiness/hosted-7a/provenance.json) retains the exact source, jobs, and artifact hashes.
This September component run used Wails as the default. The later native cutover is described above; #343 and #344 still require their own acceptance evidence.

## Build/test matrix

Red/green status per combination, from the KVM E2E rig (laptop runners) and
the hosted-runner matrix (`.github/workflows/windows-e2e-matrix.yml`). Legend:
✅ proven green · 🟡 in progress / partially proven · 🔴 known-red (tracked
issue) · ⚪ not yet run.

**Last full matrix sweep: 2026-07-25 — 12 of 22 cases green**, with targeted
re-runs since (dates on the affected rows).

> ⚠️ **The ✅s below predating 2026-07-27 are currently UNVERIFIED** (per-row
> exceptions are called out — e.g. the `dakota` composefs cell was re-proven on
> the failure-ledger harness on 2026-08-02). Until commit
> `3d7f9e2`, `fail()` only printed — a failed check that did not itself
> abort could not stop the run reaching "ALL TESTS PASSED". A real BitLocker run
> was recorded PASS with `[FAIL] User data NOT visible in Phase 2 $HOME` in its
> own log, which is the North Star assertion itself. The harness now records
> every failure to a ledger and gates the banner on it, so this class of false
> green cannot recur — but the counts above were produced by the old harness and
> are being re-run. Treat them as claims awaiting evidence, not as status.

> ℹ️ **Resolved (2026-07-27):** the hosted-runner TPM blocker
> ([#59](https://github.com/tuna-os/wootc/issues/59)) was ours, not GitHub's —
> our sshd wrapper took PID 1 from `tini`, so `swtpm`'s `-d` daemonization never
> wrote its pid file and dockur silently disabled TPM. Fixed in `4a087eb`;
> GitHub-hosted runners are back in scope.

**Historical native-cycle matrix** (Windows 11 Pro, Secure Boot + TPM 2.0):

| Image family | Backend / rootfs | Native arm | Deploy | Phase-2 boot | Phase-3 graduate | GUI-driven native cycle |
|---|---|:--:|:--:|:--:|:--:|:--:|
| `bluefin:lts` | ostree · ext4-sealed | ✅ | ✅ | ✅ | ✅ (29/29) | ✅ |
| `yellowfin:gnome` (EL10) | ostree · ext4-sealed | ✅ | ✅ | ✅ | ✅ | ⚪ |
| `yellowfin:kde` / `:xfce` (EL10) | ostree · ext4-sealed | ✅ | ✅ | ✅ | ⚪ | ⚪ |
| `bonito:gnome` / `:kde` / `:niri` (Fedora) | ostree · **xfs** (unsealed) | ✅ | ✅ | ✅ | ⚪ | ⚪ |
| `dakota` | composefs-native | ✅ | ✅ | 🔴 [#209](https://github.com/tuna-os/wootc/issues/209) | ⚪ | ⚪ |
| `marlin` (Arch) / `flounder` (Debian) | ostree · xfs (unsealed) | ✅ | 🔴 | ⚪ | ⚪ | ⚪ |
| `bazzite:stable` (Bazzite-branded GUI) | ostree · GRUB2, Universal Blue MOK | ✅ | ✅ | ✅ | ⚪ | ✅ ([38792319332](https://github.com/tuna-os/wootc/actions/runs/38792319332), 2026-10-15) |
| `bazzite-deck:stable` (Bazzite-branded GUI) | ostree · GRUB2, Universal Blue MOK | ⚪ | ⚪ | ⚪ | ⚪ | ✅ ([38844455285](https://github.com/tuna-os/wootc/actions/runs/38844455285), 2026-10-16) |
| `aurora:stable` (Aurora-branded GUI) | ostree · GRUB2 | ✅ | ✅ | ✅ | ⚪ | 🟡 generic exe only ([32613697020](https://github.com/tuna-os/wootc/actions/runs/32613697020), 2026-08-23) |
| `bluefin:stable` (Bluefin-branded GUI) | ostree · GRUB2 | ✅ | ✅ | ✅ | ⚪ | 🟡 generic exe only ([32604804979](https://github.com/tuna-os/wootc/actions/runs/32604804979), 2026-08-22) |

`bluefin:stable` and `aurora:stable` now queue the MOK enrollment of the Universal Blue key too (`mokEnroll` in `app/data/images.json`).
Their kernel is Fedora-signed, but both ship akmods modules signed by `/etc/pki/akmods/certs/akmods-ublue.der`.
In hosted run [39886118219](https://github.com/tuna-os/wootc/actions/runs/39886118219) (`bluefin:stable`, Secure Boot on), the deployer skipped the enrollment, and the kernel refused `v4l2loopback`, so Phase-2 `systemd-modules-load.service` failed.
The green cells above predate that change; no run with the enrollment has been made for either image yet.
`dakota` ships no akmods cert, and this change does not touch it.

A missed MokManager countdown (#286) is recoverable from Windows.
Status: proven for `bazzite:stable` with the GUI in run [50156899479](https://github.com/tuna-os/escape-hatch/actions/runs/50156899479), on `f3fd963c`.
In that run, the first countdown ran out, GRUB refused the kernel, and Windows started.
The app showed "The blue screen timed out", and Continue showed the blue screen again.
The harness enrolled the key, and Phase 2 Linux booted.

MokManager deletes the key request when it starts. If the 10-second countdown runs out, GRUB refuses a kernel signed with the Universal Blue key (runs 38755153727 and 38776066218, `bazzite:stable`).
The Phase-2 GRUB menu now records the refused kernel in `EFI\wootc\grubenv` and starts Windows.

The deployer keeps a copy of the request (`wootc\install\mok-request\`). On Continue, the app writes the same `MokAuth` and `MokNew` bytes again, and the blue screen appears again.

`bluefin:stable` and `aurora:stable` boot a Fedora-signed kernel, so after a missed countdown Linux starts without the key and only the akmods modules fail.
GRUB records no refused kernel there, so the Windows recovery never runs.
For them the deployer installs a helper into `/etc` (`payload/migration/wootc-mok-rearm`, kept by bootc updates).
On each boot while Secure Boot is on and the key is not enrolled, it queues `mokutil --import` again with the catalog password, unless a request is already pending.
A login notice tells the person to restart, with a **Restart now** button.
At shutdown, while a request is pending, it sets BootNext to the boot entry of this system, so the restart shows the blue screen.
When the key is enrolled, the helper removes itself.
Status: unproven (no E2E run yet).
The E2E option `--mok-miss-first` (`mok_miss_first` in `windows-e2e-nightly.yml`) lets the first countdown run out and checks the recovery: from Windows on Bazzite, and from Linux on Bluefin and Aurora (`mok_linux_rearm_check` in `tests/e2e/lib/mok.sh`).

`bazzite:stable` has a green GUI run on 2026-10-15, [38792319332](https://github.com/tuna-os/wootc/actions/runs/38792319332).
It ran on `b102db9`, the head of PR #609, which also contains the launch fix of PR #516.
The harness built the Bazzite-branded installer, and the GUI clicked Install.

The deployer queued the MOK enrollment, and the harness drove MokManager.
After the enrollment, Phase 2 started with the Bazzite kernel under Secure Boot.
Linux read the Documents file from this run, and then Windows started again.
Phase 3 was off, and the image download on Windows (`WOOTC_PRELOAD=0`) was off.

The earlier green run was [32679831098](https://github.com/tuna-os/wootc/actions/runs/32679831098) on `4fd4bc8` (2026-08-24).
On 2026-10-15, [38803985996](https://github.com/tuna-os/wootc/actions/runs/38803985996) also passed with the branded deployer menus of PR #610.
`bazzite-deck:stable` has a green GUI run on 2026-10-16, [38844455285](https://github.com/tuna-os/wootc/actions/runs/38844455285), on `139c29a`, the head of PR #633.
The GUI install, the deploy, MokManager under Secure Boot and Phase 2 passed.
Linux read the Documents file from this run, and then Windows started again and `wootc.exe status` said healthy.

On 2026-10-16, [38832644743](https://github.com/tuna-os/wootc/actions/runs/38832644743) ran on `main` with the scratch sizing of PR #629 (`97552e0`).
The GUI install and the deploy passed. MokManager enrolled the key, and Phase 2 started under Secure Boot.
Then Windows started again, and `wootc.exe status` said healthy.
That run was inconclusive because the Phase-2 guest agent never answered, so the harness could not read the Documents file in Linux.

The deployer had also warned that `qemu-ga` was absent after the ntfs-3g injection.
That warning was a probe defect: the image ships `/usr/bin/qemu-ga`, and the `bazzite:stable` run that passed logged the same warning.
[#633](https://github.com/tuna-os/wootc/pull/633) fixes the probe. Its run above has the guest agent and the user-data check.
Before that, [38804321935](https://github.com/tuna-os/wootc/actions/runs/38804321935) (2026-10-15) stopped when the deployer ran out of space.
The [test record for the Bazzite brand](branded-walkthroughs.md#bazzite-brand-test-record) has each check.

The Aurora and Bluefin current runs installed their image through the GUI.
Phase 2 started, and then Windows started again. Phase 3 was off.
Both runs used the generic `wootc.exe`. The hosted job did not build the brand installer for each image before 2026-08-24.
Thus they prove the image, not the Aurora or Bluefin installer.

[#226](https://github.com/tuna-os/wootc/issues/226) needs a green GUI run of each `branded-*` cell in `tests/e2e/matrix.tsv`.
None of the three cells has that run yet.

`dakota` (composefs-native) went green on the failure-ledger harness —
composefs full chain, run `30710282014` (2026-08-02);
[#28](https://github.com/tuna-os/wootc/issues/28) is closed. Its Phase-2
**first boot after a clean GUI deploy** currently hangs CPU-bound
([#209](https://github.com/tuna-os/wootc/issues/209), 2026-08-22) — being
root-caused for v0.2.0-alpha. `marlin`/`flounder` fail in
`bootc install` with *"bootupd is required for ostree-based installs"*: they are
ostree images that ship no `bootupd`.

On 2026-11-20 `dakota` went back to `experimental` in the catalog (now the `windows-x86_64` block in `../catalog/catalog.json`).
The `dakota:stable` re-run 44702635033 deployed and booted Phase 2.
Then user data, the first-boot record and the return to Windows all failed ([#752](https://github.com/tuna-os/wootc/issues/752)).
It returns to green when a run passes.

**Axes** (against the EL10 / `bluefin:lts` baseline):

| Axis | Status | Notes |
|---|:--:|---|
| Windows 11 Pro | ✅ | primary proven path |
| Windows 11 Home / Enterprise / LTSC | ✅ | all three green on EL10 |
| Windows 10 Pro | ✅ | green in 37 min via the restored Windows base image |
| Windows 10 Home / Enterprise / LTSC | 🔴 | Setup stops on its edition picker — the answer file's product key matches no image in the ISO for those editions — [#58](https://github.com/tuna-os/wootc/issues/58) |
| Root filesystem: `xfs` (unsealed) | ✅ | mounted with explicit `-t` (a typeless mount tried ext4 on xfs) |
| Root filesystem: `ext4` (sealed, fs-verity) | ✅ | proven sealed default |
| Root filesystem: `btrfs` (sealed) | ✅ | green cell on bonito via `wootc.filesystem=btrfs` (2026-08-22); blocked on EL10 kernels whose out-of-tree btrfs kmod is rejected under Secure Boot |
| Encryption: none | ✅ | |
| Encryption: `tpm2-luks` | 🟡 | [#33](https://github.com/tuna-os/wootc/issues/33) fixed (`bffd284`, 2026-08-10) — Phase-2 dracut regen works; green cell re-verification pending under the failure-ledger harness |
| Encryption: `luks-passphrase` | ✅ | [#604](https://github.com/tuna-os/escape-hatch/issues/604): the app hands the passphrase to the deployer. Proven in run [51590315569](https://github.com/tuna-os/escape-hatch/actions/runs/51590315569) on main (2026-12-24), for `ghcr.io/tuna-os/yellowfin:gnome` in a hosted VM with BitLocker off (C: plaintext). After a GUI install, Phase 2 asked for the disk passphrase, booted, and had its root on a LUKS mapping inside `root.disk`. The run's picture of the passphrase prompt was opened. Run [51591857823](https://github.com/tuna-os/escape-hatch/actions/runs/51591857823) on `9b3c7a97` (2026-12-24) passed for the same image on Windows 11 Pro, BitLocker off, GUI install. Its `luks-unlock-prompt` picture shows systemd's `Please enter passphrase for disk root:` prompt in Phase 2. The harness typed the passphrase on the VM keyboard, and the system reached its real root. `luks-root.txt` shows the root source `/dev/mapper/root` as a LUKS2 `crypt` node on a partition of the loop device of `root.disk`. BitLocker on and other images are unproven. The cell is `luks_passphrase=true` with `gui_install=true` in `windows-e2e-nightly.yml` (`run-e2e.sh --luks-passphrase`) |
| BitLocker FDE (unencrypted-volume path) | ✅ | refusal path green 2026-08-22; full install path is the v0.3.0-beta gate — [#34](https://github.com/tuna-os/wootc/issues/34). Setup carves unencrypted volume E: for `root.disk` while C: stays encrypted |
| 200 MiB EFI partition: an image that cannot fit is refused | ⚪ | [#715](https://github.com/tuna-os/escape-hatch/issues/715): the app refuses a composefs image whose startup files do not fit on the EFI partition. **Unproven**: the records of `windows-e2e-nightly.yml` run 51584212503 on main were opened, and all four required results passed. They show that on a 200 MiB ESP (209715200 bytes, 169543680 bytes free) the engine refused `ghcr.io/projectbluefin/dakota:stable`, which needs 285 MiB there with 161 MiB available. No new `root.disk`, ESP file or boot entry appeared. The only screenshot of the run is all black, so no picture supports the claim yet. It counts as proven only when a run has a picture that was opened and shows the refusal or its state. To run it, dispatch `windows-e2e-nightly.yml` with `image=ghcr.io/projectbluefin/dakota:stable`, `gui_install=true`, `small_esp_refusal=true` and `use_base_image=false` (`run-e2e.sh --small-esp-refusal`). Such an image still cannot be installed on that PC |
| Secure Boot `db`: 2011 / 2023 / both / none | ⚪ | harness cells landed for [#322](https://github.com/tuna-os/wootc/issues/322) (`firmware_db=` in `tests/e2e/matrix.tsv`). The VM firmware gets each `db`, and Windows reads it back before the run. 2011, 2023 and both must boot the dual-signed shim. The none cell has no third-party CA, so the app must refuse with nothing written. No hosted run yet |
| Offline (`-nic none`, pre-downloaded image) | ⚪ | code path shipped (branded builds / `WOOTC_PRELOAD=1`); matrix axis tracked as [#217](https://github.com/tuna-os/wootc/issues/217) |

The historical native chain passed on `bluefin:lts` through the script path
(29/29) and the real GUI. It checked the seeded file after native deployment,
Phase-2 boot, and Phase-3 graduation. Upstream discontinued `bluefin:lts`, so the
release gate now exercises that native chain on `bluefin:stable`. It does not
establish the Windows-hosted Phase-1 journey.

## Running the E2E yourself

The E2E harness drives a Windows 11 VM (via
[dockur/windows](https://github.com/dockur/windows)) over the QEMU Guest
Agent — no guest networking required. It needs a host with KVM, UEFI Secure
Boot, and TPM 2.0.

```bash
just remote-sync               # push + reset a runner to origin/main
just remote-e2e                # fresh install + deploy (~30 min)
just remote-e2e-quick          # reuse the installed disk (~5 min)

just remote-logs               # tail the run
just remote-serial             # watch the deployer serial console
just remote-status             # grep PASS/FAIL markers
```

Every E2E run records a sped-up timelapse to
`tests/e2e/storage/artifacts/<run>/video/`. To refresh the
[walkthrough](https://tuna-os.github.io/wootc/e2e/latest/) on the README,
publish a passing run's clip:

```bash
tests/e2e/publish-visual.sh --from-host <host>   # or a local artifact dir
git add pages && git commit -m 'docs: refresh E2E walkthrough' && git push origin main
```

A GitHub-hosted workflow (`.github/workflows/windows-pages.yml`) then deploys it to
Pages — no self-hosted runner required. The README hero is a committed
relative path, so it renders inline on GitHub even before Pages redeploys.
