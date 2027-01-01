# Custom images on Windows

You can move a Windows PC to your own bootc image, such as an image that you
build from [bst-image-template](https://github.com/tuna-os/bst-image-template).
The engine installs the image only when your GitHub repository signed it.
The image comes from its builder, not from TunaOS. The signature shows only who
built the image. It does not show that the image is safe or that it starts.
This is the same check that the Linux helper does before it builds an ISO
(issue #212). Images can use either keyless cosign signatures or a cosign key
whose public key is published in its source repository.

## What the image needs

- The image is public on `ghcr.io` or `quay.io`.
- The image has a version for 64-bit PCs (`linux/amd64`).

For a keyless signature, a workflow on the source repository's `main` branch
must sign the image. You may name a different branch with
`--signed-by owner/name@branch`.

For a key signature, the source repository must publish the cosign public key
at a branch and path, and you must supply its pinned SHA-256. For example, the
Bluefin key hash checked by `helper.yml` is:

```powershell
wootc-engine.exe install --image ghcr.io/ublue-os/bluefin:stable `
  --signed-by-key ublue-os/bluefin@main:cosign.pub `
  --key-sha256 af78ecfda6eb21c35195af3739341715e9cfc3f2f5911dd9c10b0670547bf6e8 `
  --username me --password ...
```

The key URL is built from the repository, branch and path; it is never
accepted as an arbitrary URL. A changed key file fails its pinned-hash check.

## Install from the command line

Run the engine as an administrator:

```powershell
wootc-engine.exe install --image ghcr.io/owner/name:latest --signed-by owner/name --username me --password ...
```

For an image `ghcr.io/owner/name:tag`, you can leave out `--signed-by`. The
engine then uses the GitHub repository with the same name, `owner/name`, and
its `main` branch. All other images that are not on the list below need
`--signed-by` or `--signed-by-key`:

- an image on `quay.io`
- an image with a longer path, such as `ghcr.io/owner/name/other:tag`
- an image that a repository with a different name, or a different branch, signed

`--signed-by` is the repository that must have signed the image, written as
`owner/name` or `owner/name@branch`. For a key signer, give both
`--signed-by-key owner/name@branch:path` and `--key-sha256 HEX`. Give the
image as a tag, not as a digest. Use only one signer form.

The engine does these steps in this order:

1. Before it changes this PC, the engine runs the bundled
   `tunaos-media-helper.exe check-image`. The helper finds the signature of
   the image. It checks either the requested keyless repository and branch,
   or the key from the named repository against the pinned hash.
2. The engine downloads the image by the digest that the helper checked, not
   by the tag. A tag that moves during the install has no effect.
   When the connection drops, it tries each part at most three times.
3. The installer on the next start installs only that download.
   If the download is missing or fails its check, the installer stops.
   It does not download the image again, because it cannot check a
   signature.

The engine refuses the install and changes nothing when:

- the image has no signature
- another repository signed the image
- the key file is missing, has a different hash, or cannot verify the signature
- the keyless signature does not match the repository and branch you named
- the helper is missing or gives no clear answer
- you gave no signer, and the image reference does not name one
- you gave no signer, and the image has no tag or is given as a digest

## Images in the catalog of the installer

You give no signer for an image that the installer lists itself, also an
experimental one. The engine checks it all the same (issue #939):

1. The engine finds the image in the
   [Bootables](https://github.com/tuna-os/bootables) catalog, by its exact
   reference.
2. The bundled helper checks the signature of the Bootables catalog. That
   catalog names who must have signed the image, and the digest that Bootables
   checked. The helper checks that signature on that digest.
3. The engine downloads that digest, and the installer on the next start
   installs only that download. This is as for a custom image. It also applies
   to an unbranded build and when `WOOTC_PRELOAD=0` is set.

The digest can be older than the one that the tag names now. The first update
of the installed system gets the newer one.

The engine stops before it changes Windows, with a sentence that names the
system, when:

- the image has no signature from the project that Bootables names. The
  sentence also names that project.
- Bootables has no listing for the image. On 2026-12-30 these are
  `ghcr.io/tuna-os/ohio-nvidia:stable` and `ghcr.io/tuna-os/flounder:gnome`,
  both experimental.
- Bootables hides the listing, or its latest check of the image failed.
- the Bootables catalog has no valid signature
- there is no network, or `tuna-os.github.io`, the registry or
  `raw.githubusercontent.com` does not answer. An image that is already
  downloaded does not change this: each install checks again.

A brand can have its own catalog. Each image in it needs a Bootables listing.

## Images that your organization or the installer brings

| Image | Check |
|---|---|
| In the catalog of the installer, and also in `C:\wootc\images.json`, in `AllowedImages`, or named by `--managed` | Checked as above. A policy chooses an image. It does not turn off the check. |
| Only in `C:\wootc\images.json`, `AllowedImages` or `--managed` | Not checked. The administrator chose the image, and Bootables does not say who must sign it. |
| Included with an offline installer | Not checked, because it must install without a network. Who made the installer chose these bytes. The installer on the next start installs only the included copy. |

An offline installer with the old `store` format does not count as included.
The app checks and downloads its image when the catalog of the installer lists
it. An image that the engine downloaded for an earlier install does not count
either.

## Where you can use it

| Installer | With custom signer flags | Without them, for an image that needs a signer |
|---|---|---|
| Alpha channel | Refused | Refused |
| Beta and stable channels | Allowed | `ghcr.io/owner/name:tag` must have the signature of `owner/name`; others refused |
| Branded installer (`hideCustomImage`) | Refused | Refused |
| `AllowedImages` policy | Refused. You give no signer for an image that the policy allows | Refused, because the policy does not allow the image |
| `--managed` | Refused, as for all install flags | Not checked, unless the catalog of the installer lists the image |

## Limits

- The app window has fields for a custom image only for a USB stick ("Use your
  own image" above the list of systems). To move a Windows computer to a custom
  image, use the command line.
- The engine checks the signature once, at install time.
- Later updates of the installed system (`bootc upgrade`) get the tag from
  the registry. The move off `root.disk` also gets the tag. The app does not
  check these.
- Linux in a virtual machine on Windows does not use this check.
- A full move with the check of a catalog image is **proven** in a VM for
  `ghcr.io/ublue-os/bluefin:stable`: `windows-e2e-nightly.yml` run 52783864085
  (2026-12-30, `gui_install` on, no BitLocker). `WOOTC_PRELOAD=0` was set, so
  only the check could start the download on Windows. The installer used that
  download without the registry, and the first Linux start reported its digest,
  `sha256:48edb7654b72b370d5d4d9e50e965903a0958539015083538076b196bb82fb99`.
  Someone opened the pictures of the download, the Bluefin desktop and the
  return to Windows. No log of the run holds the answer of the check itself.
  `TestCatalogImageLive` shows that answer for the same digest (run
  52783865010).
- A refusal of a catalog image in a full VM move is **unproven**.
  `TestCatalogRefusalLive` in `windows-custom-image.yml` covers it on a Windows
  runner: the engine meets a wrong signer and an unsigned image, and must stop
  before the download. The images and signatures are real. The Bootables catalog
  is a stand-in, because the real one names no wrong signer.
- A full move of a Windows PC to a custom image is **unproven**.
  `windows-e2e-nightly.yml` run 51999479087 of the E2E lane below succeeded on
  2026-12-26 (started 20:04 UTC, `engine_install` on, with
  `ghcr.io/hanthor/bst-template-test:latest`). Someone opened its four
  engine-install pictures (converted from `.ppm`) and read every file of its
  small `engine-install-run-51999479087-1` artifact. The run used a VM. It says
  nothing about physical hardware, a PC with BitLocker on or other images.
  - Proven by the opened files: the engine refused the wrong signer,
    `tuna-os/bst-image-template`, for `ghcr.io/hanthor/bst-template-test:latest`
    (digest
    `sha256:d6d8a151404e5560b7f01b65f3a43e9d342c0c8557e999d005f3dac154f4fe1f`;
    the helper check found the signer `hanthor/bst-template-test`). It refused
    `ghcr.io/hanthor/bst-template-test/live-iso:latest` as unsigned. Both
    installs failed in "Downloading your Linux system", about 5 s after they
    started. The next install ran 20:12:13 to 20:32:55 UTC (1242 s), went
    through every phase to `commit`, and ended with "install complete: system
    is armed to boot the deployer on next restart".
  - What each picture shows:
    - `engine-install-other-signer-refused` and `engine-install-unsigned-refused`:
      the Windows 11 desktop (Recycle Bin, Microsoft Edge, the `wootc-e2e...`
      folder, `Daily_Tasks`), with the run id on the wallpaper and the clock at
      5:10 AM and 5:11 AM. The clocks match the refusal times in the logs
      (20:10 and 20:11 UTC). Windows
      was still running after each refusal. The pictures show no error and no
      Linux entry, because the engine has no window. The refusals rest on the
      engine output, not on the pictures. That nothing changed on disk after each
      refusal has no opened evidence: the snapshot comparison is not in the
      artifact.
    - `engine-install-installed`: all black (every pixel is 0). It shows nothing
      and proves nothing. The reason is unproven.
    - `engine-install-first-linux-start`: the Bluefin login screen, with the
      user `wootc`, in German ("Nicht aufgeführt?"), at 05:48 on 27 December.
      Linux started from the disk and reached its login screen. The picture does
      not show which image digest booted.
  - Still unproven: that the deployer finished (its log is not in the small
    artifact), that the first Linux start passed the image digest check of the
    app, that Windows returned and reported the install as healthy, and that the
    install used the default signer (the kept output does not show the command;
    the harness gives no `--signed-by`). The artifact has no `install.state.json`
    and no `*.timeout.txt`. `run-e2e.current` ends with "exited (status 0)".
  - The lane stays unproven until a run has an `engine-install-installed`
    picture that is not black, and the later steps above have a log or a picture
    that someone has opened.
- Run 51974962645, on main at `13be3420` (2026-12-26), the scheduled run,
  succeeded. Its engine output shows the same refusals and the same armed
  install. None of its pictures has been opened.
- Run 51677024199, on main at `f26f90a2` (2026-12-25), also succeeded. No
  picture of it has been opened.
- Run 51654630344, on main at `8173addc`, also succeeded. No picture of it has
  been opened.
- After run 51654630344, the deployer changed: for a composefs image, it now
  installs from the checked download itself (`7887b4be`). The commit of run
  51677024199 includes this change, and the run succeeded. No deployer log or
  picture of the run has been opened, so the change is still unproven.
- Earlier runs of this lane did not pass. Run 51400152722 stopped in the
  deployer, because the manifest of the test image does not have the optional
  `mediaType` field. In run 51482298935 the test harness rejected its own
  handoff. Run 51568520187 ended without a verdict for the unsigned image. In
  run 51565972439 the engine command gave no exit code within 2400 s; the cause
  is unproven. Runs 51623357616 and 51625765678 failed after the first Linux
  start, because Linux reported another image digest than that of the download.

## Test it end to end

The engine-install lane of the Windows E2E test runs the installed engine
from the command line. It never opens the app window. It uses
`ghcr.io/hanthor/bst-template-test:latest`, which the catalog does not list.

To start the lane, dispatch the workflow `windows-e2e-nightly.yml` on main
with these inputs:

- `image`: `ghcr.io/hanthor/bst-template-test:latest`
- `gui_install`: on
- `engine_install`: on

The workflow also runs this lane on its own each Saturday.

On a Linux PC with KVM, the same lane is
`WOOTC_E2E_GUI_FRONTEND=native ./run-e2e.sh --gui-install --engine-install IMAGE`
in `windows/tests/e2e`. The harness refuses other images and the options that do not
fit the lane, before it starts a VM.

The lane does these steps in this order:

1. It names a wrong signer. The engine must refuse with `other-signer`.
2. It names an image without a signature. The engine must refuse with
   `unsigned`.
3. After each refusal, it checks that the disk image, the EFI files, the boot
   entries and the bundle did not change.
4. It installs with the right signer and without `--signed-by`. Then it checks
   the bundle, the boot arguments and the one-time boot entry.
5. It restarts the PC and follows the same path as the other lanes: the
   installer, the first Linux start and the return to Windows.

The hosted run keeps the engine's output in a small artifact,
`engine-install-<case>-<run id>-<attempt>`. When a command gives no exit code,
it also holds two readings of the download.
Runs after this change also keep the redacted command line of each step
(`*.args.txt`, which shows whether `--signed-by` was given), `*.state.json`,
`bundle.json`, `grub.cfg`, `one-shot.txt`, `results.jsonl`, the deployer logs
and the first-start digest check records. No run has produced them yet, so
every item they would prove stays unproven.

The same artifact holds a few pictures of the VM screen, named
`engine-install-other-signer-refused.png`, `engine-install-unsigned-refused.png`,
`engine-install-installed.png` (the install has ended, before the restart) and
`engine-install-first-linux-start.png` (after the first-start check passed).
A host without ffmpeg keeps a `.ppm` file instead of the `.png`. The run is red
when one of the four is missing or is not a picture, and the upload step fails
when it finds no file. A green run therefore means that the four files were
captured and uploaded. It does not mean that they show the right screen: a
picture counts as evidence only when a person has opened it.
