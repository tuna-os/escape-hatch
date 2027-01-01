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
| Check of the export and the native entry `native-entry.conf` | `app/vm_promotion.go` (`unpackVMBootExport`, `vmNativeBootEntry`) | Unit tests only |
| Attach of `root.disk` in the initramfs | `platform/dracut/99wootc-boot` | Used by the deployer path. Not run with a VM-prepared disk |
| Boot entry transaction in Windows | `app/boot_txn.go` | Used for the deployer path. Not connected to the export |
| A file that survives a second VM boot | `app/vm_prepare_marker_test.go` | Runs `53007585997`, `53070015906` and `53101491067` |

`InstallPreviewForReal` (`app/vm_windows.go`) runs the export and then refuses.
It changes no ESP and no firmware entry.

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
  unproven until a run. Step A waits for a `passed` export.
- Nothing puts `native-entry.conf`, the kernel or the native initramfs on the ESP.
- No decision for the Secure Boot chain of the installed kernel on this path.
- No preflight of the ESP space, BitLocker, Fast Startup or the volume state for
  a promotion.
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

The job's `go test` limit is 110m and its `timeout-minutes` is 135, for the 20
minutes of the export.

Neither part changes the ESP, the firmware or a screen.
