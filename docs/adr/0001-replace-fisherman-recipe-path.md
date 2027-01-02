# ADR 0001: replace fisherman's recipe path with `bootc install to-filesystem`

- Status: accepted, partly implemented (2026-12-31)
- Issue: [#952](https://github.com/tuna-os/escape-hatch/issues/952), part of #937
- Ruled on the maintainer's behalf in the discussion of #952

## Context

Windows and the Mac bootstrap install through fisherman recipe files.
[ADR 0018 in tuna-os/tunaOS](https://github.com/tuna-os/tunaOS/blob/main/docs/adr/0018-image-installer-suite-and-fisherman-retirement.md)
retires that path. The candidates to replace it are the `fishermand` daemon and
a direct call of `bootc install`.

`fishermand` does not fit today. Source: `docs/FISHERMAND.md` on the `dev`
branch of tuna-os/fisherman, read on 2026-12-30.

- Its real executor installs from a GPT installer medium. systemd-repart copies
  the medium's partitions onto a whole, unmounted target disk.
- It refuses an unencrypted install (`unsupported_config`).
- It documents no install into existing partitions.

Windows installs into a loop-attached `root.disk` from a registry or bundle
image. The Mac installs into existing partitions and keeps the existing ESP
unformatted. Its agent also refuses every encrypted install, because
fisherman's manual partition path applies no LUKS.

## Decision

Both apps call `bootc install to-filesystem` themselves. They do not use
`fishermand`.

The cost: the work that fisherman does around bootc moves into this repository,
and each app must test it. The tables below are the checklist for that work.

## Inventory

Behaviour comes from this repository's scripts, comments and tests.
**Unproven** means that they do not confirm it. The source of the
`windows/fisherman` submodule (revision `0c29dce1`) was read only for the target
size minimum and for TPM2. The Windows submodule and the Mac pin name different
revisions, so a behaviour seen on one side is unproven on the other.

### Call sites

| Name | Code |
|---|---|
| Deployer | `windows/payload/deployer/deploy.sh`: writes `/tmp/recipe.json`, runs `fisherman` |
| Graduate | `windows/payload/migration/wootc-go-native`: `graduate_to_disk_execute` runs `fisherman validate`, then `native_install_staged` pulls and runs `fisherman` |
| Mac | `macos/components/bootsahi-agent/`: `bootsahi-agent-recipe.sh` writes the recipe, `bootsahi-agent.sh` runs `fisherman` |

### Recipe fields

A dash means that the call site does not pass the field. What fisherman does
for an absent field is unproven.

| Field | Deployer | Graduate | Mac |
|---|---|---|---|
| `disk` | loop device of `root.disk` | whole spare disk | - |
| `customMounts` | - | - | ESP at `/boot/efi` (`unformatted`), root at `/` |
| `filesystem` | xfs, ext4 or btrfs | the recorded `SOURCE_FILESYSTEM`, else xfs | per mount, from the config |
| `composeFsBackend` | from the image probe | - | Apple silicon true, Intel false |
| `bootloader` | grub2 or systemd | - | Apple silicon `systemd`, Intel `grub2` |
| `genericImage` | true for ostree without bootupd | - | - |
| `unifiedStorage`, `selinuxDisabled` | false, false | - | - |
| `encryption` | type and passphrase | - (**the native disk is not encrypted**) | from the config; only `none` gets this far |
| `image` | registry ref, injected local image, or `oci:` bundle | source image ref | digest that cosign verified |
| `targetImgref` | only with the `oci:` source | - | the tag, for updates |
| `imageType`, `distroID` | - | - | `bootc`, `bootsahi` (effect unproven) |
| `hostname` | cmdline or vault | this system's, else `wootc` | config |
| `user` | name, hash, `wheel`, `fullname` | the same, from this system | the config object, passed through |
| `timezone`, `locale`, `keyboard` | from Windows | from this system | - |
| `copyNetworkProfiles` | - | true | - |
| `flatpaks` | `[]` | this system's apps | `[]` |

The deployer also expands `BUNDLE_JSON`, which is always empty.

### Work around `bootc install`

| Work | What the call sites rely on fisherman for | New code must also keep |
|---|---|---|
| How bootc runs | `podman run` inside the target image. Direct mode failed on bluefin:lts (runs 20260723T0106 and T0155). | A local image is not pulled again. Composefs exports a containers-storage image to a new OCI layout, which can change the digest (run 51625765678). |
| Partitions and format | Deployer: ESP and root (composefs), or ESP, `/boot` and root (ostree). Graduate: wipes and partitions the whole disk. Mac: formats root only, never the ESP. | Deployer verification expects p1 = ESP, p2 = `/boot` or root, last = root. Graduate takes the largest partition as root. |
| Target size check | `validate` refuses a bad recipe before the pull. It also refuses a whole `disk` under 50 GiB. A loop device is exempt, so the minimum does not apply to the deployer's `root.disk`. The Mac passes no `disk`, so it gets no such check. | Graduate keeps the 50 GiB minimum and refuses before it downloads or writes anything. The deployer must not apply it: the hosted E2E installs onto a `root.disk` of 25 or 35 GiB. |
| LUKS and TPM | Deployer: LUKS format, mapper closed on return, unlock karg in every BLS entry. TPM2 is not enrolled during the install: fisherman stages the enrolment for first boot (see [TPM2](#tpm2)). | The app accepts only `none` and `luks-passphrase`. The passphrase stays out of argv and logs. `bls_luks_args_check` only verifies the karg. |
| LUKS on the Mac | None. | Keep `reject_unsupported_encryption` until the new path has a proven LUKS install. |
| Composefs and fs-verity | `composeFsBackend` selects bootc's composefs path. ext4 gets `-O verity` (seen at the Mac pin). | By default the deployer picks ext4 for a sealed image; `wootc.filesystem=btrfs` overrides it. Graduate passes no backend flag, so its result for a composefs system is unproven. |
| Bootloader and EFI entry | Installs grub or systemd-boot. Graduate gets a UEFI entry for the new disk. | Graduate finds the entry by the ESP PARTUUID and sets BootNext. On the Mac, the vendor firmware and m1n1 on the ESP survive. On Intel, the hook that hides other ESPs runs before the install. NVRAM writes by the deployer's install are unproven. |
| Kernel cmdline | The deployer's header says that fisherman injects kargs. Which ones, apart from LUKS, is unproven. | Root mount spec and `rw`. |
| User | `useradd` in the deployment (also composefs `state/deploy`), `--comment` from `fullname`, a `$` hash goes to `chpasswd -e`. A `useradd` error stops the install. | `wheel` only for the deployer and graduate. Home directory creation and its labels. |
| Hostname | Written to the target. | |
| Time zone, locale, keyboard | `/etc/localtime`, `/etc/locale.conf`, `/etc/vconsole.conf` and the X11 keyboard file. The console keymap follows the first layout. | The value rules in `fisherman_settings_members`: drop a bad value, do not stop the install. |
| Network profiles | Graduate: `copyNetworkProfiles` copies the NetworkManager profiles. | Mac: the recipe asks for no copy, but fisherman at the Mac pin copies the bootstrap's `.nmconnection` files on every install (`CopyWiFiConnections`). Without them a Mac with no Ethernet starts offline. |
| Flatpaks | Graduate: a non-empty list copies the whole system installation, runtimes included. | Graduate reports missing apps. The deployer installs apps itself (`install_selected_flatpaks`). |
| Target image reference | `targetImgref` is the update source. fisherman removes a `containers-storage:` prefix (`macos-selftest.yml`). | An `oci:` path, an injected `localhost/` tag or a digest pin never becomes the update source. |
| SELinux labels | A tmpfiles `Z` line restores labels in the graduated home on first boot (conditions unproven). | Graduate's `setfiles` pass. The Intel bootstrap's `relabel_installed_files`. Labels on Apple silicon are unproven. |
| Scratch storage | Heavy I/O under `/var/fisherman-tmp`. It finds a scratch directory when the root is tmpfs (Intel bootstrap). | Deployer: a sized ext4 loop on NTFS, bind-mounted over `/var/lib/containers` and `/var/tmp`. Graduate: its own scratch, mounted in PID 1's namespace. Apple silicon scratch needs are unproven. |
| Cleanup | Unmounts the target and closes the mapper. It can leave `/mnt/fisherman-target` mounted (run 32556250889). | No mount on the NTFS volume at reboot. Each file with a secret, such as one that replaces the recipe, must be mode 0600 and removed on every exit. For the recipe, only the Mac does both today. Graduate sets the mode but leaves the recipe when a step fails. The deployer sets no mode and does not remove `/tmp/recipe.json`. |

### TPM2

The deployer accepts `tpm2-luks` and `tpm2-luks-passphrase` from the kernel
command line, but TPM2 installs do not work today:

- For `tpm2-luks`, fisherman generates a recovery key and emits it. The deployer
  does not capture it.
- The deployer's verification then opens the root with `tpm2-device=auto`,
  before first boot has enrolled the TPM. The install aborts there.
  (`deploy.sh` has a comment about "the token enrolled by fisherman". It is out
  of date.)
- The app therefore refuses `tpm2-luks` (`windows/app/install_policy.go`, #551,
  #33). It also refuses `tpm2-luks-passphrase`, as an unsupported mode. A failed
  verification for this type follows from the code, but no run shows it.

The new path keeps both refusals until a TPM2 install is proven.

## Migration order

One PR for each call site:

1. **Mac** (Apple silicon and Intel share the agent). It has the fewest duties:
   existing partitions, no LUKS, no locale settings, no network or Flatpak
   copy. It has a real install test with canaries on the neighbour partitions.
2. **Deployer.** It adds partitioning, LUKS and the probed backends. It
   keeps the fisherman binary, because it copies it into the installed system
   for graduate.
3. **Graduate.** It adds whole-disk install and the carried settings. This PR
   can then remove fisherman from the deployer image and the installed system.
   It needs its own refusal before the pull in place of `fisherman validate`.

Both Mac paths are implemented behind `BOOTSAHI_INSTALL_BACKEND=bootc`, off by
default, so both Macs still use fisherman. An Intel bootstrap takes the switch
from the `bootsahi.backend=` kernel argument, which the shipped `grub.cfg` does
not set.

- Apple silicon (composefs): run 52881728922 passed it on the stand-in image,
  not on `bonito:gnome-asahi` and not on Apple hardware.
- Intel (ostree): run 52895085723 (push to main, commit ea42ab9e) passed the
  install and boot with ext4 and `yellowfin:gnome` in QEMU, not on Apple
  hardware. The bootstrap runs from RAM, so the path formats the root before the pull and
  keeps the image store and scratch files on it. A network failure thus leaves
  a formatted root. It takes only a registry image.

The path does not support xfs and refuses it before any disk change. It takes an
ext4 root on both Macs, and a btrfs root on Apple silicon only. A btrfs root
follows fisherman's `customMounts` at the Mac pin: `mkfs.btrfs -f` and a plain
mount, with no subvolumes, mount options or extra root kernel arguments.

- Apple silicon (composefs): run 52907753695 passed btrfs on the stand-in image,
  not on Apple hardware.
- Intel (ostree): in the same run the btrfs install of `yellowfin:gnome` ended,
  but GRUB then reported "no such device" for the root and the system did not
  start. The path refuses btrfs there. The cause is not known. A hypothesis, not
  confirmed from the image: the image's GRUB cannot read btrfs. The Mac app's
  default is btrfs, so `bootc` cannot yet be the default on an Intel Mac.
- Intel, fisherman path (the default): it also puts `/boot` on a btrfs root for
  the same config. This is unmeasured, and run 52933670288 does not show it. To
  measure it, dispatch `macos-bootstrap-x86_64.yml` with `filesystem=btrfs`.
  The input changes the fisherman install only, and the job log shows the GRUB
  files of the result.

fisherman at the Mac pin (`205e07d`) runs some steps whatever the recipe says.
The bootc path keeps the pull retries (three tries) and the Wi-Fi profile copy.
It leaves these out on purpose:

| Left out | Effect on the installed system |
|---|---|
| Plymouth kernel args (`rhgb quiet`) | The image's own kernel args decide whether there is a boot splash. |
| Bluetooth pairing copy | A device paired in the bootstrap must be paired again. |
| WirePlumber audio rules | Audio devices keep the image's names, and none is hidden. |
| Flatpak copy | For an empty list, fisherman still copies the bootstrap's system Flatpaks, if it has any. Whether it has any is unproven. |
| Wallpaper thumbnails | None are made in advance. |
| OEM setup (menu icon, vendor packages) | No menu icon for the architecture. The vendor packages are for ASUS and Framework only. |
| Print services (`cups-browsed`, `avahi-daemon`, `ipp-usb`) | The image's own defaults apply. |
| Cache warming | No cache is made during the install. |
| Scratch on the target disk when `/var` is tmpfs or overlay | The Intel bootc path always uses the target disk. The Apple silicon one always uses `/var`. |
| Image store redirect and OCI export on a tmpfs root (Intel) | The Intel bootc path binds a directory on the target over `/var/lib/containers` instead, and passes no `--source-imgref`. |

The deployer path is behind the kernel argument `wootc.backend=bootc`
(`windows/payload/deployer/deploy-bootc.sh`). Nothing in the product sets it, so
the default is still fisherman. Four PR smoke cells of `windows-e2e-matrix.yml`
set it and fail if the path does not run. The unit tests stub every disk,
container and account tool.

The path takes two cases: an ostree image with grub2 on an xfs, ext4 or btrfs
root, and a composefs image with systemd-boot on an ext4 or btrfs root. The
ostree case also takes a disk passphrase (`luks-passphrase`): ESP and `/boot`
stay unencrypted, the root is LUKS2, and bootc gets `rd.luks.name=<UUID>=root`.
A sealed image needs ext4 or btrfs. Composefs from an offline bundle is refused,
because the path does not handle the `oci:` bundle source. TPM2, LUKS with
composefs and every other case are refused before the target disk is written.

- Passed: run 52993141789, cell `el10-gnome-win11pro-bootc-backend`
  (`yellowfin:gnome`, ostree, grub2, no LUKS). It ran on a PR head (aa6dd559),
  not on main. It passed no `wootc.filesystem`, so the root had the deployer's
  default. That default is xfs for this image as run 47547302394 saw it, which
  is an inference. An ext4 root is not proven.
- Passed: run 53021473291, cell `fedora-gnome-win11pro-btrfs-bootc-backend`
  (`bonito:gnome`, ostree, grub2, a btrfs root, no LUKS). It ran on a PR head
  (f3997238), not on main. `/boot` stays ext4, so GRUB does not read btrfs. The
  path makes no subvolumes. The `windows/fisherman` source was not read for
  this: `deploy.sh` reads the deployment at the top of the root filesystem and
  adds no `rootflags`.
- Passed: run 53048587827, cell `bluefin-dakota-win11pro-bootc-backend`
  (`dakota:stable`, composefs, systemd-boot, no LUKS). It ran on a PR head
  (5fb076b8), not on main. It does not count as evidence for the default path.
  These parts are inferred, not read from the `windows/fisherman` source: the
  ESP (2 GiB, mounted at `/boot/efi`) and the root with the x86-64 root type as
  p1 and p2 (from `deploy.sh`), the export to an OCI layout and
  `--source-imgref` (from `bootsahi-agent-bootc.sh`, run 52881728922), and
  `useradd --root` with the initramfs tools. The image's `/usr` is asked of
  `podman run` for the time zone and the console keymap.
- Passed: run 53106557689, cell `el10-gnome-win11pro-luks-bootc-backend`
  (`yellowfin:gnome`, ostree, grub2, a disk passphrase). It ran on the head of
  PR #1190 (636a2cce), not on main. It passes the passphrase on the deployer's
  command line, as only a test does. It does not count as evidence for the
  default path.

Still missing:

- TPM2, and LUKS with composefs.
- Composefs from an offline bundle.
- Graduate with composefs, and a passed run of Graduate (see below).

The path leaves out the other steps that fisherman runs, such as the Wi-Fi
profile copy and the Plymouth kernel args. It adds no SELinux relabel for the
files that it writes, apart from the home directory. The effect of both on the
installed system is unproven.

`windows/fisherman` and `macos/bootstrap-image/fisherman.rev` stay unchanged,
and the deployer still copies fisherman into the installed system. Both
bootstraps and the Windows build use them until the new paths are proven.

The Graduate path is behind `WOOTC_GN_BACKEND=bootc` in `wootc-go-native`. The
default is `fisherman`. The phase3 E2E can now turn the switch on (see below),
but the path is **UNPROVEN**: only unit tests with stubbed disk and container
tools have run it. It writes no
recipe. It takes an ostree image with grub2 from bootupd, on xfs, ext4 or
btrfs, and uses the disk and container steps of `deploy-bootc.sh`, which
`deploy.sh` installs next to `wootc-go-native`.

- Before the pull it refuses composefs, a system that is not an ostree boot,
  another bootloader, an image without bootupd's grub, a sealed image on xfs, a
  `localhost/`, `containers-storage:`, `oci:` or digest reference, an account
  without a readable password hash, a missing tool, and a target that is not a
  whole disk, is the Windows disk, is under 50 GiB or is in use. It asks the
  pulled image for its backend again before it writes the disk.
- It never passes `--generic-image`, which makes bootc skip the firmware
  changes. An image without bootupd is refused for this reason.
- The install container gets `efivars`, so bootupd can create the UEFI entry.
  Whether it does is unproven. If no entry names the new ESP, the path creates
  one with `efibootmgr -C`, outside BootOrder.

It leaves these out:

- Composefs, and images without bootupd.
- The other steps that fisherman runs (see the table above for the Mac). Which
  of them fisherman runs for Graduate is unproven.
- Extra kernel arguments, and disk encryption (as with fisherman).
- A check that the installed system starts. Labels, the account, the carried
  settings, the network profiles and the Flatpaks are unproven on a real system.

The switch for the test now exists: a second request line `backend=bootc` that
the phase3 dispatcher turns into `WOOTC_GN_BACKEND=bootc` for the migrate call,
`WOOTC_E2E_GN_BACKEND=bootc` in `run-e2e.sh`, and the `graduate_backend` input
of `windows-e2e-nightly.yml`. Nothing sets it by default. Before Graduate can be
the default: a passed `phase3` run with the switch on, on an ostree image, and
composefs, which the path still refuses.

### Run 53269790558: the first Graduate run with the bootc backend (failed)

`windows-e2e-nightly.yml` run 53269790558 on main (`b0dd4ba3`), read from its
`run-e2e-console.log`, `failure-ledger.txt` and first-boot check files. The log
says `Phase 3: Graduate backend: bootc` and `image=ghcr.io/tuna-os/yellowfin:gnome`
(ostree). The Graduate path stays **UNPROVEN**: this run failed.

- Reported by the log, **unproven**: no picture of this run was opened, so no
  claim below counts as proven. The log says that the deployer pulled the image,
  Phase 2 reached its real root, Graduate wrote `/dev/sdb` and applied the
  SELinux labels, set BootNext (`Boot0006`), and the native system booted from
  the graduated install (`[PASS] Phase 3 native system booted from the graduated
  install (non-loopback)`). D-Bus, logind, `graphical.target`, gdm and the
  sysusers check passed there, per the log.
- Failed, two checks, each reported by the run:
  1. **Phase 2 units.** `FAIL: unit failed: tunaos-branding-contract.service`.
     `mcelog.service` also failed, but it is on the known-failure list. The
     unit's journal: `verify-branding --runtime` exited 1,
     `TUNAOS_BRANDING_FAIL variant=yellowfin desktop=gnome failed=boot.efi`, and
     `FAIL: [boot.efi] firmware boot entries: Boot0005 'wootc Deployer' loads
     \EFI\fedora\shimx64.efi but is not labelled NAME 'Yellowfin'`. Every other
     branding check passed. This happened before Graduate, so Graduate did not
     cause it.
  2. **Phase 3 health gate** (`[FAIL] Phase 3 native system failed the generic
     post-boot health gate`), with two `FAIL:` lines. The first is the same
     `unit failed: tunaos-branding-contract.service` with the same `boot.efi`
     message, again about `Boot0005 'wootc Deployer'` (the native boot
     kept it). The second is `1 path(s) under /etc or /var/home have incorrect
     SELinux labels`: `Would relabel /etc/foomatic/hashes.d/hashes.new from
     system_u:object_r:etc_runtime_t:s0 to system_u:object_r:etc_t:s0`.
- Cause of the label failure, the image's own file: tunaOS
  recorded the same path and the same two labels on a clean `albacore:gnome`
  boot with no migration
  ([tuna-os/tunaOS#6062](https://github.com/tuna-os/tunaOS/issues/6062)).
  The log reports that no other path was mislabeled after Graduate's
  `setfiles` pass; this is unproven, and so is the reading that the image
  creates the file at run time. When the file was
  written in this run is **unproven**. `KNOWN_FAILED_UNITS` lists units only, so
  no entry is possible. This is an open finding.
- Cause of the `boot.efi` failure: the entry name `wootc Deployer` comes from
  `bcdedit /copy {bootmgr} /d "wootc Deployer"` in
  `windows/tests/e2e/setup-wootc.ps1`. The product (`windows/app/boot_txn.go`)
  uses the name `wootc`. The branding check wants every firmware entry that loads
  shim to carry the variant's name. The log shows `Boot0005` still present after
  the native boot; why Graduate leaves it there is **unproven**. Whether wootc should rename or
  remove the entry, or tunaOS should exempt wootc's entry, is **unproven** and
  needs a maintainer's decision. tuna-os/tunaOS#6062 is cited above for the label
  failure; it was not checked against this `boot.efi` failure, and no public
  issue is known for the `wootc Deployer` entry, so no known-failure entry was
  added. This is an open finding.
- Not run: a second run to see whether the unit passes without the entry, and
  Phase 3 steps after the health gate (the run ended with `native-health` and
  `native-user-data` missing). The first-boot check file reports network and
  sound as `unknown`, files and the Windows entry as `ok`, and updates as
  `pending`; they are not failures of the gate.

## Proof for each move

A move counts only with a run id. The passed runs of a new path, both with ext4,
are 52881728922 (Apple silicon, stand-in image) and 52895085723 (Intel, QEMU).

| Move | Run | Does not prove |
|---|---|---|
| Mac | `macos-selftest.yml`, job `install-selftest` (Apple silicon branch), and `macos-bootstrap-x86_64.yml`, job `build-and-boot`, the bootc backend step (Intel branch) | The default target is a stand-in image; a dispatch with `install_target_image=ghcr.io/tuna-os/bonito:gnome-asahi` uses the real one. The Apple silicon `bootc` step installs btrfs, so CI does not repeat that ext4 install. The Intel one installs ext4. Apple hardware is not run. |
| Deployer | All three: (1) `windows-e2e-matrix.yml`, the composefs, ostree, btrfs, offline and BitLocker cells. (2) LUKS: `windows-e2e-nightly.yml` dispatched with `gui_install=true` and `luks_passphrase=true`. (3) The `oci:` source: the same workflow with `gui_install=true`, `engine_install=true` and `image=ghcr.io/hanthor/bst-template-test:latest` ([custom images](../../windows/docs/custom-images.md)). | No matrix cell installs Linux with LUKS, and no offline cell uses a composefs image. The LUKS dispatch uses an ostree image by default, so LUKS with composefs needs its own `image` input. Run (3) counts only when the deployer log shows an `oci:` source and the first Linux start passes the image digest check; the current path has not proven this yet. TPM2 stays refused. |
| Graduate | `windows-e2e-nightly.yml` dispatched with `phase3=true` and `graduate_backend=bootc` on an ostree image (for example `ghcr.io/tuna-os/yellowfin:gnome`). The path stays UNPROVEN until that run passes. Composefs stays refused. | The hosted matrix skips its `phase3=on` cells. A spare physical disk is not run. |

The tests that call fisherman change in the same PR as their call site. These
include `test-agent-disk.sh`, `test-agent-install.sh`, the `validate-recipe` job
in `windows-ci.yml`, and the bats tests of the recipe, such as
`fisherman-recipe-contract.bats`, `deployer-recipe-source.bats` and
`go-native.bats`.

## Open

ADR 0018 in tuna-os/tunaOS names both apps in its retirement conditions
(tuna-os/tunaOS#6642). #952 stays open for the migrations.
