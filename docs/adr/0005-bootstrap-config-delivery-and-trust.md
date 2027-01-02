# ADR 0005: delivery and trust for the bootstrap config

- Status: proposed (2027-01-01). `assess --config` checks a file and shows the plan. `install --config` starts a move only for `try` or `switch-keep` with `confirm-each` (unit tests only). `--discover` finds the file on a removable drive (unit tests only).
  The `match` check of "Machine matching" is accepted and built (unit tests only).
- Issue: [#1159](https://github.com/tuna-os/escape-hatch/issues/1159)
- Schema: [`bootstrap.v1.schema.json`](../../catalog/schema/bootstrap.v1.schema.json)
  and [`bootstrap.v2.schema.json`](../../catalog/schema/bootstrap.v2.schema.json),
  described in [`bootstrap-config.md`](../../windows/docs/bootstrap-config.md)

## Context

An administrator wants to prepare one file and use it to move many Windows
computers. Today `wootc-engine.exe assess --config FILE` and `install --config FILE` read the file
([`headless_managed.go`](../../windows/app/headless_managed.go),
[`bootstrap_install.go`](../../windows/app/bootstrap_install.go)). Only `try` or `switch-keep` (without BitLocker) with `confirm-each`
can start a move from it. No other delivery path and no enterprise use is supported.

**Today's engine runs inside Windows.** A boot from a network or a stick, with
no running Windows, needs a different runner that can read the Windows disk.

The closest code is the deployer in
[`windows/payload/deployer`](../../windows/payload/deployer). It is Linux, it
mounts NTFS, and it takes its choices from the kernel command line and
`vault.json`. The Windows engine prepares and starts it. It is not a runner that
can start on an untouched computer.

The statements about today come from the source. Nothing was run for this
record. Each proposal below is **unproven** and needs its own change and tests.

## Decision

### Delivery options

"In" means that we plan to build it first. It does not mean that it works.

| Option | Verdict | What runs and reads the file | Today | Missing, and the reason for the verdict |
|---|---|---|---|---|
| In-OS launch, `--config` | In, first | The Windows engine | `assess --config`, and `install --config` for `try`, or `switch-keep` without BitLocker, with `confirm-each` only, unit tests only ([`bootstrap_install.go`](../../windows/app/bootstrap_install.go)) | Proof on real Windows hardware, and the other modes |
| In-OS launch, drag and drop | Later | The Windows app passes the file to the engine | The app reads links from its arguments ([`MainWindow.xaml.cs`](../../windows/shell/Wootc.Shell/MainWindow.xaml.cs)). No file input for a config was found | A screen that shows the plan and asks. It needs `install --config` first |
| USB stick, well-known path, Windows running | In, second | The Windows engine finds `\tunaos\bootstrap.json` at the root of a removable drive (proposed path) | `assess --discover` and `install --discover` search the removable drives (unit tests only, unproven on real Windows hardware). Refusals: `config-not-found`, `config-multiple-found`, `config-unreadable` | A run on a real stick and a real Windows |
| USB stick, booted | Later | A new Linux boot runner | The stick writer stages an installer ([`helper/`](../../helper/README.md)). CI gives it an `--autoinstall` recipe to install on an empty virtual disk ([`install-proof.sh`](../../helper/e2e/install-proof.sh)). That is not a move from Windows | The runner. Whether the stick has room for a file that a person can edit is unproven |
| PXE or iPXE | Later | The boot runner, with the file or its URL from the boot script | Nothing. The deployer starts DHCP ([`init`](../../windows/payload/deployer/init)), but nothing boots it from a network | The runner, a network boot chain that passes Secure Boot, and fetching the file |
| UEFI HTTP Boot | Later | The same runner. Only the boot transport differs | Nothing | The same as PXE. Firmware support on real fleets is unproven |
| Second partition | Out | — | Nothing | On a stick it is the well-known path again. On the internal disk, someone must change the disk first, and other software can change the file |
| Admin server at first boot | Out | — | Nothing. The [enterprise proposal](../../windows/docs/specs/enterprise-migration.md) names an optional fleet controller | First boot comes after the move, so it cannot describe the move. A fetch before the move belongs to the PXE row |
| Management tool copies the file (Intune, ConfigMgr, RMM) | In, with `--config` | The Windows engine, from a task of the signed-in user | [Group Policy](../../windows/docs/group-policy.md) has a scheduled task example for `install --managed` | An example for `--config` |
| Network share (UNC path) | In, with `--config` | The Windows engine | The engine opens the path that it gets. Not tested | A test, and one read of the file so that it cannot change between check and use |
| `tunaos-media-writer://` link | Out | — | A build link names a target (with an optional installer image and digest), a listing or a system. A migrate link names an image and can pre-select `keep`, `replace` or `try` ([protocol](../../helper/PROTOCOL.md#migrating-this-computer-from-a-link)). No link starts a move | Any web page can open a link. A link may select an image and a switch mode. It never starts a move, and it must not carry or point to a bootstrap config |
| MSI property | Out | — | No MSI property can start or change a migration | Installing the tools must stay separate from a move. A deployment tool copies the file and runs the engine |
| File built into the installer or ISO | Out | — | Nothing | Each change needs a new build, and the file needs the same signature anyway |
| BMC virtual media | Later | The boot runner | Nothing | The same as a booted stick |

### Order of delivery

1. **Done (unit tests only):** a `match` block, checked and reported by
   `assess --config`. It writes nothing and needs no key. It has `schemaVersion`
   2, because a version 1 reader refuses unknown keys.
2. **Done (unit tests only):** signature verification, reported by
   `assess --config`. See [Signing](#signing-proposal).
3. **Done (unit tests only):** `install --config` for `try` with `confirm-each`, on a running Windows. It reuses the checks of `assess --config`, refuses `switch-replace`, and `confirm-once` or `unattended` from a verified file, asks for confirmation and the password at the keyboard, and asks again before a restart. Unproven on real Windows hardware. Issue #1159 stays open.
4. **Done (unit tests only):** `switch-keep` in `install --config`, with `confirm-each`, on a running Windows without BitLocker. `assess --config` and `install --config` refuse it on a BitLocker drive C: (`bitlocker-unsupported`, exit 20) before any prompt. The prompt says that Linux becomes the default start after its first good boot and that Windows stays. E2E drive mode run 53074825523 proved `switch-keep` itself on an unencrypted VM; no run has used a config file, and real Windows hardware is unproven.
5. **Done (unit tests only):** discovery on a USB stick. `assess --discover` and `install --discover` look for `\tunaos\bootstrap.json` on each removable drive, A to Z, and run the same pipeline as `--config` on the one file found. No file is `config-not-found`, a file on two or more drives is `config-multiple-found` (neither is read), and a `tunaos` that is not a folder or a `bootstrap.json` that is a link or not a regular file is `config-unreadable`. A removable drive with no disk in it counts as a drive without the file. All exit 30. `--discover` cannot go with `--config` or `--image` (exit 2, before any drive is scanned). Unproven on real Windows hardware.
6. `unattended` for `try` and `switch-keep`, with a signed and matched file.
7. The boot runner: first a booted stick, then PXE, then UEFI HTTP Boot.
8. `switch-replace`, last.

### Signing (proposal)

Built, with unit tests only: the detached signature, the `BootstrapPublicKey`
machine policy anchor, reading the file one time, the three results (`none`,
`no-key`, `verified`), refusal of a bad signature, and the downgrade of an
unsigned file to `confirm-each`, all reported by `assess --config`. Not built:
the image digest in the file, `notBefore`, `expiresAt`, `rolloutId`, replay
records, a boot runner anchor and key management. Nothing is proven on real
hardware.

- A detached signature (`bootstrap.json.sig`) covers the exact bytes of the
  file, not a canonical form. The runner reads the file one time, then checks
  and parses those bytes. The file names the image digest (`sha256:…`), so the signature covers
  the file and the digest. The runner installs only that digest. Version 1
  cannot do this: a signed image there must be given by tag.
- This signature does not replace the image signature. Both must pass.
- The trust anchor is a public key that the computer has before it reads the
  file: for example a machine policy value in
  `HKLM\SOFTWARE\Policies\<policyKey>`. A file can never vouch for its own key.
  A key beside the file on the same stick or server is not an anchor.
- A boot runner has no such policy. Its anchor must be part of a verified boot
  chain. How to do that is open. Until it is solved, a boot runner treats every
  file as unsigned.
- The signed file has `notBefore`, `expiresAt` and a `rolloutId`. An expired
  file is refused. A clock that cannot be trusted counts as expired. The runner
  checks this before a new write or boot change. Expiry never interrupts a disk
  write.
- Replay: the computer records the `rolloutId` that it finished, and does not
  run it again. A wiped disk or a restored snapshot loses this record. Until
  the file expires, it can then run again.
- A bad signature or a changed file is refused. It does not become an unsigned
  file.
- An unsigned file is always planned as `confirm-each`, whatever it says. An
  unsigned or tampered file can never run an unattended replace.
- Key creation, custody, rotation and revocation are not decided. This record
  creates no key.

### Machine matching

The `match` check in `assess --config` and `install --config` is built. It prevents mistakes, it is
not a security check, and it is unproven on real hardware. `install --config` takes only `try` or `switch-keep` with `confirm-each`. The rules for a move, a replace and timeouts below are
proposals.

- `match` can list serial numbers, MAC addresses, hostname patterns and asset
  tags. Each kind that the file gives must match. Inside one kind, one value is
  enough.
- A mismatch stops before the first write, with its own reason code. So does an
  identifier that cannot be read, or an empty or placeholder serial number.
- An unattended run needs a serial number or asset tag match. A hostname or a
  MAC address is never the only identity.
- Matching prevents mistakes. It is not a security check: a person can change a
  hostname or a MAC address.
- A replace needs a serial number or asset tag match, and the person types the
  computer name. A screen first says what will be destroyed. Whether a signed
  and matched file may skip the typing for an unattended fleet is a question
  for the maintainer. Until there is an answer, it may not.
- An unattended run has a time in which a person can cancel.
- A timeout never wipes. At any question, a timeout stops with no change.

### Group Policy and deployment tools

- Machine Group Policy wins over the file, as it does in `assess` today.
- One run takes its choices from `ManagedInstall` or from a file, never a mix.
- The engine refuses the SYSTEM account. A deployment tool must start it as the
  signed-in administrator, as [Group Policy](../../windows/docs/group-policy.md)
  describes.
- PXE servers, imaging, MDM and identity enrollment stay with their own tools.
  This file describes one move. It is not a fleet manager.
- A boot runner, which does not exist yet, must read the policy of the
  installed Windows, or refuse.

### Dry run and audit log

The dry run today is `assess --config`. It writes nothing by design and makes no
state folder. It does not plan partitions, users, files or space in full, check a
signature, or check hardware against the image. A dry run for a fleet needs
those, and a test that shows that no disk and no boot entry changes.

An audit log needs, for each computer: the hash of the file, the signature
result and key id, the image digest, the match and preflight results, the users
and files moved or skipped, the outcome and the times. It holds no password,
recovery key, browser token or file content. By default it holds no full user
name either, as section 7 of the enterprise proposal says. It must survive the removal of Windows, and an administrator must be able to export
it. The plan has `configSha256` today. No audit log of this form was found.
The diagnostic bundle of
[#1136](https://github.com/tuna-os/escape-hatch/issues/1136) is separate.

A second run on a moved computer must detect the move and change nothing. This
is not designed for a boot runner.

## Relation to the enterprise proposal

For the bootstrap config, this record replaces these parts of the
[enterprise proposal](../../windows/docs/specs/enterprise-migration.md). Its
other rules still apply.

| Topic | Enterprise proposal | This record, and the reason |
|---|---|---|
| File format (section 5) | An illustrative payload for one device | The bootstrap schema. It exists, and `assess --config` reads it |
| Signed bytes (section 5) | The canonical bytes | The exact bytes. No canonical form must be defined and kept the same in each runner. `configSha256` already hashes the exact bytes. An edit of only spaces or line ends breaks the signature |
| Replay (sections 3 and 5) | A plan bound to a device, with a nonce, an expiry and a monotonic sequence. Stale operations are refused after a snapshot restore | `rolloutId`, `notBefore`, `expiresAt` and a local record. One file serves many computers, and no fleet controller exists to issue a value for each one |
| MSI (section 4) | `WOOTC_POLICY_FILE` passes the path of a policy file | No MSI property passes a bootstrap config. The engine gets the path with `--config` |

The replay rule here is weaker. It does not refuse an unexpired file after a
wiped disk or a restored snapshot. A short expiry limits this. A fleet
controller that signs a plan for each device can add the stronger binding.

## What stays unsupported

- `switch-replace`: `assess --config` refuses it today.
- Version 1 has no fields for multiple Windows users, files or settings. The
  engine makes locked accounts for other Windows profiles
  ([`vault_windows.go`](../../windows/app/vault_windows.go)), but a file cannot
  choose them. The [data contract](../data-contract.md) is the limit of each
  claim.
- A password is never in the file. An unattended install needs one from another
  source. That is not decided for a fleet.
- Backup is `recommended` by default. `required` is the administrator's choice
  in the file. Only `install --config` acts on them, for `try` and `switch-keep` with `confirm-each`.
- Domain and Entra ID accounts, identity join, and post-install scripts.

## Not done

All of the proposals above, except the `match` check and items 2, 3 and 4 of the delivery order. No VM run, no hardware run and no fleet run was made.
[#1159](https://github.com/tuna-os/escape-hatch/issues/1159) stays open.
