# systemd-boot packaging and trust policy

Catalog entries carry explicit `bootloader` and `composeFs` metadata. EL10
presets use GRUB2 without the composefs backend; all other presets use
systemd-boot with composefs. A custom catalog at `C:\wootc\images.json` can
override either field. The GUI accepts tagged or digest-pinned images under
`ghcr.io/tuna-os`, `ghcr.io/ublue-os`, and `ghcr.io/projectbluefin`; for a
custom reference, the default is the conservative choice: composefs plus
systemd-boot.

The EFI executable is a build artifact, not a runtime download. `just
bundle-systemd-boot` extracts Fedora's binary beside the packaged application
at `app/build/bin/efi/systemd-bootx64.efi`. Unsigned builds work only when
Secure Boot is known to be off.

For Secure Boot, a release package for Debian Trixie can also supply:

```
efi/debian/shimx64.efi
efi/debian/systemd-bootx64.efi.signed
```

The pair must come from Debian's `shim-signed` and
`systemd-boot-efi-amd64-signed` packages. Windows must validate both
Authenticode signatures. The installer copies the signed loader to shim's
expected `EFI/systemd/grubx64.efi` next-stage name and points BCD at shim. A
lone signed loader is never considered a trusted chain. When Secure Boot is on
or its state is unknown, the installer fails closed if an asset is missing or
a signature is not valid.

The initial entry is `ESP:/loader/entries/wootc-deployer.conf`. Deployment
replaces it with `wootc.conf`; `wootc-esp-sync.service` then atomically
refreshes the installed kernel, initramfs, and BLS entry after OS updates.
The refreshed entry keeps the distribution name and the console policy that the
deployer recorded in `/etc/wootc/host-esp.conf` (`DISTRO_NAME`,
`PHASE2_CONSOLE`). The GRUB menu uses the same two values.

## composefs images on the GRUB chain

The installer stages the signed Fedora shim and GRUB by default.
Thus GRUB starts Phase 2 of a composefs image, not systemd-boot.
bootc reads the `LoaderInfo` EFI variable to find its boot entries.
GRUB sets that variable to GRUB, so bootc looks in `/sysroot/boot`.
`bootc install --bootloader systemd` writes the entries on the ESP of `root.disk`.
Then `bootc status` fails on the installed system.

So the deployer reads `LoaderInfo` when the deployer starts.
If the loader is not systemd-boot, `wootc-cfs-boot adopt` moves the entries and their kernel folders into `/sysroot/boot`.
That is the layout that `bootc install --bootloader grub` makes.
Then `wootc-cfs-boot sync` writes a menu on the Windows ESP, with one item for each bootc entry.
The items have the order that bootc uses for GRUB: the file names in reverse order.

`wootc-esp-sync.service` runs the sync at boot.
`wootc-esp-sync-shutdown.service` runs it at shutdown, after `bootc-finalize-staged.service`.
Thus an upgrade or a rollback starts on the next boot.

Each normal menu entry starts the deployer kernel, because the Fedora shim trusts only that kernel.
GRUB loads `EFI/wootc/phase2-overlay.cpio` first and then the initrd of the entry.

### The own-kernel entry (experimental)

The image's own modules may not load with the deployer kernel (#717).
When Secure Boot is off, a sync of the Phase 2 system adds one more entry: `<title> (own kernel, experimental)`.
It starts the default deployment with that deployment's own kernel.
The options and the initrds are the same as in the normal entry.

