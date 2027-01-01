# Bootstrap config

A bootstrap config is one JSON file that describes a move.
Version 1 only checks a file and shows the plan. It cannot start a move.

- Schema: [`bootstrap.v1.schema.json`](../../catalog/schema/bootstrap.v1.schema.json)
- Examples: [side-by-side keep](../../catalog/tests/fixtures/bootstrap/side-by-side-keep.json),
  [replace](../../catalog/tests/fixtures/bootstrap/replace.json),
  [unattended fleet](../../catalog/tests/fixtures/bootstrap/unattended-fleet.json),
  [PXE-delivered](../../catalog/tests/fixtures/bootstrap/pxe-delivered.json)

PXE and HTTP Boot delivery do not exist yet.
The PXE-delivered example shows only the file.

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
| `schemaVersion` | Required. `1`. |
| `image` | Required. A catalog ID, a listing or an image reference. |
| `signedBy` | `owner/name[@branch]`, the GitHub repository that must sign the image. `assess` does not check the signature. |
| `mode` | Required. `try`, `switch-keep` or `switch-replace`. This release cannot do `switch-replace`. |
| `interaction` | `confirm-each` (default), `confirm-once` or `unattended`. Nothing acts on it yet. |
| `backup` | `recommended` (default) or `required`. Nothing acts on it yet. |
| `diskSizeGB` | 20 to 2048. Without it, the engine uses its default. |
| `account.username` | Required. The Linux user name. |
| `account.hostname` | The Linux host name. Empty means the brand default. |

The file has no field for a password.
It has no policy for other Windows users, files or settings.
The [data contract](../../docs/data-contract.md) says what a move keeps.

## Refusals

The engine refuses a file that it does not fully understand. The exit code is 30.

| Reason code | Cause |
|---|---|
| `config-unreadable` | The engine cannot read the file, or it is larger than 64 KiB. |
| `config-not-json` | The file is not one JSON object. |
| `config-schema-unsupported` | `schemaVersion` is not `1`. |
| `config-unknown-key` | A key is unknown. Names are case-sensitive. |
| `config-duplicate-key` | A key is in one object two times. |
| `config-password-inline` | A key name contains `password`. |
| `config-image-invalid` | The image reference is bad, or the catalog does not know the name. |
| `config-mode-unsupported` | The mode is not one of the three. |
| `config-value-invalid` | Another value is wrong. |

A valid file with `switch-replace` gives `config-mode-unavailable` and exit code 20.
