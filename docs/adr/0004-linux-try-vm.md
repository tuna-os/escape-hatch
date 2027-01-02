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

`try_vm.py` also checks the host path of a document portal folder. A path in
the portal mount (`$XDG_RUNTIME_DIR/doc/<id>/…`, `/run/user/<uid>/doc/<id>/…`)
is resolved with `org.freedesktop.portal.Documents.GetHostPaths`, and the
too-wide, VM-data and overlap rules use that host path. `virtiofsd` still gets
the sandbox path. A portal path whose id or host path cannot be found is
refused. `remove_share` calls `Documents.Delete` for the document when no other
share uses it, and ignores a missing portal; the host files are not touched.
The list `shares.json` keeps `doc_id` and `host_path` for such folders, and old
lists without them still read. This is unit-tested with a fake portal only.
`virtiofsd` on a live document portal mount and the folder chooser are
unproven or absent.

`try_vm.start_vm` runs the plan: it starts each `virtiofsd` with its log under
a log folder, waits for its ready line and socket (without connecting), checks
every daemon still runs, then starts QEMU. On an early exit, a timeout or a QEMU
that does not start it stops every process and raises `VmError`. `VmSession`
has `wait`, `stop` (terminate, then kill after a grace period) and works as a
context manager. Unit-tested with fake processes; the boot check below uses it.

`try_vm.set_read_only` changes one share's mode and keeps its tag; it applies
the same rules as `add_share`.

### The flag-gated window and controller

`linux/tunaos_media_writer/try_vm_controller.py` is the controller: it keeps the
`kvm.preflight` result, lists, adds, changes and revokes shared folders (a
`ShareError` becomes a plain sentence from `strings.TRY_VM_SHARE_ERRORS`), builds
the plan from `TUNAOS_TRY_VM_DISK`, `_QEMU`, `_VIRTIOFSD` and `_FIRMWARE` (QEMU
and `virtiofsd` fall back to `/app/bin/qemu-system-x86_64` and
`/app/libexec/virtiofsd` when present; the disk to `try_vm.disk_path()`), and
runs `start_vm` on a worker thread. Its state is stopped, starting, running or
failed. Stopping, a closed window and app shutdown stop QEMU and every
`virtiofsd`; folders cannot change while the VM runs. A stop or a shutdown
during the start cancels `start_vm` (it looks within 0.1 s, stops what it began
and raises `VmCancelled`), and shutdown returns only after the worker is done.
Only its default
`post` needs GLib, so the unit tests (`tests/test_try_vm_controller.py`) use
fake preflight, fake `start_vm` and fake processes.

The screens are off unless `TUNAOS_TRY_VM=1` (or `Application(try_vm_enabled=True)`).
Off, the Migrate screens, the screenshots and the Flatpak manifest are exactly
as before. On, the review page of a move that can go ahead has a "Try it in a
window first" row that opens a dialog:

- without KVM: the plain reason (`strings.TRY_VM_PROBLEMS`), "Switch now, keep
  the old system" (continues the Keep flow), "Make a USB Installer" (Write
  mode), and "Switch now, replace the old system" shown as not available;
- with KVM: a notice that the new system can read, change and delete the shared
  folders, "Add Folder…" (`Gtk.FileDialog.select_folder`; `file.get_path()` goes
  straight to `add_share`, which decides), a read-only switch and "Stop
  Sharing" for each folder, and Start and Stop. Start is disabled with a
  message while QEMU, `virtiofsd`, the firmware or the guest disk is not set up.

