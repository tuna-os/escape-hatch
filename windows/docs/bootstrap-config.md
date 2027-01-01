# Bootstrap config

A bootstrap config is one JSON file that describes a move.
The engine only checks a file and shows the plan. It cannot start a move.
Version 2 is version 1 with an optional [`match`](#match-a-computer) block.

- Schema: [`bootstrap.v1.schema.json`](../../catalog/schema/bootstrap.v1.schema.json),
  [`bootstrap.v2.schema.json`](../../catalog/schema/bootstrap.v2.schema.json)
- Version 2 example: [fleet match](../../catalog/tests/fixtures/bootstrap-v2/fleet-match.json).
  Its identifiers are made up.
- Examples: [side-by-side keep](../../catalog/tests/fixtures/bootstrap/side-by-side-keep.json),
  [replace](../../catalog/tests/fixtures/bootstrap/replace.json),
  [unattended fleet](../../catalog/tests/fixtures/bootstrap/unattended-fleet.json),
  [PXE-delivered](../../catalog/tests/fixtures/bootstrap/pxe-delivered.json)

No move from these files is proven, because the engine cannot start one.
Two of them, side-by-side keep and unattended fleet, use `switch-keep`, which is
proven in E2E drive mode but not run through a config file (see
[the modes](#fields)).
The unattended fleet example does not run unattended yet.

PXE and HTTP Boot delivery do not exist yet.
[ADR 0005](../../docs/adr/0005-bootstrap-config-delivery-and-trust.md) proposes
the delivery options, signing and machine matching. Of these, only the `match`
check is built.
The PXE-delivered example shows only the file.
It names a custom image that does not exist. Use your own image and repository.

## Check a file

```powershell
wootc-engine.exe assess --config bootstrap.json --json
```

The command only reads. It does not write, arm or restart anything.
You cannot use `--image` with `--config`, and `install` does not accept `--config`.
The result is the [`assess` result](group-policy.md#assess) with a `plan` object.
The exit codes are the [same](group-policy.md#exit-codes).
Group Policy limits win over the file.

## Fields

| Field | Value |
|---|---|
| `schemaVersion` | Required. `1` or `2`. |
| `image` | Required. A catalog ID, a listing or an image reference. See [Image rules](#image-rules). |
| `signedBy` | `owner/name[@branch]`, the GitHub repository that must sign the image. `assess` shows it and does not check the signature. |
| `mode` | Required. `try`, `switch-keep` or `switch-replace`. `switch-keep` is proven in E2E drive mode (run 53074825523) but not run through a config file. A config file cannot use `switch-replace` in this release. |
| `interaction` | `confirm-each` (default), `confirm-once` or `unattended`. Nothing acts on it yet. |
| `backup` | `recommended` (default) or `required`. Nothing acts on it yet. |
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
  `assess --config` refuses this mode.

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
`install` still does not accept `--config`.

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

The signature, the network and the image itself are checked only by an install.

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

A valid file can still be one that this release cannot install.
The exit code is then 20 and the result has a plan.

| Reason code | Cause |
|---|---|
| `config-mode-unavailable` | The mode is `switch-replace`. |
| `config-signer-required` | The image needs a signer, and the file or the reference does not name one. |
| `config-custom-image-refused` | This installer does not offer custom images, or it cannot check this reference. |
| `config-match-mismatch` | A key in `match` has no value for this computer. |
| `config-match-unreadable` | This computer gives no usable value for a key in `match`. |
| `config-match-required` | A version 2 file is `unattended` and has no `serialNumbers` or `assetTags`. |
