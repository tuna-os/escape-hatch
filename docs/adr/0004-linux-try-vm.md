# ADR 0004: "Try first" on Linux is a VM that the app runs itself

- Status: proposed (2027-01-01). Nothing here has run on a real host: unproven.
- Issue: [#1161](https://github.com/tuna-os/escape-hatch/issues/1161)

## Context

A person on Linux must be able to use the new desktop in a window, with shared
folders, before they change the computer. The Linux app has no code for this.
The app is a Flatpak, and it must also work on a host where the person cannot
easily install packages.

## Decision

### Runtime: QEMU from the Flatpak

| Choice | For | Against |
|---|---|---|
| QEMU in the Flatpak | Same version on every distribution. No host package. No root. | The bundle grows. The sandbox needs `--device=kvm`. |
| QEMU on the host | Small bundle. | Often absent. To install it differs per distribution, and an image-based system needs a restart. |
| libvirt on the host | Manages the VM and its folders. | All the host problems above, plus a daemon and its permissions. |

The app starts QEMU inside its sandbox, as the person's user. The window is
QEMU's own GTK display.

### Shared folders: virtiofs

| Choice | For | Against |
|---|---|---|
| virtiofs | Fast, normal file behaviour, in the Linux guest kernel. | One `virtiofsd` per folder, and shared guest memory. Inside Flatpak it cannot make its own namespaces (`--sandbox=none`). |
| 9p (`-virtfs`) | Part of QEMU, no second process. | Slow, and some programs fail on its file behaviour. |
| SPICE webdav | Needs no host file system support. | Needs a SPICE client and a guest mount service. Slowest. |

Use virtiofs. If `virtiofsd` cannot serve a folder from inside the sandbox,
use 9p. That is not tested.

### Grant and revoke, per folder

- The VM gets no folder at first. The Flatpak gets no new `--filesystem` permission.
- The person adds one folder at a time with the system's folder chooser. The
  document portal then gives the sandbox that folder only.
- The screen names each shared folder and says that the new system can read,
  change and delete what is in it. A read-only choice is per folder.
- "Stop sharing" stops that folder's `virtiofsd` and removes the portal grant.
  The files stay on the host.

To prove: `virtiofsd` on a document portal folder.

### The disk, and a later direct start

- The VM has one raw, sparse disk with a GPT, in the app's data folder
  (`~/.var/app/org.tunaos.MediaWriter/data/try/`).
- The app never deletes it on its own, not after a move. The person deletes
  it. `flatpak uninstall --delete-data` deletes it too.
- It is under `/home`, which a move with `bootc-rebase` keeps. Files in shared
  folders are host files and stay where they are.
- A later direct start is the move that the app already does. The apps that
  were chosen in the VM and the files that are only on the VM disk must then be
  copied to the moved system. That step does not exist yet.

Open: whether the computer can start the VM disk itself. Linux has no code to
start a system from a disk file, so this ADR does not promise it.

### Without KVM

No software emulation: a desktop is too slow to judge that way. `kvm.preflight`
(`linux/tunaos_media_writer/kvm.py`) opens `/dev/kvm` and asks for its API
version. If that fails, it gives a plain reason and three other ways: "Switch
now, keep the old system", "Switch now, replace the old system" and a USB
installer. The Linux app does not offer "replace" before a move yet
([`migrators.md`](../migrators.md)).

## What exists (2027-01-01)

`linux/tunaos_media_writer/try_vm.py` makes the empty sparse disk, keeps the
list of shared folders and builds the `virtiofsd` and QEMU command lines. A
read-only folder gets `virtiofsd --readonly` (read in the 1.15.0 source; the
bundled `virtiofsd` must have it).

Nothing starts these commands and nothing has booted: unproven. QEMU and
`virtiofsd` are not in the Flatpak, and there are no screens, no guest image and
no removal of portal grants. The disk is empty, with no GPT.

The folder rules compare the paths that the sandbox sees. A document portal
folder (`/run/user/…/doc/…`) hides its host path, so they cannot tell that it
is the home folder. The code that adds the folder chooser must check the host
path.

## Not covered

App mapping is [#1162](https://github.com/tuna-os/escape-hatch/issues/1162).
Which disk image the VM starts from is not decided.
