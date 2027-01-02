# Testing and automation

This document explains how this project runs tests, gates pull requests, and
automates validation. This text complements `ROADMAP.md` and
`docs/cfs-cli-generations.md`.

## The pyramid

| Layer | What | Where it runs | Budget |
|---|---|---|---|
| Unit | Pure logic: parsers, planners, mergetc tables, routing, digest handling, probe classification | `just test` / CI `validate`, every push | seconds |
| Feature-matrix | Same, with every cargo feature on (`composefs-native` is invisible to the default build) | `just test-all-features` (part of `just check`) | seconds |
| Integration (host) | Real repositories on loopback filesystems, real podman probes of real images — no VM | developer machines + scheduled canary | minutes |
| E2E (VM) | Full migrations in QEMU: partition → install → migrate → reboot → assert | bootc-migrate-e2e-tests.yml, called from bootc-migrate-ci.yml's `e2e` job: a round-robin slice of the gating cells per PR/push, alternate cells each night (every cell every other night) | ~30 min/cell |

Rules of thumb:

- **Logic goes down the pyramid.** Test behavior without a VM whenever possible.
  Extract a pure function, fabricate store contents through public APIs, or
  feed fixture bytes. E2E cells catch what only a
  real boot can: initrd behavior, bootloader handoff, mount namespaces,
  systemd unit order.
- **A failed E2E cell must name its phase.** The harness (`tests/run-e2e.sh`)
  prints `=== Phase N ===` banners and asserts with `FAIL:` prefixes so logs
  are greppable (`just e2e-failures`).
- **Evidence over inference.** When upstream behavior is unclear, test it
  with a loopback verity store or container probes. Do this before you design
  around an assumption. See the worked example in docs/cfs-cli-generations.md.

## E2E matrix: current and planned

Current (the four **MVP gates for regressions, which must stay**, plus the M1 addition):

