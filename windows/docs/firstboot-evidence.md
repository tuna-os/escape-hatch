# Installed Linux boot evidence

Windows can say that Linux booted only after it checks the record of that boot.
The deployer status alone does not prove a Linux boot.

## Installation identity

The installer writes `install/installation.json` before it returns success.
OEM tests write the same record. It contains a fresh 128-bit ID, arm time,
selected image, staged ESP GUID and EFI loader path, full NTFS serial,
and `/wootc/disks/root.disk`. It survives removal of `armed.json` by recovery.

A new installation resets `installed-linux-boot.complete`. It keeps the old record.
That ID does not match the new installation.

The NTFS identity uses all 64 bits of the serial returned by
[FSCTL_GET_NTFS_VOLUME_DATA](https://learn.microsoft.com/en-us/windows/win32/api/winioctl/ns-winioctl-ntfs_volume_data_buffer).
The 32-bit serial from `GetVolumeInformation` cannot match the UUID Linux reads.

## Linux observations

One collector writes the record: `payload/migration/lib/wootc_firstboot_evidence.py`.
The record is the schema-1 record of `wootc status` (#332).
The service runs after the private host mount and profile bridge complete.

The collector reads the kernel, the boot ID and the Secure Boot variable.
It reads the image ref and digest from bootc, after the sysroot lock.
It decodes the current EFI boot entry, or it uses `efibootmgr -v`.
It follows `/sysroot` to the loop device of `root.disk`, by the rule of the ESP controller.
It reads the UUID of the mounted NTFS volume.

The collector then compares the boot with `install/installation.json`.
The boot must start after the arm time.
The kernel arguments must name the root disk and host UUID of the identity.
The recorded source image must be the selected image.
The booted image must be the image that the deployer installed, which can be a local derivative.

A decoded boot entry must be the staged ESP and loader.
When the firmware does not let Linux decode the entry, the collector writes `unavailable`.

The record lists each folder bind with its source, target and Linux user.
A bind of the whole Windows volume or of the `wootc` records stops the check.
The collector sets `bitlockerUnlocked` only for the bridge mapping of an actual BITLK volume.
Both bridge units must complete.
The record also lists the units that failed. Linux does not refuse the boot for them.

The service publishes `installed-linux-boot.json` before `state.json = healthy`.
It then publishes a local summary and the completion marker.
A failure leaves the service eligible to retry on the next boot.
When the record of this installation exists without the marker, the service does not measure again: it completes the publication.
The service measures again over the record of another installation.
The NTFS writer preserves the Windows ACL on each record.

## Restarts during the first boot

Some images restart during their first boot.
Bazzite adds kernel arguments and then restarts ([#265](https://github.com/tuna-os/escape-hatch/issues/265)).
The one-time boot entry from Windows is already used at that time.
Thus `wootc-boot-hold.service` sets `BootNext` to the current boot entry, early in each Phase-2 boot.
A restart of the image then starts Linux again.

When systemd reports a complete boot, `wootc-boot-hold-release.service` deletes that `BootNext`.
It also deletes it after ten minutes of a boot that does not stop.
Then Windows is the next boot again.
The service does not delete a `BootNext` that another program set.

These rules keep the way back to Windows:

- The services write only `BootNext`. They never change `BootOrder`, so Windows stays the default.
- A boot that fails before the hold starts has used its `BootNext`. The next boot is Windows.
- After three boots that do not complete, the hold stops. The next boot is Windows.
- The GRUB menu on the Windows ESP keeps its Windows entry.

One exception: for an install made with "switch and keep", `wootc-keep-default.service` puts Linux first in `BootOrder` after a good boot, so from then on a boot without `BootNext` starts Linux, not Windows.
This restart is proven in E2E drive mode (run 53074825523).

At shutdown, `wootc-esp-sync-shutdown.service` copies the new boot entry to the Windows ESP.
It runs after ostree or bootc writes a staged deployment.
A kernel argument change moves the ostree boot path, so the old entry on the ESP cannot boot.
The new menu keeps two arguments that only the deployer set: the guest agent request and the serial console (unit test only, no VM run).
The record of the ESP contents is in `/var/lib/wootc/esp-chain.json`, because all deployments share `/var`.
Each deployment has its own `/etc`, so a record there does not show a change made at shutdown.

`wootc-esp-control` can refuse to refresh the signed boot files.
Then `wootc-esp-sync` can still update `grub.cfg`, so that the menu has the new ostree boot path.
It does this only when the boot identity and the ownership of the ESP files pass their checks.
The kernel of the default boot entry must also be identical to the kernel on the ESP.
The initramfs must be identical too, or be the form that the deployer writes (see below).
It does not write the shim, GRUB, MokManager, the kernel or the initramfs.
If a check fails, it writes nothing, and the old menu stays.
In both cases the unit fails, and the kernel log has the reason on a line that starts with `wootc-esp-sync:`.
If no source of signed boot files matches, the reason names each source vendor and why it was refused.
The bootupd metadata of an image can name an older package than the image contains.
Bazzite 45.20261221.0 recorded GRUB `1:2.12-83.fc45`, but contained only `1:2.12-84.fc45` ([#733](https://github.com/tuna-os/escape-hatch/issues/733)).
When the recorded version is absent and exactly one version is installed, the sync uses the installed version.
All signature and revocation checks still apply to it, and `resolvedVersions` in the receipt names the versions used.
When no version or more than one version is installed, the sync does not guess: it refuses, and the reason lists the recorded and the installed versions.
When the E2E check finds a failed `wootc-` unit, it saves the journal of the ESP sync in `esp-sync-refusal.log` and shows the refusals in an annotation.

The deployer puts its own files in front of the initramfs on the ESP.
Thus that initramfs is not identical to the one in `/boot`.
The files of the deployer stay there after a normal sync.
A restart with "switch and keep" passed in run 53074825523.
An OS update replaces only the part after them.
No VM run has proven that an update keeps them (unproven).
The menu update accepts that form: the files of the deployer, then the exact bytes of the initramfs in `/boot`.
It refuses all other differences.

The first-boot record names the first boot, also when the image restarts after it.
The E2E check compares `bootId` with the oldest boot in the journal of the installed system.
If the restart stops the first boot before the service measures it, the service measures the next boot.
The record then names that boot, and the E2E check reads it from the journal of the service.

## Windows and the UI

Windows reads the record as untrusted strict JSON.
Windows checks the installation ID, the arm time, the selected source,
the host volume, the root disk and a decoded ESP GUID and loader.
A failed `wootc-` unit makes the boot unhealthy.

`UninstallInfo.deployed` also needs the current ESP GUID and the current host UUID.
A missing or invalid record cannot set `deployed` or remove recovery controls.
The CLI refuses a healthy claim that it cannot verify. A staged system can still offer its first boot.

The control panel shows the verified kernel, selected image and bridge counts.
The native-move done screen shows those facts as the verified boot before the move.
It does not treat them as proof of a later native boot.

The public Linux summary contains only kernel, selected image, image digest,
folder and user counts, and time. It does not expose the private UUIDs,
paths, or profile mappings to ordinary Linux users.

## Evidence and remaining gate

Eleven tests passed on Windows, with all their subcases. They cover record checks,
new IDs, the full NTFS API and the status audit. [Native output](experiments/evidence/2026-09-27-firstboot-record/native-go.log)
and [source hashes](experiments/evidence/2026-09-27-firstboot-record/native-go-provenance.json) retain the result.
OEM tests also passed on Windows. A mutation that kept the stale marker for completion failed.
A mutation that skipped the check of the current ESP failed its Go test.

Tests in Python check truncated and ambiguous EFI paths, wrong installations, volumes and images,
bridge observations, fallback rules, and summary privacy.

[Issue #332](https://github.com/tuna-os/wootc/issues/332) remains open.
A hosted full cycle must prove actual `BootCurrent`, loop-root observations,
record publication, UI summary and the Windows cross-check on the final code.
Local fixtures do not prove that cycle.
