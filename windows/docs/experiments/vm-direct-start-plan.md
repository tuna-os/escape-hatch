# Plan: direct start of the VM-prepared disk (#953)

Goal: a file made in the VM is still there after a direct start of the same
disk. Status on 2027-01-01: **not run**. This plan comes from reading the source.
[status.md](../status.md#phase-1-linux-inside-windows) has the VM results.

## What a direct start needs

1. The kernel and an initramfs that can mount the Windows NTFS volume and attach
   `\wootc\disks\root.disk` as a loop disk.
2. A boot entry with the measured root UUID, `loop=` and `wootc.host_uuid=`.
3. Those files on the Windows ESP, behind a boot chain that the firmware accepts,
   also with Secure Boot on.
4. A one-shot firmware entry that the person confirms, and a way back to Windows.
5. Windows in a state that lets Linux write the volume: the VM is stopped, the
   volume is clean, Fast Startup is off and BitLocker is handled.
6. A record of the first direct boot that Windows can check against the disk.

## What exists

| Need | Source | State |
|---|---|---|
| Export of the kernel, the generic initramfs, the boot entry and a native initramfs, from a read-only disk | `payload/builder/wootc-export.sh`, operation `export-boot` | Unit tests cover its refusals, its choice of the kernel version and its NTFS driver. Run `53101491067` ran it on a disk: `failed` |
| Host side of the export: clean stop required, disk released, space check, journal `promotion.json` | `app/vm_promotion_windows.go` (`prepareVMNativeExport`) | The `windows-prepare` job calls it. Run `53070015906`: `failed` at the runtime check, before the helper VM. Run `53101491067`: passed that check; the helper failed |
| Check of the export, the native entry `native-entry.conf`, and the Phase 2 `grub.cfg` | `app/vm_promotion.go` (`unpackVMBootExport`, `vmNativeBootEntry`, `vmPhase2GrubConfig`) | Unit tests only |
| Target-signed shim, GRUB and optional MokManager in the export | `payload/builder/wootc-export.sh` (`locate_secure_boot_chain`), same lookup order as `deploy.sh` | Unit tests of the lookup and its refusals. Not run on a real disk |
| Host preflight, ESP staging and arming of the boot entry | `app/vm_promotion_host.go`, `app/vm_promotion_windows.go` (`promoteVMToDirectStart`) | Unit tests on a temporary ESP and the simulated BCD store. Not run on Windows |
| Attach of `root.disk` in the initramfs | `platform/dracut/99wootc-boot` | Used by the deployer path. Not run with a VM-prepared disk |
| Boot entry transaction in Windows | `app/boot_txn.go` | Used for the deployer path. `promoteVMToDirectStart` now calls it for the export; not run |
| A file that survives a second VM boot | `app/vm_prepare_marker_test.go` | Runs `53007585997`, `53070015906` and `53101491067` |

`InstallPreviewForReal` (`app/vm_windows.go`) runs the export and then
`promoteVMToDirectStart`. That refuses unless the disk is cleanly stopped and
released, the PC starts in UEFI mode, no restart or hibernation is pending, Fast
Startup is off and the NTFS host volume is not BitLocker-encrypted. It then
guards the ESP against foreign bootloader files (`EFI\fedora`, `EFI\redhat`)
and too little space, stages the target-signed shim and GRUB, the kernel, the
native initramfs and the Phase 2 `grub.cfg`, registers the recovery tasks, and
prepares and arms a one-time boot entry for `\EFI\fedora\shimx64.efi`
(`direct-start-armed` in `promotion.json`). It records the disk as deployed in
`state.json`, so a Windows start before the first direct start offers Continue.
A failure before the entry is confirmed removes the recovery tasks, `armed.json`,
`bcd-guid.txt` and that record again. It does not restart the PC and no
screen calls it. All of this is source and unit-tested only: **not run** on
Windows.

## What is missing

- **A proof of the export.** `prepare_native_initramfs` took the kernel version
  from the `version` line of the boot entry, where ostree writes a sort number
  ([`ostree-sysroot-deploy.c`, v2025.7](https://github.com/ostreedev/ostree/blob/v2025.7/src/libostree/ostree-sysroot-deploy.c#L2074-L2076)).
  It now takes the version from the one module directory whose `vmlinuz` is the
  kernel of the entry. The export of a real prepared disk is **unproven**, and
  no entry from such a disk has been read. Run `53070015906` stopped at the
  runtime check (`%SystemDrive%/…/cversions.2.db` was in the runtime folder).
  Run `53101491067` passed that check and stopped in the helper: the image has
  no `ntfs3` module and no `ntfs-3g`. The helper now adds its own `ntfs-3g`;
  unproven until a run. Step A needed a `passed` export, which run `53171617429` gave. Runs
  `53198823022` and `53206875183` then passed Step A (below).
- The staging of the kernel, the native initramfs and the Secure Boot chain on
  the ESP exists in source (above) and has never run on a PC. The chain is the
  installed image's own, so whether its shim trusts the kernel is **unproven**.
- No button or screen starts the promotion, and nothing restarts the PC.
- No record of the first direct boot, and no check of it in Windows.
- Not known: whether Linux can use the sparse `root.disk` that the VM path makes.

## How CI can run it

**Step A, in the current `windows-prepare` job.** After the export of the first
code slice, make a VHD with an NTFS volume, copy `root.disk` to
`\wootc\disks\` in it, and detach it. Boot QEMU with the exported kernel, the
native initramfs, the options of `native-entry.conf` (with the serial number of
that volume) and the VHD as the only disk. The marker unit must report
`present`. This tests the initramfs and the loop attach. It does not test the
ESP, the firmware or Secure Boot, so it is not a direct start. It needs more
time than the job has now: it adds a disk copy and one more boot.

**Step B, on the hosted KVM rig (`windows-e2e-hosted.yml`).** Put a prepared
`root.disk` in the Windows guest, let the app stage and arm the direct start,
restart the guest and read the marker on the serial console. Then return to
Windows and boot the disk in QEMU once more. Not known: whether WHPX can run the
preparation inside that guest. If it cannot, the Linux host prepares the disk
with the same helper and copies it into the guest. Only step B can meet the
second done-when item of #953.

## First code slice

Done in the source. The receipts of runs `53070015906` and `53101491067` have
`export_outcome: failed` (see above). The second run:

| Field | Value |
|---|---|
| `outcome` (preparation) | `passed`, 468 seconds |
| `marker_first_boot`, `marker_second_boot` | `written`, `present` |
| `window_outcome` | `opened` |
| `export_outcome` | `failed` |
| `export_detail` | `builder failed: installed kernel and userspace have no NTFS driver` |

Run `53171617429` (main at `8232e342`, with the NTFS driver fix), read from
its receipt, logs and pictures. The fixture image is the `yellowfin` digest
`c979412420c8…`; the guest CPU is the host's AMD EPYC 9V74 under
`whpx,kernel-irqchip=off`.

| Field | Value |
|---|---|
| `outcome` (preparation) | `passed`, 576 seconds |
| `marker_first_boot`, `marker_second_boot` | `written`, `present` (both boots ended with a clean shutdown) |
| `window_outcome`, `window_detail` | `opened`, `gdkWindowToplevel, 1296x839` |
| `export_outcome`, `export_detail` | `passed`, empty |

The pictures show the GNOME overview (tuna wallpaper, dock, clock) in the guest
screens of the first boot, the second boot and the window boot. A picture of the
Windows screen shows a QEMU window titled "TunaOS (VM)" with that desktop. The
export is therefore proven for this image on a hosted runner. It is not a direct
start.

1. `payload/builder/wootc-export.sh` takes the kernel version from the module
   directory whose `vmlinuz` has the same content as the kernel of the entry. It
   stops before the overlay mount if no directory or more than one matches
   (`tests/unit/test_vm_helper.py`).
2. `app/vm_prepare_fixture_windows_test.go` calls `prepareVMNativeExport` and
   records `export_outcome` (`passed`, `failed` or `not run`) and
   `export_detail` in the receipt, report only. It runs after the two marker
   boots and before the window boot, so that a window boot without a clean stop
   cannot block it. The fixture:
   - sets `artifactPublicKey` to `WOOTC_TEST_ARTIFACT_PUBLIC_KEY` and restores
     it;
   - gives the fixture's `wootc` folder the trusted owner and access rules,
     which the job's runtime install does not set. The production checks did not
     change;
   - records `not run` if the disk is not in the `stopped` state.

3. Step A, report only, runs last in the same test
   (`app/vm_prepare_native_windows_test.go`, `reportNativeDisk`). It makes a
   VHD with DiskPart, formats an NTFS volume, copies `root.disk` (sparse) to
   `\wootc\disks\`, detaches the VHD and boots QEMU with the published
   export's `kernel` and `native-initramfs`, the options of `native-entry.conf`
   with the host volume replaced by the new volume's serial number (plus
   `console=ttyS0` if the entry has none), and the VHD as the only disk. The
   receipt gets `native_disk_outcome` (`passed` only if the marker is
   `present`), `native_disk_detail`, `marker_native_disk`,
   `native_disk_elapsed_seconds`, `native_disk_pictures` and
   `native_disk_shutdown`; the serial log and pictures are in the artifact as
   `*-native-boot-*`. **Step A is not a direct start**: no ESP, firmware entry,
   Secure Boot or BCD is involved, and nothing of the runner is written beyond
   the temporary VHD. Run `53198823022` ran it (next section): it passed, so the
   VHD from DiskPart, QEMU's `vpc` reader and the sparse copy worked for this
   image.

Run `53198823022` (head `b23c56aa`; `windows-vm-runtime / windows-prepare`
green), read from its receipt, logs and pictures, on the same `yellowfin` digest
`c979412420c8…` and the same CPU and accelerator as above:

| Field | Value |
|---|---|
| `outcome` (preparation) | `passed`, 546 seconds |
| `marker_first_boot`, `marker_second_boot` | `written`, `present` (both boots ended with a clean shutdown) |
| `window_outcome`, `window_detail` | `opened`, `gdkWindowToplevel, 1296x839` |
| `export_outcome`, `export_detail` | `passed`, empty |
| `native_disk_outcome`, `native_disk_detail` | `passed`, empty |
| `marker_native_disk` | `present` |
| `native_disk_elapsed_seconds`, `native_disk_shutdown` | 145, `clean` |

No code change followed from this run. The second-boot and window-boot pictures
show the GNOME overview again. The two native-boot pictures show only the
SeaBIOS line "Booting from ROM..." on a black screen, so they do not show the
desktop. The evidence for Step A is the serial log: the native initramfs found
the host NTFS on `/dev/vda1`, mounted it with `ntfs-3g` (`ntfs3` unknown to that
kernel), attached `root.disk` as `/dev/loop0`, confirmed the root UUID, booted to
`TUNAOS_DESKTOP_CONTRACT_OK` with `WOOTC_MARKER=present`, unmounted the host NTFS
and powered off. It is not a direct start, and the direct start (Step B and the
ESP work) is **not run**.

The job's wall-clock time is not in the artifact, so it is not recorded. The
receipt's timers add up to about 30 minutes (546 + 600 + 300 + 180 + 145 s).
`native_disk_elapsed_seconds` (145 s) is measured from before the VHD is made,
so it holds the VHD creation, the sparse copy and the boot of Step A together.
Only the export has no timer. Run `53198823022` was green under the 165-minute
limit, so the job fit in it; the duration is not recorded.

The limits now are 130m for `go test` and 155m for the job: 10 minutes less
than the limits of run `53198823022`, which were not measured either. Step A
took 145 s in that run and the boot window allows up to 8 minutes
(`vmNativeDiskBootWindow`); the export is the only unmeasured part. The new
limits are unproven until a run.

Run `53206875183` (head `1c0f0c0d7`, with the `loop=` path of the copy, the
short-read check and these limits; `windows-prepare` green) ran under them:

| Field | Value |
|---|---|
| `outcome` (preparation) | `passed`, 525 seconds |
| `marker_first_boot`, `marker_second_boot` | `written`, `present` (clean shutdowns) |
| `window_outcome`, `window_detail` | `opened`, `gdkWindowToplevel, 1296x839` |
| `export_outcome`, `export_detail` | `passed`, empty |
| `native_disk_outcome`, `native_disk_detail` | `passed`, empty |
| `marker_native_disk` | `present` |
| `native_disk_elapsed_seconds`, `native_disk_shutdown` | 147, `clean` |

The serial log shows `ntfs3` unknown, the NTFS mounted via `fuse-ntfs-3g`,
`root.disk` attached as `/dev/loop0`, `WOOTC_MARKER=present` and a clean
power off. The native-boot pictures again show only the SeaBIOS line; the window
picture shows the GNOME overview. So the `loop=` path and the short-read check
worked in a passing run, and the job fit the 130m/155m limits. The job's
wall-clock time is not in the artifact, so it is not recorded. No code change
followed. Step A is still not a direct start, which is **not run**.

Neither part changes the ESP, the firmware or a screen.
