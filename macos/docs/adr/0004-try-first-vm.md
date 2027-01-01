# ADR 0004: "Try first" on macOS runs Linux in a window

Date: 2027-01-01
Status: **Proposed**
Issue: [#1160](https://github.com/tuna-os/escape-hatch/issues/1160), part of #1138

No Try VM exists yet and nothing here was run on a Mac. Every claim about
run-time behaviour is **unproven**. The sizes are estimates, not measurements.

## Decision

Use Apple's [Virtualization.framework](https://developer.apple.com/documentation/virtualization)
on both architectures.

| Need | Virtualization.framework | QEMU with HVF |
|---|---|---|
| Ships with | macOS | A binary that we build, sign and update |
| Permission | `com.apple.security.virtualization` entitlement | `com.apple.security.hypervisor` entitlement |
| Guest architecture at full speed | Same as the Mac only | Same as the Mac only |
| Window | `VZVirtualMachineView` | Its own window |
| Shared folders | virtio-fs; read-only set on the host | 9p; no virtio-fs server ships for a macOS host |
| 3D acceleration for a Linux guest | None | None in a stock macOS build |

QEMU stays the tool for CI. It is not the fallback for a Mac that
Virtualization.framework refuses.

The minimum is **macOS 13**, for the
[EFI boot loader](https://developer.apple.com/documentation/virtualization/vzefibootloader)
and the
[Linux display device](https://developer.apple.com/documentation/virtualization/vzvirtiographicsdeviceconfiguration).

## Images

| Mac | Guest | Images |
|---|---|---|
| Apple silicon | arm64 | The generic image, if its index lists arm64. Not the `-asahi` image, which is built to run on the bare Mac. |
| Intel | x86_64 | The generic amd64 image |

On 2027-01-01 the `ghcr.io/tuna-os` indexes listed arm64 for `bonito`
(`gnome`, `kde`, `niri`, `xfce`, `cosmic`), `grouper:gnome`, `grouper:kde`,
`flounder:gnome`, `marlin:gnome` and `yellowfin:kde`. They did not list it for `yellowfin:gnome`,
`yellowfin:xfce`, `skipjack:gnome` or `albacore:gnome`. A listed architecture
does not prove that the image boots in this VM.

An image without the Mac's architecture has **no safe option**: the app does
not offer it in Try and never emulates the other architecture.

macOS cannot run `bootc install` itself. A small Linux builder VM of the same
architecture installs the chosen image to a raw disk image, as the Windows
helper does. That helper does not exist for macOS. The raw disk image is the
guest disk, attached to the builder as a block device, not through a shared
folder. The app deletes the builder's disk, with its copy of the image, when
the guest disk is ready or the build fails.

## Can this Mac try?

| Check | Limit (estimate) |
|---|---|
| macOS | 13 or later |
| Virtualization | [`VZVirtualMachine.isSupported`](https://developer.apple.com/documentation/virtualization/vzvirtualmachine/issupported) is true |
| Memory | 8 GB or more. The guest gets half. |
| Free disk | 110 GB or more. See the table below. |

| Disk use while the app makes the VM | Size (estimate) |
|---|---|
| Builder VM disk, which holds the pulled image. Deleted after the build. | 30 GB |
| Guest disk, sparse, at its largest. It stays until the person removes the VM. | 40 GB |
| Free space that macOS keeps (`SpacePlanner.macOSFreeFloor`) | 38 GB |

The sum is 108 GB. The archive of a carry-over is not in this limit. It has its
own check (see below).

A failed check gives a plain reason and offers these routes:

- **USB** and **install beside macOS**, only when `MacCompatibility` does not
  refuse them. Thus Apple silicon never gets "start from a USB stick", and
  today no Intel Mac gets an install beside macOS.
- **Keep macOS**, always.
- **Replace macOS** is not offered yet. In
  [`MIGRATION.md`](../MIGRATION.md) it is a later phase on Intel, which starts
  from an installed Linux, and D11 recommends not to offer it on Apple silicon.

## Shared folders

- Nothing is shared until the person picks a folder in the open panel. The one
  exception is the private share of a carry-over (see below).
- Each folder is read-only until the person allows writes. The host sets this
  on the [`VZSharedDirectory`](https://developer.apple.com/documentation/virtualization/vzshareddirectory),
  so root in the guest cannot change it.
- The app refuses `/`, the home folder, `/Users`, the root of a volume,
  `~/Library` and every folder inside it, and any folder that contains one of
  these. It resolves symbolic links and `..` first and ignores case.
  `/System/Volumes/Data` and `/Volumes` count as protected even when no volume
  list names them, so their parents are refused too.
- The app refuses a folder that is inside or around a picked one. Thus a
  read-only folder is not writable through another entry.
- The person sees the list and can remove a folder. If the app cannot remove it
  from a running VM, it stops the VM first.
- The app keeps a security-scoped bookmark for each folder and no other path.
- A symbolic link must not give access outside a picked folder. A test on a
  real Mac must show this before release.

## Apps

The list comes from the bundle IDs on the Mac, matched with
`match.macosBundleId` in `bootc-migrate/catalog/apps.json`, as the move does.
The person picks from the proposed Linux apps. The first start of the guest
installs them as Flatpaks. An app with no match is listed as "stays on the
Mac". A catalog app with no build for the guest architecture is not offered.

## From the VM to a direct install

The VM disk does **not** become the installed system. On Apple silicon the
install uses a different image and the Asahi boot chain.

The files and the app choice carry over instead:

1. The app starts the VM for the carry-over. The guest writes an archive of its
   home folder, which keeps Unix permissions, and its Flatpak list to a private
   share.
2. The app stops the VM and checks the space (see below).
3. After the install makes the moving box, the app puts the archive and the
   list into the box of [`MIGRATION.md`](../MIGRATION.md). It checks their
   hashes there, then deletes the private share.
4. The first start of the installed system restores them.

### The private share

This is the one folder that the guest can write to and that the person did not
pick:

- The app makes a new, empty folder that it owns. It holds no other app data.
- Only the carry-over start attaches it. That start attaches no picked folder,
  so the archive cannot take in the person's shared Mac files.
- The app treats all that the guest writes there as untrusted. It accepts only
  the expected regular files, with a size limit, and follows no symbolic link.
  It does not unpack the archive on the Mac.
- The Linux restore treats the archive as untrusted too. It refuses absolute
  paths, `..`, and links or special files that lead outside the home folder.

### Space for a carry-over

The Try check does not prove that the work can carry over. The guest disk and
the archive (up to 40 GB each) are still on the APFS container when it shrinks.
After the archive is written, and before any change to the disk, the app runs
`SpacePlanner` with the free space of that moment. The export size includes the
archive. The planner keeps its 38 GB floor. If it refuses, nothing is changed
and the person frees space first. The app removes the VM only if the person
confirms it.

### What is missing

None of this is built, and neither architecture has a restore step for the
archive or the Flatpak list. On Intel, the install engine is
[`macos/bootstrap-x86_64`](../../bootstrap-x86_64/README.md). CI tests it only
in QEMU. No Swift code puts its files on the disk, and `MacCompatibility` still
returns `noIntelInstaller`. Thus work on Intel cannot carry over yet.

Until the carry-over works, the app says before the person starts Try that work
in the VM stays in the VM. Removing the Try VM needs a confirmation that names
the files that go.

## Proof that is still open

All **not run**, on an Intel Mac and on an Apple silicon Mac:

- The desktop shows in a window, and is usable without 3D acceleration.
- A shared file is edited from both sides, and read-only is respected.
- Chosen apps are present after a direct start, and a file made in the VM
  survives it.
- A Mac that cannot run the VM shows the reason and the other offers.
