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
  `unknown` need a reason and an alternative.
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

| Id | Windows (`windows/app`) | macOS (`macos/`) | Linux (`linux/`, `bootc-migrate/`) |
|---|---|---|---|
| `esp-space` | `checkPhase2ESPSpace` refuses composefs images that do not fit (#715). ostree images are not checked | Missing. The planner sets a fixed ESP size | Fixed 150 MB test, then GRUB2 instead. The size of the target's startup files is missing |
| `disk-space` | `checkInstallSpace`, `checkLinuxRoom` | `SpacePlanner` (`MacMove`) | `check_free_space`; the helper reports `storage` errors |
| `encryption` | BitLocker: refused while it encrypts or decrypts, or when the channel lacks support; recovery key notice | `fileVault-on` note (`MacMove`) | LUKS with TPM2: notice only. Other encrypted setups are missing |
| `secure-boot` | `secureBootChainVerdict`, `validatePlatformConfig` | Notes for Startup Security and recoveryOS approval (`MacMove`) | Notice about MOK enrolment |
| `architecture` | `assess` refuses 32-bit Windows | `HardwareGate` model list; `MacClassifier` | Only listings for this architecture are offered |
| `ram` | Reported; limits the trial VM only. No install refusal found | Missing | Missing |
| `network` | The image is downloaded before the first change | Missing as a preflight | Failures are classified after they happen. Missing as a preflight |
| `wifi` | Missing as a known-problem check; `assessStagedHardware` compares devices with the image's drivers | `broadcom-wifi` note (`MacMove`) | Missing |
| `gpu` | `gpuSteeringFindings`, `assessStagedHardware` | Missing | Missing |
| `firmware` | UEFI required | Boot disk checks (`MacMove`) | UEFI and NVRAM notices |
| `power` | Battery state is reported. No refusal found | Missing | Missing |
| `system-state` | Pending restart and hibernation are reported. No refusal found | Local snapshot note (`MacMove`) | Pending ostree transaction is refused |
| backup | Missing | Missing | Missing |
| summary | Disclosures only. No common summary | Missing as a common summary | Review and confirm screens. No common summary |

## Not done

Each of these is later work:

- The apps make the result and show the summary and backup step.
- The checks for each system:
  [#1129](https://github.com/tuna-os/escape-hatch/issues/1129),
  [#1130](https://github.com/tuna-os/escape-hatch/issues/1130),
  [#1131](https://github.com/tuna-os/escape-hatch/issues/1131).
- Proof on real hardware or a VM, with screenshots: **not run**.
- The newcomer test ([`newcomer-test.md`](../newcomer-test.md)): **not run**.
