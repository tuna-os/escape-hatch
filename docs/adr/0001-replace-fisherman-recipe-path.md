# ADR 0001: replace fisherman's recipe path with `bootc install to-filesystem`

- Status: accepted, not implemented (2026-12-30)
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

The `windows/fisherman` submodule was not read for this record. Behaviour comes
from this repository's scripts, comments and tests. **Unproven** means that
they do not confirm it. The Windows submodule and the Mac pin name different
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
| Target size check | `validate` refuses a bad recipe, and a target under 50 GiB, before the pull. | Graduate refuses before it downloads or writes anything. |
| LUKS and TPM | Deployer: LUKS format, TPM2 token enrolment, mapper closed on return, unlock karg in every BLS entry. | Types `none`, `luks-passphrase`, `tpm2-luks`, `tpm2-luks-passphrase`. The passphrase stays out of argv and logs. `bls_luks_args_check` only verifies the karg. |
| LUKS on the Mac | None. | Keep `reject_unsupported_encryption` until the new path has a proven LUKS install. |
| Composefs and fs-verity | `composeFsBackend` selects bootc's composefs path. ext4 gets `-O verity` (seen at the Mac pin). | The deployer picks ext4 for a sealed image. Graduate passes no backend flag, so its result for a composefs system is unproven. |
| Bootloader and EFI entry | Installs grub or systemd-boot. Graduate gets a UEFI entry for the new disk. | Graduate finds the entry by the ESP PARTUUID and sets BootNext. On the Mac, the vendor firmware and m1n1 on the ESP survive. On Intel, the hook that hides other ESPs runs before the install. NVRAM writes by the deployer's install are unproven. |
| Kernel cmdline | The deployer's header says that fisherman injects kargs. Which ones, apart from LUKS, is unproven. | Root mount spec and `rw`. |
| User | `useradd` in the deployment (also composefs `state/deploy`), `--comment` from `fullname`, a `$` hash goes to `chpasswd -e`. A `useradd` error stops the install. | `wheel` only for the deployer and graduate. Home directory creation and its labels. |
| Hostname | Written to the target. | |
| Time zone, locale, keyboard | `/etc/localtime`, `/etc/locale.conf`, `/etc/vconsole.conf` and the X11 keyboard file. The console keymap follows the first layout. | The value rules in `fisherman_settings_members`: drop a bad value, do not stop the install. |
| Network profiles | Graduate: `copyNetworkProfiles` copies the NetworkManager profiles. | The Mac connects Wi-Fi only in the bootstrap and asks for no copy. |
| Flatpaks | Graduate: a non-empty list copies the whole system installation, runtimes included. | Graduate reports missing apps. The deployer installs apps itself (`install_selected_flatpaks`). |
| Target image reference | `targetImgref` is the update source. fisherman removes a `containers-storage:` prefix (`macos-selftest.yml`). | An `oci:` path, an injected `localhost/` tag or a digest pin never becomes the update source. |
| SELinux labels | A tmpfiles `Z` line restores labels in the graduated home on first boot (conditions unproven). | Graduate's `setfiles` pass. The Intel bootstrap's `relabel_installed_files`. Labels on Apple silicon are unproven. |
| Scratch storage | Heavy I/O under `/var/fisherman-tmp`. It finds a scratch directory when the root is tmpfs (Intel bootstrap). | Deployer: a sized ext4 loop on NTFS, bind-mounted over `/var/lib/containers` and `/var/tmp`. Graduate: its own scratch, mounted in PID 1's namespace. Apple silicon scratch needs are unproven. |
| Cleanup | Unmounts the target and closes the mapper. It can leave `/mnt/fisherman-target` mounted (run 32556250889). | No mount on the NTFS volume at reboot. Secret files are mode 0600 and removed on every exit, also a recipe-like file that replaces the recipe. |

## Migration order

One PR for each call site:

1. **Mac** (Apple silicon and Intel share the agent). It has the fewest duties:
   existing partitions, no LUKS, no locale settings, no network or Flatpak
   copy. It has a real install test with canaries on the neighbour partitions.
2. **Deployer.** It adds partitioning, LUKS, TPM and the probed backends. It
   keeps the fisherman binary, because it copies it into the installed system
   for graduate.
3. **Graduate.** It adds whole-disk install and the carried settings. This PR
   can then remove fisherman from the deployer image and the installed system.
   It needs its own refusal before the pull in place of `fisherman validate`.

`windows/fisherman` and `macos/bootstrap-image/fisherman.rev` stay unchanged
until the new path has a passed run. Both bootstraps and the Windows build use
them until then.

## Proof for each move

A move counts only with a run id. No run of a new path exists yet.

| Move | Run | Does not prove |
|---|---|---|
| Mac | `macos-selftest.yml`, job `install-selftest` (Apple silicon branch), and `macos-bootstrap-x86_64.yml`, job `build-and-boot` (Intel branch) | The default target is a stand-in image; a dispatch with `install_target_image=ghcr.io/tuna-os/bonito:gnome-asahi` uses the real one. Apple hardware is not run. |
| Deployer | `windows-e2e-matrix.yml`, the composefs, ostree, btrfs, offline and BitLocker cells | No cell installs Linux with LUKS. `run-e2e.sh --luks-passphrase` needs a run by hand. TPM2 has no run named here. |
| Graduate | `windows-e2e-nightly.yml` dispatched with `phase3=true`, for an ostree and a composefs image | The hosted matrix skips its `phase3=on` cells. A spare physical disk is not run. |

The tests that call fisherman change in the same PR as their call site. These
include `test-agent-disk.sh`, `test-agent-install.sh` and the `validate-recipe`
job in `windows-ci.yml`.

## Open

ADR 0018 in tuna-os/tunaOS still has to name both apps in its retirement
conditions. It waits for Windows and does not mention the Mac. #952 stays open
for that edit and for the migrations.