The Bluefin sources are `ghcr.io/ublue-os/bluefin:stable` (Fedora 45) and `:lts` (CentOS Stream 10), the images that users run (#167). Before 2026-12-10 the cells used `ghcr.io/projectbluefin/bluefin`, which was last built in September 2026.

| Cell | Proves | Status |
|---|---|---|
| bluefin stable → dakota (btrfs) | new-gen host path: probe → delegation ladder → builder | active |
| bluefin latest and dx → dakota | the other images Bluefin users run (#167 A3, A5) | active, gating |
| bluefin gts → dakota | the same for `:gts` (#167 A2), which had the digest of `:stable` when the cell was added | added, non-gating |
| bluefin nvidia-open and dx-nvidia-open → dakota-nvidia | the NVIDIA images (#167 A6, A7), booted with no GPU | red in the nightlies, cause not identified; non-gating |
| bluefin LTS → dakota (ext4) | legacy fast path, ext4 fs-verity | active |
| bluefin LTS → dakota (xfs+LUKS) | loopback store, passphrase injection | active |
| bluefin LTS → dakota (xfs+LVM+LUKS, split /var) | worst-case storage stack | active |
| bluefin LTS → dakota (xfs+LUKS, `bootloader-trial`) | GRUB2 source → systemd-boot one-boot trial, OVMF `BootOrder` swap, kernel-install ESP resync, guarded promotion and undo | added for #382; pending first green run |
| ublue-os bluefin stable → dakota (`anaconda-btrfs`) | the layout the Bluefin ISO installs (#167 B2): ESP + ext4 `/boot` 2 GiB + btrfs with the subvolumes `root`, `home` and `var`, and an Anaconda fstab. Homes stay on the `home` subvolume and `/var` on the `var` subvolume after the migration | active, gating |
| `lived_in: true` on the two Anaconda cells (`tests/lived-in.sh`) | a lived-in Bluefin (#167 D3-D12): an rpm-ostree layered package that the preflight snapshot must name as not carried over, an administrator with UID 1000 and a second one with UID 1500 (after the move it types its password into `su`, and a wrong password must be refused), rootless podman and distrobox containers, Wi-Fi and WireGuard profiles, hostname, time zone, locale and keymap, a `chrony.conf` edit, dconf settings and a user extension, a CUPS printer, a fingerprint enrolment (the stored file only: the VM has no reader), the SSH host keys and Homebrew. The seed writes its expectations to the host, and the check after the migration reads them from there | active, gating |
| ublue-os bluefin stable → dakota (`anaconda-btrfs-home`) | Anaconda custom partitioning with `/home` on its own ext4 partition (#167 B6): homes stay on that partition and `/var` on the var subvolume after the migration | active, gating |
| ublue-os bluefin stable → dakota (`anaconda-btrfs+crypt`) | the same layout in LUKS2 with `rd.luks.uuid` and a crypttab line, as the ISO's "encrypt my data" makes it (#167 B3) | active, gating |
| ublue-os bluefin stable → dakota (`anaconda-btrfs+crypt`, `E2E_TPM_UNLOCK=1`) | B3, plus a TPM2 key slot bound to PCR 7 as `ujust setup-luks-tpm-unlock` enrolls it. The source and the migrated system must unlock with no passphrase prompt (#167 B4) | active, gating |
| ublue-os bluefin stable → dakota, `E2E_FIRMWARE=secureboot` | OVMF with the Microsoft keys and Secure Boot on (#167 C2), with the OVMF build and VARS of the Windows E2E's dockurr/windows image. The migration starts Dakota through its shim and queues Dakota's key; the harness confirms the key in MokManager over the serial console. Dakota boots with Secure Boot on, and the rollback boots Bluefin | active, gating |
| ublue-os bluefin stable, `E2E_FIRMWARE=bios` | legacy BIOS (#167 C3): the migration refuses, and the deployments, BLS entries, GRUB environment, ESP files, NVRAM and composefs state are the same before and after, also after a reboot | active, gating |
| ublue-os bluefin stable → dakota, `E2E_WINDOWS_ESP=1` | a Windows Boot Manager on the same ESP and in the NVRAM (#167 C4): its files and entry stay, and systemd-boot lists Windows | active, gating |
| ublue-os bluefin stable, `E2E_FILL_DISK=1` | a disk with 2 GiB free (#167 B7): the same refusal checks as the BIOS cell | added, non-gating |
| ublue-os bluefin stable → dakota, `E2E_POWER_LOSS="3 4 5"` | the power goes off (sysrq b) as Phases 3, 4 and 5 start (#167 E3): each next boot is the same Bluefin and healthy, then a full run over what the cuts left succeeds | active, gating |
| ublue-os bluefin stable → dakota, `E2E_RERUN=1` | a second run on the migrated system (#167 E4) stages nothing and changes no boot state | active, gating |
| bluefin stable → bluefin gts (ostree-rebase mode) | OstreeDeploy strategy + rollback presence | PR #69/#70 |
| bluefin stable → aurora (ostree-rebase mode) | cross-DE native `/etc` merge probe (#80) | active, non-gating |
| bluefin stable → dakota (tui-migrate mode) | TUI wizard + Config Drift Review event loops on a pty (`tests/tui-e2e-driver.py`), then the full composefs pipeline + all default-mode assertions | active, gating |
| dakota stable (composefs-native) → fedora-bootc 44 (`composefs-to-ostree` mode) | the reverse backend switch (#260): `--plan` resolves `OstreeInstall`; a journal records the hash-verified ESP rollback and observed NVRAM state; the target is armed through `BootNext` while "Linux Boot Manager" stays first; `/etc` + `/var` + `/var/home` fixtures survive; a real new `boot_id` proves the reboot; `commit --apply` promotes GRUB, removes composefs state, and another new `boot_id` proves the persistent target boot | active, non-gating |
| dakota stable → fedora-bootc 44 (`composefs-to-ostree`, `E2E_BOOT_TXN_FAULT=after-esp-wipe`) | interruption after bootc wipes the ESP is classified `needs-repair`; restart restores both snapshot and ESP to journaled hashes, clears `BootNext`, observes rollback-first `BootOrder`, and a real reboot returns to composefs | active, non-gating |
| dakota stable → fedora-bootc 44 (`composefs-to-ostree`, `E2E_BOOT_TXN_FAULT=before-arm`) | interruption after durable preparation is classified `resumable`; restart re-observes both entries and ESP hashes, arms `BootNext`, and completes the ordinary route | active, non-gating |
| dakota stable (composefs-native) → utah testing (`composefs-to-ostree` mode) | the Dakota → Utah migration through `OstreeInstall` (#302): the same transaction assertions as the fedora-bootc cell, plus the booted os-release `ID=hummingbird` and GDM running | active, non-gating |
| dakota stable (composefs-native) → utah testing (`image-swap` mode) | a composefs image swap across distributions: `--plan` resolves `ImageSwap`, the host's `bootc switch` stages Utah (Bluefin on Fedora Hummingbird), `/etc` + `/var` + `/var/home` fixtures survive, the reboot lands in Utah and the Dakota deployment stays as rollback | active, non-gating |
| utah testing (OSTree, `btrfs+crypt`) → utah testing | the full conversion with the same image: ESP + ext4 `/boot` + btrfs in a passphrase-unlocked LUKS2 root, the reboot lands in Utah booted from composefs through systemd-boot, and the composefs-migrate fixtures survive | active, non-gating |
| utah testing (OSTree, `btrfs+crypt`) → ohio stable | the full conversion to another OS from the `utah -> utah` layout: Ohio (Dakota with Tuna Desktop) booted from composefs through systemd-boot, GDM running, and the composefs-migrate fixtures survive | active, non-gating |
| tunaOS marlin gnome (composefs-native, Arch) → utah testing (`image-swap` mode, `E2E_CROSS_FAMILY=1`) | a cross-family image swap: the swap is refused without `--accept-cross-base`, then the host's `bootc switch` stages Utah, and the same fixture, reboot and rollback checks as the Dakota cell run | active, non-gating |
| tunaOS marlin gnome (composefs-native, Arch) → utah testing (`composefs-to-ostree` mode) | the OstreeInstall route from a host with no `efibootmgr` and no SELinux: NVRAM through the target's `efibootmgr`, `/boot` labelled with Utah's policy, the apps Marlin preinstalled still installed after Utah's first-boot `flatpak preinstall`, and the commit dry run's `/var` check | active, non-gating |
| bluefin stable → bootcrew/opensuse-bootc (`composefs-migrate`, `E2E_CROSS_FAMILY=1`) | cross-family gate and `/etc` policy: target defaults, sidecars, machine state and identity merge | active, non-gating |
| bluefin stable → bootcrew/opensuse-bootc (`ostree-rebase`, `E2E_CROSS_FAMILY=1`) | native finalization, then cross-family policy, `/var` remap and SELinux relabel | active, non-gating |
| bluefin stable → bootcrew/debian-bootc (`E2E_CROSS_FAMILY=1`) | cross-family migration to Debian (apt package family, `/etc/apt`, `/etc/dpkg`) | active, non-gating |
| bluefin stable → bootcrew/ubuntu-bootc (`E2E_CROSS_FAMILY=1`) | cross-family migration to Ubuntu (`ID_LIKE=debian`) | active, non-gating |
| bluefin stable → bootcrew/arch-bootc (`E2E_CROSS_FAMILY=1`) | cross-family migration to Arch Linux (pacman package family, no `ID_LIKE`) | active, non-gating |
| Fedora Cloud → `fedora-bootc:43` (`package-install`) | official Fedora Cloud btrfs image → package host → OSTree target, `/home` + `/var` fixtures and Previous system | exploratory (#380) |
| Fedora Workstation → Bluefin (`package-install`) | Fedora Workstation package layout with separate `/boot`, GNOME/GDM, desktop state and Flatpak fixtures | exploratory (#380) |
| Ubuntu Cloud → `fedora-bootc:43` (`package-install`) | official Ubuntu ext4/dpkg cloud image, `--accept-cross-base`, and cross-family `/etc` policy | exploratory (#380) |
| Debian Cloud → `fedora-bootc:43` (`package-install`) | official Debian 13 ext4/dpkg cloud image, `--accept-cross-base`, and cross-family `/etc` policy | green on `main` in 53190971696 (2027-01-01), a single-cell dispatch; non-gating |

The TUI driver aborts a screen wait when `Migration Failed` appears or the
child exits, reporting its exit status instead of waiting for the timeout.
The `wizard-expect-failure` self-test explicitly expects the failure screen
and still passes.

### Package-based base images (`E2E_MODE=package-install`)

The package cells do not run `bootc install to-disk`. `tests/package-base.sh`
downloads the official cloud image at its pinned version, verifies its SHA-256 (SHA-512 for Debian, which publishes no SHA-256), converts it
to `disk.raw`, grows the root filesystem, and attaches a `cloud-localds` seed.
The seed installs the root SSH key and the harness socket before the live
fixture step. `fedora-workstation` starts from the Fedora Cloud image and installs
the Workstation environment with `dnf`. It creates a separate ext4 `/boot`
partition. Thus, the test covers a bootloader layout beyond a single btrfs root.

Select the source with `E2E_PACKAGE_BASE=fedora-cloud`,
`fedora-workstation`, `ubuntu-cloud`, or `debian-cloud`. The Ubuntu and Debian cells also set
`E2E_PACKAGE_CROSS_FAMILY=1`, which adds `--accept-cross-base` to the
package → OSTree command. The matrix skips the base-image `podman pull` for
these cells but still pulls the target image used by the migration.

Each package cell creates and checks these fixtures:
- A real human password, an SSH key and a `/home` marker.
- Modified configuration for the package manager and an unpackaged `/etc` file.
- A NetworkManager profile and a rootless Podman image.
- System and user Flatpak fixtures, and the package-only `cowsay` CLI.

With `package_commit`, the cell removes the previous system from the CLI or the
app. After the commit, and again after a restart, it checks that the old system
and its boot entries are gone and that the `/home` marker stays. It also checks
that `realuser` has the same uid and groups as before the commit, that a typed
`su` login accepts the password and refuses a wrong one, and that
`authorized_keys` and the NetworkManager profile stay.

After the target reboot, it checks `bootc status`, health, the software report
and precedence for the target vendor's `/etc` files. Then it selects the
generated `Previous system` entry, verifies the old distribution and data,
and returns to the target.
The package route (#373–#379) has landed, and the package cells are still
non-gating. Each of the four has a green `main` run: the Fedora Cloud and Ubuntu Cloud cells
in 52616253091 (2026-12-29), the Fedora Workstation cell in 52846261707
(2026-12-30), and the Debian Cloud cell in 53190971696 (2027-01-01). Making the Fedora Cloud cell a required gate is still to do.

### Cross-base OstreeDeploy coverage — active, gating

The gating `bluefin:stable → dakota:stable` OstreeDeploy cell is cross-base:
the target scan finds different `ID`/`ID_LIKE` lineages. It exercises the
complete #67 flow without adding another expensive matrix entry:

1. A dry run without `--accept-cross-base` must identify the pair as
   cross-base and refuse it. An unscannable target instead takes #191's
   fail-closed `Unknown` path, which the harness reports separately.
2. The harness finds the first UID/GID difference in the remap report. It
   creates a file in the stateroot's shared `/var`. The file uses the old
   numeric owner. It also adds a marker to `/etc/dconf/db/distro`. Bluefin
   and Dakota have different vendor defaults for this file. This creates an
   intentional three-way conflict.
3. The accepted re-base must emit the remap and `/etc` conflict reports.
   It must also emit their JSON forms. Before reboot, the `/var` fixture must
   have the target ID. `/etc/dconf/db/distro` must equal the target default.
   The `.rebase-old` file must contain the displaced marked value.
4. The same ownership, target-default and sidecar checks run again after
   reboot.

These assertions prevent two vacuous results that before left #67 unproven.
One result is a scan that never evaluates `is_cross_base`. The other is a
report without work from either filesystem pass. The assertions also cover
the actual OSTree `/var` layout. Deployments share
`/ostree/deploy/<stateroot>/var`; no `var` tree exists per deployment.

Every ostree-rebase cell probes the registry path in the guest
(`curl`, `https://ghcr.io/v2/`, and resolver state) before it starts the gate.
This separates registry or token infrastructure from code and assertion
failures. Current runs no longer get the earlier ghcr.io token-request 403.
They receive the expected registry challenge. They scan the target and
classify the Bluefin → Dakota pair as cross-base.

`E2E_CROSS_BASE=1` can make an ostree-rebase pair reach the cross-base
report. The normal gating cell no longer needs that flag. Its dry-run scan
identifies a cross-base pair. The harness then runs all remap and policy
checks for conflicts.

### Side-by-side prototype (`E2E_MODE=side-by-side-prototype`, #889)

Dispatch-only through `bootc-migrate-e2e-single.yml`. `tests/side-by-side-proto.sh`
installs `base` on a LUKS2 ext4 root, shrinks it (filesystem, then LUKS mapping,
then partition), adds a second ESP and a LUKS2 btrfs root, installs `target`
there with `bootc install to-filesystem --composefs-backend`, then boots the old
system and the new one. bootc installs to the first ESP on the disk, so a second
ESP needs the old one hidden during the install (`partx -d`, the kernel's view
only); this bears on the open question about a second ESP in
`docs/side-by-side.md`. After every step it opens the old root read only and
checks `e2fsck` and a marker file. The new system is started by setting the GPT
attribute NoBlockIOProtocol on the old ESP, and the attribute is cleared after. Production routes are not
touched. A failed boot check prints the SSH answer, the last `ssh` error and the
end of the serial log.

Status: **proven** in a VM by run
[53097717996](https://github.com/tuna-os/escape-hatch/actions/runs/53097717996),
for `ghcr.io/ublue-os/bluefin:stable` -> `ghcr.io/projectbluefin/dakota:stable`
on a LUKS2 ext4 root. The old system booted before and after the move, and the
new system booted on btrfs. The run does not cover a power loss inside a step,
the setup environment, a devicetree machine or the start-once boot entry. QEMU
on x86_64 proves nothing on a ThinkPad X13s. The engine route and the app are
not built.

### Desktop migration (`E2E_DE_MIGRATE=1`)

The `bluefin -> aurora` cell (GNOME → KDE) passes `--de-migrate`.
Without this flag, the controller reported a skip and stash code never ran.

The harness will write a GNOME config for the first human user. It asserts that
a cross-desktop plan exists and `~/.local/share/de-migrate` exists.
The failure branches report the exact cause if a test fails.

Desktop detection uses the same target-image scan as the cross-base gate.
The fix for registry token scope keeps both checks live. The harness now
separates a scan regression from a same-desktop result.

After reboot, the cell checks the return trip. On the booted Aurora system,
it restores the GNOME stash with `de-migrate restore`. It asserts that the
seeded config is in `$HOME` and gone from the stash. The health check needs SDDM.

### tunaOS desktop ring

Four non-gating cells re-base between Albacore (AlmaLinux 10) desktop tags in a ring:
GNOME → Niri → COSMIC → XFCE → GNOME. Each desktop serves as source once and
target once. The tags use different display managers: GDM for GNOME, greetd with
DMS for Niri, cosmic-greeter for COSMIC, and greetd with gtkgreet for XFCE.

The ring does not use Yellowfin. On Kitten 10, a fresh install cannot start
D-Bus: SELinux denies `dbus_contexts` to dbus-broker (tunaOS#2485).
The XFCE cell forwards the journal to the serial console to record `qemu.log`.

Each cell sets `de_from` to the base desktop. The harness will write one config
file and asserts that `--de-migrate` stashes it. After reboot, it restores
the file and checks the target display manager.

Status on `main`, from the 17 E2E runs from 50270146255 (2026-12-18) to
52616253091 (2026-12-29). A nightly runs half of the cells, and a cancelled run
can still hold finished cells. A cell that both passed and failed is **RED**, by
the flaky rule of [support-matrix.md](support-matrix.md#maintenance).

| Cell | Status | Runs |
|---|---|---|
| GNOME → niri | **RED** | failed in all 11 runs that ran it, the latest 52616253091 |
| niri → COSMIC | **PROVEN** (non-gating) | passed in all 11 runs that ran it, the latest 52616253091 |
| COSMIC → XFCE | **PROVEN** (non-gating) | passed in all 11 runs that ran it, the latest 52616253091 |
| XFCE → GNOME | **RED** (flaky) | failed in 51069946214, 51136437728, 52567133627 and 52616253091; passed in 7 others, among them 52440730114 |

Run 52799582120 on `main` gave the same health check for both red cells. Neither
cause is classified.

- GNOME → niri: `Would relabel /etc/systemd/system/uupd.timer from system_u:object_r:etc_t:s0 to system_u:object_r:systemd_unit_file_t:s0`,
  and the same for `fwupd-refresh.timer`. The harness makes both masks.
- XFCE → GNOME: `Would relabel /etc/foomatic/hashes.d/hashes.new from system_u:object_r:etc_runtime_t:s0 to system_u:object_r:etc_t:s0`.

The harness now prints the label of each mask when it makes it, and the label
and write time of up to five new mislabeled `/etc` paths.

### Post-reboot health check (every mode)

The per-mode assertions verify that user data survived. They do not prove that
the host system functions. Issue #267 showed D-Bus failures on Dakota → Utah migrations.

After every reboot into a migrated system, `tests/e2e-health.sh` runs inside the VM:

- The boot must complete with a valid state (`running` or `degraded`).
  The check waits 5 minutes. If then only the first-boot app install
  (`flatpak-preinstall.service`) runs, the check waits 5 more minutes. An
  install that still runs after that gives a WARNING and does not fail the
  cell, and `graphical.target` can wait for it. An install that fails, or any
  other unit that holds up the boot, still fails the cell.
- No unit must fail, except patterns in `E2E_ALLOWED_FAILED_UNITS`. A cell
  sets them in `allowed_failed_units`. The reason for each unit is in
  `.github/e2e-scenarios.yml`. For one known failure, the check
  prints a WARNING and does not count it: the busy metacopy probe in
  `podman-clean-transient.service` (projectbluefin/media-writer#529). Any
  other failure of that unit still fails the cell.
- A geoclue timeout fails the check. If nothing else failed, the workflow
  retries the cell once. It uploads the log of the first attempt as the
  `geoclue-retry-<cell index>` artifact, also when the retry passes. The cause
  is a deadlock in GLib. GLib 2.90.2 fixes it (GNOME/glib#4078).
- The system bus and logind must answer.
- For graphical targets, `graphical.target` must be active and the display
  manager must run.
- Every user and group in the target's `sysusers.d` must resolve.
- systemd must not report an ordering loop through a `bootc-migrate` unit.
- On SELinux targets, no denial against `unlabeled_t` files must occur.
  `restorecon -n` must find no new paths to relabel under `/etc` or `/var/home`.
  The harness records existing mislabeled paths before migration.
  Cells can list globs in `allowed_mislabeled` with a reason.

To tell a migration bug from an image's own bug, dispatch
`bootc-migrate-e2e-single.yml` with mode `ostree-rebase-plan` and the cell's
target as `base`. This run checks the image with no migration and does not fail
on health findings. Read the `[baseline]` lines at the end of the log.
They are a short summary, with the failures last. The `[health]` lines earlier
in the log have the details, with at most 20 relabel lines. The
`mislabeled /etc directories` line counts every new path by directory.
The `lsm:` lines, in both places, show the state of `libstoragemgmt.service`,
its directories and its account, and never change the result (#531).

Before each migration, the harness masks `uupd.timer` and
`fwupd-refresh.timer` on the source. These timers start network updates at
random times, and the updates can fail in CI or change the deployment. The
`/etc` merge keeps the masks, so the migrated system does not run them.

In composefs migration mode, the test checks all target `/etc` files.
Every file shipped by the target in `/etc` must exist after migration.
`tests/run-e2e.sh` lists allowed removals with reasons.

### Boot entries (`E2E_BOOT_ENTRIES=1`)

The gating `bluefin ostree re-base` cell runs `boot-entries`. It executes a
`--json` audit, then `--rename-branding --apply --yes`, followed by `--undo`.
It asserts that `efibootmgr -v` output is identical before and after.

This cell changes real UEFI NVRAM (#189). It tests the write path and the
snapshot-restore path against firmware variables.

The separate `bootloader-trial` cell covers #65/#382. It installs the
standalone systemd-boot path on a GRUB2 Bluefin guest. OVMF does not honor
`BootNext`, so the cell saves and swaps `BootOrder`. It reboots through the

trial and calls the installed `kernel-install` resync hook for a second kernel
version. It then tests `--promote` and `--undo`. The final check confirms the
original firmware order and GRUB fallback. It also confirms restoration of
migration-owned ESP files and the hook.

Planned items per milestone:

- **M1**: dakota → utah (`ImageSwap`, `E2E_MODE=image-swap`), active as the non-gating cell above
- **M3**: the cross-base cell above covers centos-family → fedora-family.
  The exit criterion names the opposite direction (fedora → centos). That
  direction needs a target image from the CentOS family. The harness does not
  install one now. Decide if the direction matters (#187).
- **M4**: a migration where **no** legacy-CLI bootc exists (NativeStore
  writer); kernel-version gate ≥6.12 for file-backed EROFS mounts
- **M0**: rollback cell — migrate, boot, and run `rollback`. Confirm that the
  OSTree deployment boots and the store stays intact (#22/#26). Confirm that
  health scripts compatible with greenboot are present.

Design rules: create new cells for new capabilities.
Use `E2E_MODE` flags in the shared harness. Run cells locally with `just e2e*`.

Every route refuses an image that no trusted signer signed. These targets
always take the strict check:

- all images in `ghcr.io/tuna-os/` and `ghcr.io/ublue-os/`
- `ghcr.io/projectbluefin/dakota` and `ghcr.io/projectbluefin/dakota-nvidia`
- `arch-bootc`, `debian-bootc` and `opensuse-bootc` of `ghcr.io/bootcrew/`

For every other target, `tests/run-e2e.sh` sets
`BOOTC_MIGRATE_ALLOW_UNSIGNED=1` in the VM. You do not have to export it.
If the check refuses an image of the list above, it also refuses that image
for users. Do not add the opt-out to make the cell pass.

Before the real move, each cell also asks its route for an unsigned image and
for an image of another signer, without the opt-out. Both must be refused for
their signature, and the boot state must stay the same. After the move, the
new system must follow the tag of the target.

## TUI testing (three layers)

Interactive code splits into three layers:

1. **State machines and headless display**: pure functions (`handle_key`)
   process keys. Every frame draws into ratatui's `TestBackend` for tests.
   `cargo test` runs these tests without a terminal.
2. **Terminal event loop in VM**: `tests/tui-e2e-driver.py` spawns the TUI on a
   pty and sends key events. The `tui-migrate` cell drives `etc-drift --interactive`
   and a full migration. The driver writes asciicast files (`--record`) and
   screenshots (`--snapshot-dir`). CI renders casts into GIFs with `agg` and
   saves them in `tui-walkthrough`. Replay casts locally with `asciinema play`
   or render with `agg`.
3. **Manual exploratory tests**: use Corral VMs (AGENTS.md) for UI tests.

Run driver self-tests with:

```bash
cargo build
python3 tests/tui-e2e-driver.py --mode wizard-expect-failure \
  --binary target/debug/bootc-migrate --target-image quay.io/x/y:z
```

### TUI driver unit tests

Run `just test-tui-driver` after a change to `tests/tui-e2e-driver.py`.
`just check` also runs these tests. They need only Python: no build, terminal
or VM. `tests/test_tui_e2e_driver.py` gives the driver a prepared screen and a
simulated child process, and checks that:

- a wait stops when `Migration Failed` appears, unless the caller expects
  that screen;
- a wait reports the exit status of a child that ended, also when the pty
  closes before the status is available;
- the driver does not send a signal to a child that already ended.

They do not start the TUI. The self-test above and the `tui-migrate` cell do.

## KVM runner options

The E2E matrix needs `/dev/kvm`. GitHub-hosted Linux runners provide KVM access.
`ubuntu-24.04` is the default runner.
The workflows do not use `ubuntu-latest`. On `ubuntu-26.04`, the fixture for bluefin LTS fails.

Both workflows set up podman storage. The runner image defaults to
`Native Overlay Diff: "false"`, which causes slow layer builds. The step
`Use native overlay diffs for podman` configures `/etc/containers/storage.conf`
to reduce build time to ~8 minutes. Self-hosted runners skip this step.

Runner precedence:

1. **`E2E_RUNSON_SPEC` set**: RunsOn EC2 runners with nested virtualization, for
   `schedule`, `workflow_dispatch`, `merge_group` and a push to `main`. A pull
   request never uses them.
2. **`E2E_SELF_HOSTED=true`**: self-hosted runner with KVM.
3. **Default**: `ubuntu-24.04`.

Use `KVM_E2E_ENABLED='false'` to disable the E2E matrix.

The workflows add the RunsOn key `runs-on=<run-id>`.
Set the variable to `runner=kvm-amd64`. The machine is defined in
[tuna-os/ci](https://github.com/tuna-os/ci/blob/main/.github/runs-on.yml): 8 vCPUs,
nested virtualization, a 150 GB disk, and a retry when AWS takes a spot machine back.
The matrix runs at most 6 cells at a time.

Set `KVM_E2E_ENABLED='false'` to stop the matrix.
The `required-checks` job treats a skipped `e2e` job as a pass.
Leave the variable unset or set it to `'true'` to run the matrix.
Change the variable, not the workflow.

### Which cells run when

The scenarios live in `.github/e2e-scenarios.yml`. Cells without
`allow_failure: true` are gating. Pull requests and pushes to `main` keep
`E2E_ROUND_ROBIN_SIZE` baseline cells (default 2). The first cell is
`(run_number × size) mod <gating cells>`.

TUI source, entry point, drift review, harness, dependency, or selector changes
also need the existing `tui-migrate` cell. The path list is in
`scripts/select_e2e.py`. This adds at most one VM and keeps every baseline cell.
PRs compare the merge base with the head. Pushes compare `before` with `after`.

A failed diff stops the plan. Tests run with `just test-ci-selection`.
The nightly schedule runs alternate cells, so each cell runs every other night.
`workflow_dispatch` runs every cell.
The matrix runs at most 6 cells at once (`max-parallel`). The pull-request slice
is normally smaller than that, so the cap mainly affects nightly and dispatched
runs. Those runs take longer in wall-clock time, while total job-minutes stay
about the same.

### Timeouts, and why they are what they are

| Budget | Value | Reason |
|---|---|---|
| Per-cell job timeout | 90 min | The tui-migrate cell measured 65 min end to end (image bake + migration + reboot + rollback + commit, driven through the wizard). |
| `e2e` job (bootc-migrate-ci.yml) | — | No wait window: bootc-migrate-ci.yml calls bootc-migrate-e2e-tests.yml as a reusable workflow, so `required-checks` depends on the matrix result directly. The old `e2e-gate` polled for a separately triggered run and held a runner for up to five hours per PR. |

The `Enable KVM access` step checks `/dev/kvm` and warns if KVM is absent.

## Narrow dispatch

`bootc-migrate-e2e-single.yml` runs a single matrix cell:

```bash
gh workflow run bootc-migrate-e2e-single.yml -R tuna-os/media-writer -f filesystem=btrfs -f mode=composefs-migrate
```

This tests one scenario without the full matrix.
A failed run also shows its failing assertions as annotations on the check run.

## Coverage floor

CI runs `cargo llvm-cov --workspace --all-features` with `--fail-under-lines`.
The floor prevents unintended drops in test coverage. Run `just coverage` locally.

## Failure triage

E2E workflows write failure summaries to `$GITHUB_STEP_SUMMARY`.
The summary contains the last phase banner, failed assertions, and log tails.

### E2E run 53013169552 of `utah -> utah` (#1115)

A single-cell run on `main` with #1116: `utah -> utah`, `btrfs+crypt`,
`composefs-migrate`. It failed: SSH did not answer for 1082s after the
migration reboot.

The initrd rebuild passed. The log has
`[phase5] LVM/DM/crypt + loopback store initrd rebuilt and staged at /var/tmp/bootc-boot-files-8smv4B/initrd.`,
then `systemd-boot installed from target image` and
`=== MIGRATION COMPLETED ===`, and no `No space left on device`. In `qemu.log`,
systemd-boot started that entry, the passphrase query finished
(`Password query on /dev/ttyS0 finished successfully.`) and the initrd reached
`Switching root.`

The boot then stopped in the new system. SELinux loaded as enforcing, PID 1
stayed in `kernel_t` (`avc:  denied  { relabelto } for  pid=1 comm="systemd" ... scontext=system_u:system_r:kernel_t:s0`),
and systemd ended with `Failed to allocate manager object: Permission denied`.

Cause (inference from the code, not from the log): the native composefs store
built the image with no `security.selinux` labels. It now labels the image with
the SELinux policy of the target. **The boot fix is unproven until the cell runs
with KVM on `main`.** The legacy `bootc internals cfs` store path is not
changed. The cell stays `allow_failure`.

### E2E run 52942484813 of 2026-12-31 (#912)

Run 52942484813 on `main` (head c3d0e7dc) passed, and 9 non-gating cells
failed. The causes below come from the logs of those 9 cells. "Inference" marks
what the log does not show directly. **A fix marked unproven stays unproven
until the cell runs with KVM on `main`.** Each cell stays `allow_failure`.

| Cell | Kind | Cause | Log line | State |
|---|---|---|---|---|
| `dakota -> fedora-bootc (OstreeInstall)` | harness fault (inference) | The boot transaction check read `BootNext` with a seeking `od -j4`, which returned nothing. The tool had armed the entry. The log does not show why the read was empty | `[boot-txn] committed: BootNext=Boot0007`, then `FAIL: BootNext=, target=0007` | fix, unproven: the check reads the whole variable |
| `dakota -> utah (OstreeInstall)` | harness fault (inference) | As above | The same two lines | fix, unproven |
| `dakota -> fedora-bootc boot transaction resume before BootNext` | harness fault (inference) | As above | The same two lines, the first from the resumed run | fix, unproven |
| `bluefin -> Debian (composefs)` | product bug | The tool needs `curl` to reach the registry, and the Debian target has none. So a second run on the migrated system fails | ``could not execute `curl` to probe https://ghcr.io/v2/ (is curl installed in this image?)`` | proven: the tool has its own HTTP client and needs no `curl` (#1114). The cell passed in E2E run 53039793913 on `main` (`bootc-migrate-e2e-single.yml`, composefs-migrate, btrfs), with the dry run on the migrated system |
| `bluefin -> Ubuntu (composefs)` | not classified | `/etc/resolv.conf` is an empty regular file, while `systemd-resolved` runs and writes its files in `/run`. So programs ask `[::1]:53`. The log does not show if the file came from the source or the target. The CA store directory `/etc/ssl/certs` is there | `-rw-r--r--+ 1 root root 0 Dec 31 12:32 /etc/resolv.conf` | not fixed. A failed upgrade check now also prints the other copies of the file and the `tmpfiles.d` rules |
| `tunaOS albacore xfce -> gnome` | image fault (inference) | `foomaticrip-upgrade.service` of the target ran when the file was written, 8 s after the boot. The file got `etc_runtime_t`, and the policy wants `etc_t` | `written: ... etc_runtime_t:s0 0 2026-12-31 13:05:05.323 ... /etc/foomatic/hashes.d/hashes.new`, `13:05:05.301747 ... Starting foomaticrip-upgrade.service` | not fixed, not allowed |
| `tunaOS marlin gnome -> utah (ImageSwap)` | not classified | The pull of the image config ended early. A network or registry fault is an inference. The disk space and journal did not print, because `set -e` with `pipefail` ended the harness first (a harness fault) | `Failed to pull config Descriptor ...: unexpected EOF reading tar entry` | pull not fixed. Diagnostics fix, unproven: they print on the next failed swap |
| `utah -> utah (btrfs on LUKS)` | product bug | The initrd rebuild writes a second initrd, and the 512 MiB ESP has no room for it | `initrd.tmp': No space left on device`, `... 230 MiB; the initrd was 256 MiB before the rebuild` | fix, unproven: the initrd is rebuilt in `/var/tmp`, and only the finished file goes to the ESP. Too little room is refused before the ESP changes (#1115) |
| `dakota -> utah (ImageSwap)` | product bug (SELinux denials), image fault (inference, `/etc` label) | Services read `/var` while it was still unlabeled. `foomaticrip-upgrade.service` ran when the mislabeled file was written | `avc:  denied  { getattr } for  pid=711 comm="systemd-modules" path="/var" ... tcontext=system_u:object_r:unlabeled_t:s0`, `written: ... 13:14:30.581 ... hashes.foomatic-opt-update` | not fixed, not allowed |

These earlier fixes now have one green run: Tumbleweed (ostree re-base and
composefs), `albacore gnome -> niri`, the ESP wipe recovery, `marlin -> utah
(OstreeInstall)` and `utah -> ohio`. This is an inference from their absence
among the 9 failed cells. The job list of the run was not read for this record.
Nothing changed for the host name fault of `utah -> ohio`, so one green run does
not show that it is fixed. No cell is promoted.

### E2E run of 2026-12-31 (#912)

Run 52891277110 on `main` (head 06a61fb2, dispatch) passed, and 12 non-gating
cells failed. The causes below come from the logs of those 12 cells. "Inference"
marks what the log does not show directly. **Each fix is unproven until the cell
runs with KVM on `main`.** Each cell stays `allow_failure`.

| Cell | Kind | Cause | Log line | State |
|---|---|---|---|---|
| `bluefin -> openSUSE Tumbleweed (ostree re-base)` | product bug (inference) | The target's `/etc/ssl` links into `/var/lib/ca-certificates`. The move carries the source's `/var`, so the CA store is missing. That `ca-certificates-setup.service` of openSUSE did not run is also an inference | `pinging container registry ghcr.io: Get "https://ghcr.io/v2/": tls: failed to verify certificate: x509: certificate signed by unknown authority` | fix, unproven: `bootc-migrate-ca-store.service` builds the store |
| `bluefin -> openSUSE Tumbleweed (composefs)` | product bug (inference) | As above | The same `x509` line. Also `skipped 3 path(s) under ssl/certs: a symlink in the target's /etc, not a directory` | fix, unproven |
| `bluefin -> Debian (composefs)` | not classified | The health check and the upgrade check passed. The log stops in the dry run on the composefs host. The harness lost its output and its `FAIL` line inside `$( )`, which is a harness fault, but the reason the dry run failed is missing | `=== Verifying composefs is accepted as a migration source ===`, then `Terminating QEMU (PID: 30817)...` | output fix, unproven: the next run prints the dry run. Cause not fixed |
| `bluefin -> Ubuntu (composefs)` | not classified | The new system has no working resolver. The log does not show `/etc/resolv.conf` or the state of `systemd-resolved` on the target | `dial tcp: lookup ghcr.io on [::1]:53: read udp [::1]:50785->[::1]:53: read: connection refused` | not fixed. A failed upgrade check now prints the resolver and the CA store |
| `dakota -> fedora-bootc boot transaction recovery after ESP wipe` | harness fault | The harness enables `sshd.service` on the base, beside its own `e2e-sshd.socket` on port 22. The recovered source boots both | `sshd[910]: error: Bind to port 22 on 0.0.0.0 failed: Address already in use.` | fix, unproven: the cell masks `sshd.service` and `sshd.socket` on the source |
| `tunaOS albacore gnome -> niri` | harness fault | The timer masks that the harness makes had `etc_t` on the source, before the move | `lrwxrwxrwx. 1 root root system_u:object_r:etc_t:s0 9 Dec 31 06:46 /etc/systemd/system/uupd.timer -> /dev/null` | fix, unproven: the harness runs `restorecon` on the masks |
| `tunaOS albacore xfce -> gnome` | image fault (inference) | A target process wrote the file 8 s after the boot, with a label that the policy does not give it. The writer is not in the log | `booted at: 2026-12-31 07:03:30`, `written: ... etc_runtime_t:s0 0 2026-12-31 07:03:38 ... /etc/foomatic/hashes.d/hashes.new` | not fixed, not allowed. The health check now prints the foomatic units and journal |
| `tunaOS marlin gnome -> utah (ImageSwap)` | not classified | The pull of the image config ended early. A network or registry fault is an inference | `Failed to pull config Descriptor ...: unexpected EOF reading tar entry` | not fixed. A failed swap now prints disk space and the journal |
| `tunaOS marlin gnome -> utah (OstreeInstall)` | harness fault | The check ran `efibootmgr` on the Arch source, which has none. The tool armed the entry | `bash: line 7: efibootmgr: command not found`, `[boot-txn] committed: BootNext=Boot0007` | fix, unproven: the check reads the EFI variables |
| `utah -> utah (btrfs on LUKS)` | product bug | The initrd rebuild writes a second initrd, and the 512 MiB ESP has no room for it | `initrd.tmp': No space left on device`, `... 230 MiB; the initrd was 256 MiB before the rebuild` | not fixed: it needs a design change |
| `dakota -> utah (ImageSwap)`, SELinux denials | product bug | Services read `/var` before the first-boot relabel ended | `avc:  denied  { getattr } for  pid=713 comm="systemd-modules" path="/var" ... tcontext=system_u:object_r:unlabeled_t:s0` | not fixed |
| `dakota -> utah (ImageSwap)`, `/etc` label | image fault (inference) | A file written after the boot, as in `xfce -> gnome`. The writer is not in the log | `written: ... etc_runtime_t:s0 0 2026-12-31 07:09:22 ... /etc/foomatic/hashes.d/hashes.foomatic-opt-update` | not fixed, not allowed. New diagnostics as above |
| `utah -> ohio (btrfs on LUKS)` | harness fault (inference) | The guest took a host name from the network of the runner, and the branding check of the target wants `ohio`. The log does not show where the name came from | `FAIL: [hostname] hostname 'ip-10-0-2-15.ec2.internal', want 'ohio'` | not fixed. A failed unit now prints the host name sources |

These formerly failing cells did not fail in this run: `dakota -> fedora-bootc
(OstreeInstall)`, `dakota -> utah (OstreeInstall)` and `dakota -> fedora-bootc
boot transaction resume before BootNext`. One or two green runs do not promote a
cell.

### E2E runs of 2026-12-28 and 2026-12-29 (#899)

All three runs were on `main`. The symptoms below come from the job annotations,
as collected in the review of this record. The full job logs were not read for
it. The annotations give the failing assertion, not the root cause. The two
causes given for run 52440730114 come from #902. Start times are those the
GitHub API reports.

| Run | Start (UTC) | Event | Result |
|---|---|---|---|
| 52368262120 | 2026-12-28T19:25:26Z | schedule | cancelled: a gating cell reached its 90-minute job timeout |
| 52412698486 | 2026-12-28T23:57:24Z | dispatch | cancelled: the 03:24 dispatch replaced it. Both are in one `cancel-in-progress` concurrency group, so this is expected |
| 52440730114 | 2026-12-29T03:24:50Z | dispatch | failed |

The scheduled run takes only an alternate-night half of the matrix: 23 jobs with
`plan`, against 46 in a dispatch. A cell that is absent from 52368262120 may not
have run there.

The runs [52891277110](#e2e-run-of-2026-12-31-912) and
[52942484813](#e2e-run-52942484813-of-2026-12-31-912) replace the causes and fix
states below for the cells that they list. The later run wins.

| Cell | Failed in | Gating | Symptom | Kind and cause |
|---|---|---|---|---|
| `bluefin -> dakota, then a second run changes nothing (#167 E4)` | 52440730114 | yes | The second run passed. The next SSH command ran out of its 2 s `ConnectTimeout` | harness flake, fixed in #902 |
| `bluefin on a full disk refuses (#167 B7)` | 52412698486, 52440730114 | no | `the refused migration changed the boot state (diff above)` | 52440730114: harness flake, only the `grubenv` hash differed, fixed in #902. The writer of `grubenv` is unproven. 52412698486: same annotation, cause not read |
| `bluefin LTS -> dakota (LUKS + systemd-boot + composefs)` | 52368262120 (cancelled, job 161977578169, 19:25:41 to 20:55:58) | yes | In `Run E2E test suite`: `The job has exceeded the maximum execution time of 1h30m0s` | runner/timeout. Why it was slow is unproven |
| `bluefin -> openSUSE Tumbleweed (cross-family ostree re-base, OstreeDeploy)` | all three, 52799582120 | no | `FAIL: bootc-rebase exited nonzero` | product bug: the cross-family reports were written into the finalized deployment root. Run 52799582120: `Error: failed to write /ostree/deploy/default/deploy/8991efd6...0/bootc-migrate-remap-report.json`, caused by `Operation not permitted (os error 1)`. Fix unproven, see below (#912) |
| `dakota -> fedora-bootc (composefs -> ostree, OstreeInstall)` | all three | no | `FAIL: bootc-rebase commit (dry run) exited 1` | product bug: the commit refused on a file written after the `/var` copy. Fixed: the cell passed in run 52740080585, see below (#912) |
| `dakota -> fedora-bootc boot transaction recovery after ESP wipe` | 52412698486, 52440730114, 52799582120 | no | `FAIL: recovered boot did not return to composefs` (52799582120) | harness fault: the check looked for `composefs=` only. The base boots with `rw composefs.digest=v1-sha512-12:9d789549...`. The earlier product bug, the journal write under a read-only `/sysroot`, is fixed: run 52799582120 printed `OK: rollback journal, ESP hashes, and fallback BootOrder are observed.` Harness fix unproven (#912) |
| `dakota -> fedora-bootc boot transaction resume before BootNext` | all three | no | `FAIL: prepared transaction did not resume` | product bug: the same read-only mirror write. Run 52740080585: `Error: writing /sysroot/ostree/deploy/default/var/lib/bootc-rebase/boot-transaction.json`, caused by `Read-only file system (os error 30)`. Fixed: the cell passed in run 52799582120 (#912) |
| `dakota -> utah (composefs -> ostree, OstreeInstall)` | 52412698486, 52440730114 | no | `FAIL: bootc-rebase commit (dry run) exited 1` | product bug: the commit refused on a file written after the `/var` copy. Fixed: the cell passed in run 52740080585, see below (#912) |
| `dakota -> utah (composefs -> composefs, ImageSwap)` | all three, 52799582120 | no | Health check: SELinux denials on unlabeled files, and 1 new mislabeled path under `/etc` | two findings. Product bug: services read `/var` before the first-boot relabel ended. Run 52799582120: `[    5.966189] ... avc:  denied  { getattr } for  pid=710 comm="systemd-modules" path="/var"`, and the unit `bootc-migrate-cross-family-firstboot` reported success at `[   25.047520]`. Not classified: `Would relabel /etc/foomatic/hashes.d/hashes.foomatic-opt-update from system_u:object_r:etc_runtime_t:s0 to system_u:object_r:etc_t:s0`. The log does not show the writer (#912) |
| `tunaOS albacore gnome -> niri (OstreeDeploy, --de-migrate)` | all three, 52799582120 | no | Health check: `2 path(s) under /etc or /var/home are mislabeled for the target's policy and were not on the base` | not classified. Both paths are timer masks that the harness makes. Run 52799582120: `Would relabel /etc/systemd/system/uupd.timer from system_u:object_r:etc_t:s0 to system_u:object_r:systemd_unit_file_t:s0`, and the same for `fwupd-refresh.timer`. The log does not show if the mask had that label on the source or got it in the move (#912) |
| `tunaOS albacore xfce -> gnome (OstreeDeploy, --de-migrate)` | 52799582120, and see [tunaOS desktop ring](#tunaos-desktop-ring) | no | Health check: 1 new mislabeled path under `/etc` | not classified. Run 52799582120: `Would relabel /etc/foomatic/hashes.d/hashes.new from system_u:object_r:etc_runtime_t:s0 to system_u:object_r:etc_t:s0`. The log does not show what wrote the file or when (#912) |
| `tunaOS marlin gnome -> utah (cross-family composefs -> ostree, OstreeInstall)` | all three | no | `FAIL: BootNext=, target=0007` | not classified |
| `tunaOS marlin gnome -> utah (cross-family composefs, ImageSwap)` | 52412698486, 52440730114 | no | Exit 1. Last phase banner: `image-swap: running bootc-rebase --target-backend composefs --accept-cross-base` | not classified |
| `utah -> utah (ostree -> composefs, btrfs on LUKS)` | 52412698486, 52440730114, 52799582120 | no | `failed to rebuild the composefs initrd ... dracut failed` | product bug: the rebuild writes a second initrd on the ESP, and the 512 MiB ESP has no room for it. Run 52799582120: `initrd.tmp': No space left on device`, then `... 230 MiB; the initrd was 256 MiB before the rebuild.` Not fixed (#912) |
| `Fedora Workstation -> Bluefin (package install)` | 52368262120, 52440730114. Cancelled in 52412698486 | no | Health check: `first-boot verify probe reported: FINDINGS 20`, and about 6,190 mislabeled paths | image behaviour: `brew-setup.service` unpacks Homebrew after the move and sets no labels. The cell now allows `/var/home/linuxbrew`. The cell passed in run 52846261707, see below (#972). The cancellation is the concurrency effect above |
| `utah -> ohio (ostree -> composefs, btrfs on LUKS)` | none. Cancelled in 52412698486 | no | Cancelled by the 03:24 dispatch | concurrency |

The two `OstreeInstall` cells from `dakota` share a cause (#912). It was read
from the job logs of run 52678696683 on `main`. In both, the migration, the
reboot and the health check passed, and the commit dry run then refused:

    FAIL: commit dry run, missing from /var: lib/alsa/asound.state

It was the only missing path that blocked. The `/var` copy reported one skipped
file, a socket. So the file was probably written on the composefs side after the
copy, by `alsactl store` when `alsa-state` or `alsa-restore` stopped before the
reboot. The logs do not show the writer or the time of the write. The commit now
allows that one path to be missing. Both cells passed in run 52740080585 on
`main` (dispatch, 2026-12-30). One green run does not promote them, so both stay
`allow_failure`.

The two boot transaction cells also share a cause (#912). It was read from the
job logs of run 52740080585. In both, the fault stopped the first run as
intended, and the restart classified the journal correctly (`needs-repair` and
`resumable`). It then failed to write the journal mirror in the new stateroot.
The restart path runs before the install path makes `/sysroot` writable, and
`/sysroot` is read-only on a composefs host. The journal write now makes it
writable itself.

It is an inference that the #899 runs failed for this reason: they printed the
same assertions, but their logs were not read.

In run 52799582120 on `main`, the resume-before-BootNext cell passed. The ESP
wipe cell passed the journal checks and the reboot, and then failed in the
harness. The check for the recovered boot now accepts both composefs kernel
arguments, as the other checks do. The health check after it has not run yet.

The Tumbleweed re-base failed after finalization, when ostree has made the
deployment root immutable. `OstreeDeploy` now writes its cross-family reports to
the stateroot's `/var/lib/bootc-rebase/`, as the `OstreeInstall` route does. A
unit test covers the location. The later steps of the cell have not run.

On the same path, `/.autorelabel` was also written after finalization, where a
failure only warns. This was found in the code, not in a run log. The marker is
now scheduled before finalization. A unit test covers the order in the helper,
not the call on a real deployment. The fix is unproven and was not run with KVM.

The logs of run 52799582120 were read for six failed cells only. Other cells
that failed in that run are not recorded here.

Run 52740080585 on `main` showed 6197 paths in `/var/home/linuxbrew` with the
label `home_root_t` in the `Fedora Workstation -> Bluefin` cell (#972). The
Fedora source has no Homebrew. The `brew-setup.service` of `ublue-os/brew`
copies it there on the first boot and runs no `restorecon`. It is an inference
from that unit that it wrote these paths. The cell now allows
`/var/home/linuxbrew` only. The cell passed in run 52846261707 on `main`
(dispatch, 2026-12-30). One green run does not promote it, so it stays
`allow_failure`. Other findings of the cell are not allowed.

A cell that is "not classified" can be
a product bug. `allow_failure` only keeps it from gating. The B7 and E4 fixes are
unproven until those cells run green with KVM.

## Upstream drift canary

`.github/workflows/bootc-migrate-upstream-drift-canary.yml` (monorepo root) runs twice a week and on dispatch.
`tests/drift-canary.sh` probes every image in `tests/canary-baseline.tsv`.
It checks the cfs CLI generation. Exit 1 means drift and creates or updates a
canary issue. Exit 2 means that probe infrastructure failed. The next run tries

again without an alert. This catches breakage from #72.

**A change from the pinned legacy builder to the new generation is the important
alert.** It breaks the delegation ladder and blocks the MVP.

To maintain the baseline: when a drift is real and absorbed (code adapted,
docs updated), update `canary-baseline.tsv` in the same PR that absorbs it.

- Network timeouts and pull errors are infrastructure flakes. Rerun via narrow dispatch.
  Assertion failures need a diagnosis before a rerun.
- `gh run rerun` reuses the original merge commit. Merge main into the branch
  to test new fixes.
- Cancelled runs show as failed checks.
- Disk sizing affects guest behavior. A lack of disk space creates false errors.
- Mount errors on new-gen hosts are expected in phases 4 and 5 until PR #76 lands.
- The LVM-on-LUKS cell uses tight disk space (80 GB). Check for disk space
  exhaustion before you diagnose regressions.

- **Retry taxonomy:** Retry a cell after a GHCR connection reset or ENOSPC
  during an image pull. Diagnose assertion failures and phase errors before a retry.
- **`gh run rerun` uses the original merge commit.** If main changed,
  merge main into the PR branch to test the new code.
- **Cancelled runs show `fail`** in `gh pr checks`. A stuck queue can need
  cancellation and a new run.
- **Disk size is part of the test.** ENOSPC inside the guest can cause errors
  later in the run. See the probe asymmetry note in CONTEXT.md.
  The cells explain their disk sizes in bootc-migrate-e2e-tests.yml.
- **Mount errors on new-gen hosts:** Phases 4/5 use podman fallbacks until
  PR #76 lands. Do not treat those expected mount errors as the failure signal.
- **The LVM-on-LUKS cell has the least free space.** Its disk is 80G. It
  contains a BIOS-boot partition, an ESP, separate `/boot`, and a fixed 4G
  `/var` LV before root. Check for ENOSPC first. Then investigate other regressions.

### Incident: `required-checks` did not gate on `e2e-gate`

PR #73 auto-merged on 2026-07-19. Its LVM-on-LUKS cell had an ENOSPC failure.
Branch protection watched `required-checks`. That job listed `[validate,
cargo-deny, coverage, actionlint]` in `needs`, but omitted `e2e-gate`.
The two jobs had been independent since the workflow began.
GitHub accepted the fast checks even when E2E failed.

The fix added `e2e-gate` to `required-checks` in `needs`.
Every gate must feed into `required-checks`; branch protection cannot see a
new job that this list omits.
The merge needed no revert: the other three cells verified the fix, including
btrfs. The failed cell had the ENOSPC flake from the previous section.

## Local reproduction

- `just check` runs the checks from CI's validate job, including
  `test-all-features`.
- `just e2e`, `e2e-lts`, `e2e-luks`, and `e2e-lvm` run full cells locally.
  Use `e2e-status`, `e2e-ssh`, `e2e-tail`, `e2e-scan`, or `e2e-reboot-test`
  to inspect one phase.
- `just drift-canary` runs the upstream probe without CI.
- For cross-generation store experiments, see docs/cfs-cli-generations.md.
  These need a loopback filesystem made with `mkfs.ext4 -O verity`.
  Root filesystems often lack verity.

## Future automation

1. Add a weekly integration test for the store: write with the legacy CLI,
   then run new-gen fsck. This needs about 2 GB and no VM.
2. Watch `cargo update --dry-run` nightly for new composefs-rs 0.x releases.
   NativeStore pins 0.7.
3. After the stacked fleet lands, enable the merge queue on GitHub.
   Use `required-checks` as the single required context; it accepts optional jobs that did not run.

## E2E input regressions

Run `just test-harness` for the cloud-init package list, package-manager fixture,
and executable setup for bootloader trials. `just check` also runs these tests without
a VM. The tests execute the shell snippets that produce the inputs; they do not
prove that the scenario boots.

[Run 39227338849](https://github.com/tuna-os/bootc-migrate/actions/runs/39227338849)
failed before migration in three harness paths:

- Fedora package install appended a bare marker to `dnf.conf`; `dnf` rejected
  line 4 with `Missing '='`. Use a comment marker and retain the sidecar check.
- Ubuntu cloud-init requested `NetworkManager`, the Fedora package name.
  Ubuntu needs `network-manager`.
- The bootloader trial wrote to `/usr/local/bin`, which was read-only. The remote
  shell continued after failed `install` commands. Keep binaries in a unique root-owned `0700` directory under `/var/tmp`.
  Reject symlinks and wrong ownership, check executable bits, and stop if setup fails.
  Stage, promote, and undo use that same directory across the trial reboot.

The remaining failures in that run (read-only stateroot `/var`, failed service
health, and SSH readiness) need separate diagnosis. These input fixes do not
waive those checks or establish that the full migration passes.

## U-Boot file-backed EFI variables

On U-Boot firmware (Aurora on Apple Silicon), `efivarfs` is mounted read-only
and `efibootmgr` writes fail with `EROFS`. U-Boot keeps its variables in
`ubootefi.var` on the ESP. Package rollback (`package_rollback::run_undo`) now
restores the saved `BootOrder` by editing that file when `efivarfs` is read-only
and the file exists on the ESP (`/boot`, `/boot/efi` or `/efi`); it writes a
temporary file and renames it, and keeps `ubootefi.var.bak`. Everywhere else it
still runs `efibootmgr --bootorder`. The ESP snapshot includes `ubootefi.var`,
and a restore replaces the new one with a synced temporary file and a rename.

The OSTree-install route (`ostree_install.rs`) uses the file too. When
`efivarfs` is read-only and the ESP holds `ubootefi.var`, these helpers edit it
instead of running `efibootmgr --create` or `--bootorder`:

- `ensure_systemd_boot_entry` creates or repoints the "Linux Boot Manager"
  entry (`systemd-bootaa64.efi` on aarch64, `systemd-bootx64.efi` elsewhere).
- `put_grub_first` creates the entry named after the target and puts it first in
  `BootOrder`, or puts the first shim/GRUB entry first. The old entries stay.
- `set_boot_order_checked` writes `BootOrder`.

`read_nvram` (and so `observe_transaction`, `clear_boot_next` and the checks
after each write) reads the same file. The running kernel does not see an edit
of `ubootefi.var` until the next boot, and the file is what the next boot
uses. The install flow also looks for systemd-boot under the name of the
architecture, so an Apple Silicon ESP (`systemd-bootaa64.efi`) passes the check
before `ensure_systemd_boot_entry`. The transaction check
`esp_files_restored` compares `ubootefi.var` on the ESP by "parses with a valid
CRC", not by hash, because the route edits it in place after the restore. The
snapshot copy must still match its journaled hash.

A new entry copies the device-path nodes in front of the file path from an
existing `Boot####` on the ESP partition. The partition is told by its
hard-drive node, and its GUID is asked of the directory that holds
`ubootefi.var` (the ESP, also when the file is in `<boot>/efi` or `/efi`). With
no such entry the helper fails and does not invent a hard-drive node. An entry
of the same name on the same partition is reused, also when it has no
file-path node. The loader must exist on the ESP. The file is written through a
sibling temporary file, synced and renamed, `ubootefi.var.bak` keeps the first
version, and the result is read back. The other variables keep their bytes.
Without the file, or with a writable `efivarfs`, these helpers run
`efibootmgr` as before. `efibootmgr` writes are not available on U-Boot with a
read-only `efivarfs`.

Open and unproven:

- `migration/bootloader/live.rs`, `migration/rollback.rs`, `migration/boot.rs`
  and `boot_cleanup/live.rs` still call `efibootmgr`.
- `arm_transaction` in the OSTree-install route still arms the one-boot entry
  with `efibootmgr --bootnext`, which cannot write on a read-only `efivarfs`.
  The install then rolls back.
- No run on real Apple Silicon hardware or a U-Boot VM has shown a boot entry
  selected after reboot or a rollback restoring the file (#1296).
