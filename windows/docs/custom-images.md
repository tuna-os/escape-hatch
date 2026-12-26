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

## Images that need no signer

The engine installs these images without a signature check when you give no
signer. The image reference must match exactly:

- an image in the catalog of the installer, also an experimental one
- an image in the `C:\wootc\images.json` file of your organization
- the image that an offline installer includes
- an image that the `AllowedImages` policy allows

An image that the engine downloaded for an earlier install is not on this list.

## Where you can use it

| Installer | With custom signer flags | Without them, for an image that needs a signer |
|---|---|---|
| Alpha channel | Refused | Refused |
| Beta and stable channels | Allowed | `ghcr.io/owner/name:tag` must have the signature of `owner/name`; others refused |
| Branded installer (`hideCustomImage`) | Refused | Refused |
| `AllowedImages` policy | Refused. An image that the policy allows needs no signer | Refused, because the policy does not allow the image |
| `--managed` | Refused, as for all install flags | Not checked: the administrator chose the image |

## Limits

- The app window has no field for a custom image yet. Use the command line.
- The engine checks the signature once, at install time.
- Later updates of the installed system (`bootc upgrade`) get the tag from
  the registry. The move off `root.disk` also gets the tag. The app does not
  check these.
- A full move of a Windows PC to a custom image is **unproven**.
  `windows-e2e-nightly.yml` run 51974962645 of the E2E lane below succeeded on
  2026-12-26. It was the scheduled Saturday run, on main at `13be3420`, with
  `ghcr.io/hanthor/bst-template-test:latest`, `gui_install` on and
  `engine_install` on. No picture of it has been opened: its pictures are in the
  very large `e2e-run-<id>` artifact. The run used a VM. It says nothing about
  physical hardware, a PC with BitLocker on or other images.
  - The files of its small engine-install artifact show these results. The
    engine refused the wrong signer, `tuna-os/bst-image-template`, for
    `ghcr.io/hanthor/bst-template-test:latest`. The helper check named the
    digest `sha256:d6d8a151404e5560b7f01b65f3a43e9d342c0c8557e999d005f3dac154f4fe1f`
    and the signer it found, `hanthor/bst-template-test`. The engine refused
    `ghcr.io/hanthor/bst-template-test/live-iso:latest` as unsigned. Then the
    install ended with "install complete: system is armed to boot the deployer
    on next restart".
  - The kept install output does not show the command or a signature check, and
    no digest of the install. That the install used the default signer follows
    from the harness, which gives no `--signed-by`.
  - The output stops before the restart. The later steps rest only on the green
    result and the checks of the harness, not on a log that was read: that
    nothing changed after each refusal, that the deployer finished, that the
    first Linux start passed the image digest check of the app, and that
    Windows returned and reported the install as healthy.
  - The next engine-install run keeps its own pictures (see the lane below). The
    next scheduled run, on 2027-01-02, is the one whose pictures can prove the
    lane, once someone has opened them.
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

The same artifact holds a few pictures of the VM screen, named
`engine-install-other-signer-refused.png`, `engine-install-unsigned-refused.png`,
`engine-install-installed.png` (the install has ended, before the restart) and
`engine-install-first-linux-start.png` (after the first-start check passed).
A host without ffmpeg keeps a `.ppm` file instead of the `.png`. The run is red
when one of the four is missing or is not a picture, and the upload step fails
when it finds no file. A green run therefore means that the four files were
captured and uploaded. It does not mean that they show the right screen: a
picture counts as evidence only when a person has opened it.
