# ADR 0004: ComposeFS Kernel & Module Matching Strategy (#78)

## Status
Approved Technical Specification

## Context
When booting a composefs deployment during Phase 2 under Secure Boot, GRUB boots the deployers signed kernel (/boot/vmlinuz-deployer) with the targets UKI initrd. Because the UKI embedded vmlinuz lacks a detached PE signature (only the .efi wrapper is signed), shim/GRUB cannot verify it under Secure Boot.

Consequently, the running system executes a kernel version that does not match the sealed image /usr/lib/modules/<version> tree, causing post-boot kernel module loading (e.g. Wi-Fi drivers, GPU drivers, zram) to fail.

---

## 1. Architectural Strategy: Target Signed Kernel / UKI Direct Chainloading (Option 2/1)

To ensure strict parity between the running kernel and the sealed /usr/lib/modules tree across all target images, wootc adopts the following dual-path kernel resolution architecture:

1. **Option 2 (Standalone Signed Target Kernel)**:
   - Target bootc images publish a standalone, signed kernel binary (/usr/lib/modules/<version>/vmlinuz) in addition to the UKI.
   - During Phase-1/Phase-2 staging, wootc extracts the target image signed vmlinuz and matching initrd, staging them directly onto the EFI System Partition (ESP).
   - GRUB chainloads the target own signed kernel, matching the image module tree exactly.

2. **Option 1 (Signed UKI Chainloading with kargs Addons)**:
   - For images shipping UKIs exclusively, GRUB direct chainloads the signed UKI (chainloader /EFI/Linux/<target-uki>.efi).
   - Command line arguments (root=UUID=..., wootc.host_uuid=...) are passed via systemd-stub signed kargs addons or MOK-enrolled ephemeral signatures.

---

## 2. Requirements & Verification

- **Module Tree Alignment**: uname -r in the booted target system MUST match /usr/lib/modules/$(uname -r).
- **Zero Missing Module Timeouts**: Eliminates dev-zram0 and driver load timeouts during systemd initialization.
- **E2E Validation**: The E2E test matrix validates module loading (lsmod, modprobe zram) in Phase-2 composefs boots.

---

## 3. Progress

- **Secure Boot off (#717)**: `wootc-cfs-boot` adds one extra menu entry that boots the default Phase 2 deployment with its own kernel. It is experimental. It is the default, with a fallback: the entry records its kernel copy in `EFI/wootc/grubenv`, the boot-time sync on a boot of that kernel clears the record (the sync at shutdown does not), and while the record stays the menu starts entry 0 (the deployer kernel). A new kernel gets one new try. A good boot means only that this sync ran, early in userspace: a failure after it, such as a black screen or a hung desktop, does not trigger the fallback, and the user must select the normal entry at each start. With Secure Boot turned on after a sync, the old menu starts entry 0. After "Replace Windows" the native entry stays the default, with the deployer kernel, and a pending move still starts entry 0. The fallback is unproven (unit tests only, no VM run). VM runs 51630944388 and 51646815457 failed the own-kernel boot check. Run 51674103839 passed it: in a hosted VM with Secure Boot off, the selected, non-default entry booted the image's own kernel. Run 51737720245 (`main` at `83745647`) passed with the entry as the default, by its logs; pictures were not looked at. The VM has no NVIDIA GPU. No run on an NVIDIA PC exists (not run).
- **Still open**: the signed path of section 1. With Secure Boot on or unknown, every entry still boots the deployer's kernel. The native ("Replace Windows") default does so in all cases. For testers only, the native menu can also have a selectable own-kernel entry that is not the default. It is off by default: it needs Secure Boot off and the file `EFI/wootc/native-own-kernel` on the ESP, which no part of the product creates. It has unit tests only, and no VM run has booted it. A VM run is necessary before it can be on by default.
