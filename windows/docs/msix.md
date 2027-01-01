# The MSIX package

The MSIX is the package for the Microsoft Store. The Store listing uses
the name "Escape Hatch". Partner Center gave this identity to the
package:

- Package name: `EscapeHatch.EscapeHatch`
- Publisher: `CN=00398F6B-4DAD-4526-90A6-2903E9F842C0`

The package is a spike. On 2026-12-05, no person had installed it on a
test machine, and the Store had not accepted it. On the same day, a
hosted runner installed, started and removed it in run
[47474207180](https://github.com/tuna-os/media-writer/actions/runs/47474207180). On 2026-12-15, run
[49575804255](https://github.com/tuna-os/escape-hatch/actions/runs/49575804255) did the same steps again on the bundle of
the pull request.

On 2026-12-23, the VM run
[51233403302](https://github.com/tuna-os/escape-hatch/actions/runs/51233403302)
of `windows-e2e-msix.yml` on `main` at `6b645671` passed. It used the
dev-signed package, version `0.0.1.0`. This is an automated VM pass of
items 1, 2, 4, 5 and 7. It is not a full pass of the eight steps, and it
is not a pass by a person. Earlier VM runs failed (see
[Open problems](#open-problems)). Item 8 has an automated VM pass in a
different run,
[51466762036](https://github.com/tuna-os/escape-hatch/actions/runs/51466762036).
That run is also not a full pass of the eight steps, and not a pass by a
person. On 2026-12-24, run
[51642490883](https://github.com/tuna-os/escape-hatch/actions/runs/51642490883)
passed the write of item 6 on a virtual USB disk. The run also reported a
`PASS` for the start of a VM from that disk. An agent opened the picture of
that screen, and it shows the installer. A physical USB device
and a physical computer are not run.

On 2026-12-30, the VM run
[52735531385](https://github.com/tuna-os/escape-hatch/actions/runs/52735531385)
of `windows-e2e-msix.yml` on `main` started with package version
`0.0.1.0`. Item 8 updated it to `0.0.2.0` before the restart into the
deployer. `1 gui`, `2 gui`, `3 gui` and item 7 ran after that, on
`0.0.2.0`. The file `msix-package-version.txt` holds only the version of the
first install. The run reported `PASS` for items 1, 2, 4, 5, 7 and 8, and
for `2 gui` and `3 gui`. An agent opened the pictures of these two desktop
checks, and they show the results. `1 gui`, item 3 and item 6 are
`NOT_RUN`, so the entry in Settings, Apps stays not run. This is not a pass
by a person. The
[test checklist](#test-checklist) gives the status of each step. The MSI
and the setup program stay the packages that persons install today.

A later VM run on 2026-12-30,
[52806910813](https://github.com/tuna-os/escape-hatch/actions/runs/52806910813)
on `main`, passed. It also started with package version `0.0.1.0`, and
item 8 updated it to `0.0.2.0`. It reported `PASS` for items 1, 2, 4, 5, 7
and 8, and for `2 gui` and `3 gui`. `1 gui`, item 3 and item 6 are
`NOT_RUN`. It recorded the paths of both recovery tasks before and after
the update. This is not a pass by a person.

## What the package holds

The package holds the same files as the MSI bundle: the app, the engine,
the media helper and its two engines. The layout is the same. One file
is new: `Package.appxmanifest`. It names the package, and it asks
Windows for two rights:

- `runFullTrust`: the app and the engine are normal Windows programs.
- `allowElevation`: the engine and the helper must run as administrator.
  The engine makes disk partitions, writes the EFI system partition and
  changes the boot configuration. The helper writes to a USB device.

The manifest also declares the `tunaos-media-writer` link scheme. The
MSI writes this scheme to the registry. The MSIX cannot write to that
part of the registry, so the manifest declares it, and Windows registers
it for this package only.

The package holds no Group Policy templates. The MSI puts the templates
in `PolicyDefinitions` for administrators to copy. A Store package
installs for one user and cannot put files in that place.

## How the app checks the package

`native-package.json` records each file of the bundle and its SHA-256
digest. The app and the engine read all the files at the start. They refuse
a file that has no record. The package build adds the tile pictures to
`Assets`, so `build-msix.ps1` records them in its own copy of the manifest.
The build stops if the package holds any other file with no record.

Windows and the Store own five more files: `AppxManifest.xml`,
`AppxBlockMap.xml`, `AppxSignature.p7x`, `[Content_Types].xml` and
`AppxMetadata/CodeIntegrity.cat`. The app and the engine accept these files
with no record, but only in the package folder of this app under
`C:\Program Files\WindowsApps`. The checks of the owner, the access rules
and the links apply to these files too.

In that folder only, the app and the engine also read an access rule that
has a condition. They accept the rule if it gives no right to change files.
In all other places they refuse such a rule. Windows can put such rules on
the package folders. No run has measured this. The install job prints the
access rules.

## How the package differs from the MSI

| Point | MSI | MSIX |
|---|---|---|
| Install scope | The whole machine | One user |
| Install place | `C:\Program Files\wootc Native\<brand>\bundle` | A folder that Windows owns, with the package version in its name |
| Removal | The uninstall entry in Settings | Remove the package in Settings |
| Updates | Install the new MSI over the old one | The Store replaces the whole package |
| Signature | None today | The Store signs the package after it accepts it |

## Build the package

The workflow `MSIX spike (Store package)` builds the bundle for the
`tunaos` brand and packs it. The package and a development certificate
are in the run artifacts. On a Windows machine with the bundle built,
run:

```powershell
./shell/packaging/msix/build-msix.ps1 -BrandId tunaos `
  -PackageDirectory out/msix-bundle -OutputDirectory out/msix `
  -Version 0.0.0 -FileName EscapeHatch.msix
```

The script stamps the version into a copy of the manifest. The manifest
in the tree keeps version `0.0.0.0`. With no certificate given, the
script makes a certificate for that run only and signs with it.

Trust the `.cer` file on the test machine before you install the
package. That certificate is for tests only. It must never ship. The
Store signs the package that it gives to users, so the submitted
package needs no certificate from this repository.

## Test checklist

The package must pass all eight steps before the Store submission. Use
a clean Windows 11 VM, and make a snapshot first: the app changes disk
partitions.

The install job of the workflow does the steps that a hosted runner can
do. The script is `shell/packaging/msix/test-msix-install.ps1`. It writes
one `PASS`, `FAIL` or `NOT RUN` line for each check, and each line names
its step. A step that the runner cannot do prints `NOT RUN: manual
checklist item N`.

Each status below is "proven", "unproven" or "not run". A status is
"proven" only when a run id shows it.

Items 4, 5, 7 and 8 also have a VM run. The workflow
`windows-e2e-msix.yml` ("E2E MSIX") calls the hosted KVM E2E with
`msix_package` and `gui_install`. A person can dispatch it. A push to
`main` that changes the workflow file or `tests/e2e/lib/msix.sh` also
starts it, with the uninstall and update checks on and the USB write
off. The guest installs the dev-signed MSIX from the same bundle instead
of the preview installer, starts the shell through its package
application id, and the engine elevates by itself. The run prints one
`PASS`, `FAIL` or `NOT RUN` line for each item, with its number. Item 8
runs only on such a push, or when the input `update_check` is on.
In CI, read the results in the small artifact
`msix-results-<case>-<run id>-<attempt>`. It has `msix-checklist.txt`,
`msix-checklist-reasons.txt` (the reason of each line, the diagnostics of a
Settings check that could not be driven, and the recovery tasks of item 8),
`results.jsonl`, the installed package identity with its version and, with
`usb_write`, the USB write evidence and the picture of the screen of the
second VM (`screen.png`, or `screen.ppm` when the conversion fails).
The code is `tests/e2e/lib/msix.sh`. The nightly and the
Windows release gate do not call it. The run is evidence only: the
automatic app release ([`RELEASING.md`](../../RELEASING.md)) does not wait
for it, and a red run does not stop that release. With `usb_write` on,
the workflow can also do the write of item 6 on a virtual USB disk, and
then start a second VM from that disk. Run
[51642490883](https://github.com/tuna-os/escape-hatch/actions/runs/51642490883)
passed the write and the VM start (see item 6).

**What counts for the VM items** (decided in
[#927](https://github.com/tuna-os/escape-hatch/issues/927)): the checks run
in two passes. Pass 1 covers items 1 to 5, 7 and 8 in a VM with no person:
a GUI-driven VM check whose pictures someone has opened counts. Record it
with the date, the package version and the run id, and never call it a pass
by a person. Pass 2 is item 6 on a physical USB stick and a physical
computer. It stays unproven until it is done, and all eight steps still
must pass before the Store submission.

The VM run also checks items 1 to 3 on the desktop. These lines are
`1 gui`, `2 gui` and `3 gui`, and the pictures are `msix-gui-*.png` in the
results artifact:

- `1 gui`: opens Settings, Installed apps, searches for Escape Hatch and
  reads the entry. A `NOT RUN` line names the step that failed: `window`,
  `search-box`, `set-text` or `list-not-readable`.
- `2 gui`: opens Start with the keyboard, types the name, presses Enter,
  and looks for a new app process from the package folder with a window.
- `3 gui`: clicks a `tunaos-media-writer://build?target=...` link on a
  local page in Edge, accepts the browser prompt, and reads the link on the
  command line of the new app process.

A line is `FAIL` only when the desktop was driven and the result was wrong:
for `1 gui`, the list could be read and had no entry; for `2 gui`, Start
search showed the app; for `3 gui`, the browser prompt was accepted or an app
started. When the run could not drive or read the desktop, the line is
`NOT RUN` with a reason. So an app that is missing from Start search shows as
`NOT RUN`, and the picture tells why. These checks run after item 5 and close
what they start. With `update_check` on, they run on the updated package.

1. **Trust and install.** Import `EscapeHatch-dev.cer` into Local
   Machine, Trusted People. Install the package with
   `Add-AppxPackage .\EscapeHatch.msix`. The package must show in
   Settings, Apps, with the name Escape Hatch and the publisher
   `CN=00398F6B-4DAD-4526-90A6-2903E9F842C0`.
   - Trust, install and the identity on a hosted runner: proven, run
     [47474207180](https://github.com/tuna-os/media-writer/actions/runs/47474207180). The family name is
     `EscapeHatch.EscapeHatch_fjygz19jrdjsa`.
   - Trust in Local Machine, Trusted People, and install for the user, in
     the VM E2E: proven, run
     [51233403302](https://github.com/tuna-os/escape-hatch/actions/runs/51233403302).
   - Trust and install in the VM E2E, line `1`: `PASS`, run
     [52735531385](https://github.com/tuna-os/escape-hatch/actions/runs/52735531385)
     (2026-12-30), with package version `0.0.1.0`.
   - The entry in Settings, Apps: unproven. The line `1 gui` of the same run,
     on package version `0.0.2.0`, is `NOT_RUN`. The artifact does not record
     the reason. An agent opened `msix-gui-settings.png`: it shows Installed
     apps with an empty search box and the start of the list. No Escape Hatch
     entry is in view, so the picture does not show if the entry is there.
   - Line `1` of run
     [52806910813](https://github.com/tuna-os/escape-hatch/actions/runs/52806910813)
     (2026-12-30), with package version `0.0.1.0`: `PASS`.
   - Line `1 gui` of that run, on package version `0.0.2.0`: `NOT_RUN`, with
     the reason `step=search-box: the search box of Installed apps was not
     found`. An agent opened `msix-gui-settings.png`: it shows Installed apps
     with a "Search apps" box and the start of the list. No Escape Hatch entry
     is in view. The entry stays unproven.
   - The `1 gui` check was changed after that run to find the search box, and
     has not yet run.
2. **Start.** Start the app from the Start menu. The app window must
   open. The app then starts its engine to read the computer, so an
   engine process can run. It must be the `wootc-engine.exe` of the package
   folder. The app must find
   `native-package.json` and `Branding\brand.json` in the package folder.
   - Start and window on a hosted runner: proven,
     run [47474207180](https://github.com/tuna-os/media-writer/actions/runs/47474207180). The runner starts the app
     through its application id, not the Start menu. That run also saw no
     engine process. The package check in the app refused the package before
     the engine could start (see "Open problems"), so that result does not
     show a correct start.
   - Start through the application id, in the VM E2E: proven, run
     [51233403302](https://github.com/tuna-os/escape-hatch/actions/runs/51233403302).
     The app wrote its readiness marker.
   - Each installed file has a record or belongs to Windows, and an engine
     process runs only from the package folder: unproven. The install job
     has these checks, but no run has done them. The job tells if it saw
     an engine. It does not fail without one.
   - The app reads its bundle files: not run.
   - Start through the application id, line `2`: `PASS`, run
     [52735531385](https://github.com/tuna-os/escape-hatch/actions/runs/52735531385)
     (2026-12-30), with package version `0.0.1.0`.
   - Start from the Start menu, in the VM E2E: proven. The line `2 gui` of
     the same run, on package version `0.0.2.0`, is `PASS`. An agent opened
     its two pictures. `msix-gui-start-search.png` shows Escape Hatch as the
     best match of the search. `msix-gui-start-app.png` shows the app window.
     The window has the name `wootc`, not Escape Hatch.
   - Run
     [52806910813](https://github.com/tuna-os/escape-hatch/actions/runs/52806910813)
     (2026-12-30): line `2` is `PASS` with package version `0.0.1.0`, and line
     `2 gui` is `PASS` on `0.0.2.0`. An agent opened the two pictures of
     `2 gui`. They show Escape Hatch as the best match of the search, and then
     the app window with the name `wootc`.
3. **Link.** Open `tunaos-media-writer://build?target=<a test target>`
   from a browser. The app must open with the link as its argument. The
   MSI gives the same result through its registry entry.
   - The link on a hosted runner (no browser): proven, run
     [47474207180](https://github.com/tuna-os/media-writer/actions/runs/47474207180). Windows gives the app the
     link as `tunaos-media-writer://build/?target=...`, with a slash
     after `build`. The app accepts that form.
   - The link from a browser, in the VM E2E: proven, run
     [52735531385](https://github.com/tuna-os/escape-hatch/actions/runs/52735531385)
     (2026-12-30), with package version `0.0.2.0`. The line `3 gui` is
     `PASS`. An agent opened `msix-gui-browser-link.png`: it shows the test
     page in Edge, and the app with "Opened from a link" and the TunaOS
     GNOME image.
   - The line `3` of that run (the link without a browser) is `NOT_RUN`. The
     VM run does not repeat the check of the hosted runner. The run reports
     this line at its end, after the update to `0.0.2.0`.
   - Run
     [52806910813](https://github.com/tuna-os/escape-hatch/actions/runs/52806910813)
     (2026-12-30): line `3 gui` is `PASS` with package version `0.0.2.0`. An
     agent opened `msix-gui-browser-link.png`: it shows the test page in Edge,
     and the app with "Opened from a link" and the TunaOS GNOME image. Line
     `3` is `NOT_RUN`, with the reason that the link without a browser is
     proven on a hosted runner and is not repeated in the VM.
4. **Engine as administrator.** Start a move. The UAC prompt for
   `wootc-engine.exe` must show. The engine must run as administrator
   from the package folder under `WindowsApps`. This step tests
   `allowElevation`.
   - The engine as administrator from the package folder, in the VM E2E:
     proven, run
     [51233403302](https://github.com/tuna-os/escape-hatch/actions/runs/51233403302).
     `wootc-engine.exe` ran elevated (high integrity) from the package
     folder under `C:\Program Files\WindowsApps`. The app started
     unelevated.
   - The UAC prompt on the secure desktop: not run. The VM E2E accepts the
     `runas` elevation of the engine (`ConsentPromptBehaviorAdmin=0`) and
     does not show the prompt. A hosted runner has no person to accept it,
     so the prompt stays a manual check.
   - Line `4` of run
     [52735531385](https://github.com/tuna-os/escape-hatch/actions/runs/52735531385)
     (2026-12-30), with package version `0.0.1.0`: `PASS`, also with no
     secure-desktop prompt.
   - Line `4` of run
     [52806910813](https://github.com/tuna-os/escape-hatch/actions/runs/52806910813)
     (2026-12-30), with package version `0.0.1.0`: `PASS`, with no
     secure-desktop prompt. The prompt stays not run.
5. **ESP and BCD.** Let the move write the boot files. The engine must
   write its state to `C:\wootc`. It must write the ESP entries and add
   the one-time BCD entry. The build without a package does the same.
   Restart. The
   computer must start the deployer one time, and then Windows again.
   - Not run by hand. This step needs a disposable disk and restarts.
   - The ESP and BCD write from the package, in the VM E2E: proven, run
     [51233403302](https://github.com/tuna-os/escape-hatch/actions/runs/51233403302).
     The packaged engine wrote the `C:\wootc` state, the ESP entries and the
     one-time BCD entry. The VM started the deployer one time and returned
     to Windows. The item reuses the Phase-1 and Phase-2 checks of the E2E.
   - Line `5` of run
     [52735531385](https://github.com/tuna-os/escape-hatch/actions/runs/52735531385)
     (2026-12-30): `PASS`. The boot files were written with package version
     `0.0.1.0`. The package was updated to `0.0.2.0` before the restart, so
     the deployer boot and the return to Windows came after the update.
   - Line `5` of run
     [52806910813](https://github.com/tuna-os/escape-hatch/actions/runs/52806910813)
     (2026-12-30): `PASS`. The boot files were written with package version
     `0.0.1.0`, and the deployer boot and the return to Windows came after the
     update to `0.0.2.0`.
6. **USB write.** In the USB installer mode, select a disposable USB
   device. The helper must ask for administrator rights, download the
   image and write the device. The device must start a test computer.
   - A physical USB device: not run. This is a manual check.
   - Line `6` of run
     [52735531385](https://github.com/tuna-os/escape-hatch/actions/runs/52735531385)
     (2026-12-30): `NOT_RUN`. That run did no USB write. It reports this line
     at its end, after the update from `0.0.1.0` to `0.0.2.0`.
   - Line `6` of run
     [52806910813](https://github.com/tuna-os/escape-hatch/actions/runs/52806910813)
     (2026-12-30): `NOT_RUN`, with the reason `manual: no USB stick in the VM,
     and the write was not requested`. The run reports this line at its end,
     after the update from `0.0.1.0` to `0.0.2.0`.
   - The write to a virtual USB disk, in the VM E2E: proven, run
     [51642490883](https://github.com/tuna-os/escape-hatch/actions/runs/51642490883)
     (2026-12-24), with package version `0.0.1.0`. The backup GPT was moved to
     the end of the disk, as described below: the run accepted the three changed
     header fields, and with them set back the hash of the disk was the hash of
     the image (`usb-gpt-relocated:`). Dispatch
     `windows-e2e-msix.yml` with `usb_write` on (it is off by default). The
     VM then gets a blank file as a removable USB disk. The installed app
     downloads a small installer that the signed Bootables catalog names, and
     writes it. The run prints `PASS` or `FAIL` for this item. A `FAIL` line
     names each claim that does not hold: `elevated-helper` (the helper runs
     as administrator from the package folder under `WindowsApps`),
     `only-virtual-disk` (each write names the virtual disk, and the first
     MiB of each other disk did not change) and `written-bytes` (the bytes on
     the disk are the image, or differ only by the GPT relocation below).
     `refuted` means that the run saw the opposite. `not-observed` means
     that the run has no result for the claim. For `elevated-helper`,
     `refuted` means that a value that the run read contradicts the claim.
     `not-observed` means that no value contradicts it, but the run could
     not read all of them. The run reads such a helper again for about 10
     seconds. Both results are a `FAIL`. The `FAIL` line then shows what the
     run read of the helper: the integrity level, the elevation, the read
     error, the kind of account and the path.
     Run [51290191789](https://github.com/tuna-os/escape-hatch/actions/runs/51290191789)
     tried the write and reported `written-bytes=refuted`. A run now also
     records the result that the app showed (`usb-ui:`), and which 1 MiB
     chunks of the disk differ and the partitions that they overlap
     (`usb-diff:`).
     Run [51335372496](https://github.com/tuna-os/escape-hatch/actions/runs/51335372496)
     recorded them: 1 of 2116 chunks differs, the first MiB of the disk, and
     the app reported a successful write. The cause was not known then. A run
     now also records the bytes that differ in the first MiB, with the name of
     the field or the partition (`usb-diff-bytes:`). The `FAIL` line has a
     short form. These lines do not change the verdict.
     Run [51377714202](https://github.com/tuna-os/escape-hatch/actions/runs/51377714202)
     (2026-12-23, `main`) failed in the Passthrough check of the boot output.
     The boot line that matched is not known, and the run is not recorded as
     a pass for this item.
     Run [51453832544](https://github.com/tuna-os/escape-hatch/actions/runs/51453832544)
     (2026-12-23, `main`) is a FAIL: `written-bytes=refuted`. It showed the
     cause. In the image range, 10 bytes differ, all in the primary GPT header:
     - The header CRC (bytes 528-531) became the CRC of the changed header.
     - The backup LBA (bytes 544-546) was `0x421a5f`, the last sector of the
       image. It became `0xffffff`, the last sector of the 8 GiB disk.
     - The last usable LBA (bytes 560-562) was `0x421a20`. It became
       `0xffffc0`. It moved by the same number of sectors as the backup LBA.

     The helper has no code that edits a GPT, and it compares the disk with
     the image before it asks Windows to read the partition table again. So
     the inference is that Windows moved the backup GPT to the end of the
     larger disk after the write. No run has shown which program did it.
     The check now accepts this one change and no other. The three fields must
     agree with the size of the disk, and a valid backup header and entry array
     must be at its end. The hash of the disk, with only those three fields set
     back to the values in the image, must be the hash of the image
     (`usb-gpt-relocated:`). The `PASS` line then names the three fields. Any
     other changed byte is still a `FAIL`.
     Run [51520560207](https://github.com/tuna-os/escape-hatch/actions/runs/51520560207)
     (2026-12-24, `main`) is a FAIL: `elevated-helper=refuted`.
     `only-virtual-disk` and `written-bytes` were not among the failing
     claims. The cause is not known, because the run did not show what it
     read of the helper. An incomplete read is possible, but it is not proven.
     The `written-bytes` claim held in that run, but the item did not pass.
   - The start of a VM from the written virtual USB disk, in the VM E2E:
     proven. Run
     [51642490883](https://github.com/tuna-os/escape-hatch/actions/runs/51642490883)
     (2026-12-24), with package version `0.0.1.0`, reported a `PASS` for
     `checklist item 6 boot`. An agent opened `msix-usb-boot/screen.ppm` of
     that run: it shows the language page of the installer.
     Run
     [51669859323](https://github.com/tuna-os/escape-hatch/actions/runs/51669859323)
     (2026-12-24, `main`), with package version `0.0.1.0`, also reported a
     `PASS` for `checklist item 6` and `checklist item 6 boot`. An agent
     opened `msix-usb-boot/screen.ppm` of that run: it shows the language
     list of the installer. The run as a whole ended in failure. In its
     `msix-checklist.txt`, item 5 is `FAIL`, so it is not a pass of item 5.
     Items 3 and 8 are `NOT_RUN`.
     With `usb_write` on, after the disk leaves the Windows VM, a
     second disposable VM starts with only that disk, as removable USB
     storage. It runs on a snapshot, so the written bytes do not change. It
     has no network and no Secure Boot. The run prints a separate line,
     `checklist item 6 boot`, with `PASS` or `FAIL`. A `PASS` needs a report
     from inside the started system that the installer process
     (`os-installer`) runs. QEMU gives systemd a small probe unit for this
     report, and nothing on the disk is edited. The probe knows only the
     Arkane Linux installer. Firmware or boot menu output is not sufficient.
     `installer-start=refuted` means that the system started and the
     installer did not. `not-observed` means that there is no report. When
     the second VM is killed or crashes, or the check does not finish, the run
     counts it as a runner fault and not as a product fault. The
     serial output and a picture of the screen are in the run artifacts
     (`msix-usb-boot/`). Mark the start as proven when a person or an agent
     has opened the picture of a passed run and it shows the installer.
   - A physical computer that starts from a physical stick: not run. This is a
     manual check.
7. **Removal.** Remove the package in Settings. The package folder and
   the link scheme must go. `C:\wootc` stays: the uninstall flow of the
   app removes it, as for the MSI. Run that flow before you remove the
   package, and make sure that `C:\wootc` is gone.
   - Removal, the package folder and the link scheme on a hosted
     runner: proven, run [47474207180](https://github.com/tuna-os/media-writer/actions/runs/47474207180). The runner
     removes the package with `Remove-AppxPackage`, not in Settings.
   - The uninstall flow, then `Remove-AppxPackage`, in the VM E2E
     (`uninstall_check`): proven, run
     [51233403302](https://github.com/tuna-os/escape-hatch/actions/runs/51233403302).
     No registration, package folder or link handler stayed.
     `C:\wootc\install` and `state.json` were gone. `root.disk` stays under
     `C:\wootc\disks`, because the uninstall keeps the data of the user by
     default.
   - Line `7` of run
     [52735531385](https://github.com/tuna-os/escape-hatch/actions/runs/52735531385)
     (2026-12-30), with package version `0.0.2.0`: `PASS`.
   - Line `7` of run
     [52806910813](https://github.com/tuna-os/escape-hatch/actions/runs/52806910813)
     (2026-12-30), with package version `0.0.2.0`: `PASS`.
   - The uninstall flow of the app by hand: not run.
   - The removal in Settings: not run.
8. **Update.** Build the package with a higher version. Do steps 1 to 4
   again, and let the move of step 5 write the boot files. Install the
   higher version while the move is armed, before the restart: the engine
   removes the recovery tasks after a healthy first boot. Record the path
   of both recovery tasks before and after the update. After the update,
   one package must be registered, at the higher version. Both tasks must
   still point at `C:\wootc\install\wootc.exe`, and the hash of that file
   must match `armed.json`. Then start the app again.
   See [Updates and the recovery tasks](#open-problems) under "Open
   problems".
   - Not run by hand.
   - Line `8` of run
     [52735531385](https://github.com/tuna-os/escape-hatch/actions/runs/52735531385)
     (2026-12-30): `PASS`. The run installed version `0.0.2.0` over
     `0.0.1.0`. It does not show the task paths before the update. Line `8`
     does not show a new start of the app. The lines `2 gui` and `3 gui` of
     the same run show it: after the update and the return to Windows, each
     started a new app process from the package folder, at `0.0.2.0`. These
     are VM desktop checks, not a start by hand.
   - Line `8` of run
     [52806910813](https://github.com/tuna-os/escape-hatch/actions/runs/52806910813)
     (2026-12-30): `PASS`. The run installed version `0.0.2.0` over `0.0.1.0`
     while the move was armed. It recorded these tasks, each with one action:

     | Task | Before the update | After the update |
     |---|---|---|
     | `wootc-recovery` | `C:\wootc\install\wootc.exe recover --startup` | `C:\wootc\install\wootc.exe recover --startup` |
     | `wootc-recovery-prompt` | `C:\wootc\install\wootc.exe recover --prompt` | `C:\wootc\install\wootc.exe recover --prompt` |

     The hash of that file matched `armed.json`. Line `8` does not show a new
     start of the app. The lines `2 gui` and `3 gui` of the same run show it,
     at `0.0.2.0`. These are VM desktop checks, not a start by hand.
   - The update in the VM E2E (`update_check`, off by default): proven, run
     [51466762036](https://github.com/tuna-os/escape-hatch/actions/runs/51466762036).
     The run installed version `0.0.2.0` over `0.0.1.0` while the move was
     armed. A pass of this check requires all of these:
     - Exactly one package is registered, for the user and for the whole
       machine, at `0.0.2.0`.
     - Both recovery tasks point at `C:\wootc\install\wootc.exe`.
     - The hash of that file matches `armed.json`.

     The run then continued through the deployer boot and the return to
     Windows (item 5 is also a required result). The basis for "proven" is
     that the run was green and its package artifact holds the update package.
     With the update on, the harness cannot be green unless item 8 passed.

     Three earlier runs failed before this pass.
     Run [51313880331](https://github.com/tuna-os/escape-hatch/actions/runs/51313880331)
     (2026-12-23) failed in the install session, before the update check.
     Run [51329034694](https://github.com/tuna-os/escape-hatch/actions/runs/51329034694)
     (2026-12-23), on the branch of PR #723, failed in the uninstall flow.
     Run [51377714202](https://github.com/tuna-os/escape-hatch/actions/runs/51377714202)
     (2026-12-23), on `main`, failed because the scan of the Phase-2 boot
     output reported an unrecoverable error. The annotations of the run did
     not record the line that matched, so the cause is not established.

     Both packages come from the same bundle. Each package has its own
     run-only certificate. The test closes the app first, so it restarts
     Windows itself with the command that the engine uses. It does not use
     the restart button.
     The check of item 8 now also reads both recovery tasks before the
     update, and requires the same path and arguments as after it. Run
     52806910813 shows this (see its line `8` above). The check does not start
     the app again. In a run that has the desktop checks, `2 gui` and `3 gui`
     start the app after the update (see the line `8` of run 52735531385
     above).
     Without `update_check`, the run prints `NOT RUN` for this item.

## The package in a release

`release.yml` builds `EscapeHatch.msix` and keeps it as the workflow artifact
`TunaOS-Media-Writer-Windows-x64-msix`; it is not attached to the GitHub
Release (#308). `release.yml` calls
the workflow with `store_package`. The script then makes the package with
`-Unsigned`. It makes no certificate. The Store signs the package after it
accepts it.

A person cannot install this package. On 2026-12-15, the
`EscapeHatch.msix` of `media-writer-v0.11.0` had no `AppxSignature.p7x`
file, and `osslsigncode verify` found no signature. Windows does not
install a package with no signature. App Installer says "Ask the
developer for a new app package". For this reason, the Download table in
`README.md` does not link to the package. The table links only to the MSI.

The `release-first-run` job of the workflow downloads the files that
`README.md` links to from the latest release. It records the Authenticode
state of the MSI and the MSIX. It also tries to install the MSIX with no
certificate trusted first, as a person would. The job fails when an MSIX
with no trusted signature installs, or when `signing.json` gives a state
that the MSI does not have. The signature state alone never fails the
job, because it changes when the owner signs the packages.

On 2026-12-15, run [49575804255](https://github.com/tuna-os/escape-hatch/actions/runs/49575804255) checked
`media-writer-v0.11.0`. `Get-AuthenticodeSignature` gave `NotSigned` for
the MSI and for the MSIX. `Add-AppxPackage` refused the MSIX with
`0x800B0100`, "No signature was present in the subject".

The workflow stops when the package is in the workflow artifact
`TunaOS-Media-Writer-Windows-x64-msix`, not the GitHub Release. The submission to
the Store is a manual step. It needs the Partner Center account of the
owner. `RELEASING.md` gives the steps.

## Open problems

- **History: four VM runs failed before the first pass.** Runs
  [50689000984](https://github.com/tuna-os/escape-hatch/actions/runs/50689000984)
  (2026-12-20),
  [50775621352](https://github.com/tuna-os/escape-hatch/actions/runs/50775621352)
  and
  [50845409857](https://github.com/tuna-os/escape-hatch/actions/runs/50845409857)
  (2026-12-21) failed in `e2e/e2e`. In the third run, the app wrote no
  readiness marker in 180 seconds. A defect found by reading the code can
  cause this: the package held files that `native-package.json` did not
  record, and the app refuses such a package. The code is now changed (see
  [How the app checks the package](#how-the-app-checks-the-package)). Run
  [51162146243](https://github.com/tuna-os/escape-hatch/actions/runs/51162146243)
  (2026-12-22) did the move, and then the uninstall did not report success.
  The cause of that failure is not established. Run
  [51233403302](https://github.com/tuna-os/escape-hatch/actions/runs/51233403302)
  (2026-12-23) later passed.
- **Updates and the recovery tasks.** An update replaces the package
  folder. The recovery tasks do not point into that folder. When the
  engine arms a move, it copies itself to `C:\wootc\install` first. It
  registers the tasks against that copy. The copy stays in place across
  an update. Recovery runs only when the hash of the copy matches the
  recorded hash. While a move is in progress, the engine checks the
  tasks at each recovery start. A recovery start is a boot or a logon.
  The engine registers a task that is missing. It replaces a task that
  points at the wrong file. It does not replace a task that differs in
  any other field. Such a task is not its own. The engine reports it
  and leaves it in place. The check runs at the next boot or logon
  after a change, not at update time. A task that points at a missing
  file cannot start the engine. Its repair waits for the next start of
  the other task, or for a retry from the app.
- **The recorded app path after an update.** `armed.json` records the path
  of the app when the engine arms the move. For the MSIX, that path has the
  package version in it, and an update replaces the folder. The logon task
  opens the app at that path when it offers Continue. After an update, it
  cannot find the app there and does not open it. This comes from reading
  the code (`app/logon_open.go`); no run has shown it. The check of item 8
  does not cover it. The task `wootc-logon-open` of an install from a
  standard account names the same path and has the same limit
  ([ADR 0006](adr/0006-standard-account-prompt-count.md)).
- **State outside the package.** The app writes Linux state to
  `C:\wootc`. A full-trust program can write there from a package, but
  removal of the package does not remove that state. The app removes it
  in its own uninstall flow, as it does for the MSI.
- **Store approval.** `allowElevation` needs approval from Microsoft.
  The package cannot start the engine as administrator without it. This
  is a decision by Microsoft, not a build step. No person can prove it
  before a submission.