- The normal entries do not change. The entry is the default, except after "Replace Windows" (the native entry is) and on a pending move (entry 0). VM run 51737720245 passed with the default (see below; pictures not looked at). The fallback is unproven (unit tests only, no VM run).
- Before the entry loads the kernel, it records `wootc_own_try=<kernel copy>` in `EFI/wootc/grubenv`. `wootc-cfs-boot sync` on a boot of that kernel (`/proc/cmdline`) clears it. The sync at shutdown does not clear it, because a start that hung can shut down cleanly.
- While the record names the current kernel copy, the menu starts entry 0, the deployer kernel. An update or a rollback to another kernel gets one new try.
- If `grubenv` cannot be created, or GRUB cannot write it, entry 0 stays the default.
- If Secure Boot is turned on after a sync, the old menu starts entry 0 (GRUB has `lockdown=y`).
- A kernel that hangs before the boot-time sync needs a shutdown or a power cycle by the user. The fallback acts on the next start.
- A failure after the boot-time sync does not trigger the fallback. `wootc-esp-sync.service` runs early in userspace, before startup has finished, and does not see the display. With a service that hangs later, a black screen or a hung desktop, the user must select the normal entry in the boot menu at each start.
- `wootc-cfs-boot` reads the `SecureBoot` EFI variable. If the variable is missing, malformed or not 0, there is no such entry.
- The kernel is copied to `EFI/wootc/` only if the ESP then still has 16 MiB free. If not, the warning gives the needed and the free size.
- If a step for this entry fails, the sync writes a warning and the normal menu.
- If a necessary initrd does not fit, the sync deletes the kernel copy and tries one more time.
- After an update or a rollback, the entry follows the new default deployment. If Secure Boot is on at a later sync, the entry and the copy go away.
- After "Replace Windows", the native system has no such entry by default. A tester can turn it on (see below).

#### The native entry (testers only, off by default)

The entry has unit tests only. No VM run has booted it, so a VM run is necessary before it can be on by default.
The VM test can now do that: dispatch `windows-e2e-own-kernel.yml` with `replace_windows` (not run).
No part of the product creates or deletes the file that turns it on.
To turn it on, run these commands on the native system, with Secure Boot off:

```bash
. /etc/wootc/host-esp.conf
sudo mount "/dev/disk/by-uuid/$HOST_ESP_UUID" /mnt
sudo touch /mnt/EFI/wootc/native-own-kernel
sudo umount /mnt
sudo systemctl restart wootc-esp-sync.service
```

The sync adds the entry for the first native entry. It can be selected and is never the default.
It has no fallback, records no try and gets no pending `/var` move. A later Phase 2 sync does not keep it.
To turn it off, do the same steps with `rm` in place of `touch`. The sync then removes the entry and the kernel copy.
The uninstaller keeps files that it did not write, so remove the file before you uninstall.

VM run 51558714042 proved the firmware seeding with the real VM image, and Secure Boot was off in Windows.
It found no own-kernel entry: the 512 MiB ESP had 187781120 bytes free, which was less than the old reserve for Dakota.
The rule above replaces that reserve.
The VM test now uses a 1024 MiB ESP and a full Windows install.
Runs 51584202281, 51605389387, 51586969563 and 51607343303 did that install, and Windows then said that Secure Boot was on.
Dockur replaces the firmware variables when it starts a Windows install.
The harness now mounts a template with Secure Boot off, and turns Secure Boot off again after the install if it is still on.
Run 51630944388 had the second step and no template mount, and it got past the Secure Boot check.
Its own-kernel boot check then failed: the kernel file was `deployer-vmlinuz`, not the image's own. The cause is not known.
The result of run 51644592873, which has both steps, is not recorded here.
Run 51646815457 selected the entry by its title, and the check still did not get the image's own kernel.
Run 51674103839 passed: in a hosted VM with Secure Boot off, the entry, selected by the id `wootc-own-kernel`, booted the image's own kernel.
The pass fits the title as the cause of that failure, but the cause was not confirmed.
Run 51737720245 (`main` at `83745647`) passed by its logs; pictures were not looked at. Secure Boot was off, GRUB started the own-kernel entry as the default, one module of the image's kernel loaded, the try was cleared and Windows returned.
The VM has no NVIDIA GPU. Still open: a check on an NVIDIA PC (not run) and a start of the image's own kernel with Secure Boot on (not run).
