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
the pull request. On 2026-12-20, the first VM dispatch of
[`windows-e2e-msix.yml` on `main`](https://github.com/tuna-os/escape-hatch/actions/runs/50689000984)
had `e2e/native-shell` succeed and `e2e/e2e` fail; it did not complete a
full pass of the eight steps. On 2026-12-21, the second VM dispatch
([50775621352](https://github.com/tuna-os/escape-hatch/actions/runs/50775621352),
`main` at `ccbff901`) also passed `e2e/native-shell` and failed `e2e/e2e`;
the cause is unknown. On the same day, the third VM dispatch
([50845409857](https://github.com/tuna-os/escape-hatch/actions/runs/50845409857),
`main` at `7570abca`) passed item 1. The app then wrote no readiness marker
in 180 seconds. On 2026-12-22, a later VM dispatch
([51162146243](https://github.com/tuna-os/escape-hatch/actions/runs/51162146243))
got past that stop. It did the move and returned to Windows, and then
the uninstall in item 7 failed. The cause is not established. Items 4, 5
and 7 remain unproven. Items 6 and 8 remain not run. The
[test checklist](#test-checklist) gives the status of each step. The MSI
and the setup program stay the packages that persons install today.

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

Items 4, 5 and 7 also have a VM run. The workflow `windows-e2e-msix.yml`
("E2E MSIX (manual)", `workflow_dispatch` only) calls the hosted KVM E2E
with `msix_package` and `gui_install`. The guest installs the dev-signed
MSIX from the same bundle instead of the preview installer, starts the
shell through its package application id, and the engine elevates by
itself. The run prints one `PASS`, `FAIL` or `NOT RUN` line for each item,
with its number. The code is `tests/e2e/lib/msix.sh`. The nightly and the
release gate do not call it. With `usb_write` on, the workflow can also do
the write of item 6 on a virtual USB disk. No run has done this yet, so
item 6 is still not run.

1. **Trust and install.** Import `EscapeHatch-dev.cer` into Local
   Machine, Trusted People. Install the package with
   `Add-AppxPackage .\EscapeHatch.msix`. The package must show in
   Settings, Apps, with the name Escape Hatch and the publisher
   `CN=00398F6B-4DAD-4526-90A6-2903E9F842C0`.
   - Trust, install and the identity on a hosted runner: proven, run
     [47474207180](https://github.com/tuna-os/media-writer/actions/runs/47474207180). The family name is
     `EscapeHatch.EscapeHatch_fjygz19jrdjsa`.
   - The entry in Settings, Apps: not run.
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
   - Each installed file has a record or belongs to Windows, and an engine
     process runs only from the package folder: unproven. The install job
     has these checks, but no run has done them. The job tells if it saw
     an engine. It does not fail without one.
   - The app reads its bundle files: not run.
3. **Link.** Open `tunaos-media-writer://build?target=<a test target>`
   from a browser. The app must open with the link as its argument. The
   MSI gives the same result through its registry entry.
   - The link on a hosted runner (no browser): proven, run
     [47474207180](https://github.com/tuna-os/media-writer/actions/runs/47474207180). Windows gives the app the
     link as `tunaos-media-writer://build/?target=...`, with a slash
     after `build`. The app accepts that form.
   - The link from a browser: not run.
4. **Engine as administrator.** Start a move. The UAC prompt for
   `wootc-engine.exe` must show. The engine must run as administrator
   from the package folder under `WindowsApps`. This step tests
   `allowElevation`.
   - Not run. A hosted runner has no person to accept UAC, and the
     engine changes disks.
   - The engine as administrator from the package folder, in the VM E2E:
     unproven. Run
     [50689000984](https://github.com/tuna-os/escape-hatch/actions/runs/50689000984)
     and [50775621352](https://github.com/tuna-os/escape-hatch/actions/runs/50775621352)
     both failed in `e2e/e2e`; the second run's cause is unknown.
     Run [50845409857](https://github.com/tuna-os/escape-hatch/actions/runs/50845409857)
     stopped before this step.
     Run [51162146243](https://github.com/tuna-os/escape-hatch/actions/runs/51162146243)
     got past the readiness stop, did the move and returned to Windows.
     Its first recorded failure came later, in item 7. No person has
     read its `PASS` line for this item yet, so the item stays unproven.
     The test accepts the `runas` elevation of the engine
     (`ConsentPromptBehaviorAdmin=0`). It does not show the UAC prompt on
     the secure desktop, so the prompt itself stays a manual check.
5. **ESP and BCD.** Let the move write the boot files. The engine must
   write its state to `C:\wootc`. It must write the ESP entries and add
   the one-time BCD entry. The build without a package does the same.
   Restart. The
   computer must start the deployer one time, and then Windows again.
   - Not run by hand. This step needs a disposable disk and restarts.
   - The ESP and BCD write from the package, in the VM E2E: unproven. Run
     [50689000984](https://github.com/tuna-os/escape-hatch/actions/runs/50689000984)
     and [50775621352](https://github.com/tuna-os/escape-hatch/actions/runs/50775621352)
     both failed in `e2e/e2e`; the second run's cause is unknown.
     Run [50845409857](https://github.com/tuna-os/escape-hatch/actions/runs/50845409857)
     stopped before this step.
     Run [51162146243](https://github.com/tuna-os/escape-hatch/actions/runs/51162146243)
     got past the readiness stop, did the move and returned to Windows.
     Its first recorded failure came later, in item 7. No person has
     read its `PASS` line for this item yet, so the item stays unproven.
     The item reuses the Phase-1 and Phase-2 checks of the E2E.
6. **USB write.** In the USB installer mode, select a disposable USB
   device. The helper must ask for administrator rights, download the
   image and write the device. The device must start a test computer.
   - A physical USB device: not run. This is a manual check.
   - The write to a virtual USB disk, in the VM E2E: not run. Dispatch
     `windows-e2e-msix.yml` with `usb_write` on (it is off by default). The
     VM then gets a blank file as a removable USB disk. The installed app
     downloads a small installer that the signed Bootables catalog names, and
     writes it. The run prints `PASS` or `FAIL` for this item. A `FAIL` line
     names each claim that does not hold: `elevated-helper` (the helper runs
     as administrator from the package folder under `WindowsApps`),
     `only-virtual-disk` (each write names the virtual disk, and the first
     MiB of each other disk did not change) and `written-bytes` (the bytes on
     the disk are the image). `refuted` means that the run saw the opposite.
     `not-observed` means that the run has no result for the claim. Record
     the run id and the package version here when it passes.
   - The start of a computer from the written disk: not run. The VM E2E does
     not do this.
7. **Removal.** Remove the package in Settings. The package folder and
   the link scheme must go. `C:\wootc` stays: the uninstall flow of the
   app removes it, as for the MSI. Run that flow before you remove the
   package, and make sure that `C:\wootc` is gone.
   - Removal, the package folder and the link scheme on a hosted
     runner: proven, run [47474207180](https://github.com/tuna-os/media-writer/actions/runs/47474207180). The runner
     removes the package with `Remove-AppxPackage`, not in Settings.
   - The uninstall flow of the app: not run by hand.
   - The uninstall flow, then `Remove-AppxPackage`, in the VM E2E
     (`uninstall_check`): unproven. Run
     [50689000984](https://github.com/tuna-os/escape-hatch/actions/runs/50689000984)
     and [50775621352](https://github.com/tuna-os/escape-hatch/actions/runs/50775621352)
     both failed in `e2e/e2e`; the second run's cause is unknown.
     Run [50845409857](https://github.com/tuna-os/escape-hatch/actions/runs/50845409857)
     stopped before this step.
     Run [51162146243](https://github.com/tuna-os/escape-hatch/actions/runs/51162146243)
     reached this step and failed. The first recorded failure was
     "Uninstall: wootc.exe uninstall did not report success". The removal
     check of this item then failed too. The cause is not established.
     `C:\wootc\install` and `state.json` must be gone.
     `root.disk` stays under `C:\wootc\disks`, because the uninstall keeps
     the data of the user by default.
8. **Update.** Build the package with a higher version. Install it over
   the package from step 1. Look at the recovery tasks that the engine
   registered in step 5, and record their path. This step must fail
   today. See [Updates and the recovery
   tasks](#open-problems) under "Open problems".
   - Not run. This step needs the recovery tasks from step 5.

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

- **First VM dispatch failed before readiness.** Run
  [50689000984](https://github.com/tuna-os/escape-hatch/actions/runs/50689000984)
  on 2026-12-20 passed `e2e/native-shell` and failed `e2e/e2e`; no full VM
  pass is proven. MSIX activation hands off to the already-running Explorer,
  so `launch-gui.cmd` does not set drive-mode variables for this package.
  When readiness is missing, the activated shell's startup probe records its
  effective process environment; the runner uses that probe, not the staged
  machine registry values, to report `FAIL: checklist item 4` when drive mode
  did not reach the shell. After Phase 2 the native summary expects the
  packaged `Wootc.Shell.exe` under WindowsApps, which needs the engine's
  logon task to start it.
- **Second VM dispatch failed without an identified cause.** Run
  [50775621352](https://github.com/tuna-os/escape-hatch/actions/runs/50775621352)
  on 2026-12-21, `main` at `ccbff901`, passed `e2e/native-shell` and failed
  `e2e/e2e`. No cause is established; items 4, 5 and 7 remain unproven.
  Items 6 and 8 remain not run.
- **Third VM dispatch: the app was not ready in 180 seconds.** Run
  [50845409857](https://github.com/tuna-os/escape-hatch/actions/runs/50845409857)
  on 2026-12-21, `main` at `7570abca`, passed item 1 in the VM. The app then
  wrote no readiness marker in 180 seconds. A defect found by reading the
  code can cause this. The package held the tile pictures and the files of
  Windows, and `native-package.json` did not record them. The app and the
  engine refuse such a package, so the app could not connect to its engine.
  The code is now changed (see [How the app checks the
  package](#how-the-app-checks-the-package)). Run
  [51162146243](https://github.com/tuna-os/escape-hatch/actions/runs/51162146243)
  on 2026-12-22 got past this stop. When an MSIX run misses readiness
  again, a warning in the run gives the number of app and engine
  processes, the environment of the app and the names of the files with no
  record.
- **VM dispatch of 2026-12-22: the uninstall did not report success.** Run
  [51162146243](https://github.com/tuna-os/escape-hatch/actions/runs/51162146243)
  got past the readiness stop, did the move and returned to Windows. The
  first recorded failure was "Uninstall: wootc.exe uninstall did not report
  success". The removal check of item 7 then failed too. The cause is not
  established, because the run did not report the reason. The test now gives
  the uninstall 900 seconds, not 60. This is a precaution, not a proven fix.
  When the uninstall fails again, an error annotation in the run gives the
  exit code of the guest call and the last lines of the output. The `FAIL`
  line of item 7 names each claim that does not hold: `present` means that
  the thing is still there, and `not-observed` means that the test has no
  result for the claim. Items 4, 5 and 7 remain unproven until a person
  reads the `PASS` lines of a run.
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
- **State outside the package.** The app writes Linux state to
  `C:\wootc`. A full-trust program can write there from a package, but
  removal of the package does not remove that state. The app removes it
  in its own uninstall flow, as it does for the MSI.
- **Store approval.** `allowElevation` needs approval from Microsoft.
  The package cannot start the engine as administrator without it. This
  is a decision by Microsoft, not a build step. No person can prove it
  before a submission.
