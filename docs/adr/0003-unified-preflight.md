# ADR 0003: one preflight result for every app

- Status: proposed (2026-12-31). The contract exists. The Linux, Windows and macOS
  apps write the full result before a move (`preflight.json`, report only: nothing
  uses its verdict, unproven on a VM or hardware). No app reads it. The Linux, Windows and macOS apps ask
  for a backup or a waiver (macOS only in a build with an installer backend).
- Issue: [#1128](https://github.com/tuna-os/escape-hatch/issues/1128)
- Schema: [`preflight.v1.schema.json`](../../catalog/schema/preflight.v1.schema.json),
  with examples in `catalog/tests/fixtures/preflight/`

## Context

Each app and engine has some checks of its own. They do not share a result, no
app records a backup confirmation, and some failures show late
([#715](https://github.com/tuna-os/escape-hatch/issues/715)).

## Decision

Before the first change, an app makes one JSON result:

- `checks`: an `id`, a `status` (`pass`, `warn`, `block`, `unknown`), a
  `reason` and a safe `alternative`. A `warn` needs a reason. A `block` and an
  `unknown` need a reason and an alternative. An alternative must work on this
  computer: for example, no USB system starts on a Mac with Apple silicon. The
  schema cannot check this.
- `backup`: `confirmed` (what, where, how the person verified it), `waived`
  (with the consequence) or `not-answered`.
- `summary`: what will change, what is kept, how to go back, what a power loss
  does.
- `verdict`: `ready` or `blocked`.

A refusal about the target image uses the id of what failed:

- no trusted signer signed it: `system-state`;
- the registry or the image catalog cannot be read: `network`;
- it has no build for this computer: `architecture`.

The schema refuses `ready` unless all of these are true:

- The result has `esp-space`, `disk-space`, `encryption`, `secure-boot`,
  `architecture`, `ram`, `network`, `wifi` and `gpu`. A missing check is not a
  pass. A check that does not apply to a computer is a `pass`.
- No check is `block`.
- No check is `unknown`, except `wifi` and `gpu` that the person acknowledged.
- The backup is `confirmed` or `waived`.

`firmware`, `power` and `system-state` are optional ids. When present, the same
rules apply to their status.

The data about known Wi-Fi and GPU problems comes from
[tuna-os/bootables#148](https://github.com/tuna-os/bootables/issues/148). Until
it is published, those checks are `unknown`, not `pass`. They can be
acknowledged, because a hard block would stop every install.

A change that an older reader cannot accept needs a new `schemaVersion`.

## Checks today

Read from the source at `1c664177`. These tables are no proof that a check works
on hardware. "Missing" means that we found no such check. They cover a change
to this computer's own disk or startup. Writing a USB stick and the Windows
trial VM are not in them.

### Windows and macOS

A release of the macOS app installs on no Mac today, because it has no
installer backend (`missingBackend`). A build with a backend installs only on a
listed Mac with Apple silicon (`HardwareGate`). "(dev)" marks what only such a
build reaches. The `MacMove` checks and notes belong to the move flow. That
flow starts only in the E2E Drive mode (`MoveLaunch`), so a user does not see
them today. No app screen calls `SpacePlanner`.

On Windows, a new-volume install shrinks C: early (`makeNewVolume`). Before
that it checks BitLocker, an earlier attempt, room and the recovery key. The
engine's `checkSystem` (administrator rights, the signed-in account, UEFI), the image download, its
signature check and the hardware and ESP checks come after the shrink.

| Id | Windows (`windows/app`) | macOS (`macos/`) |
|---|---|---|
| `esp-space` | `checkPhase2ESPSpace` refuses composefs images that do not fit (#715), and an ESP that it cannot read. It needs a preloaded image. ostree images are not checked before the first change; `setupSignedChain` checks the deployer files later. When the need cannot be determined (the initramfs size is missing, or image layers were skipped), `checkPhase2ESPSpace` only warns and the install continues. When the image cannot be inspected (`target == nil` in `preloadAndCheckImage`), the ESP is not checked at all. Under this contract such a case is `unknown`, so it cannot be `ready` | Missing. `SpacePlanner` sets a fixed ESP size |
| `disk-space` | `checkInstallSpace`, `checkLinuxRoom`; the image's minimum disk size (`checkDiskSizeWith`); room for a new volume (`newVolumeRoomRefusal`) | (dev) the backend asks for a size; its own checks are not in this repository. `SpacePlanner` (`MacMove`) |
| `encryption` | BitLocker: refused while it encrypts or decrypts, and for "Replace Windows" outside the test mode; recovery key notice. A channel without BitLocker support is refused in the app, `assess` and `--managed`, not in plain `install`. A new volume needs a fully encrypted C:. TPM2 unlock of the Linux disk is refused, and so is a missing or unusable passphrase | `filevault-on` note (`MacMove`). (dev) the encryption option is disabled |
| `secure-boot` | `secureBootChainVerdict`; a warning when the firmware `db` cannot be read. The systemd-boot trust check (`validatePlatformConfig`) runs in the app only | Missing before the change: the recoveryOS walkthrough comes after it. Startup Security notes (`MacMove`) |
| `architecture` | The setup program accepts only x64-compatible Windows, so ARM64 Windows passes. The 32-bit refusal of `assess` tests the build of the app, so it cannot fire in a 64-bit build | (dev) `HardwareGate` model list. `MoveEligibility` refuses an unknown generation, M3, and M4 or later (`MacMove`) |
| `ram` | `assess` reports it. No install refusal found | Missing |
| `network` | The image is downloaded and its signature checked before the first change, and a failure refuses. Not so for a new volume, or for an image that the build does not preload | Missing as a preflight for the Mac install |
| `wifi` | Missing as a known-problem check. `assessStagedHardware` compares devices with the preloaded image's drivers and can refuse; an image that it cannot inspect is only a warning | `broadcom-wifi` note (`MacMove`). (dev) model cautions |
| `gpu` | `gpuSteeringFindings`, `assessStagedHardware`, with the same limit | Missing as a check. (dev) model cautions |
| `firmware` | UEFI required | Boot disk checks (`MacMove`) |
| `power` | `assess` reports battery state. No battery refusal found. Unreadable power settings are refused (`recordPriorPowerState`) | Missing as a check. (dev) a keep-plugged-in line once the backend runs |
| `system-state` | Refused: no administrator rights, an account that the install is for that is not the signed-in desktop user or cannot be verified (`verifiedPrimaryUsername`), Windows older than 10 1809 (setup program), organization policy (`gatePolicy`), an existing install (`leaseNewInstall`), an untrusted state folder, an image that fails its signature check (`checkCatalogImage`), an uninstall entry of another product. `assess` reports a pending restart and hibernation; no refusal found for them | Organization policy can turn off the install (`ManagedPolicy`). No installer backend. (dev) only images with a trusted signer are offered (`isOfferable`); refused without admin rights or when the backend does not start. `MacMove`: refused below macOS 13.5 on Apple silicon, in a virtual Mac outside Drive mode, or when that is unknown; local snapshot note |
| backup | The install confirmation asks: a confirmed copy or a waiver. Managed, headless and command-line installs ask nothing. The answer goes into the result (`preflight.json`, report only). Unproven on a VM or hardware | (dev) the last page before the backend starts asks: a confirmed copy or a waiver. The model caution stays. Drive mode gives its own answer (`setBackup`). The answer goes into the result (`preflight.json`, report only). Unproven: needs macOS CI, opened screenshots and hardware |
| summary | Disclosures, and the result holds the plain-language summary (from the same texts). The install confirmation shows the four parts (what changes, what is kept, how to go back, power loss); unproven on a VM or hardware. For "Replace Windows" and a new volume, the confirmation says that the partitions change | (dev) a plan page. No common summary |

### Linux

`bootc-migrate` and `bootc-rebase` treat two kinds of computer differently: a
bootc host, and a package host (`package_host::assess`, then
`hardware::check_and_gate`). The app in `linux/` runs these tools.

A bootc host has five routes. A check on one route does not cover the others:

| Route | From, to | Code |
|---|---|---|
| **convert** | ostree to composefs | `run_migration` |
| **swap** | composefs to composefs | `ImageSwapConfig` (`bootc switch`) |
| **re-base** | ostree to ostree | `OstreeDeployConfig` (`bootc switch`) |
| **back** | composefs to ostree | `OstreeInstallConfig` |
| **loader** | GRUB2 to systemd-boot, same system | `migrate_bootloader_standalone` |

A package host has one route. It shares its installer with **back**
(`ostree_install.rs`). `--force`, `--skip-preflight`, `--accept-cross-base`
or `--accept-hardware-gaps` can override some refusals. "All image routes"
means every route except **loader**.

| Id | bootc host | Package host |
|---|---|---|
| `esp-space` | **convert**: preflight tests a fixed 150 MB, and uses GRUB2 below it. With systemd-boot, phase 5 compares the real size of the kernel and initrd (`StagedBootFiles::check_room`), only after the image is downloaded and staged. It refuses before the ESP or the boot entries change. **loader**: less than 50 MB free is refused (`--force` overrides). This is also a fixed number, not the real size. **swap**, **re-base**, **back**: missing | A separate `/boot` with less than 200 MiB free is refused (`REQUIRED_BOOT_FREE_BYTES`). The real size of the startup files is not compared |
| `disk-space` | **convert**: too little space is refused (`check_free_space`; a dry run skips it). Without reflink, `bootc-rebase` refuses without `--force`, and `bootc-migrate` asks. Low container storage is a warning. Other routes: missing | Refused from the image size (`Free space`); a warning when a size is unknown |
| `encryption` | **convert** with systemd-boot: a disk that TPM2 unlocks gets a notice, and the unlock is handed over. **back**: `/boot` on LUKS is refused when the ESP has no systemd-boot. **swap**, **re-base**, **loader**: missing | A LUKS root with an unencrypted `/boot` is accepted. Refused: LUKS without it, LVM on LUKS, an encrypted `/boot`, an encrypted separate `/home` |
| `secure-boot` | **convert** with systemd-boot, and **back**: the target boot loader is checked (`enforce_target_bootloaders`). It refuses only when the loader's Microsoft signer is identified, the firmware `db` is read, and the `db` does not trust that signer. An unknown signer or an unread `db` is only a warning. **convert** also gives a notice about MOK enrolment, and refuses a target with its own shim when `mokutil` is not installed. **swap**, **re-base**, **loader**: missing | The same loader check as **back**, with the same limits |
| `architecture` | The list of systems is not filtered by architecture. All image routes: `verify_target` refuses an image index with no build for this computer (`resolve_image_digests`); a single manifest, not an index, is not checked there. A target with no devicetree for this board is refused on a devicetree host. A failed registry scan: **re-base** refuses it as an unknown base (`gate_cross_base`, unless `--accept-cross-base` or `--force`); on **convert**, **swap** and **back** it is only a warning | The same index refusal, with the same limit, and the same devicetree check. An image that cannot be scanned stops the run |
| `ram` | Missing | Missing |
| `network` | No separate network check and no connection test. All image routes: an implicit early refusal, because `verify_target` reads the image manifest from the registry and fetches the Bootables catalog before the first change. **loader**: missing | The same implicit refusal. The image scan also needs the registry before the first change |
| `wifi` | All image routes: missing as a known-problem check. `hardware::check_and_gate` compares devices with the image's drivers and firmware, and refuses a blocking gap. A target that it cannot inspect is only a warning. **loader**: missing | The same check |
| `gpu` | All image routes: the same device check, with the same limit. **loader**: missing. NVIDIA steering refuses nothing; it orders or labels the offered images: in the app (`_ohio_nvidia_fits` in `linux/tunaos_media_writer/migrate.py`) and in the `bootc-migrate` wizard (`steer_to_ohio_nvidia`) | The same device check, and the same steering in the app |
| `firmware` | **convert**: legacy BIOS is refused (`legacy_bios_refusal`); NVRAM that is not writable is a notice, and GRUB2 is used. **back**: legacy BIOS is refused. **loader**: refused without UEFI, writable NVRAM or an ESP (`--force` overrides). **swap**, **re-base**: missing | Legacy BIOS is refused (`Boot mode`) |
| `power` | Missing | Missing |
| `system-state` | All image routes: `image_signature::verify_target` refuses, before the first change, an image that no trusted signer signed. It also refuses an unreadable registry or catalog (`network`) and an index with no build for this computer (`architecture`). `--force` does not override it. Only `BOOTC_MIGRATE_ALLOW_UNSIGNED` does (an unreadable registry or a missing build is then only a warning there), and the app never sets it. **loader** does not call it: with `--from-image`, it can take the systemd-boot binary from an image whose signature is not checked. All image routes: a target of another OS family is refused (`cross_family`). **convert**: refused outside a bootc deployment, or with a pending ostree transaction; `bootc-rebase` also refuses an image that is not composefs-capable. **swap**: refused when the computer did not start from composefs; the same `bootc-rebase` image refusal. **re-base**: refused outside an ostree deployment, with a pending transaction, or for another or unknown base (`gate_cross_base`). **back**: refused when the computer did not start from composefs, when an ostree deployment is already there, when the target has no bootc or no bootupd, when `podman` is not installed (`--force` does not override this), or for an unfinished boot transaction that it cannot resume. **back** is also refused when the ESP snapshot has no composefs kernel directory; this comes after the image download, before `bootc install`, and `--force` does not override it. **loader**: refused with no deployment; with no systemd-boot binary and no `--from-image`, it fails only after it copied the kernels to the ESP. All routes need root. **convert** and **back** refuse a second run at the same time | The same signature check. Refused: no root rights, a second run at the same time, an unfinished boot transaction that it cannot resume, `podman` not installed, a running package manager or a pacman lock (`Package transaction`), a read-only root (`Root writable`), an unsupported root filesystem, a btrfs top-level root, an LVM root, a separate `/boot` or `/home` on LVM, an ostree deployment that is already there, a target of another OS family, a target with no bootc or no bootupd. Also refused when no kernel is found under `/boot`; this comes after the image download, before `bootc install`, and `--force` does not override it |
| backup | The app in `linux/` asks before the move: a confirmed copy or a waiver, and writes it into the result (`preflight.json`, report only). The tools run by hand ask nothing. Unproven with a real user or on hardware | The same step in the app. The same limits |
| summary | Review and confirm screens in the app. The result also holds the plain-language summary (report only). No common summary screen | The same screens, and a printed report. No common summary |

The app also offers no move when the organization policy turns it off or cannot
be read, or does not allow the image (`system-state`).

## Not done

Each of these is later work:

- The apps make the result and show the summary. The Windows install confirmation shows it (unproven on a VM or hardware); the macOS and Linux summary screens, verdict gating, #1129-#1131, hardware proof and the newcomer test remain open.
- The Linux app writes it before a move, report only
  and unproven on hardware: it does not gate on the verdict, and the checks it
  cannot read (`disk-space`, `secure-boot`, `architecture`, `ram`, `network`, and
  the space of `esp-space`) are `unknown`. The Windows app writes it when the
  person confirms the install (report only, unproven on a VM or hardware, no
  gate). It reads only `encryption`, `secure-boot`, `gpu` and `system-state`
  from the install grant; the others are `unknown`, so the verdict is `blocked`
  today. The macOS app writes it right after the backup step (`PreflightResult`,
  `~/Library/Logs/Bootsahi/preflight.json`), report only, with no gate and no common
  summary screen. It reads `encryption`, `architecture` and `system-state`; the
  others are `unknown`, so the verdict is `blocked` today. Its alternative is
  always `stop`, never `usb-try`, because no USB system starts on Apple silicon.
  The macOS step is only in a build with an installer backend, and it is
  unproven on a Mac or VM.
- The checks for each system:
  [#1129](https://github.com/tuna-os/escape-hatch/issues/1129),
  [#1130](https://github.com/tuna-os/escape-hatch/issues/1130),
  [#1131](https://github.com/tuna-os/escape-hatch/issues/1131).
- Proof on real hardware or a VM, with screenshots: **not run**.
- The newcomer test ([`newcomer-test.md`](../newcomer-test.md)): **not run**.