Unproven or absent: a product guest disk image and firmware; QEMU and
`virtiofsd` in `org.tunaos.MediaWriter.yml` (they are not in the released
Flatpak, only in the test bundle below); `virtiofsd` on a live document portal
mount; app carryover (#1162); the direct start. The window tests
(`tests/test_try_vm_window.py`) need GTK and a display and are not part of
`ui_smoke.py`; this change did not run them (no GTK in its environment), and
no screenshot of the dialog exists. The disk that `create_disk` makes is empty, with no GPT.

### The boot check in CI

The `try-vm-boot` job of `linux.yml` runs `linux/tests/try_vm_boot_e2e.py` on a
hosted x86_64 runner, in a Fedora 44 container with `/dev/kvm` and `CAP_DAC_READ_SEARCH`. It uses
`create_disk`, `add_share` and `launch_plan`. It writes a Fedora Cloud image to
the disk, as a test guest only. It replaces `-display gtk` with `-display none`,
and adds a cloud-init seed and a serial console. It checks that:

- the guest boots and mounts a writable and a read-only folder by tag;
- the guest reads a host file, and the host reads a guest file;
- the read-only folder refuses changes, also after the guest remounts it
  read-write;
- a host file outside the folders is not reached, also through links in a
  folder. This uses a normal Linux guest, not a hostile virtiofs client;
- `remove_share` leaves the host files.

A result counts only with the run id of a job that passed.

The job does not check these, so they stay unproven: portal folders, a person's
own host, aarch64 and the direct start. The GTK window is not checked by this
job (no window); the sandbox job below covered it under Xvfb only.

### The same check inside the Flatpak sandbox

The `linux-try-vm.yml` workflow (path filters, read-only token, no secrets,
x86_64, a timeout; no release calls it and it is not in the merge gate) asks
whether the choice above works: QEMU and `virtiofsd` inside the sandbox. It
does not change the product manifest. It has two jobs:

1. `bundle` builds `linux/org.tunaos.MediaWriter.TryVMTest.yml`. That manifest
   includes `linux/try-vm-modules.yml` and the app's Python code. Its permissions
   are the product's without the ones that the check does not use, and no
   `--filesystem`. The modules build libcap-ng 0.8.5 (for `virtiofsd`'s `capng`
   crate), QEMU 11.1.4 (`x86_64-softmmu`, KVM, GTK, pixman, vhost-user,
   `qemu-img`, no network device, no docs) and `virtiofsd` v1.15.0 from its
   commit with `cargo build --locked`. The QEMU tarball and libcap-ng are
   pinned by sha256; the QEMU signature was checked against the release key
   when the pin was made. The Rust toolchain is the one of the `bootc-rebase`
   module. The GNOME 51 runtime already has GTK 3, pixman, libseccomp and
   libepoxy. The QEMU and Rust builds use the network at build time.
2. `boot` installs the bundle on ubuntu-24.04, opens `/dev/kvm` to the runner
   user, and runs `try_vm_boot_e2e.py` inside the sandbox with the bundle's
   `qemu-system-x86_64`, `qemu-img` and `virtiofsd`, `-display gtk` under Xvfb
   and Fedora's stateless OVMF (taken from the Fedora 44 container image, as in
   `try-vm-boot`). All the guest and host checks of the job above stay. The
   folders and the work folder reach the sandbox with
   `flatpak run --filesystem=` for this test only: that is not the portal path.
   `genisoimage`, which the runtime lacks, runs outside with
   `flatpak-spawn --host`.

Result: run
[53199162734](https://github.com/tuna-os/escape-hatch/actions/runs/53199162734)
passed. It proves that the bundle's QEMU 11.1.4, `qemu-img` and `virtiofsd`
1.15.0 built and ran inside the Flatpak sandbox on a hosted ubuntu-24.04 x86_64
runner, with `-display gtk` under Xvfb, Fedora's stateless OVMF and two
vhost-user-fs folders (one read-write, one read-only). All the guest and host
checks of `try_vm_boot_e2e.py` passed. The 9p fallback stays only as the
alternative; it was not needed. The module sizes are in the job summary of run
53199162734.

Still unproven: portal (document portal) folders (the log shows that the
document portal did not mount on the runner, and the test used
`--filesystem`), the screens, a person's own host and desktop, aarch64 and the
direct start.

The folder rules compare host paths. A document portal folder
(`/run/user/…/doc/…`) hides its host path from the sandbox, so `try_vm.py`
asks the portal for it (see "What exists"). The code that adds the folder
chooser must pass the chosen path to `add_share` and not judge it itself.

## Not covered

App mapping is [#1162](https://github.com/tuna-os/escape-hatch/issues/1162).
Which disk image the VM starts from is not decided.
