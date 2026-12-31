# Plan: direct start of the VM-prepared disk (#953)

Goal: a file made in the VM is still there after a direct start of the same
disk. Status on 2026-12-31: **not run**. This plan comes from reading the source.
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
| Export of the kernel, the generic initramfs, the boot entry and a native initramfs, from a read-only disk | `payload/builder/wootc-export.sh`, operation `export-boot` | Unit tests cover its refusals only. No run |
| Host side of the export: clean stop required, disk released, space check, journal `promotion.json` | `app/vm_promotion_windows.go` (`prepareVMNativeExport`) | No run |
| Check of the export and the native entry `native-entry.conf` | `app/vm_promotion.go` (`unpackVMBootExport`, `vmNativeBootEntry`) | Unit tests only |
| Attach of `root.disk` in the initramfs | `platform/dracut/99wootc-boot` | Used by the deployer path. Not run with a VM-prepared disk |
| Boot entry transaction in Windows | `app/boot_txn.go` | Used for the deployer path. Not connected to the export |
| A file that survives a second VM boot | `app/vm_prepare_marker_test.go` | Run `53007585997` |

`InstallPreviewForReal` (`app/vm_windows.go`) runs the export and then refuses.
It changes no ESP and no firmware entry.

## What is missing

- **A likely fault in the export.** `prepare_native_initramfs` takes the kernel
  version from the `version` line of the boot entry. ostree writes a sort number
  there, not the kernel version
  ([`ostree-sysroot-deploy.c`, v2025.7](https://github.com/ostreedev/ostree/blob/v2025.7/src/libostree/ostree-sysroot-deploy.c#L2074-L2076)).
  The export would then stop with "installed kernel has no matching module tree".
  No run has tried it, and no entry from a prepared disk has been read.
- Nothing puts `native-entry.conf`, the kernel or the native initramfs on the ESP.
- No decision for the Secure Boot chain of the installed kernel on this path.
- No preflight of the ESP space, BitLocker, Fast Startup or the volume state for
  a promotion.
- No record of the first direct boot, and no check of it in Windows.
- Not known: whether Linux can use the sparse `root.disk` that the VM path makes.

## How CI can run it

**Step A, in the current `windows-prepare` job.** After the three boots, run
`prepareVMNativeExport`. Then make a VHD with an NTFS volume, copy `root.disk` to
`\wootc\disks\` in it, and detach it. Boot QEMU with the exported kernel, the
native initramfs, the options of `native-entry.conf` (with the serial number of
that volume) and the VHD as the only disk. The marker unit must report
`present`. This tests the initramfs and the loop attach. It does not test the
ESP, the firmware or Secure Boot, so it is not a direct start. It needs what
part 2 of the first code slice needs, and more time than that part: it adds a
disk copy and one more boot.

**Step B, on the hosted KVM rig (`windows-e2e-hosted.yml`).** Put a prepared
`root.disk` in the Windows guest, let the app stage and arm the direct start,
restart the guest and read the marker on the serial console. Then return to
Windows and boot the disk in QEMU once more. Not known: whether WHPX can run the
preparation inside that guest. If it cannot, the Linux host prepares the disk
with the same helper and copies it into the guest. Only step B can meet the
second done-when item of #953.

## First code slice

1. In `payload/builder/wootc-export.sh`, take the kernel version from a source
   that ostree entries have: the module directory whose `vmlinuz` has the same
   content as the kernel of the entry. Write the test in
   `tests/unit/test_vm_helper.py` first, with `version 1` in the entry.
2. In `app/vm_prepare_fixture_windows_test.go`, call `prepareVMNativeExport`
   after the three boots and record `export_outcome` and its detail in the
   receipt, report only. It needs these, or it does not test the export:
   - **The key.** The export verifies the runtime with `artifactPublicKey`, which
     is empty in a plain `go test`. Set it to
     `WOOTC_TEST_ARTIFACT_PUBLIC_KEY` and restore it afterwards, as
     `app/deployer_auth_windows_test.go` does with its test key.
   - **A trusted state folder.** The export also refuses a `wootc` folder that
     ordinary users can change (`prepareTrustedStateTree`). The job's runtime
     install creates that folder with inherited rights, so it may be refused
     (not run). If so, create it with the trusted rights before that install.
   - **A clean stop.** The export accepts only a disk in the `stopped` state, so
     the last boot must shut down cleanly.
   - **Time.** The test allows the helper 60 minutes and the three boots 24 with
     their shutdown waits. The export has its own limit of 20. That is 104
     minutes, more than the job's `go test -timeout 85m`. Raise it to 110m, and
     `timeout-minutes: 110` in `windows-vm-runtime.yml` to 135, which keeps the
     present 25 minutes for the other steps.

Neither part changes the ESP, the firmware or a screen.
