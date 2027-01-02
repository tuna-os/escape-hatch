# Bootstrap config

A bootstrap config is one JSON file that describes a move.
`assess --config` checks a file and shows the plan. `install --config` can start a move from it only in mode `try`, or `switch-keep` without BitLocker, with `confirm-each`.
Version 2 is version 1 with an optional [`match`](#match-a-computer) block.

- Schema: [`bootstrap.v1.schema.json`](../../catalog/schema/bootstrap.v1.schema.json),
  [`bootstrap.v2.schema.json`](../../catalog/schema/bootstrap.v2.schema.json)
- Version 2 example: [fleet match](../../catalog/tests/fixtures/bootstrap-v2/fleet-match.json).
  Its identifiers are made up.
- Examples: [side-by-side keep](../../catalog/tests/fixtures/bootstrap/side-by-side-keep.json),
  [replace](../../catalog/tests/fixtures/bootstrap/replace.json),
  [unattended fleet](../../catalog/tests/fixtures/bootstrap/unattended-fleet.json),
  [PXE-delivered](../../catalog/tests/fixtures/bootstrap/pxe-delivered.json)

`install --config` can start a move from a file only in mode `try` or `switch-keep` with `confirm-each`,
and that is unproven on real Windows hardware. No move from these files is proven.
Two of them, side-by-side keep and unattended fleet, use `switch-keep`, which is
proven in E2E drive mode but not run through a config file (see
[the modes](#fields)). `install --config` accepts `switch-keep` with `confirm-each` on a computer without BitLocker.
The unattended fleet example does not run unattended yet.

PXE and HTTP Boot delivery do not exist yet.
[ADR 0005](../../docs/adr/0005-bootstrap-config-delivery-and-trust.md) proposes
the delivery options, signing and machine matching. Of these, only the `match`
check and the signature check of `assess --config`, `install --config` for `try`, or `switch-keep` without BitLocker, with `confirm-each`, and `--discover` (USB stick discovery on a running Windows, unit tests only) are built.
The PXE-delivered example shows only the file.
It names a custom image that does not exist. Use your own image and repository.

## Check a file

```powershell
wootc-engine.exe assess --config bootstrap.json --json
```

The command only reads. It does not write, arm or restart anything.
You cannot use `--image` with `--config`.
The result is the [`assess` result](group-policy.md#assess) with a `plan` object.
The exit codes are the [same](group-policy.md#exit-codes).
Group Policy limits win over the file.

### Find the file on a USB stick

```powershell
wootc-engine.exe assess --discover --json
```

`--discover` looks for `\tunaos\bootstrap.json` at the root of each removable drive, A to Z,
and checks the one file it finds like `--config` does. It is covered by unit tests only and is
unproven on real Windows hardware. It fails with exit 30 and no plan when:

- no removable drive has the file (`config-not-found`);
- two or more removable drives have it (`config-multiple-found`; neither file is read);
- `tunaos` is not a folder, or `bootstrap.json` is a link or not a regular file (`config-unreadable`).

A removable drive with no disk in it (an empty card reader, or a stick pulled out during the scan)
counts as a drive without the file, and the search goes on to the next drive. Any other read error
on a drive is `config-unreadable`.

You cannot use `--discover` with `--config` or `--image` (exit 2, before any drive is scanned).
`install --discover` does the same for `install` ([below](#install-from-a-file)).
The result, the exit codes and the Group Policy limits are the same as for `--config`, above.

## Fields

| Field | Value |
|---|---|
| `schemaVersion` | Required. `1` or `2`. |
| `image` | Required. A catalog ID, a listing or an image reference. See [Image rules](#image-rules). |
| `signedBy` | `owner/name[@branch]`, the GitHub repository that must sign the image. `assess` shows it and does not check the image signature. |
| `mode` | Required. `try`, `switch-keep` or `switch-replace`. `switch-keep` is proven in E2E drive mode (run 53074825523) but not run through a config file; `install --config` accepts it with `confirm-each` on a computer without BitLocker (unit tests only). A config file cannot use `switch-replace` in this release. |
| `interaction` | `confirm-each` (default), `confirm-once` or `unattended`. Only `install --config` acts on it, and only `confirm-each` runs: a verified file with `confirm-once` or `unattended` is refused. The plan shows `confirm-each` for a file that is not verified, whatever it says. |
| `backup` | `recommended` (default) or `required`. `install --config` asks for a separate confirmation of a backup when it is `required`. |
| `diskSizeGB` | 20 to 2048. Without it, the engine uses its default. |
| `account.username` | Required. The Linux user name. |
| `account.hostname` | The Linux host name: lowercase letters, digits and single `-`, at most 63. Empty means the brand default. |
| `match` | Version 2 only. See [Match a computer](#match-a-computer). |

A default applies only when the key is absent.
`null` is refused, and so is an empty value, except for `account.hostname`.

The modes:

- `try`: Linux starts one time. The next restart returns to Windows.
- `switch-keep`: Linux is to be the default, and Windows stays on the computer.
  Proven in E2E drive mode (run 53074825523). Not run through a config file.
- `switch-replace`: Linux is to be the default, and Windows is to be removed.
  `assess --config` refuses this mode, and so does `install --config`.

## Install from a file

```powershell
wootc-engine.exe install --config bootstrap.json [--no-reboot=false] [--json]
```

This release installs from a file only for `mode: "try"` or `mode: "switch-keep"` with the `confirm-each`
interaction, on a running Windows. Only unit tests cover it. It is unproven on
real Windows hardware.

- The same checks as `assess --config` run first, before any question or write:
  the signature, the Group Policy limits, the image rules, `match` and the
  machine checks. The exit codes are the [same](group-policy.md#exit-codes).
- `switch-replace` is refused with `config-mode-unavailable` (exit 20).
  `switch-keep` on a BitLocker drive C: is refused with `bitlocker-unsupported`
  (exit 20), before any question.
  A signed file with `confirm-once` or `unattended` is refused with
  `config-interaction-unavailable` (exit 20), so an automated run never waits
  for a person. A file that is not verified counts as `confirm-each`.
- The command prints the plan, then asks you to type `yes` to start. For
  `switch-keep` the question says that Linux becomes the default start after its
  first good boot and that Windows stays on the computer. With
  `backup: "required"` it asks for a second `yes` for the backup. An answer
  other than `yes`, or the end of input, stops the command with exit 1 and
  changes nothing.
- It then asks for the Linux password, which a console does not show. An empty
  password or the end of input stops the command. The file never holds a password.
- With `--no-reboot=false`, it asks for one more `yes` before it restarts the
  computer. It never restarts without it. The default is `--no-reboot`.
- It refuses `--managed`, `--password`, `--password-stdin` and every flag that
  makes a choice (`--image`, `--username`, `--hostname`, `--disk-size`,
  `--signed-by`, `--signed-by-key`, `--key-sha256`, `--switch-keep`,
  `--bootloader`, `--flatpaks`) with exit 2, before it reads the file.
  With `--json` it prints `policy-flag-override` or `password-flag-refused`.
  Only `--no-reboot` and `--json` can go with `--config`.
- `install --discover [--no-reboot=false] [--json]` takes the file from a removable drive
  ([how](#find-the-file-on-a-usb-stick)) and then runs exactly as `--config`. It refuses
  `--config`, stray arguments and the flags above with exit 2 before it scans a drive. A discovery
  failure is a `failed` result with exit 30.

Unattended and confirm-once runs, PXE, UEFI HTTP Boot, a booted-stick runner and
`switch-replace` are not built. USB discovery on a running Windows is built (unit tests only).

## Signature

A file can have a signature file beside it: the same path with `.sig` added, for
example `bootstrap.json.sig`. It holds the raw 64 bytes of an Ed25519 signature
over the exact bytes of the config file, with no prefix and no canonical form.
A byte order mark is part of the signed bytes. Change one byte of the file, and
you must sign it again.

The key is the machine policy value
[`BootstrapPublicKey`](group-policy.md#policy-values): 64 hex characters. The
engine never reads a key from the file, from beside the file, from HKCU or from
a command flag.

`plan.signature` is one of:

| Value | Meaning |
|---|---|
| `none` | There is no `.sig` file. |
| `no-key` | There is a `.sig` file, but the policy has no usable key (absent, or listed in `invalid`). The file is not trusted. |
| `verified` | The signature matches the file and the key. `plan.signed` is `true` only for this value. |

With a usable key, a `.sig` file that is not exactly 64 bytes, cannot be read or
does not verify is refused with `config-signature-invalid` (exit 30, no plan).
It never falls back to unsigned. Without a usable key the engine does not read
the content of the `.sig` file.

For a file that is not `verified`, `plan.interaction` is always `confirm-each`,
whatever the file says. `assess --config` reports that plan, and `install --config`
prompts for it. The `config-match-required` rule still uses the
`interaction` in the file.

To make a signature with OpenSSL 3 (this example was not run for this change):

```sh
openssl genpkey -algorithm ed25519 -out bootstrap-signing.pem
openssl pkey -in bootstrap-signing.pem -pubout -outform DER | tail -c 32 | xxd -p -c 64
openssl pkeyutl -sign -rawin -inkey bootstrap-signing.pem -in bootstrap.json -out bootstrap.json.sig
```

The second command prints the 64 hex characters for the policy. Keep the private
key off the stick and off the computers. This release creates no key, and has no
command that signs.

Only unit tests cover this check. It is unproven on real Windows hardware.

## Match a computer

`match` names the computers that a version 2 file is for:

```json
"match": {"serialNumbers": ["EXAMPLE-SN-0001"], "hostnames": ["lab-*"]}
```

| Key | Compared with |
|---|---|
| `serialNumbers` | The BIOS serial number. |
| `assetTags` | The SMBIOS asset tag. |
| `hostnames` | The current Windows computer name. `*` is the only wildcard. |
| `macAddresses` | The MAC addresses of the physical network adapters, with `:` or `-`. |

Each key is a list that is not empty. A value must not be empty, and must not
have a space or a line end at its start or end. Every key that you give must match.
Inside one key, one value is enough. The case of letters does not matter.

The plan has the outcome of each key: `match`, `mismatch` or `unreadable`.
A value that cannot be read, is empty, is all zeros or is a known firmware
placeholder (for example `Default string`) is `unreadable`.
The result never shows the serial number, asset tag or MAC address that the
engine read.

An `unattended` version 2 file must have `serialNumbers` or `assetTags`.

Matching prevents mistakes. It is not a security check: a person can change a
hostname or a MAC address. Only unit tests cover it. It is unproven on real
hardware, and the Windows queries that read the computer were not run.

## Image rules

`assess --config` applies the local image rules of
[`install`](custom-images.md). It uses no network for them.

- An image that the installer lists, that it includes, or that the
  `AllowedImages` policy allows needs no `signedBy`.
- For another `ghcr.io/owner/name:tag` image without `signedBy`, the signer is
  `owner/name`. The plan shows it.
- A custom image, or a file with `signedBy`, needs an installer that offers
  custom images. The alpha channel, a branded installer and the `AllowedImages`
  policy do not offer them.
- A signed image is on `ghcr.io` or `quay.io`. Give it by tag, not by digest.
  Without a tag, `latest` applies.

The image signature, the network and the image itself are checked only by an install.

The file has no field for a password.
It has no policy for other Windows users, files or settings.
The [data contract](../../docs/data-contract.md) says what a move keeps.

## Refusals

The engine refuses a file that it does not fully understand. The exit code is 30.

| Reason code | Cause |
|---|---|
| `config-unreadable` | The engine cannot read the file, or it is larger than 64 KiB. |
| `config-not-json` | The file is not one JSON object. |
| `config-schema-unsupported` | `schemaVersion` is not `1` or `2`. |
| `config-unknown-key` | A key is unknown. Names are case-sensitive. |
| `config-duplicate-key` | A key is in one object two times. |
| `config-password-inline` | A key name contains `password`. |
| `config-image-invalid` | The image reference is bad, or the catalog does not know the name. |
| `config-mode-unsupported` | The mode is not one of the three. |
| `config-value-invalid` | Another value is wrong, `null` or empty. |
| `config-signature-invalid` | The policy has a usable `BootstrapPublicKey`, and the `.sig` file cannot be read, is not 64 bytes or does not verify. |

A valid file can still be one that this release cannot install.
The exit code is then 20 and the result has a plan.

| Reason code | Cause |
|---|---|
| `config-not-found` | `--discover` only: no removable drive has `\tunaos\bootstrap.json`. |
| `config-multiple-found` | `--discover` only: two or more removable drives have it. Remove all but one. |
| `config-mode-unavailable` | The mode is `switch-replace`. |
| `config-interaction-unavailable` | `install --config` only: a verified file has `confirm-once` or `unattended`. |
| `config-signer-required` | The image needs a signer, and the file or the reference does not name one. |
| `config-custom-image-refused` | This installer does not offer custom images, or it cannot check this reference. |
| `config-match-mismatch` | A key in `match` has no value for this computer. |
| `config-match-unreadable` | This computer gives no usable value for a key in `match`. |
| `config-match-required` | A version 2 file is `unattended` and has no `serialNumbers` or `assetTags`. |
