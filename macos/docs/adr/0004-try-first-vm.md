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
(`gnome`, `kde`, `niri`, `xfce`), `grouper:gnome`, `flounder:gnome`,
`marlin:gnome` and `yellowfin:kde`. They did not list it for `yellowfin:gnome`,
`yellowfin:xfce`, `skipjack:gnome` or `albacore:gnome`. A listed architecture
does not prove that the image boots in this VM.

An image without the Mac's architecture has **no safe option**: the app does
not offer it in Try and never emulates the other architecture.

macOS cannot run `bootc install` itself. A small Linux builder VM of the same
architecture installs the chosen image to a raw disk image, as the Windows
helper does. That helper does not exist for macOS.

## Can this Mac try?

| Check | Limit (estimate) |
|---|---|
| macOS | 13 or later |
| Virtualization | [`VZVirtualMachine.isSupported`](https://developer.apple.com/documentation/virtualization/vzvirtualmachine/issupported) is true |
| Memory | 8 GB or more. The guest gets half. |
| Free disk | 80 GB or more: a sparse 40 GB guest disk, and macOS keeps 38 GB free |

A failed check gives a plain reason and offers only routes that
`MacCompatibility` does not refuse. Thus Apple silicon never gets "start from
a USB stick", and no Intel Mac gets an install beside macOS.

## Shared folders

- Nothing is shared until the person picks a folder in the open panel.
- Each folder is read-only until the person allows writes. The host sets this
  on the [`VZSharedDirectory`](https://developer.apple.com/documentation/virtualization/vzshareddirectory),
  so root in the guest cannot change it.
- The app refuses `/`, the home folder, `/Users`, the root of a volume,
  `~/Library`, and any folder that contains one of these.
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

1. The guest writes an archive of its home folder, which keeps Unix
   permissions, and its Flatpak list to a private share of the app.
2. The app puts both into the moving box of
   [`MIGRATION.md`](../MIGRATION.md).
3. The first start of the installed system restores them.

Until this works, the app says before the person starts Try that work in the VM
stays in the VM. Intel has no install engine, so its work cannot carry over
yet. Removing the Try VM needs a confirmation that names the files that go.

## Proof that is still open

All **not run**, on an Intel Mac and on an Apple silicon Mac:

- The desktop shows in a window, and is usable without 3D acceleration.
- A shared file is edited from both sides, and read-only is respected.
- Chosen apps are present after a direct start, and a file made in the VM
  survives it.
- A Mac that cannot run the VM shows the reason and the other offers.
