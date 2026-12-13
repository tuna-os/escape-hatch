# Custom images on Windows

You can move a Windows PC to your own bootc image, such as an image that you
build from [bst-image-template](https://github.com/tuna-os/bst-image-template).
The engine installs the image only when your GitHub repository signed it.
This is the same check that the Linux helper does before it builds an ISO
(issue #212).

## What the image needs

- The image is public on `ghcr.io`.
- A workflow on the `main` branch of your GitHub repository signs the image
  with keyless cosign. The template's build workflow does this.
- The image has a version for 64-bit PCs (`linux/amd64`).

## Install from the command line

Run the engine as an administrator:

```powershell
wootc-engine.exe install --image ghcr.io/owner/name:latest --signed-by owner/name --username me --password ...
```

`--signed-by` is the repository that must have signed the image, written as
`owner/name`. Give the image as a tag, not as a digest.

The engine does these steps in this order:

1. Before it changes this PC, the engine runs the bundled
   `tunaos-media-helper.exe check-image`. The helper finds the signature of
   the image. Then it checks that a workflow on the `main` branch of the
   repository made the signature.
2. The engine downloads the image by the digest that the helper checked, not
   by the tag. A tag that moves during the install has no effect.
3. The installer on the next start installs only that download.
   If the download is missing or fails its check, the installer stops.
   It does not download the image again, because it cannot check a
   signature.

The engine refuses the install and changes nothing when:

- the image has no signature
- another repository signed the image
- a workflow on a branch other than `main` signed the image
- the helper is missing or gives no clear answer

## Where you can use it

| Installer | `--signed-by` |
|---|---|
| Alpha channel | Refused |
| Beta and stable channels | Allowed |
| Branded installer (`hideCustomImage`) | Refused |
| `AllowedImages` policy | Only for an image that the policy allows |
| `--managed` | Refused, as for all install flags |

Without `--signed-by`, the install works as before.

## Limits

- The app window has no field for a custom image yet. Use the command line.
- The engine checks the signature once, at install time.
- Later updates of the installed system (`bootc upgrade`) get the tag from
  the registry. The move off `root.disk` also gets the tag. The app does not
  check these.
