# Installing with Bootsahi — a walkthrough

This is what the installer looks like, screen by screen. CI makes every image
on this page from the real SwiftUI views with `ScreenshotCaptureTests` (see
`.github/workflows/macos-bootsahi-app-build.yml`). Each run uploads the new images as
the `gui-screenshots` artifact. CI does not change this page. A maintainer
copies the images into `docs/screenshots/` by hand, so an image here can be
older than the app. When an image and the text do not agree, the text is
correct.

**What these images are and are not.** They are captured from the real SwiftUI
views hosted in an offscreen `NSWindow`, so the controls you see — buttons,
fields, lists, sliders — are the genuine AppKit controls the app uses. What is
absent is window chrome: no title bar with its Back button, and no vibrancy behind the bottom bar,
because the capture covers the window's content view rather than the window.

Two further caveats, both honest limits rather than bugs. The images are 1x
(640x720) — the capture follows the CI runner's backing scale, which is not
Retina. And controls may render in their *inactive* appearance, so an enabled
primary button can look paler here than on your Mac.

## Before you start

- An Apple Silicon Mac (M1 or M2). M3 and later are not supported by Asahi yet.
- macOS 13 or later, and an administrator account.
- Free space to give Linux. The installer will show you the split.
- A backup is highly recommended, but not required. This repartitions the disk
  your Mac is running from. It is designed not to touch macOS.

---

## 1. What would you like to do?

![Start page](screenshots/01-welcome.png)

