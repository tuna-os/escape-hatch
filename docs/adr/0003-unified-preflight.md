# ADR 0003: one preflight result for every app

- Status: proposed (2026-12-31). The contract exists. No app writes or reads it.
- Issue: [#1128](https://github.com/tuna-os/escape-hatch/issues/1128)
- Schema: [`preflight.v1.schema.json`](../../catalog/schema/preflight.v1.schema.json),
  with examples in `catalog/tests/fixtures/preflight/`

## Context

Each app and engine has some checks of its own. They do not share a result, no
app asks about a backup, and some failures show late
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

Read from the source at `1c664177`. This table is no proof that a check works
on hardware. "Missing" means that we found no such check.

### Windows and macOS

The macOS app installs only on a listed Mac with Apple silicon
(`HardwareGate`). The `MacMove` checks and notes belong to the move flow. That
flow starts only in the E2E Drive mode (`MoveLaunch`), so a user does not see
them today. No app screen calls `SpacePlanner`.

| Id | Windows (`windows/app`) | macOS (`macos/`) |
|---|---|---|
| `esp-space` | `checkPhase2ESPSpace` refuses composefs images that do not fit (#715). ostree images are not checked | Missing. `SpacePlanner` sets a fixed ESP size |
| `disk-space` | `checkInstallSpace`, `checkLinuxRoom` | `SpacePlanner` (`MacMove`) |
| `encryption` | BitLocker: refused while it encrypts or decrypts, when the channel lacks support, and for "Replace Windows" outside the test mode; recovery key notice | `filevault-on` note (`MacMove`) |
| `secure-boot` | `secureBootChainVerdict`, `validatePlatformConfig` | recoveryOS walkthrough; Startup Security notes (`MacMove`) |
| `architecture` | `assess` refuses 32-bit Windows. ARM64 Windows passes it, and no other refusal was found | `HardwareGate` model list; `MacClassifier` (`MacMove`) |
| `ram` | Reported; limits the trial VM only. No install refusal found | Missing |
| `network` | The image is downloaded before the first change | Missing as a preflight |
| `wifi` | Missing as a known-problem check; `assessStagedHardware` compares devices with the image's drivers | `broadcom-wifi` note (`MacMove`) |
| `gpu` | `gpuSteeringFindings`, `assessStagedHardware` | Missing |
| `firmware` | UEFI required | Boot disk checks (`MacMove`) |
| `power` | Battery state is reported. No refusal found | Missing |
| `system-state` | An uninstall entry of another product is refused. Pending restart and hibernation are reported; no refusal found for them | Local snapshot note (`MacMove`) |
| backup | Missing | Missing |
| summary | Disclosures only. No common summary | Missing as a common summary |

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
| `architecture` | The list of systems is not filtered by architecture. The registry scan reads the image for this architecture, but on a bootc host a failed scan is only a warning. All image routes: a target with no devicetree is refused on a devicetree host | As for a bootc host, but an image that cannot be scanned stops the run |
| `ram` | Missing | Missing |
| `network` | Missing as a preflight. Failures are classified after they happen | Missing as a preflight. The image scan needs the registry before the first change |
| `wifi` | All image routes: missing as a known-problem check. `hardware::check_and_gate` compares devices with the image's drivers and firmware, and refuses a blocking gap. A target that it cannot inspect is only a warning. **loader**: missing | The same check |
| `gpu` | All image routes: the same device check, with the same limit. **loader**: missing. NVIDIA steering refuses nothing; it orders or labels the offered images: in the app (`_ohio_nvidia_fits` in `linux/tunaos_media_writer/migrate.py`) and in the `bootc-migrate` wizard (`steer_to_ohio_nvidia`) | The same device check, and the same steering in the app |
| `firmware` | **convert**: legacy BIOS is refused (`legacy_bios_refusal`); NVRAM that is not writable is a notice, and GRUB2 is used. **back**: legacy BIOS is refused. **loader**: refused without UEFI, writable NVRAM or an ESP (`--force` overrides). **swap**, **re-base**: missing | Legacy BIOS is refused (`Boot mode`) |
| `power` | Missing | Missing |
| `system-state` | All image routes: a target of another OS family is refused (`cross_family`). **convert**: refused outside a bootc deployment, or with a pending ostree transaction; `bootc-rebase` also refuses an image that is not composefs-capable. **swap**: refused when the computer did not start from composefs; the same `bootc-rebase` image refusal. **re-base**: refused outside an ostree deployment, with a pending transaction, or for another or unknown base (`gate_cross_base`). **back**: refused when the computer did not start from composefs, when an ostree deployment is already there, or when the target has no bootc or no bootupd. **loader**: refused with no deployment | Refused: a running package manager or a pacman lock (`Package transaction`), a read-only root (`Root writable`), an unsupported root filesystem, a btrfs top-level root, an LVM root, an ostree deployment that is already there, a target of another OS family, a target with no bootc or no bootupd |
| backup | Missing | Missing |
| summary | Review and confirm screens in the app. No common summary | The same screens, and a printed report. No common summary |

## Not done

Each of these is later work:

- The apps make the result and show the summary and backup step.
- The checks for each system:
  [#1129](https://github.com/tuna-os/escape-hatch/issues/1129),
  [#1130](https://github.com/tuna-os/escape-hatch/issues/1130),
  [#1131](https://github.com/tuna-os/escape-hatch/issues/1131).
- Proof on real hardware or a VM, with screenshots: **not run**.
- The newcomer test ([`newcomer-test.md`](../newcomer-test.md)): **not run**.
