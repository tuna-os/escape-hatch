# ADR 0007 — A small startup stage for a small EFI system partition

- **Date:** 2026-12-24
- **Status:** Proposed. Slices (a), (b1), (b2.1) and (b2.2) of section 8 are implemented: the deployer build makes the small initramfs with its boot logic (`payload/deployer/stage1-init.sh`), CI reports its size, and `wootc-cfs-boot sync` can write menu entries that use it. The writer is off. Only the test-only deployer argument `wootc.stage1_sha256=` (b2.2) puts the image on the ESP and sets the writer's switch; nothing in the product passes it. The stage is **not offered to users**. A stage boot now carries the image's early CPU microcode on the ESP (section 7): implemented, **unproven**. In the first scheduled VM run of the opt-in E2E harness after the changed-file case was added, run 53199049383 on `main` (commit ec4b8433), a composefs Linux booted through the stage, the stage stopped on a changed initrd, and Windows returned each time with `C:` not dirty. That is **proven** for this one path; its records and both captures were opened ([VM run harness](#vm-run-harness-part-of-b2-implemented)). The ESP `grub.cfg` files are in the records and their entry matches the command line. The memory lines are samples, not a peak. Everything else stays **unproven** or not run. From slice (b2), uninstall handles the files on NTFS and the stage has keyboard drivers for its restart offer, both also **unproven**. Issue: [#715](https://github.com/tuna-os/escape-hatch/issues/715).
- **Scope:** Composefs images that boot through the signed GRUB chain, and the deployer. Out of scope: ostree images, whose initramfs the deployer builds anew, and the systemd-boot chain, which has its own files on the EFI system partition (ESP).

Paths are relative to `windows/`. "Today" means the code on the date above.

## 1. The problem

The signed GRUB cannot read NTFS, so every file that it loads is on the ESP (`app/installer_esp.go`, `setupSignedChain`). Many PCs have an ESP of 100 or 200 MiB.

| Files on the ESP today | Phase 1 (deployer) | Phase 2 (composefs) |
|---|---|---|
| `deployer-vmlinuz` | 18.40 MiB (a) | 19 MiB (b) |
| Initramfs | 134.68 MiB, the deployer's (a) | 214.38 MiB, the image's own (c) |
| `phase2-overlay.cpio` | none | 41 MiB (b) |
| shim, GRUB, MokManager | about 6 MiB (a) | 6 MiB (b) |
| Slack in the check | 4 MiB | 4 MiB |
| **Total** | **about 163 MiB** | **about 284 MiB** |

- (a) Release `media-writer-v0.30.6`, as reported in the issue.
- (b) The constants in `app/esp_phase2.go`: sizes from `media-writer-v0.30.6`, rounded up.
- (c) `dakota:stable` of 2026-12-22, as reported in the issue.

`checkPhase2ESPSpace` refuses such an image while Windows still runs. That prevents a broken install, but the person cannot install the image.

**Updates need more.** `payload/migration/wootc-cfs-boot sync` copies each boot entry's initrd to `EFI/wootc` and deletes unused ones only at the end. After an update with a changed initrd, the new entry and the rollback each have one: about 284 + 214 = 499 MiB. If an older one is still there during the copy, a third adds 214 MiB for that time. If the default entry's initrd does not fit, the script leaves the boot menu unchanged. If the rollback's does not fit, it leaves that entry out. `phase2Need` counts only one initrd.

## 2. Evaluate first: a small stage, without kexec

Today each normal composefs entry boots the deployer's Fedora kernel, with `phase2-overlay.cpio` and then the image's own initrd. The overlay has that kernel's modules and the hooks that attach `root.disk` (`payload/deployer/deploy.sh`, `payload/deployer/phase2-overlay.sh`).

**Proposal:** put a small initramfs for the same kernel on the ESP. It does this:

1. Find the volume by `wootc.host_uuid=` and mount it read-only with `ntfs3`.
2. Copy the large files from it to a tmpfs, and check the hash of each copy (section 5).
3. Unpack the overlay and then the image's initrd into a new tmpfs, in the order that GRUB uses today.
4. Unmount the volume, and switch root into the new tmpfs. Its `/init` starts as PID 1.

The running kernel does not change, so shim and GRUB need no new trust. The large files stay beside `root.disk`, in `<drive>:\wootc`. Files inside `root.disk` are the second choice: the stage would then need a loop device, the file system of `/boot`, and possibly the LUKS passphrase.

**Phase 1** can use the same stage. The canonical deployer pair is already in `<drive>:\wootc\install`, and `esp_staging_rollback` restores the ESP from there. The stage would load `deployer-initramfs.img` from that folder.

**Memory cost.** The peak is the files as stored plus the unpacked tree. The files alone are about 255 MiB for Phase 2 (overlay and initrd) and 135 MiB for Phase 1. The unpacked sizes are **to be measured**. If each file is unpacked and then deleted before the next one, the peak is lower. The size limit of the tmpfs must fit the tree. The stage must check the free memory first and stop with a message.

**What must be checked:**

- **systemd as PID 1.** The image's systemd must behave as in an initrd after the switch: it must see `/etc/initrd-release`, run its generators and later switch to the real root. `/dev`, `/proc`, `/sys` and `/run` must be as it expects. The deployer never switches root today (`payload/deployer/module-setup.sh`), so it needs its own test.
- **Handover to `wootc-attach`.** `wootc-attach-loop.sh` mounts the volume at `/run/initramfs/wootc-host` with its own options and attaches `root.disk`. It skips the mount if one is there. The first design passes on no mount and no loop device: the stage releases both, and the hook does all its work as today. A handover of a live mount is an optimisation for later. It would have to keep `rw`, `nosuid`, `nodev` and the private parent directory.
- **Clean NTFS hand-back.** `wootc-stage-shutdown.sh` copies the running initramfs to `/run/initramfs` before the switch to the real root, and `wootc-umount-host.sh` unmounts NTFS at shutdown. The copy must come from the new tmpfs, not from the small stage. The hook skips the copy below 512 MiB of available memory, so the extra memory must be free by then. The test is a Windows start without a dirty volume.

## 3. Alternative: kexec into the image's own kernel

The stage could instead start the image's own kernel with kexec. That could also help [#717](https://github.com/tuna-os/escape-hatch/issues/717), because the image's modules would match the kernel.

This is **unproven** and not a condition for section 2. Under lockdown, the running kernel must accept the signature of the target kernel. `deploy.sh` records that the composefs `vmlinuz` it handles has no PE signature of its own, and such a kernel would be refused. An image that has a signed kernel still needs its key to be trusted by the running kernel. A command line with `sysctl.kernel.kexec_load_disabled=1`, which the Easy Anti-Cheat check asks for (`tests/e2e/README.md`), also blocks kexec.

## 4. Rejected for now

- **Resize the ESP.** The issue reports that it is in front of the MSR and `C:`, so the change is risky for the person's data.
- **Turn Secure Boot off.** The product must work with it on.
- **Read NTFS from the signed GRUB.** The issue reports that this GRUB has no NTFS support, and the code agrees. Our own GRUB with that module has no signature that shim accepts.

## 5. Integrity of the files on NTFS

- The ESP holds the path, size and SHA-256 of each large file. The proposal is to put them in the menu entry in `grub.cfg`, so that one file replacement changes the entry and its hashes together.
- The stage hashes the copy in memory, not the file on NTFS, and unpacks only that copy.
- A missing file, a wrong size or a wrong hash stops the boot. The screen says which file failed and that Windows was not changed. It offers a restart, and the menu keeps its "Windows" entry. The stage never falls back to an unchecked file.

**Protects against:** an incomplete copy, disk errors, a file from another version, and a change by someone who can write to the NTFS volume but not to the ESP.

**Does not protect against:** an administrator of Windows, root in Linux, or a person with the disk in hand. Each can change the ESP, and so the hashes. Shim verifies GRUB and the kernel, but `grub.cfg` and the initramfs files on the ESP have no signature that this chain checks. That is true today too. The hashes are not a Secure Boot measure.

### Kernel command line format

The menu entry in `grub.cfg` carries these words after the usual arguments:

```
wootc.host_uuid=<UUID of the NTFS volume>
wootc.stage.mem=<bytes of free memory that this entry needs>
wootc.stage.overlay=<path>,<size>,<sha256>
wootc.stage.initrd=<path>,<size>,<sha256>
```

- `<path>` starts with `/` and is relative to the root of the Windows volume. It holds only `A-Z a-z 0-9 . _ + - /`, with no `..` part.
- `<size>` is the size in bytes, in decimal, above zero. `<sha256>` is 64 lower-case hex digits.
- `wootc.stage.initrd=` repeats once for each initrd of the entry. The stage unpacks the overlay first, then the initrds in the order given.
- `wootc.stage.mem=` is the peak for the copies, the decompressed archives and the unpacked tree. The stage compares it with `MemAvailable`, refuses a value below the sum of the sizes, and uses it as the size limit of its two tmpfs. The stage holds no number of its own. The writer uses an **estimate that has not been measured**: the sum of the stored sizes plus twice the sum of the decompressed sizes. The decompressed size of a file is its leading uncompressed cpio archives as stored, plus what the compressed rest expands to. The writer measures it in bash, because the deployer has no `python3`; the deployer initramfs carries `gzip`, `zstd`, `xz` and `lz4` for this.
- x86 limits the command line to 2047 characters. The writer checks this, also when the deployer runs it, and keeps 96 characters free.
- `bootc` copies the booted entry's options into each new entry. `wootc-cfs-boot` must drop `wootc.stage.*` from them and write new ones, or a new entry names old files and hashes.

## 6. Cases to handle

| Case | Today | What the stage needs |
|---|---|---|
| Hibernated or dirty NTFS | The install turns hibernation off (`app/sysprobe_windows.go`, `disableFastStartup`). A person can turn it on again. `wootc-attach-loop.sh` mounts with `rw,force`. | Mount read-only. For a hibernated volume (`hiberfil.sys` on it starts with `hibr`), stop and send the person to Windows for a full shutdown. A volume that is only dirty is read; the hashes find damaged files. With `root.disk` on a separate volume, the stage does not see a `hiberfil.sys` on `C:`. |
| BitLocker on `C:` | `root.disk` is on a separate unencrypted volume, such as `wootc-data`, and `wootcDir()` follows it. | Keep the large files on that volume. Never look for them on `C:` by name. |
| Update | `wootc-cfs-boot sync` runs after boot, and before shutdown by `wootc-esp-sync-shutdown.service`. | Write and flush the new file on NTFS, read it back, and only then change the menu. If the volume is not mounted or is full, keep the old menu. |
| Rollback | The rollback entry has its own initrd. | Delete a file on NTFS only when no menu entry names it. |
| Uninstall and ESP ownership | Each ESP path is claimed before it is written (`app/esp_ownership.go`, `payload/migration/wootc-esp-own`). Cleanup uses these claims (`app/esp_cleanup.go`). | Claim the new ESP file in the same way, and add it to `phase2ReplacedFiles`. Remove the ESP entries before the files on NTFS. |
| Failed staging | `esp_staging_rollback` restores the deployer pair to the ESP. | Restore the small stage instead. The full pair would not fit. |
| Replace Windows | The native entries still use the kernel, the overlay and the initrd on the ESP (`--native-root`). | Load from NTFS only while that volume is there. Otherwise load from the native `/boot`. |
| Remove Windows | The bridge goes off first (`--detached`), then `C:` is deleted (`--gone`, `payload/graduate/removewin.go`). | Before the bridge goes off, move the files to the native `/boot`, change the entries and prove one boot from there. After the deletion there is no way back. |

## 7. Target ESP budget

Let `S` be the size of the small initramfs, **to be measured**. Let `W` be what Windows and the PC maker keep on the ESP, measured on each PC.

| File | Size |
|---|---|
| `deployer-vmlinuz` | 19 MiB (b) |
| shim, GRUB, MokManager | 6 MiB (b) |
| `grub.cfg` and slack | 4 MiB, as in today's check |
| Small initramfs | `S`, to be measured |
| Early CPU microcode of one entry | `U`, to be measured |
| **Total** | **29 MiB + `S` + `U`** |

- The ESP must have `W + 29 MiB + S + U`. If the small initramfs is replaced safely, with the new copy beside the old one, it needs `W + 29 MiB + 2S + U`.
- An image update adds no initramfs to the ESP. If it changes the microcode, the new file and the old one (the rollback entry's, or the one the old menu names until the new menu is written) are there together: add another `U`. Entries with the same microcode share one file.
- `U` is not measured on any image. It can be large beside the other rows.
- The issue asks for a total of 25 to 35 MiB. That leaves at most 6 MiB for `S` and `U` together. Whether storage drivers, `ntfs3` and the tools fit in that is not known.
- This table is not a claim that a 100 or 200 MiB ESP is enough. Slice (a) gives the first number: the `build-deployer` CI job writes the compressed and unpacked size of `/out/stage1-initramfs.img` to its summary. No number is recorded here yet.
- What that image holds or leaves out can change `S`.
- **Test delivery, implemented.** With `wootc.stage1_sha256=` the deployer puts the image on the ESP (b2.2). Runs 51799757566 and 53199049383 booted through an image delivered this way; the changed-file stop is proven in the second, and the rollback path is unproven. The preflight sizes do not count it, so the test needs an ESP with room to spare.
- **Restart input, implemented, unproven.** For the restart offer of section 5, the image has the drivers for PS/2, USB HID (also Logitech receivers), Hyper-V and virtio keyboards. `/init` loads `i8042` and `atkbd` by name before it reads the command line; the udev triggers that find the volume load the others. A stop before udev starts has no USB or virtual keyboard, and a stop before that load (`/proc`, `/sys`, `/dev` or `/run` cannot be mounted) has no PS/2 keyboard either, unless the driver is built into the kernel; the person then holds the power button. No keyboard has been tried on a boot.
- **CPU microcode, implemented, unproven.** The stage image has none, and the stage unpacks the image's initrd too late for the kernel to apply microcode from it. So `wootc-cfs-boot sync` copies it to the ESP, as `EFI/wootc/bootc_composefs-ucode-<sha256>.img`, and the entry's `initrd` line loads that file before the stage image. The full initrd stays on NTFS with its hash.
  - **What is copied.** From the start of each initrd of the entry: the uncompressed cpio archives, byte for byte with their padding, that have a member under `kernel/x86/microcode/` and no member other than `.`, `early_cpio`, `kernel` or under `kernel/`. Copying stops at the first other archive and at compressed data. The walk still reads the uncompressed archives after that one, to find microcode that would be left behind. Each copied archive starts on a 4-byte boundary in the new file, with zero bytes in front where needed. Nothing is filtered by CPU vendor, repacked or compressed.
  - **No microcode.** No uncompressed archive at the start of an initrd has microcode. The entry loads the stage image alone, and `sync` says so.
  - **Failure.** These are handled like the other stage failures (section 8, the writer): an archive that cannot be read; microcode in one archive with other files; microcode after an uncompressed archive without it in the same initrd (for example behind a separate ACPI table archive); or no room on the ESP. So an image with such a layout cannot use the stage. No stage entry is written that leaves out microcode found in the uncompressed archives. Compressed data is not searched.
  - **ESP ownership.** The file is claimed before it is written. `sync` removes it when no menu entry names it, a failed staging removes it, and uninstall removes it through its claim. Unit tests only.
  - **Unproven.** The size on a real image is not measured. Run 53199049383 booted with it: the ESP `grub.cfg` `initrd` line loads the microcode image and then `stage1-initramfs.img`. Its measured size and whether a real CPU applies it are not shown, and a VM is not expected to show that. Until it is shown, the stage must not become the default (slice (e)) and must not be offered to users.

## 8. Slices

Each slice is one pull request. Each is off by default until slice (e).

| Slice | Work | Done when |
|---|---|---|
| (a), implemented | Build the small initramfs in the deployer build (`payload/deployer/Containerfile`, module `payload/deployer/stage1-module-setup.sh`). Only the test-only delivery (b2.2) uses it. | CI builds it, checks its required contents and reports its size. Section 7 has the number. |
| (b1), implemented; the boot that succeeds and the stop on a changed file are proven, the other stops are unproven | The boot logic of the stage, inside the stage image (`payload/deployer/stage1-init.sh`, installed as `/init`). Only the test-only delivery (b2.2) uses it. | Unit tests pass with the outside commands stubbed (`tests/unit/stage1-init.bats`). It booted in run 51799757566. In run 53199049383 it stopped on a changed initrd (`wootc: STOPPED: <path> has the wrong SHA-256`); no other stop (such as a missing file) has happened on a boot. |
| (b2.1), implemented, not enabled; updates and rollback unproven | The writer of the arguments above and of the files on NTFS, in `wootc-cfs-boot sync` (details below). | Unit tests pass (`tests/unit/stage1-menu.bats`). An entry from the deployer booted in run 51799757566. |
| (b2.2), implemented, test-only; failure and rollback unproven | Delivery of the stage image, its ESP claim and the first-boot entries in the deployer (details below). Not offered to users. | Unit tests pass (`tests/unit/phase2-esp-rollback.bats`). Its delivery booted in run 51799757566. |
| (b2), remaining | CPU microcode on a real PC (section 7; the writer is implemented, unproven). The VM run: runs 51799757566 and 53199049383 prove the boot, the clean return and, in run 53199049383, the stop on a changed file (below). A missing file has unit tests only. The peak memory is not measured; the memory lines are samples. (b2) stays open. | In a VM with the normal 512 MiB ESP and Secure Boot on: Linux boots, Windows returns with a clean volume, and a changed or missing file stops with the message. The peak memory is recorded. |
| (c) | Phase 1 through the stage, behind the same switch. | In the same VM, the deployer completes an install, and a failed one can be tried again from Windows. |
| (d) | The E2E with a 200 MiB ESP. | Install, boot, update, rollback and return to Windows pass in one recorded run, and its records were opened. |
| (e), blocked | Only after it is shown that a stage boot applies CPU microcode (section 7): change the preflight sizes (`setupSignedChain`, `phase2Need`) and make the stage the default. | The preflight uses the measured sizes, a PC that is still too small gets the refusal, and the cases of section 6 have tests or are refused. |

### VM run harness (part of b2), implemented

`.github/workflows/windows-e2e-stage1.yml` runs on Fridays and on dispatch. Run 53199049383 on `main` (commit ec4b8433, after #863) finished with success, and every file of its `stage1-records-stage1-53199049383-1` artifact was opened (an earlier run, 51799757566, is described after the table):

| Record | What it shows |
|---|---|
| `results.jsonl` | 53 lines: the start line, 51 assertions and the terminal line. All 51 assertions passed, among them `stage1-boot`, `stage1-changed-file` and `windows-return`. The verdict is passed, with no failure and no missing assertion. |
| `stage1-boot.txt` | The Linux command line has `wootc.stage1=1`, `wootc.stage.mem=946017508`, `wootc.stage.overlay=` and `wootc.stage.initrd=`. After the return, `secure_boot=True` and `C:` is "NOT Dirty". |
| `stage1-changed-file.txt` | One byte at offset 112395634 of the 224,791,268-byte staged initrd was changed (size kept). `seen=stop`; the serial line is `wootc: STOPPED: /wootc/stage/initrd-a3dfc163….img has the wrong SHA-256`; `C:` is "NOT Dirty" after the reset; `restored_sha256` equals the original SHA-256. |
| `stage1-sha256.txt` | The SHA-256 of the stage image that the run gave to the deployer (`57a7bf13…`). |
| `stage1-serial.txt` | Both boots, with each line twice (console and kernel log, partly interleaved). First boot: `wootc: small startup stage (unproven)` and four memory sample lines. Second boot: the same banner, one memory sample, the `STOPPED` line and `wootc: Linux did not start. Windows was not changed.` |
| `stage1-esp-fedora-grub.cfg`, `-redhat-`, `-wootc-` | Three files, byte-identical (same MD5). The menu `Bluefin` has the `linux` line and the `initrd` line with `stage1-initramfs.img` after the microcode image. Its arguments are the same, word for word, as the command line in `stage1-boot.txt`; the only extra is `${wootc_graduate_args}`, empty here. A `Windows` entry follows. |
| `stage1-linux.ppm` | A 1280x800 Bluefin desktop with the "Welcome to Bluefin" dialog (Skip, Take Tour). Not black or blank. |
| `stage1-windows.ppm` | A 1280x800 Windows sign-in screen of the test account with "Your password has expired and must be changed." and OK and Cancel. Not black or blank. It does not show the Windows desktop. |

The command line names an overlay of 59,755,008 bytes and an initramfs of 224,791,268 bytes. Each file name carries the same SHA-256 as its argument. The ESP menus were read from the returned Windows and are present, so the entries **were** compared with the command line, and they match. The 512 MiB ESP is not in these records; it rests on the harness, which accepts no other size (below).

**Memory samples** (`wootc.stage.mem` is the writer's estimate; `MemAvailable` is what the stage read), first boot: after `check_memory` 5,744,584 kB; after `copy_files` 5,383,132 kB; after the unpack of the overlay 5,378,336 kB; after the unpack of the initrd 5,302,396 kB. Each line shows `wootc.stage.mem=946017508` bytes (about 902 MiB). Second boot, after `check_memory`: 5,736,416 kB. These are **samples between steps**, never a measured peak: the drop from the first to the last is about 432 MiB, and the peak inside a step was not read.

**Proven** by run 53199049383 (records and captures): the boot through the stage; the stop with the `STOPPED` line on a changed initrd, with no Linux start; the return to Windows with `C:` not dirty after the reset, and the file restored to its SHA-256; the `wootc.stage.initrd=` and `wootc.stage.overlay=` arguments; the ESP menu entries matching the command line. Secure Boot `True` is recorded, but no capture can show it, so it is not called proven. The Windows capture shows the sign-in screen, not a desktop, and says nothing about the dirty state. **Not run or unproven**: a missing file (unit tests only), the peak memory, CPU microcode on a real PC (the menu names a microcode image, but a run on a real CPU did not read it), Phase 1 through the stage, the install, boot, update and rollback with a 200 MiB ESP, and uninstall on Windows.

Run 51799757566, earlier, passed `stage1-boot` only: its artifact had no ESP `grub.cfg`, no changed-file case and no memory samples. Another earlier run, 51779015340, also finished with success, but its records were not opened.

**What (b2) still needs before slice (c) starts.** The records show the boot and the changed-file stop in one VM, so those two no longer block (c). Still needed, in this order: the missing-file case in the harness (today unit tests only); a measured peak of memory, because the samples above are between steps and the 200 MiB ESP and low-memory PCs need the real peak; and the CPU microcode read on a real PC. (b2) stays open until then. Slice (c) does not start on this record.

- **Switch.** `WOOTC_E2E_STAGE1=1` (`tests/e2e/lib/stage1.sh`). It accepts a composefs image on the signed-GRUB chain, installed by the script path, with Secure Boot on and the normal 512 MiB ESP. It refuses other combinations before the VM starts.
- **Input.** `stage1-initramfs.img` comes from the same deployer build as the deployer pair. The run stages it in `C:\wootc\install` and passes its SHA-256 in `wootc.stage1_sha256=`.
- **Pass.** The required assertion `stage1-boot`: the installed Linux has `wootc.stage.initrd=` and `wootc.stage.overlay=` on its command line, then Windows returns with Secure Boot on and `C:` not dirty.
- **Records.** `stage1-boot.txt` (command line, Secure Boot, dirty state), `stage1-changed-file.txt`, `stage1-sha256.txt`, `stage1-serial.txt`, the whole serial log and the ESP `grub.cfg` files (`stage1-esp-<dir>-grub.cfg`). The menus are read from the returned Windows, so a run that does not get back to Windows keeps none of them. Screen captures of the Linux that booted through the stage (`stage1-linux`) and of the returned Windows (`stage1-windows`) are evidence only and never fail the run. The small files, without the whole serial log, and the captures are also in their own artifact, `stage1-records-*`, kept for 90 days.
- **Changed file, proven in run 53199049383.** After `stage1-boot` passed, the run changes one byte of the staged `\wootc\stage\initrd-<sha256>.img` that the command line named, and keeps its size. It boots the Linux entry again. The required assertion `stage1-changed-file` needs the serial line `wootc: STOPPED: <path> has the wrong SHA-256`, a return to Windows with `C:` not dirty, and the file restored to its SHA-256. The stage reads Enter from the serial console, where the harness cannot type, so the harness resets the VM. The offered restart is not tried. It resets only after it saw a `STOPPED` line. When Windows answers instead, or nothing does, it does not reset. A serial log that cannot be read counts as a harness failure, not a product failure. The record is `stage1-changed-file.txt`.
- **Memory samples, seen in run 53199049383.** The stage prints `wootc.stage.mem` and `MemAvailable` after the memory check, after the copies and after each unpacked file. A reading that fails prints `not read` and the boot goes on. The lines are in `stage1-serial.txt`. They are samples between steps, **not a measured peak**; the run's values are above.
- **Not in the harness.** A missing file (unit tests only) and the peak memory. Both are open before slice (c). The rest of the "Done when" of (b2) stays open.

### Uninstall (part of b2), implemented, unproven

- Every uninstall, also the one that keeps `root.disk`, removes `<drive>:\wootc\stage` on the storage drive and on `C:`. It does so only after the ESP cleanup passed, so a menu that is still there does not name deleted files. The final check reports a folder that is still there (`app/uninstall_stage.go`).
- "Give the space back" checks every file on the volume first. That check (`app/partition-policy.ps1`) now knows the writer's file names in `\wootc\stage`. Any other file there still stops it.
- `EFI/wootc/stage1-initramfs.img` is **not** in `phase2ReplacedFiles`. Only the test-only delivery (b2.2) rewrites it, and `sync` does not. The ESP cleanup removes it when it is claimed.
- Only Go and PowerShell tests have run. No uninstall with these files has run on Windows.

### Test delivery by the deployer (b2.2)

- **Switch.** `wootc.stage1_sha256=<64 lower-case hex digits>` on the deployer's command line. The app, the installer scripts and the release lists do not set it; only the E2E harness does. Without it the deploy does what it did before.
- **Chain.** Only composefs with signed GRUB. Any other chain logs that the argument is ignored.
- **Delivery.** Inside the ESP staging, before `adopt` and `sync`: `<drive>:\wootc\install\stage1-initramfs.img` is claimed and copied to `EFI/wootc/stage1-initramfs.img`, and the SHA-256 of the copy on the ESP must equal the argument. The person who runs the test, or the E2E harness, puts the image in that folder.
- **Entries.** `adopt` adds `wootc.stage1=1`, and `sync --install` writes the entry and the files in `\wootc\stage` through the deployer's mount of the Windows volume.
- **Failure.** A missing file, a malformed or wrong hash, a failed copy or a refused path fails the deploy. There is no fallback to an entry without the stage.
- **Rollback.** A failed staging removes the image that this attempt wrote over, also one from an earlier run, so that the deployer pair fits again. An image that the attempt did not touch stays. Files that `sync` already wrote to `\wootc\stage` stay; the next `sync` or uninstall removes them.

### The writer (b2.1)

- **Switch.** `sync` uses the stage for a Phase 2 entry only when its options carry `wootc.stage1=1` and `EFI/wootc/stage1-initramfs.img` is on the ESP. With the switch and no image it warns and writes today's entry. Inherited `wootc.stage.*` words are dropped from every Phase 2 and native entry, with or without the switch. "Replace Windows" knows a stage menu by its `wootc.stage.overlay=` word (`app/linux_graduation.go`).
- **Files.** `\wootc\stage\overlay-<sha256>.cpio` and `initrd-<sha256>.img` on the mounted Windows volume (`/run/initramfs/wootc-host`). Each is written under a temporary name, flushed, read back and checked before `grub.cfg` changes. A file that no menu entry names is deleted after the new menu is on the ESP.
- **Microcode.** The early CPU microcode goes to the ESP (section 7), after the files on NTFS are written.
- **Failure.** An unmounted or full volume, a failed check, an archive that cannot be measured, microcode that cannot be read, cannot be copied whole (section 7) or does not fit on the ESP, or a command line over 2047 characters is handled as an initrd that does not fit is today: for the default entry the menu stays unchanged; a rollback entry is left out, with the reason.
- **Not covered.** The native entries of "Replace Windows" still use the files on the ESP, so that step can still run out of ESP space. There is no own-kernel entry when the default entry uses the stage.

If (a), (b1) or (b2) shows that `S`, the memory cost or the switch of PID 1 is not acceptable, stop and change this record before the next slice.
