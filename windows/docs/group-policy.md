# Group Policy and unattended migration

This page is for administrators who manage many Windows PCs.
It covers the policy keys, the Group Policy templates and the two engine commands for managed fleets.
Read the [IT administrator quick start](it-admin-quick-start.md) first.
Run a pilot on one recoverable PC before you use any of this on a fleet.

## Where the engine reads policy

The engine reads machine policy only, from `HKLM\SOFTWARE\Policies\<policyKey>`.
It never reads `HKCU`, because users can write their own hive.
Each brand has its own `policyKey` in `app/branding/<brand>/brand.json`:

| Brand | Policy key |
|---|---|
| `tunaos` | `HKLM\SOFTWARE\Policies\TunaOS\MediaWriter` |
| `wootc` | `HKLM\SOFTWARE\Policies\wootc` |
| `bluefin` | `HKLM\SOFTWARE\Policies\Bluefin\Installer` |
| `aurora` | `HKLM\SOFTWARE\Policies\Aurora\Installer` |
| `bazzite` | `HKLM\SOFTWARE\Policies\Bazzite\Installer` |

A `brand.json` file in `C:\wootc` cannot change the key.
The engine takes the key from the brand in its own binary.

## Policy values

| Name | Type | Effect |
|---|---|---|
| `DisableMigrate` | `REG_DWORD` 1 | The app shows "Move This Computer to a New System" as "Turned off by your organization." The engine refuses every install with `policy-migrate-disabled`. |
| `DisableWriteMedia` | `REG_DWORD` 1 | The app shows "Write a USB Installer" as "Turned off by your organization." It also refuses `tunaos-media-writer://` links. |
| `AllowedImages` | subkey with `REG_SZ` values | Each value is a catalog ID, its Bootables listing (`OWNER/ID`) or an exact image reference. The value names do not matter. The app offers only the matching images and hides the custom image field. It also refuses `tunaos-media-writer://build?bootables=` and `?system=` links. The engine refuses other images with `policy-image-not-allowed`. If no value has the right type, the engine offers no image. |
| `DefaultImage` | `REG_SZ` | The app selects this catalog ID or listing first. It ignores an image that it does not offer. |
| `DiskSizeGB` | `REG_DWORD` 20 to 2048 | The app hides the disk size control. The engine uses this size and refuses other sizes with `policy-disk-size`. |
| `BootstrapPublicKey` | `REG_SZ` | An Ed25519 public key as 64 hex characters. `assess --config` checks the signature file of a bootstrap config against it ([how](bootstrap-config.md#signature)). The engine takes the key only from this machine policy. A value of another type, length or encoding is ignored and listed in `invalid`, and counts as no key. |
| `ManagedInstall` | subkey | The settings for `install --managed`. See the next table. |

Values in the `ManagedInstall` subkey:

| Name | Type | Effect |
|---|---|---|
| `Enabled` | `REG_DWORD` 1 | Lets `install --managed` run. |
| `Image` | `REG_SZ` | A catalog ID, a listing or an exact image reference. It must pass `AllowedImages`. |
| `Username` | `REG_SZ` | The first Linux user name: up to 32 lowercase letters, digits, `-` or `_`, starting with a letter or `_`. The engine refuses `root`, `nobody`, `daemon`, `bin` and `sys` with `policy-managed-username-invalid`. |
| `Hostname` | `REG_SZ` | The Linux host name. Leave it empty to use the brand default. |
| `PasswordFile` | `REG_SZ` | The full path of a file with the first password on its first line. |
| `RebootPolicy` | `REG_SZ` | `defer` (the default) arms the move for the next restart. `now` restarts at once. |

Any nonzero `REG_DWORD` turns a flag on.
The engine ignores a value of the wrong type or range.
It lists the names of ignored values in the `invalid` field of `assess --json`.
If the engine cannot read a policy key that exists, it refuses to install.

Do not put a password in the registry.
Every user of the PC can read `HKLM\SOFTWARE\Policies`.

## Install the templates

The MSI puts the templates in `C:\Program Files\wootc Native\<brand>\PolicyDefinitions`.
You can also make them from a checkout:

```sh
python3 packaging/admx.py --brand tunaos --out build/policy
```

The output is `TunaOSMediaWriter.admx` and `en-US/TunaOSMediaWriter.adml`.
The file name is the policy key without its backslashes.

To use the templates in a domain, copy them to the central store:

1. Copy the `.admx` file to `\\<domain>\SYSVOL\<domain>\Policies\PolicyDefinitions\`.
2. Copy the `.adml` file to `\\<domain>\SYSVOL\<domain>\Policies\PolicyDefinitions\en-US\`.
3. Open the Group Policy editor and edit a computer policy.
4. Find the product name under `Computer Configuration\Administrative Templates`.

For one PC, copy the same files to `C:\Windows\PolicyDefinitions` and its `en-US` folder.
For Intune, import the ADMX file under the imported administrative templates.
You can also set the registry values with any tool that writes machine policy.

## The commands

The MSI puts the engine at `C:\Program Files\wootc Native\<brand>\bundle\wootc-engine.exe`.
A branded single-file build, such as `Bazzite-Installer.exe`, takes the same commands.

### `assess`

`assess [--image ID|LISTING|REF] [--json]` checks if this PC can move now.
It only reads; it never writes, arms or restarts anything.
Without `--image`, it uses the `ManagedInstall` image, then `DefaultImage`.
`assess --config FILE` checks a [bootstrap config](bootstrap-config.md) file and shows its plan.
`install --config FILE` installs from such a file only for `try` or `switch-keep` (without BitLocker) with `confirm-each`: a person confirms and types the password ([how](bootstrap-config.md#install-from-a-file)). It is unproven on real Windows hardware. `switch-replace` and `unattended` are not supported.
`assess --discover` and `install --discover` take the file from `\tunaos\bootstrap.json` on the one removable drive that has it; with none or with two, they fail with exit 30 (`config-not-found`, `config-multiple-found`); a `tunaos` that is not a folder or a `bootstrap.json` that is a link or not a regular file is `config-unreadable`. Unit tests only, unproven on real Windows hardware ([how](bootstrap-config.md#find-the-file-on-a-usb-stick)).

With `--json`, it writes one JSON object to standard output:

```json
{"schemaVersion":1,"state":"eligible","image":"dakota","reasons":[],
 "policy":{"source":"HKLM\\SOFTWARE\\Policies\\TunaOS\\MediaWriter","present":true,
  "disableMigrate":false,"disableWriteMedia":false,"allowedImages":["dakota"],
  "defaultImage":"","diskSizeGB":64,
  "managedInstall":{"enabled":true,"image":"dakota","username":"alice","hostname":"",
   "passwordFile":"C:\\ProgramData\\Org\\pw.txt","rebootPolicy":"defer"},
  "invalid":[]},
 "system":{"osVersion":"Windows 10.0.26100","isUefi":true,"bitLockerState":"off","...":"..."}}
```

`state` is `eligible` or `blocked`.
Each entry in `reasons` has a `code` and a `message`.
The checks are the same checks that an install makes before it writes data.
The check of hardware support needs the downloaded image, so the install makes that check later.

### `install --managed`

`install --managed [--password-stdin] [--json]` moves the PC with the settings of the `ManagedInstall` policy.
No flag can change the policy settings.
The engine refuses `--password`, `--image`, `--disk-size` and every other install flag together with `--managed`.

The engine gets the password in one of two ways:

- `--password-stdin` reads one line from standard input.
- The `PasswordFile` policy names a file on a local drive.

The engine reads `PasswordFile` only when SYSTEM or Administrators owns the file.
No other account can have a right to read it.
Otherwise the engine refuses with `policy-password-file-refused`.
Delete the file after the move.

With `--json`, the last line on standard output is one JSON object:

```json
{"schemaVersion":1,"state":"armed","reasonCode":"","retryable":false,"nextAction":"Restart the computer to start the migration."}
```

`state` is `armed`, `rebooting`, `blocked` or `failed`.
Progress lines go to standard error when you use `--json`.

The older command, `install --image … --username … --password …`, still works.
It also obeys `DisableMigrate`, `AllowedImages` and `DiskSizeGB`.
To install a custom image signed by your GitHub repository, use
`--signed-by owner/name[@branch]` for a keyless signature or
`--signed-by-key owner/name@branch:path --key-sha256 HEX` for a pinned cosign key.
The engine always checks the signature of an image in the catalog of the installer, also with `--managed`. The PC then needs access to `tuna-os.github.io`, `raw.githubusercontent.com` and the registry. See [custom-images.md](custom-images.md#images-in-the-catalog-of-the-installer).
Without these flags, an image that is not in the catalog and that `AllowedImages` does not allow must have the signature of the GitHub repository with its own name.
See [Custom images on Windows](custom-images.md).

## Exit codes

| Code | Meaning | Examples of `reasonCode` |
|---|---|---|
| 0 | Eligible, armed or restarting | — |
| 10 | Policy stops the move | `policy-migrate-disabled`, `policy-image-not-allowed`, `policy-managed-install-off`, `policy-password-missing`, `password-flag-refused` |
| 20 | This PC cannot move now | `installer-account`, `installer-not-elevated`, `bitlocker-unsupported`, `secure-boot-chain`, `disk-space`, `firmware-not-uefi` |
| 30 | The assessment or the install failed | `policy-unreadable`, `image-unknown`, `install-failed`, `reboot-failed` |

## Run as the signed-in user

The engine runs only as the signed-in Windows user, with administrator rights.
That user must be a local administrator.
This rule makes sure that the engine moves the profile of the correct person.

The engine refuses the SYSTEM account and every other account.
It gives exit code 20 with `installer-account`.
Without administrator rights, it gives exit code 20 with `installer-not-elevated`.

Most deployment tools run commands as SYSTEM by default.
Thus you must start the engine in the session of the user:

- **ConfigMgr or an RMM tool:** use a job that runs as the logged-on user, with elevation.
  A ConfigMgr program with "Install for user" does not get elevation.
- **Intune:** "Install behavior: User" runs without administrator rights.
  "Install behavior: System" runs as SYSTEM.
  Neither works directly. Use Intune to deliver a scheduled task, as below.
- **Scheduled task:** the task runs as the signed-in user, at logon, with the highest privileges.

## Example: scheduled task at logon

Deliver this script with any tool that runs as SYSTEM.
It registers a task for the signed-in user.
Change `$Engine` to the engine path on your PCs.

```powershell
$Engine = 'C:\Program Files\wootc Native\tunaos\bundle\wootc-engine.exe'
$User = (Get-CimInstance Win32_ComputerSystem).UserName
$Log = 'C:\ProgramData\MediaWriterManaged'
New-Item -ItemType Directory -Force -Path $Log | Out-Null
$Command = "& '$Engine' assess --json > '$Log\assess.json'; " +
    "if (`$LASTEXITCODE -eq 0) { & '$Engine' install --managed --json > '$Log\install.json' }"
$Action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -ExecutionPolicy Bypass -Command $Command"
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
$Principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Highest
Register-ScheduledTask -TaskName 'MediaWriterManagedMove' -Action $Action `
    -Trigger $Trigger -Principal $Principal -Force
```

The task runs `assess` first.
It runs `install --managed` only when `assess` gives exit code 0.
The password comes from the `PasswordFile` policy.

## Example: detection and requirement rules

Use `assess --json` in the same user context as the install.
Read the exit code:

- 0: the PC can move. Run the install.
- 10: policy stops the move. Change the policy, or leave the PC out.
- 20: the PC cannot move now. Read `reasons`, then fix the PC.
- 30: the check failed. Read `reasons` and run it again.

A detection script that runs as SYSTEM always gets exit code 20 with `installer-account`.
Thus a SYSTEM script must read the JSON file that the task wrote.
For example, it can read `C:\ProgramData\MediaWriterManaged\install.json` and look for `"state":"armed"`.

## Safety

- Pilot first. Move one recoverable PC, then a small group, then more.
- Make a backup of the user's data and the BitLocker recovery key before the move.
- Test the return to Windows and the uninstall on the pilot PC.
- Keep `RebootPolicy` at `defer` until the pilot passes. Then the user can save work before the restart.
