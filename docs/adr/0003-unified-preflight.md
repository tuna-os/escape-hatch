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
`hardware::check_and_gate`). The app in `linux/` runs these tools. `--force`,
`--skip-preflight` or `--accept-hardware-gaps` can override some refusals.

| Id | bootc host | Package host |
|---|---|---|
| `esp-space` | Preflight tests a fixed 150 MB, and uses GRUB2 below it. The move to composefs with systemd-boot compares the real size of the kernel and initrd (`StagedBootFiles::check_room`), but only in phase 5, after the image is downloaded and staged. It refuses before the ESP or the boot entries change | A separate `/boot` with less than 200 MiB free is refused (`REQUIRED_BOOT_FREE_BYTES`). The real size of the startup files is not compared |
| `disk-space` | The move to composefs refuses too little space (`check_free_space`). Low container storage is a warning | Refused from the image size (`Free space`); a warning when a size is unknown |
| `encryption` | LUKS with TPM2: notice, and the unlock is handed over. From composefs, with `/boot` on LUKS: refused when the ESP has no systemd-boot | A LUKS root with an unencrypted `/boot` is accepted. Refused: LUKS without it, LVM on LUKS, an encrypted `/boot`, an encrypted separate `/home` |
| `secure-boot` | A boot loader that the firmware does not trust is refused (`enforce_target_bootloaders`); notice about MOK enrolment | The same loader refusal |
| `architecture` | The move does not filter its list by architecture. The registry scan reads the image for this architecture. A target with no devicetree is refused on a devicetree host | As for a bootc host. An image that cannot be scanned stops the run |
| `ram` | Missing | Missing |
| `network` | Missing as a preflight. Failures are classified after they happen | Missing as a preflight. The image scan needs the registry before the first change |
| `wifi` | Missing as a known-problem check; `hardware::check_and_gate` compares devices with the image's drivers and firmware, and refuses a blocking gap | The same check |
| `gpu` | The same device check; NVIDIA steering (`steer_to_ohio_nvidia`; `nvidia_gpus` in `linux/tunaos_media_writer/migrate.py`) | The same device check; the app steers NVIDIA in the same way |
| `firmware` | UEFI and NVRAM notices. The route back to ostree and the bootloader move refuse a computer without UEFI | Legacy BIOS is refused (`Boot mode`) |
| `power` | Missing | Missing |
| `system-state` | A pending ostree transaction is refused. The route back to ostree refuses an ostree deployment that is already there. A target of another OS family is refused (`cross_family`) | Refused: a running package manager or a pacman lock (`Package transaction`), a read-only root (`Root writable`), an unsupported root filesystem, a btrfs top-level root, an LVM root, an ostree deployment that is already there, a target of another OS family |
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
