# wootc End-to-End Tests

Automated testing using [dockur/windows](https://github.com/dockur/windows) — Windows
running inside a Docker container via QEMU. Tests verify the full wootc
pipeline: Windows setup → one-shot wubildr chainload → deployer → bootc
system boot.

The Windows 11 VM uses UEFI Secure Boot and a TPM 2.0 emulator. The harness
verifies those features and KVM acceleration from QEMU's command line before
it waits for installation.

`WOOTC_E2E_GN_BACKEND=bootc` (the `graduate_backend` input of
`windows-e2e-nightly.yml`) makes the `--phase3` Graduate step run with
`WOOTC_GN_BACKEND=bootc`; it needs `--phase3`, and the run fails unless the
progress log shows that path. The default is `auto`. See
[ADR 0001](../../../docs/adr/0001-replace-fisherman-recipe-path.md).

## Architecture

```
┌──────────────────────────────────────────────────────┐
│ docker compose up -d                                  │
│                                                       │
│  dockur/windows container                             │
│  ┌──────────────────────────────────────────────┐    │
│  │ QEMU VM (Windows 11)                          │    │
│  │                                               │    │
│  │  1. Windows boots (auto-install via answer)   │    │
│  │  2. Dockur copies ./oem to C:\\OEM             │    │
│  │  3. SYSTEM task installs QEMU Guest Agent       │    │
│  │  4. QGA runs setup and exposes logs             │    │
│  │  5. Setup creates root.disk and BCD entry       │    │
│  │  6. Reboot → wubildr → deployer initramfs       │    │
│  │  7. Deployer pulls image, runs fisherman        │    │
│  │  8. Reboot → installed Phase 2 Linux            │    │
│  │                                               │    │
│  │  QEMU serial console: $STORAGE/qemu.pty       │    │
│  │  QEMU monitor: $STORAGE/qemu.monitor          │    │
│  │  VNC: port 5900                                │    │
│  │  QGA: /run/shm/qga.sock (private virtio channel)│   │
│  └──────────────────────────────────────────────┘    │
│                                                       │
│  Shared volumes:                                       │
│    ./oem:/oem:ro         — local setup + boot payload  │
│    ./storage:/storage    — VM disk + QEMU artifacts    │
└──────────────────────────────────────────────────────┘
```

## Quick Start

```bash
# On any Linux machine with KVM:
curl -sSL https://raw.githubusercontent.com/tuna-os/wootc/main/tests/e2e/setup-kvm-runner.sh | bash
cd tests/e2e && ./run-e2e.sh

# Or test a specific image:
./run-e2e.sh ghcr.io/tuna-os/bonito:gnome
```

To avoid re-downloading the multi-gigabyte installer, keep a pristine Windows
ISO at `tests/e2e/iso-cache/windows-11.iso`. The runner makes a separate,
copy-on-write working copy at `storage/custom.iso`, so Dockur cannot alter the
cache. A different cache location can be selected with:

```bash
WOOTC_WINDOWS_ISO=/srv/iso/windows-11.iso ./run-e2e.sh --skip-build
```

## Manual Setup

```bash
# Clone with submodules
git clone --recurse-submodules https://github.com/tuna-os/wootc.git
cd wootc

# Install prerequisites
# The QGA client uses only Python's standard library.

# Build the deployer initramfs
podman build -f payload/deployer/Containerfile -t wootc-deployer .
mkdir -p payload/deployer/out tests/e2e/wootc-files/grub
podman run --rm --entrypoint /bin/cat localhost/wootc-deployer \
    /out/deployer-initramfs.img > payload/deployer/out/deployer-initramfs.img
podman run --rm --entrypoint /bin/cat localhost/wootc-deployer \
    /out/deployer-vmlinuz > payload/deployer/out/deployer-vmlinuz
cp payload/deployer/out/deployer-vmlinuz tests/e2e/wootc-files/
cp payload/deployer/out/deployer-initramfs.img tests/e2e/wootc-files/
cp /path/to/wubildr.efi tests/e2e/wootc-files/
cp app/grub/*.cfg tests/e2e/wootc-files/grub/

# Run the e2e test (~30-45 minutes)
cd tests/e2e && ./run-e2e.sh
```

## Prerequisites

- Linux host with KVM support (`/dev/kvm` accessible)
- Docker or Podman
- At least 8 GB RAM available
- At least 80 GB free disk space
- `tests/e2e/wootc-files/wubildr.efi`: the custom GRUB core image with its
  embedded NTFS bootstrap configuration. A stock `grubx64.efi` cannot replace it.

## Test Steps (automated by run-e2e.sh)

1. Stage the local OEM payload and start dockur/windows.
2. Wait for the unattended Windows install. During `specialize`, the answer
   file creates a one-shot SYSTEM task; at the first automatic desktop logon it
   installs the cached QEMU Guest Agent MSI and starts the agent service.
3. The runner waits for QGA and uses its private virtio-serial channel to run
   PowerShell as SYSTEM, retrieve `C:\OEM` logs, and invoke `setup-wootc.ps1`.
   No guest networking, SMB, WinRM, or Windows password is needed.
4. `setup-wootc.ps1` runs from that OEM payload and:
   - Create C:\wootc\disks\root.disk (2GB sparse, enough for test)
   - Copy deployer kernel, initramfs, and wubildr.efi from C:\OEM
   - Install wubildr to the ESP and add a one-shot BCD entry
   - Configure Windows to boot wootc once
4. Monitor qemu.pty for deployer progress:
   - "[wootc] Searching for /wootc/disks/root.disk..."
   - "fisherman: Partitioning disk"
   - "Deploying image"
   - "Installation complete!"
6. Re-arm the one-shot BCD entry through QGA and verify the installed Phase 2
   Linux system boots, then verify the entry returns to Windows through QGA.

## Secure Boot `db` axis (#322)

`WOOTC_E2E_FIRMWARE_DB` sets the Microsoft third-party CAs in the VM's
Secure Boot `db`. Use `2011`, `2023`, `both` or `none`. Leave it empty to
keep the stock Dockur firmware, which has both CAs.

- Before QEMU starts, `firmware-db.py build` writes the cell into
  `storage/windows_secure.vars`. Each cell keeps the Windows CAs, so
  Windows still boots. This step needs `virt-fw-vars`
  (`pip install virt-firmware`).
- After Windows starts, the harness reads `db` with `Get-SecureBootUEFI`.
  `firmware-db.py grade` then checks it against the cell. If the host file
  had no effect, the run fails here.
- The shim is dual-signed, so the `2011`, `2023` and `both` cells must
  each finish a full cycle.
- `none` is the default on Secured-core PCs, and no shim can start there.
  This cell needs `--gui-install`. It passes only when the app refuses
  with its Secure Boot message, and `wootc.exe status`, the BCD and the
  drives show that nothing was written.

## Own-kernel boot (#717)

`WOOTC_E2E_OWN_KERNEL=1` checks that a composefs image with Secure Boot off
starts its own kernel, from the "(own kernel, experimental)" menu entry, on a
normal Phase 2 boot. It is off by default. In CI,
`windows-e2e-own-kernel.yml` runs it once a week (Wednesday), and you can also
dispatch it. No matrix cell or release gate starts it.

Run 51558714042 proved the firmware seeding with the real VM image, and Windows
said that Secure Boot is off. Run 51560840500 completed the normal Phase 2 cycle
up to this check. Both runs then failed, because the menu had no own-kernel
entry. The 512 MiB EFI system partition (ESP) had 187781120 bytes (179 MiB)
free, and the space rule of `wootc-cfs-boot` asked for more than that. The rule
now asks for the kernel and 16 MiB. The test now uses a 1024 MiB ESP and a full
Windows install.

Runs 51584202281, 51605389387, 51586969563 and 51607343303 failed at the Secure
Boot check: `Confirm-SecureBootUEFI` returned `True`, so the boot of the entry
was not tried. All four runs did a full Windows install. When Dockur 6.02 starts
one, it deletes `*.rom` and `*.vars` from storage and copies the stock
variables, with Secure Boot on. The harness now mounts a template with Secure
Boot off, and turns Secure Boot off again after the install if it is still on.

Run 51630944388 (`main` at `8d7c5494`) had the second step and no template
mount. It got past the Secure Boot check after a full install. Then the
own-kernel boot check failed: `the kernel file is 'deployer-vmlinuz', not the
image's own (bootc_composefs-*-vmlinuz)`.

Run 51644592873 (`main` at `b200b5cb`, `dakota:stable`) has both steps. It got
past the Secure Boot check after a full Windows install, and the menu had the
own-kernel entry. But the Linux that booted ran `EFI/wootc/deployer-vmlinuz`
too. It is not recorded which step turned Secure Boot off. This run did not
prove the boot of the own-kernel entry, and the cause of its failure is unknown.

Run 51646815457 failed: the harness selected the entry, and the check still did
not get the image's own kernel. One possible cause: the harness named the entry
by its title in `default`, and GRUB can read a title character such as `>` as a
submenu path and then start entry 0. The entry then got the fixed id
`wootc-own-kernel`, and the harness selects it by that id.

Run 51674103839 passed: in a hosted VM with Secure Boot off, the own-kernel
entry, selected by the id `wootc-own-kernel`, booted the image's own kernel. One
of its modules loaded, the menu went back to `set default=0` and Windows
returned. `Confirm-SecureBootUEFI` returned `False` after the install, before any
second edit. The pass fits the title explanation above, but the cause was not
confirmed.

Run 51680274463 (`main` at `9f21eac8`, which still selected the entry by its
title) failed the check of the selected entry. All three menus read back with `set
default='Bluefin (own kernel, experimental)'`, but GRUB highlighted `*Bluefin`,
printed ``Booting `Bluefin'`` and started `deployer-vmlinuz`. Fedora's GRUB
(`grub-core/normal/menu.c`) first matches the ids up to the first space of the
value, and an entry without `--id` has its title as its id. So that value
selects the entry `Bluefin`. The fixed id does not depend on the title. A choice
by hand in the menu does not use the title.

Run 51737720245 (`main` at `83745647`, `dakota:stable`) passed by its logs;
pictures were not looked at. `Confirm-SecureBootUEFI` returned `False` before any
second edit. GRUB highlighted `*Bluefin (own kernel, experimental)` and started
it after its countdown, so this run used the default. Kernel 7.3.9 of the image
ran, the module `dummy` loaded, the try was cleared, the menu went back to
`set default=0` and Windows returned. The serial log does not have the two GRUB
lines that the harness adds.

After "Replace Windows" the native system can also have an own-kernel entry. It
is off by default. A tester turns it on with the file
`EFI/wootc/native-own-kernel` on the ESP
([steps](../../docs/systemd-boot.md#the-own-kernel-entry-experimental)), with
Secure Boot off. It can be selected and is not the default. It has unit tests
only, and no VM run has booted it. A VM run is necessary before it can be on by
default.

`WOOTC_E2E_OWN_KERNEL=1` with `--gui-install --replace-windows` can test this
entry (not run). To start it in CI, dispatch `windows-e2e-own-kernel.yml` with
`replace_windows`. The weekly run does not do this. After the checks of the
native boot:

1. The harness creates the marker on the native system and runs
   `wootc-esp-sync`.
2. From Windows, each wootc menu must have one `wootc-own-kernel` entry, and the
   default must be the native entry.
3. The harness makes the entry the default for one boot.
4. That Linux must run the kernel file of the image, load one of its modules,
   and have the native root partition with no `root.disk`.
5. From Windows, the harness removes the marker, the kernel copy and the entry.
   The later stages then run as before.

The required result is `native-own-kernel-boot`. The records are the
`own-kernel-native-*` and `own-kernel-esp-native-*` files. They do not replace
those of the earlier Phase 2 boot. If Windows cannot read the ESP after the
native boot, the diagnosis says so and shows no older menu.

Still open: Secure Boot on (not run), the native own-kernel entry (not run) and
the check on an NVIDIA PC (not run). Run 51674103839 passed only with the selected,
non-default entry. The steps below describe the check of the default. The
fallback has unit tests only (no VM run). The check
does not look at the desktop of the own kernel, and the fallback does not either:
a boot-time sync that ran is a good boot.

- The answer file gives Windows Setup a 1024 MiB EFI partition. The run does not
  use a base image, because that has the 512 MiB partition. Thus it does a full
  Windows install. `--skip-install` accepts only the disk of an earlier
  own-kernel run.
- Before QEMU starts, `virt-fw-vars` sets `SecureBootEnable` to false in
  `storage/windows_secure.vars`. All other variables stay. A later run without
  the knob discards that file.
- Dockur makes that file from `/usr/share/OVMF/OVMF_VARS_4M.ms.fd` of the VM
  image when the file is absent. `compose.own-kernel.yml` mounts a copy with
  Secure Boot off over that template, read-only. The copy is
  `storage.own-kernel-template.fd`, beside the storage directory. Only an
  own-kernel run adds this compose file.
- If `Confirm-SecureBootUEFI` does not return `False` after the Windows
  install, the harness shuts Windows down, stops the VM container, makes the
  same edit in the same file and starts the VM again. The disk and the boot
  entries stay. The log has the answer before the edit and after the restart.
  A failure to stop, edit or start is an infrastructure failure.
- `Confirm-SecureBootUEFI` in Windows must return `False`, or the run stops.
- After the first return to Windows, the wootc menus on the ESP must have the
  entry with the id `wootc-own-kernel` as their default. The harness then adds
  two lines at the end of each menu, which make GRUB print the config file it
  read and the default it saw, and starts Phase 2 again. It does not change the
  default. If a menu does not have this entry as its default, the
  run fails. The message compares the free space of the ESP
  with the reserve of 16 MiB. It then names a space shortage or says where to
  look for the cause.
- That Linux must run the kernel file of the image, have its module folder,
  and load one module that was not loaded.
- If another kernel booted, `own-kernel-serial-boot.txt` has the serial of that boot, with what GRUB
  and the firmware printed before the kernel. It says if the serial copy is
  stale or empty.
- `wootc-esp-sync` must then say that it cleared the try of that kernel, and
  `EFI/wootc/grubenv` must have no `wootc_own_try`. The first default line of
  the menu must be `set default=0`, and Windows must return. The required result
  is `own-kernel-boot`.
- The records are the `own-kernel-*` files in the run's artifact directory.
  In CI, read them in the small artifact
  `own-kernel-logs-<case>-<run id>-<attempt>`. It also has `results.jsonl`, the
  serial log, the console log and the failure ledger. A failed boot check also
  gives one error annotation, which names the boot: Phase 2 or native.
- The knob does not work with `--remove-windows`, a `db` cell, BitLocker, `--offline`,
  `--msix-package`, `--engine-install`, `--phase3`,
  `--mok-miss-first`, `--small-esp-refusal` (it needs a 200 MiB ESP), a recovery
  check or a base image build.
- The VM has no NVIDIA GPU. A pass does not prove the NVIDIA driver.

## Engine install of a signed custom image (#212)

`--engine-install` installs a signed custom image with the installed engine,
without the app window.
[`docs/custom-images.md`](../../docs/custom-images.md#test-it-end-to-end) gives
the steps and how to start the lane.

Status: **unproven**. `windows-e2e-nightly.yml` run 51999479087 succeeded on
2026-12-26 with `ghcr.io/hanthor/bst-template-test:latest`, `gui_install` on and
`engine_install` on. Its four pictures and the files of its small
`engine-install-run-51999479087-1` artifact were opened:

| Picture | What it shows |
|---|---|
| `engine-install-other-signer-refused` | The Windows 11 desktop, clock 5:10 AM, the run id on the wallpaper. No error: the engine has no window. |
| `engine-install-unsigned-refused` | The same desktop, clock 5:11 AM. |
| `engine-install-installed` | All black. It proves nothing. The reason is unproven. |
| `engine-install-first-linux-start` | The Bluefin login screen with the user `wootc`, in German. Linux reached its login screen. It does not show the image digest. |

The engine output shows the other-signer refusal, the unsigned refusal (both
in "Downloading your Linux system") and the install ending "armed to boot the
deployer on next restart" after 1242 s. The pictures prove that Windows ran
after each refusal and that Linux started to its login screen. They do not prove
the refusals, the installed state, that the deployer finished, the image digest
check at the first Linux start, or that Windows returned healthy. The small
artifact has no deployer log, no `install.state.json` and no snapshot
comparison. A VM run says nothing about physical hardware, BitLocker on or other
images. [`docs/custom-images.md`](../../docs/custom-images.md#limits) gives the
details. Run 51974962645 (2026-12-26, `13be3420`) and run 51677024199
(2026-12-25, `f26f90a2`) also succeeded; no picture of them has been opened.

The lane keeps four pictures, `engine-install-*.png` (`.ppm` without ffmpeg),
after each refusal, after the install and at the first Linux start, in the
artifact `engine-install-<case>-<run id>-<attempt>`. A missing picture makes the
run red (`engine_install_picture`), but a black picture does not. The lane counts
as proven when a run has an `engine-install-installed` picture that is not black
and the later steps have a log or picture that someone has opened.

The artifact also keeps `results.jsonl`, the deployer logs,
`installed-linux-boot-check.json`, `installed-linux-boot.json`, and in
`engine-install/` the redacted `*.args.txt`, `*.state.json`, `bundle.json`,
`grub.cfg` and `one-shot.txt`. The stage step turns off the display and standby
timeouts, and each picture is preceded by a key press, so the screen is awake.
The lane stays unproven until a new run produces these and someone opens them.

## Graduate with the bootc backend (#952)

Run 53269790558 (`windows-e2e-nightly.yml`, main `b0dd4ba3`,
`ghcr.io/tuna-os/yellowfin:gnome`, `Phase 3: Graduate backend: bootc`) **failed**.
The log reports that the native system booted; this is unproven, because no
picture of the run was opened. Two checks failed: the branding contract
unit (`boot.efi`: the firmware entry `wootc Deployer` made by `setup-wootc.ps1`),
and one mislabeled path, `/etc/foomatic/hashes.d/hashes.new`
(tuna-os/tunaOS#6062). Both are open findings with no known-failure entry. The
Graduate path stays unproven. See
[ADR 0001](../../../docs/adr/0001-replace-fisherman-recipe-path.md).

## Recovery evidence (#1198)

A fault-injection cell uploads the small artifact
`recovery-logs-<case>-<run id>-<attempt>`: the serial and console logs, the
failure ledger, `recovery/`, `results.jsonl`, the container log, the QEMU status
and the screenshots. It has no video frames and no disk images. When a restart
in the recovery check sees no new boot, `recovery-stage2-no-boot.png` or
`recovery-stage5-no-boot.png` (`.ppm` without ffmpeg) shows the screen at the end of the wait.

For a run that has only the full artifact `e2e-<case>-<run id>`, dispatch
`windows-e2e-evidence-extract.yml` while that artifact still exists (14 days):

`gh workflow run windows-e2e-evidence-extract.yml --ref main -f run_id=<run id> -f case_name=<case>`

It uploads `recovery-evidence-<case>-<run id>` with the logs, the records, up to
60 video frames from the end of the run as PNG, and `index.txt`, which lists
each file and what was not found.

### Run 53106557689: `recovery-bcd-arming-win11pro` (PR #1190, head 636a2cce)

Read from `recovery-evidence-recovery-bcd-arming-win11pro-53106557689`
(extracted by run 53220411879): `run-e2e-console.log`, `failure-ledger.txt`,
`qemu-serial.log`, `results.jsonl`, `qemu-status.txt`, `guest-processes.txt`,
`disk-filesystems.txt`, `screenshot.png` and all 60 frames `video/frames/f000417.png`
to `f000595.png`.

Pictures opened in an image viewer (not only measured):

- `screenshot.png` (1280x800): a black screen. No logo, text, cursor or window.
- `video/frames/f000417.png`, the first frame: a black screen.
- `video/frames/f000508.png`, a frame near the middle: a black screen.
- `video/frames/f000595.png`, the last frame: a black screen.

The other 56 frames were not opened. ImageMagick measured all 60 frames as
1280x800 with maximum pixel value 0, so no frame has a non-zero pixel that
would have been worth opening. The four opened pictures agree with that
measurement: none shows a spinning boot logo, a BSOD, Automatic Repair, a logon
screen or a desktop.

- Stages 1 to 4 passed. Stage 2 observed a new boot. Stage 4 restored the boot
  order, the ESP and the power settings to the baseline.
- The serial log shows the firmware started `Windows Boot Manager` from the
  ESP (`Boot0003`, `\EFI\Microsoft\Boot\bootmgfw.efi`) for the Stage 5 restart
  too, so the boot order was not the fault.
- After that handoff, Windows never answered: no new boot id in 600 s
  (`Windows new boot could not be observed`), `qemu-status.txt` says
  `running`, QEMU used 99% CPU (`ps` in `guest-processes.txt`), and the
  screenshot and all 60 frames are fully black (maximum pixel value 0; the
  four pictures listed above were opened and show a black screen).
- Verdict: **Windows did not boot to a usable state; the harness did not lose
  sight of a running Windows.** A QGA-only failure would show a drawn screen
  (logon, desktop, Automatic Repair). Here nothing was ever drawn.
- The cause of the hang after the boot manager is **unproven**. The run had
  no Windows-side logs: `recovery/*` files are empty because libguestfs
  failed (`disk-filesystems.txt`), and the run predates
  `recovery-stage5-no-boot.png` and `qga_classify_reboot_failure`.
- No fault was found in the product or the harness, so no code changed. Main
  already records the screen and the restart verdict on such a failure, and
  `windows-e2e-matrix.yml` run 53232536669 on main passed this cell. One pass
  does not prove the hang cannot recur. If it does, open the
  `recovery-stage5-no-boot` picture and the `verdict:` in the failure text
  first.

## 200 MiB EFI partition (#715)

`--small-esp-refusal` proves that the engine refuses an image whose startup
files do not fit on the EFI system partition (ESP). It is off by default. No
schedule, matrix cell or release gate starts it.

Status: **unproven**. The records of `windows-e2e-nightly.yml` run 51584212503
on main were opened. They show all four required results as passed with
`ghcr.io/projectbluefin/dakota:stable`:

- ESP size: 209715200 bytes (200 MiB).
- Free space on the ESP: 169543680 bytes. The engine reported 161 MB available.
- Space needed: 285 MB, as the engine reported it. Its MB is 1024 x 1024 bytes.
- No new `root.disk`, ESP file or boot entry. Only the downloaded image is new.

The only screenshot of the run is all black, so no picture supports the claim
yet. The refusal counts as proven only when a run has a picture that was opened
and shows the refusal or its state. Such an image still cannot be installed on
that PC.

`WOOTC_E2E_GUI_FRONTEND=native ./run-e2e.sh --gui-install --small-esp-refusal ghcr.io/projectbluefin/dakota:stable`

To run it in CI, dispatch `windows-e2e-nightly.yml` with
`image=ghcr.io/projectbluefin/dakota:stable`, `gui_install=true`,
`small_esp_refusal=true` and `use_base_image=false`.

- The answer file gives Windows Setup a 200 MiB EFI partition. All other runs
  keep 512 MiB, except the own-kernel boot (1024 MiB). The run always does a
  full Windows install, because a base image has the 512 MiB partition. The VM
  disk is at least 120 GB.
- Windows must report a partition of 200 MiB, or the run stops as an
  infrastructure failure.
- `wootc-engine.exe install` downloads the image and must then stop in the
  image step. The recorded error must name the image, the space it needs and
  the space on the ESP. The harness measures that space itself, and the two
  values must agree.
- Snapshots from before and after must show no new `root.disk`, ESP file,
  firmware entry or boot manager value. The downloaded image is expected.
- If the download does not finish, the run cannot decide. That is an
  infrastructure failure, not a pass.
- The run ends there, without a restart. The required results are
  `engine-install-package`, `small-esp-size`, `small-esp-refused` and
  `small-esp-unchanged`. The records are the `small-esp*` files in
  `engine-install/` in the run's artifact directory.
- In CI, read the records in the small artifact
  `small-esp-refusal-<case>-<run id>-<attempt>`. It has `results.jsonl`, the
  files of `engine-install/` and, if there is one, the last screenshot. Runs
  from before this artifact, such as 51490455645, have only the full evidence.
- The option works only with that image and the native frontend. It exits with
  code 2 for each option that cannot reach this proof
  (`small_esp_options_valid` in `lib/small-esp-refusal.sh`).

## Easy Anti-Cheat v2 readiness (#112)

`WOOTC_E2E_ANTICHEAT=1` runs `ujust check-anticheat` in the installed Bazzite
after its first boot settles. The record is `anticheat.txt` in the run's
artifact directory. Its last line is the verdict: `all_passed`,
`requirements_failed` or `not_observed`. To run it in CI, dispatch
`windows-e2e-kvm.yml` with `lane=bazzite-anticheat`. The run publishes the
record as the `eac-readiness-*` artifact and in its summary.

If the first boot does not settle, `phase2-agent-silent.txt` records what the
host saw: which system answered, the reconnect cycles, the `ostree=` path of
each Phase 2 boot and the last serial lines. The reasons of a
refused `wootc-esp-sync` come before the other failure lines. CI also shows the
record as an error annotation. `anticheat.txt` then has `firstboot_settled=no`,
or a `reason=` when the check could not run.

If the image restarts and that boot stops in emergency mode, the wait ends at
once and the run fails. The reason is `phase2-emergency-after-restart`, and the
record has `agent_state=emergency`. Compare the `ostree=` paths: the same path
on both boots can mean that the menu on the Windows ESP is stale.

- `ujust check-anticheat` exits 0 when a requirement fails. Read the verdict,
  not the exit status.
- A failed requirement does not fail the run. It is a warning that names the
  requirement. File each one as its own issue.
- Only this check gives the VM a virtual IOMMU (`virtio-iommu-pci`, #734). The
  `iommu=` line of the record lists what the guest kernel uses. With
  `iommu=none`, a failure of the IOMMU check says nothing about the install.
- With an IOMMU, expect that check to fail on a stock install because
  `iommu.passthrough=0` and `intel_iommu=on` are not on the command line.
  Run 51444744706 (2026-12-23) measured this with `iommu=0000:00:07.0`: "EAC
  needs iommu.passthrough=0 and intel_iommu=on on the kernel command line".
  Run 51341273492, without the device, said "Enable VT-d in your BIOS".
- The device is not `intel-iommu`, because Bazzite's kernel leaves that one off
  until the command line has `intel_iommu=on`. The check would then still say
  "Enable VT-d in your BIOS".
- The check needs kernel arguments that Bazzite does not set by default
  (`ujust check-anticheat --set-kargs`). `anticheat.txt` is the record of the
  default install, without them. The lane sets them later and keeps a second
  record: see [the user step](#the-user-step-for-lockdown-and-kexec).
- CI also shows `efi_secureboot`, `sb_state`, `lockdown` and whether the command
  line has `lockdown=integrity` as one notice, "EAC v2 guest state".

### Kernel lockdown is `none` (#735)

Expect this failure on a stock Bazzite install too, also with Secure Boot on.
This comes from the Bazzite and kernel sources, read on 2026-12-23. No stock
install was run on the same firmware, so that comparison is **unproven**.

- The check passes only when the kernel command line has `lockdown=integrity`.
  Bazzite's own arguments (`/usr/lib/bootc/kargs.d`) are `quiet rhgb`.
- Fedora's kernel turns lockdown on by itself under Secure Boot. That is a
  Fedora patch. Bazzite's OGC kernel is the kernel.org source and the OGC patch,
  and neither has that code (patch releases 7.0.9-ogc3, 7.3.4-ogc10 and
  7.3.9-ogc2 were searched). Its lockdown mode stays `none` until the command
  line asks for it.

The failure of run 51341273492 fits this. When `mokutil` does not report Secure
Boot as on, the recipe adds "Set up Secure Boot first" to that failure, and the
text quoted in #735 does not have it. Run 51415428875 repeated the lockdown
failure, also without that note.

Run 51501656916 (2026-12-24, `main` at `4bb44807`) recorded the direct evidence
on an Escape Hatch install, with kernel `7.3.9-ogc1.1.fc45.x86_64`:
`efi_secureboot=1`, `sb_state=SecureBoot enabled` with no more text,
`lockdown=[none] integrity confidentiality`, and no `lockdown=integrity` in
`cmdline=`. Secure Boot was on and validated in the guest. For lockdown, only
the argument was missing. That is the third row below. It does not prove the
comparison with a stock install.

The evidence is in the record before the output of the recipe:

| Record | Meaning |
|---|---|
| `efi_secureboot=0`, or `sb_state=` starts with `SecureBoot disabled` | Secure Boot is off in the guest. Fix that first. |
| `sb_state=` has more text after `SecureBoot enabled`, such as `SecureBoot validation is disabled in shim` | The firmware has Secure Boot on, but shim does not validate. Fix that first. |
| `efi_secureboot=1`, `sb_state=SecureBoot enabled` and no more text, `lockdown=[none] …`, no `lockdown=integrity` in `cmdline=` | The result that the sources predict for a stock install. The user takes the step below. |
| The same, but with `lockdown=integrity` in `cmdline=` | The kernel ignored the argument. This is a bug: read the `dmesg:` lines. |

`unreadable` means that the guest could not read the value, for example because
`mokutil` is missing or failed. It does not mean "off", and it matches no row:
a record with an `unreadable` value that a row needs does not prove that row.

### Kexec is enabled (#736)

Expect this failure on a stock Bazzite install too. Escape Hatch does not cause
it. This comes from the sources, read on 2026-12-23 (Bazzite commit
`7f9bea0`). No stock install was run, so that comparison is **unproven**.

- The check passes only when `/proc/sys/kernel/kexec_load_disabled` is 1 and the
  kernel command line has `sysctl.kernel.kexec_load_disabled=1`. The kernel's
  default is 0.
- In the Bazzite sources, only the `check-anticheat` recipe names this setting.
  The sources of its base image (ublue-os/main, `96b423a`) do not name it.
  It adds the argument when a user runs it with `--set-kargs`. Bazzite's own
  arguments are `quiet rhgb`.
- Escape Hatch does not write or remove a kexec argument. `deploy.sh` keeps the
  arguments of the installed boot entry and adds its own for the disk file, the
  console and the services. `wootc-esp-sync` copies the arguments of the boot
  entry to the menu.

In the record, `cmdline=` without `sysctl.kernel.kexec_load_disabled=1` is this
stock result. The user takes the step below. If the argument is in `cmdline=`
and the check still fails, the cause is different: file an issue.

### The user step for lockdown and kexec

With Secure Boot on (the recipe refuses to set the arguments when it is off):

1. Run `ujust check-anticheat --set-kargs` and answer `y`. It sets the lockdown,
   kexec and IOMMU arguments together. Lockdown turns off hibernation and blocks
   some undervolting and fan control tools.
2. Restart into Bazzite, then run `ujust check-anticheat` again.

On an Escape Hatch install, `wootc-esp-sync` copies the new arguments to the
boot menu on the Windows ESP at shutdown. If one of them is in
`rpm-ostree kargs` but not in `/proc/cmdline` after the restart, that copy
failed, and it is an Escape Hatch bug. `tests/unit/test_esp_chain_refresh.py`
covers the copy with a fixture. `ujust check-anticheat --unset-kargs`
removes the arguments.

The step is **proven** on an Escape Hatch-installed Bazzite with Secure Boot
on, in a CI VM with a virtual IOMMU. It was not run on a physical PC, and a
comparison with a stock Bazzite install was not run. Run 51605902372
(2026-12-24, `main` at `4fb204c5`, `ghcr.io/ublue-os/bazzite:stable`, kernel
`7.3.9-ogc1.1.fc45.x86_64`) recorded `set_kargs_verdict=lockdown_on`:

- Before the step, 3 of 10 checks failed: IOMMU, lockdown and kexec.
- After the restart, `/proc/cmdline` had `lockdown=integrity`,
  `iommu.passthrough=0`, `intel_iommu=on` and
  `sysctl.kernel.kexec_load_disabled=1`.
- The lockdown mode was `none [integrity] confidentiality`, and Secure Boot was
  still on.
- `ujust check-anticheat` passed all 10 checks.

The record also has `system_state=degraded` after the restart. It does not name
the failed unit. The passed check does not prove that a game runs.

An earlier run, 51501656916, lost the guest agent after the restart, so it
observed no result.

The `bazzite-anticheat` lane takes this step after its other Linux checks. It
sets the arguments, points the next boot at Linux (the next boot is Windows
otherwise), restarts with a normal shutdown and runs the check again. The record
is `anticheat-set-kargs.txt`, beside `anticheat.txt` in the artifact and in the
run's summary. It has the output of the recipe, the arguments, the state after
the restart, and the `wootc-esp-sync` and `ostree-finalize-staged` journal of
the boot before it. Its last line is `set_kargs_verdict=`, which CI also shows
as an annotation:

| Verdict | Meaning |
|---|---|
| `lockdown_on` | `lockdown=integrity` is in `/proc/cmdline` and integrity mode is active after the user step. |
| `karg_lost` | After the restart, the argument is in `rpm-ostree kargs` but not in `/proc/cmdline`. This is an Escape Hatch bug: read the journal in the record. |
| `karg_ignored` | The argument is in `/proc/cmdline`, but integrity mode is not active. |
| `not_observed` | No result. The `reason=` line says why. |

Two reasons mean that the argument is not in `/proc/cmdline`, but do not show an
Escape Hatch bug. With `reason=karg-not-in-deployment`, `rpm-ostree kargs` does
not have the argument after the restart either (`rpm_ostree_kargs_after=`). The
changed deployment did not become the default, so the boot menu had nothing to
copy: read the `ostree-finalize-staged` lines. With
`reason=kargs-unreadable-after-restart`, the guest could not read that value.

These reasons mean that the state after the restart is not known:

| Reason | Meaning |
|---|---|
| `state-call-failed` | The guest agent did not complete the call that reads the state, in three tries. |
| `cmdline-unreadable` | The agent answered, but without the content of `/proc/cmdline`. |
| `lockdown-unreadable` | The argument is in `/proc/cmdline`, but the guest could not read `/sys/kernel/security/lockdown`. |
| `windows-answered` | Windows has the machine, not Linux. |

After the restart, a call that failed leaves its exit status in the record:
`settle_qga_exit=`, `state_qga_exit=` (one line for each failed try),
`recipe_qga_exit=` or `journal_qga_exit=`. 42 is a transport failure of `qga.py`
and 124 is a time limit. `state_qga_exit=0` is an answer without `cmdline=`. Only
the state call is repeated. The recipe runs in its own call, so its failure does
not change a verdict that the state proves.

The lane takes the step only when the first boot settled and the first check was
complete with Secure Boot on. It does not restart when the argument was not set.
The verdict itself does not fail the run or change the verdict of
`anticheat.txt`. If the new boot stops in emergency mode, the lane resets the VM
to get Windows back. The record then has `guest_reset=yes`, and the verdict is
`not_observed`.

The extra restart can still make the run fail. If no system answers after it, the
record has `reason=no-agent-after-restart`, and this step does not reset the VM.
If the guest then stays silent, the run fails later, at the return to Windows.
When a run fails there, read `anticheat-set-kargs.txt` first.

See the repository-root [HANDOFF.md](../../HANDOFF.md) for the QGA migration
design, package cache details, and troubleshooting evidence.