The start page has two rows, the same as in the Linux app. Select **Move This
Computer to a New System**. **Write a USB Installer** makes a USB stick for a
different computer. Its first page has two parts. **For This Mac** shows the
systems that go beside macOS, and appears only on a supported Mac. **For a
Different Computer** lists the desktops of the
[Bootables](https://bootables.org) catalog. Those are for an Intel or AMD PC
or an ARM PC, and do not start on a Mac with Apple silicon. When you pick one,
the window takes the logo and the color of that system. Its page asks which
kind of computer the stick is for. A system with one build shows that one.

The next page first checks this Mac, before any download or write. **Continue**
stays disabled until the check ends. The page shows:

- one result for a USB stick on this Mac and one for an install beside macOS;
- the FileVault, Startup Security, external-boot and recovery steps that apply;
- Wi-Fi, trackpad, audio and graphics in Linux. **Not tested** does not mean
  that the part works;
- what you can do instead, if an install beside macOS is not possible.

No real Mac has proven these results. The
[test record](#test-record) shows what was checked.

The same page, **What Will Happen**, also lists the steps. macOS stays installed.
The system you choose downloads on first start-up, not now. The final step
happens in Apple's recovery environment after a shutdown. The last step in the
list is **Go back to macOS**, with the way to [return to macOS](#go-back-to-macos).

Below the steps the app shows the name of your Mac model and a caution for
that model. Read the caution, then turn on **I have read this and want to
continue**. **Continue** stays disabled until you turn it on. If your Mac is
not on the list of supported models, the check refuses it, or the app cannot
install, the page shows the check instead, with no install steps. It has a
button to write a USB installer, unless your organization turned that off. The
page then offers no USB installer. The list
is `macos-app/Bootsahi/Sources/Bootsahi/Resources/supported-models.json`.

## 2. Choose a system

![Choosing a system](screenshots/02-choose-image.png)

Each row under **For This Mac** is a system that passed our tests for Apple
Silicon Macs. The row under **For a Different Computer** opens the USB writer,
whose systems do not start on this Mac. A
`Testing` tag means that the system gets new versions sooner and changes
faster. Select a row to continue. The next page shows the image name under
**Technical Details**. The app installs this image. Copy it into a bug report.

You can switch to a different image later. You do not have to install again.

## 3. Set up your account

![Settings](screenshots/03-settings.png)

The computer name becomes the hostname. The account you create here is an
administrator on the new system.

Two things on this screen are deliberately limited, and both are security
decisions rather than missing work:

- **Disk encryption is disabled.** The install path in use does not apply LUKS,
  so offering the toggle would produce a system that reported itself encrypted
  and was not. See [issue #20](https://github.com/tuna-os/bootc-installer-asahi/issues/20).
- **Wi-Fi asks for the network name only.** The password is requested on the
  Mac itself at first start-up in Linux, and is never written to disk by the
  installer. The config file lives on the EFI system partition, which is
  unencrypted and world-readable, so a password stored there would be readable
  by anyone with the machine. See
  [issue #21](https://github.com/tuna-os/bootc-installer-asahi/issues/21).

## Before the move starts

A build with an installer backend shows one more page before the backend
starts. The released app has no backend, so you cannot reach this page in it.

The page says what you can lose and gives a short backup checklist. Then select
one of two choices. Neither is selected for you:

- **I have a copy.** Type where the copy is, and turn on **I opened a file from
  the copy**.
- **Continue without a backup.** The page shows what this means. You type
  nothing.

A backup is highly recommended, but not required. The button that starts the
move stays disabled until your answer is complete. If you go back and return,
the page asks again.

The page also has an optional **Save Go-Back Instructions…** button. It saves a
plain-text sheet with the way back to macOS, for when the new system does not
start or has no Wi-Fi. Print it, or copy it to a phone or another drive. You can
start the move without it.

Pictures of this page are in the `gui-screenshots` artifact of CI
(`03b-backup` and `03c-backup-copy`). This page has no copy of them yet.

## 4. Decide the split

![Disk space](screenshots/04-disk-space.png)

This is the only irreversible-feeling step, and the numbers are real byte
counts reported by the installer backend — both sides of the split are shown so
you can see what macOS keeps.

Linux needs roughly 45 GB at minimum for a desktop image with room to update.
The macOS side needs headroom too; leaving it under about 30 GB free will make
macOS unhappy in ways unrelated to this installer.

## 5. Installation

![Installing](screenshots/05-installing.png)

The screen shows the current step in plain words. In one step, the app
installs m1n1 and U-Boot, so that the Mac can start a system other than macOS.

**Show Details** shows the full backend log. Each line has a symbol as well
as a colour, so you can tell warnings from errors without colour. If you are
filing a bug, this pane is selectable and copyable.

Leave the Mac plugged in and awake.

## 6. Finish in recoveryOS

![recoveryOS walkthrough](screenshots/06-recoveryos.png)

This is the step no installer can do for you, and the one where first-time
Asahi users most often get stuck.

After the Mac shuts down, **press and hold** the power button. A short press
starts macOS again. Hold the button until "Loading startup options…" appears.
Then choose TunaOS from the list of start-up disks and follow the instructions.

Select **Continue** on this screen to go to the last screen. The app does not
shut down the Mac. The last screen tells you to shut it down from the Apple
menu.

The QR code on this screen points at the online version of these instructions.
Scan it before you shut down: the Mac's screen is about to go dark, and the
instructions you need are the ones you can still read.

The last screen also shows **Go back to macOS**. Read it or take a photo of it
before you shut down.

## Go back to macOS

1. Shut down the Mac.
2. Press and hold the power button until the startup options appear.
3. Choose your macOS disk, usually **Macintosh HD**.

You need no network and no Terminal. macOS and its files stay. Files and apps in
the new system stay there, and you can go back to them the same way. The Mac
starts its default system by itself. You pick the other one from the startup
options (see [The default OS](MIGRATION.md#apple-silicon-m1-m2-and-m3-later)). No real Mac has proven this
return yet.

## 7. First start-up in Linux

The first boot does the rest by itself: it downloads the desktop image you
chose, verifies its signature, deploys it, and creates your account.

You will be asked, on the machine, for:

- the **Wi-Fi password**, if you gave a network name;
- nothing else — there is no other secret the installer defers.

Both prompts come from `systemd-ask-password` before the login screen appears.

---

## If something goes wrong

The installer is built to fail before it destroys anything rather than after.
If it stops with an error:

1. Open **Details** on the final screen and copy the failure reason.
2. `install-config.json` is deliberately **kept** on the EFI system partition
   after a failure so the run can be retried and diagnosed. It contains no
   passwords, by design.
3. Open an issue with the reason string and, if you have it, the log from the
   **Show Details** pane.

---

## Test record

### Picture review, 2027-01-01

These 13 pictures are from the `mac-move-screens` artifact of `macos-move` run
53129572332. They show test profiles, not real Macs. "OK" means that the
verdicts, steps and hardware lines agree with the check and with
[MIGRATION.md](MIGRATION.md), and that no text is cut off or overlaps, except
for the button label noted below. "Not possible" and "Not tested" are the app's
verdicts.

| Picture | USB stick / beside macOS | Result |
|---|---|---|
| `check-intel-no-t2` | Not tested / Not possible | OK. The subtitle says that the app installs only on a Mac with Apple silicon. Option key step. Wi-Fi can need a driver. |
| `check-intel-t2` | Not tested / Not possible | OK. The same subtitle. FileVault, Startup Security, external media and Option key steps. Wi-Fi needs firmware. Trackpad and audio need a driver. |
| `check-apple-m1` | Not possible / no check stops it | OK. FileVault and recovery steps. Hardware not tested. |
| `check-apple-m1-no-backend` | Not possible / Not possible | OK. No install steps. The subtitle repeats the reason. |
| `check-apple-m2` | Not possible / no check stops it | OK. Recovery step. Hardware not tested. |
| `check-apple-m3` | Not possible / Not possible | OK. The graphics driver is not finished. |
| `check-apple-m4` | Not possible / Not possible | OK. Hardware not tested. |
| `check-probe-failed` | Not possible / Not possible | OK. The rows say what the app cannot read. The subtitle is the Intel one and does not call the Mac unsupported. |
| `move-apple-m1` | Test mode screen | Open: it says that Linux gets disk encryption. The install does not apply it (see "Set up your account"). |
| `move-apple-m3-refused` | Test mode screen | OK. Refused, with only **Quit**. |
| `move-intel-no-t2` | Test mode screen | Open: it says that the Mac can move. The check page refuses an install on Intel. |
| `move-intel-t2` | Test mode screen | Open: it says that the Mac can move, and that Linux gets disk encryption. Its Wi-Fi note names a driver, and the check page names firmware. |
| `move-virtual-drive-mode` | Test mode screen | OK. It says that this is test mode. |

A review of the code, not of a picture, found two more defects. The check called
an unread chip unsupported, and an unread model not listed. Both are fixed. No
picture shows them.

The three open results above (`move-apple-m1`, `move-intel-no-t2` and
`move-intel-t2`) are the record of run 53129572332. These defects are now fixed
in code and not yet captured again. `move-virtual-drive-mode` also needs a new
capture. It is an Intel profile, so it now has the Intel headline, no steps and
only **Quit**.

Also seen:

- No refused check page shows install steps or an install button. On the two
  pages that can install, **Continue** is disabled before the caution is read.
- On each refused check page, the label of **Write a USB Installer** is hard to
  read (white on light gray). This is probably the inactive look of the capture
  window. A real Mac has not confirmed that.
- The M1 and M2 pages ask for the Wi-Fi password for the first start, while
  Wi-Fi is **Not tested**. This is still open.
- The `move-*` screens open only in test mode (`BOOTSAHI_E2E_DRIVE`).

### Picture review, 2027-01-01 (run 53197235480)

These 13 pictures are from the `mac-move-screens` artifact of `macos-move` run
53197235480 on `main`. They show test profiles, not real Macs. I opened each
one. "OK" means that the verdicts, steps and hardware lines agree with the
check and with [MIGRATION.md](MIGRATION.md), and that no text is cut off or
overlaps.

| Picture | Result |
|---|---|
| `check-intel-no-t2` | OK. Intel subtitle, USB stick Not tested with the Option key step, beside macOS Not possible. Wi-Fi can need a driver. |
| `check-intel-t2` | OK. FileVault, Startup Security, external media and Option key steps. Wi-Fi needs firmware. Trackpad and audio need a driver. |
| `check-apple-m1` | OK. USB stick Not possible. FileVault and recovery steps. Hardware Not tested. The plan list asks for the Wi-Fi password for the first start: open in this picture, fixed in the copy (see below). |
| `check-apple-m1-no-backend` | OK. Both Not possible, no steps, the subtitle gives the reason. |
| `check-apple-m2` | OK. Recovery step. Hardware Not tested. The same Wi-Fi password line: open in this picture, fixed in the copy. |
| `check-apple-m3` | OK. Not possible. The graphics driver is not finished. |
| `check-apple-m4` | OK. Not possible. Hardware Not tested. |
| `check-probe-failed` | OK. The rows say what the app cannot read. The subtitle is the Intel one and does not call the Mac unsupported. |
| `move-apple-m1` | OK. Fixed and seen: no promise of disk encryption. The note says that Linux gets no disk encryption. |
| `move-apple-m3-refused` | OK. Refused, with only **Quit**. |
| `move-intel-no-t2` | OK. Fixed and seen: the subtitle says that the app can't install on an Intel Mac yet. Only **Quit**. |
| `move-intel-t2` | OK. Fixed and seen: the same subtitle, no disk encryption claim, and the Wi-Fi note names firmware like the check page. Only **Quit**. |
| `move-virtual-drive-mode` | OK. Fixed and seen: Intel headline, no steps, only **Quit**, and the test mode note. |

Earlier open items: `move-apple-m1`, `move-intel-no-t2`, `move-intel-t2` and
`move-virtual-drive-mode` are fixed and seen. The `check-probe-failed` subtitle
is fixed and seen. The Wi-Fi password line on the M1 and M2 pages was still
there in these pictures. The copy now says that a network is needed and that
Wi-Fi may not work on the first start. That change is not yet captured again.

Still open: the label of **Write a USB Installer** is hard to read (white on
light gray) on each refused check page. It is probably the inactive look of the
capture window. A real Mac has not confirmed that.

### Picture review, 2027-01-02 (run 53232534967)

These 13 pictures are from the `mac-move-screens` artifact of `macos-move` run
53232534967 on `main`. It is the first run after the M1 and M2 Wi-Fi copy
change (#1301). They show test profiles, not real Macs. I opened each one.
"OK" means that the verdicts, steps and hardware lines agree with the check and
with [MIGRATION.md](MIGRATION.md), and that no text is cut off or overlaps.

| Picture | Result |
|---|---|
| `check-intel-no-t2` | OK. Intel subtitle, USB stick Not tested with the Option key step, beside macOS Not possible. Wi-Fi can need a driver. |
| `check-intel-t2` | OK. FileVault, Startup Security, external media and Option key steps. Wi-Fi needs firmware. Trackpad and audio need a driver. |
| `check-apple-m1` | OK. USB stick Not possible. FileVault and recovery steps. Hardware Not tested. Fixed and seen: the plan list says that a network is needed and that Wi-Fi may not work on the first start, with no Wi-Fi password. The line wraps cleanly. |
| `check-apple-m1-no-backend` | OK. Both Not possible, no steps, the subtitle gives the reason. |
| `check-apple-m2` | OK. Recovery step. Hardware Not tested. Fixed and seen: the same network line as M1, no clipping or overlap. |
| `check-apple-m3` | OK. Not possible. The graphics driver is not finished. |
| `check-apple-m4` | OK. Not possible. Hardware Not tested. |
| `check-probe-failed` | OK. The rows say what the app cannot read. The subtitle is the Intel one and does not call the Mac unsupported. |
| `move-apple-m1` | OK. The note says that Linux gets no disk encryption. |
| `move-apple-m3-refused` | OK. Refused, with only **Quit**. |
| `move-intel-no-t2` | OK. The subtitle says that the app can't install on an Intel Mac yet. Only **Quit**. |
| `move-intel-t2` | OK. The same subtitle. The Wi-Fi note names firmware like the check page. Only **Quit**. |
| `move-virtual-drive-mode` | OK. Intel headline, no steps, only **Quit**, and the test mode note. |

Earlier open item fixed and seen: the Wi-Fi password line on the M1 and M2
pages is gone.

Still open:

- The label of **Write a USB Installer** is still hard to read (white on light
  gray) on each refused check page. It is probably the inactive look of the
  capture window. A real Mac has not confirmed that.
- No real Mac has run yet. Every cell in "Runs on real Macs" stays not run.

### Runs on real Macs

An Apple silicon Mac cannot start from a PC USB installer. The app says so.
Record that no-go result in the USB stick column.

| Mac | Model | USB stick start | Install | First boot | Wi-Fi | Trackpad | Audio |
|---|---|---|---|---|---|---|---|
| Intel | not run | not run | not run | not run | not run | not run | not run |
| Apple silicon | not run | not run | not run | not run | not run | not run | not run |
