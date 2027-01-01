# `tunaos-media-helper` protocol (version 1)

The Escape Hatch GUIs (macOS SwiftUI, Windows WinUI 3, Linux GTK4) never
build or write anything themselves. They spawn `tunaos-media-helper`, a Go CLI
in [`helper/`](./) that wraps the tacklebox engine (the same engine the
browser WASM build and `purebuild` use), and read its events.

## Transport

Every subcommand writes **JSON Lines** events (one JSON object per line, UTF-8)
to stdout, or to the file given by `--events PATH` (append; needed when the
helper runs elevated through an OS prompt that does not forward stdout — macOS
`osascript ... with administrator privileges`, Windows `ShellExecute runas`).
Human logs go to stderr.

Exit codes: `0` = success, `1` = failure (an `error` event precedes it),
`2` = usage error, `130` = cancelled (SIGINT/SIGTERM, or Windows
CTRL_BREAK; also: the GUI may create the file `--cancel-file PATH` and the
helper polls it every second).

`--events PATH` and `--cancel-file PATH` are accepted by every subcommand.

## Common events

```
{"event":"progress","phase":"download|unpack|overlay|erofs|esp|iso|write|verify","current":123,"total":456,"unit":"bytes|layers|steps","message":"Unpacking layer 3/12"}
{"event":"log","level":"info|warn","message":"..."}
{"event":"error","kind":"network|storage|permission|device-changed|verify-mismatch|image-mismatch|signature|engine|cancelled|usage","message":"human readable, one sentence"}
```

`total` is `0` when unknown. GUIs must ignore unknown fields and unknown
`event` values.

Error kinds with extra fields:

- `storage` from the free-space check adds the numbers and the folder:
  `{"event":"error","kind":"storage","message":"This needs about 20 GB free in /home/u/.cache/…; there is 14 GB. Free up some space and try again.","requiredBytes":N,"availableBytes":M,"path":"/abs/dir"}`.
  `path` is the folder that is short of space. The GB numbers in the message
  are decimal (1 GB = 10⁹ bytes): `requiredBytes` rounded up,
  `availableBytes` rounded down.
- `image-mismatch` (no extra fields): the published live overlay does not fit
  any copy of the image that the registry still has. `build` finds this
  before it downloads the image.
- `signature` (custom images, `check-image` and `build --image`): no
  signature of the image passes the check. The error adds `"reason"` and
  the signer fields of the `signature` event (item 7). These are
  `signedBy` (`"owner/repo"`, the repository that the caller named),
  `signedByUrl`, `branch` and `method`. A key adds `keyPath`, `keyUrl`
  and `keySha256`. The reasons are these:
  - `unsigned`: the image has no signature.
  - `other-signer`: the image has signatures, but none from the signer
    (the workflow on that branch, or that key).
  - `no-key`: the repository has no key file at that path on that branch.
  - `key-changed`: the key file is not the file that `--key-sha256` names.
  - `bad-key`: the key file is not a PEM file with one ECDSA key on the
    P-256 curve.
  - `catalog` (`--bootables` only): the Bootables catalog does not have a
    valid signature from Bootables (item 8). This error has `listing` and
    no signer fields.

  The helper downloads only manifests, signatures and the key file before
  this error.
- `usage` from `--bootables` adds `"reason"` and `"listing"` (item 8) when
  the catalog does not offer the listing.

## Subcommands

1. `version` →
   `{"event":"version","helper":"<semver>","engine":"<tacklebox module version>","protocol":1}`

2. `catalog [--base-url https://iso.tunaos.org]` → fetches
   `catalog-snapshot.json`, `builder-config.json` and `guided-catalog.json`
   from the base URL (falls back to a copy embedded at build time if offline,
   and says so with a `log` warn), and emits

   ```
   {"event":"catalog","snapshotDigest":"sha256:...","defaultTarget":"bonito:gnome:linux/amd64",
    "desktops":[{"id":"gnome","label":"GNOME","description":"..."}],
    "bases":[{"id":"bonito","label":"Fedora 44"}],
    "targets":[{"id":"bonito:gnome:linux/amd64","base":"bonito","desktop":"gnome","platform":"linux/amd64",
                "edition":"standard","hardware":"generic","image":"ghcr.io/tuna-os/bonito:gnome",
                "compressedSize":1625549436,"browserQualified":false}]}
   ```

   Only selectable, available targets; ordering of desktops/bases follows
   builder-config facet order. GUIs show standard/generic targets for the host
   architecture by default.

   The event also says what was tested. tunaOS computes `offer.app` in the
   snapshot from its installation tests (`docs/build-pipeline.md` there). The
   helper adds one rule: a pass counts only for the installer that was tested.
   The nightly test uses a prepared installer image, so its pass counts only
   for a target with `installer`. For the other targets the app builds the
   installer, and only a browser receipt of that same target counts. A receipt
   comes from a 64-bit Intel or AMD PC without an NVIDIA driver, so it never
   counts for ARM, x86-64-v2 or NVIDIA.

   ```
   {"event":"catalog",...,"generatedAt":"2026-12-22T06:00:00Z",
    "targets":[{...,"tested":"untested","testNote":"No test has installed ...","variant":"NVIDIA"}],
    "withheld":[{"id":"hummingbird:gnome:linux/amd64","note":"It failed ..."}],
    "unoffered":[{"image":"ghcr.io/tuna-os/wolffish:tuna","platform":"linux/amd64"}]}
   ```

   - `tested`: `passed` or `untested`. Absent when the snapshot has no test
     results: an app then claims nothing and lists the target as before. An
     app reads any other value as `untested`.
   - `testNote`: a text for people. It says which test passed and when, and if
     it installed another build of the image. For an untested target it gives
     the reason, for example a pass with another installer.
   - `variant`: what sets the target apart from the standard image for a
     64-bit PC. Absent for that image.
   - `withheld`: targets that failed their last test or have a known defect.
     They are not in `targets`. An app never offers them; `build --target`
     refuses them with a `usage` error.
   - `unoffered`: TunaOS images that no target installs. `build --bootables`
     and `build --image` refuse them with a `usage` error, although
     `check-image` passes. An app refuses them after the check.
   - `generatedAt`: when the snapshot was made.

   To make a USB stick, an app lists an untested target like any other, with
   the label "Not tested" and its `testNote`. It repeats the label before it
   erases the stick. There is no switch. `defaultTarget` is an untested
   target only when the website's documents have no tested one. To move a
   computer, an app is stricter: it hides untested systems until the person
   asks for them. To install beside macOS, it never offers them. "Not
   tested" is our word. "Preview" is a project's own word about its system.
   An app does not use "Experimental" for either.

   A target whose snapshot entry carries a pinned prepared installer image
   also carries it, with all six fields:

   ```
   "installer":{"ref":"ghcr.io/tuna-os/ohio-installer:ohio-tuna-20261213",
                "manifestDigest":"sha256:...","sha256":"sha256:...",
                "sizeBytes":22579003904,
                "receiptDigest":"sha256:...",
                "cosignIdentity":"https://github.com/tuna-os/tunaOS/.github/workflows/image-installer.yml@<sha>"}
   ```

   Tuna Desktop and Pantheon have no entry in `builder-config.json`: the ISO
   builder cannot make them. A target with one of these desktops is in the
   list only when it has a valid pin and its base is in the base facet. The
   helper supplies the label and the description, and lists these desktops
   after the configured ones. An entry in `builder-config.json` wins.

   An image built in its own repository (Ohio, base `ohio`) is not in the
   website's documents. The helper adds it from its own list
   (`helper/internal/catalog/siblings.go`) to the live and to the embedded
   documents, on a base after the configured ones. `snapshotDigest` does not
   cover that list. Its `ref` names the manifest digest, not a tag. Its base
   label says "(alpha)". When the website lists the target, its entry wins.

   The pin is the exact image CI qualified, by digest. A missing or
   malformed pin reads as no pin: no installer medium for that cell, never
   a guessed reference. The apps fetch a pinned image with `medium`
   instead of building an ISO for the target, and the helper verifies the
   cell's keyless signature and qualification receipt before a byte is
   written.

   A base `label` names the distribution ("Fedora 44"), never the code name.
   An app shows the pair as "TunaOS GNOME · based on Fedora 44"
   (`catalog/README.md`, "Display names"). The `id` is the code name in lower
   case; apps do not show it as a name.

3. `build (--target ID | --request build-request.json | --image REF [SIGNER] | --bootables OWNER/ID) --out PATH [--platform linux/amd64|linux/arm64] [--workdir DIR] [--flatpaks default|none|id,id] [--base-url URL] [--clean]`
   → builds the ISO with the tacklebox engine exactly as the browser does for
   that catalog target (BuildRequest v1 constructed the same way as
   `buildRequestFromForm` in `app/public/app.js`: pinned resolvedInputs,
   per-desktop `default_flatpaks` from builder-config, outputFilename, label).
   When the target carries a pinned installer image (see `catalog` above),
   `build --target` stages that image with `medium` instead of building.
   Emits progress events, then
   `{"event":"done","path":"/abs/out.iso","bytes":N,"sha256":"..."}`.

   Before it downloads anything, `build` does these checks:

   - **System image signature** (`build --target`, and `build --request`
     without a `cell`). The helper checks that the pinned platform manifest
     (`platformManifestDigest`, or the manifest the tag names when the
     request pins none) carries a cosign signature of the catalog signer:
     the `tuna-os/tunaOS` workflow `.github/workflows/reusable-build-image.yml`
     on `main`, issued by GitHub Actions (`trustedSigners` in
     `catalog/catalog.json`). A signature on the index that lists the
     digest also counts. Nothing is built from an image that fails. The
     failure is a `signature` error with the same `reason` values as
     `--image` (`unsigned`, `other-signer`); a registry fault is `network`,
     and so is a signature that the helper cannot read. This applies to
     the index and its signatures too, also when the registry does not have
     the index that the request pins.
     When the live overlay check below moves the base, the base that is
     built is checked too. A `--request` file with `"customImage": true` and
     no `cell` is refused with a `usage` error: a request file cannot name
     its signer, so use `build --image REF SIGNER`. Paths with a `cell` are
     unchanged (`medium` checks the installer image).
   - **Live overlay.** When the request pins `platformManifestDigest` but
     not `liveOverlayDigest`, the helper reads the published overlay
     (`ghcr.io/tuna-os/live-overlay:<variant>-<flavor>`) for the target
     platform and its base annotation. It pins the overlay it read. When the
     overlay was built on another base, the helper builds that base instead:
     `platformManifestDigest` = `liveOverlayBaseDigest` = the overlay's
     base, `configDigest` = that base's config, `indexDigest` and
     `qualificationId` are cleared. It says so in an `info` log. When the
     registry no longer has that base, the build stops with
     `image-mismatch`. When no overlay is published, the request does not
     change.
   - **Free space** (`storage` error, see above). The model is
     `helper/internal/engine/space.go` `Requirement`: the ISO is about
     8 × the catalog's `compressedSize` for the first 2 GiB and 4 × the rest.
     The work folder needs the ISO size plus 1 GiB, and the ISO folder needs
     the ISO size plus 256 MiB. When both are on the same disk, the sum
     applies. A stick of a custom image or a listing adds the installer,
     3 GiB, once to each folder. When it starts the TunaOS live system,
     `compressedSize` in the formula is that system and the image is the
     addition. Downloads kept from an earlier try are already on the disk,
     so the helper subtracts them. The website shows the same number.

   `--image REF [SIGNER]` builds a custom image, one that is not in the
   catalog. `REF` and `SIGNER` are as for `check-image` (item 7). First the
   helper does the `check-image` check and emits the same `signature`
   event. Then it logs an `info` line that says that the image does not
   come from TunaOS, and names the repository.

   The stick starts the custom image's own desktop, with the TunaOS
   installer added to it, and installs that same image with no network. The
   installed computer gets its updates from `REF`. A TunaOS image is
   refused with a `usage` error: pick its catalog target instead.

   The request is a `customImage` request with an `installerKit`: `source`
   (the catalog's standard GNOME image), `overlayDigest` and `baseDigest`
   of its published live overlay, and `name` (what the installer shows).
   The helper checks the signature of that base first, as for a catalog
   target. `platformManifestDigest` and `indexDigest` are the digests that
   the helper checked; the engine fetches that manifest by digest and does
   not read the tag again. The engine takes only the installer's Flatpak
   installation and polkit files from the overlay.

   A system with no desktop has nothing to try from the stick. This is a
   listing whose desktop is `none`, or an image in which the engine finds no
   desktop or no flatpak, or that ships a Flatpak installation of its own.
   Its stick starts the TunaOS live system with the TunaOS installer and
   carries the image: a catalog request with a `payload` (`image`, `name`,
   `platformManifestDigest`, `indexDigest`).
   `--platform linux/arm64` builds an ARM stick (item 7). `--platform` goes
   only with `--image` and `--bootables`. TunaOS publishes no installer for
   ARM yet. Thus an ARM stick starts the system to try it, its request has
   no `installerKit` and no `payload`, and it has an installer only if the
   image has its own.
   The `signature` event and the `bootables` event of a listing say with
   `"installer":true` that the stick gets the installer, and with
   `"installer":false` that it does not (an ARM stick). An app must call the
   result an installer only when the field is true. A false or missing field
   means that the app must not (#1000).

   `--bootables OWNER/ID` builds the image of a Bootables listing (item 8).
   The helper emits the `bootables` event, and then does the same steps as
   for `--image`, with the image and the signer that the catalog names. The
   installer shows the listing's `displayName`.
   The helper builds the digest that the catalog names, not the digest
   that the tag names now. The request keeps the tag, so the installed
   system gets its updates from that tag.

   Work happens in `<workdir>/build-<key>`, one folder per target (image,
   platform and pinned digest). `--workdir` defaults to an OS cache folder.
   Every downloaded layer is kept there, checked against its digest, also
   after a failed or cancelled build. The next `build` of the same target
   starts from those files and continues a partly downloaded layer. The
   helper says so in an `info` log at the start, and names the folder and
   size it kept in an `info` log at the end of a failed build. The folder
   is deleted after a successful build, when a build of another target
   starts, and by `--clean` (which deletes kept files before it builds).

   Progress phases come in this order, each once: `download` (bytes of the
   image layers; `total` is the sum of the layer sizes), `unpack` (layers;
   the engine applies the last layers after the download ends), `overlay`
   (live overlay layers, then `steps` with `total` 0 while the live system is
   set up), `erofs` (bytes of the live root), `esp` (`steps`), `iso` (bytes
   of the ISO file, then of its checksum pass).

4. `medium --cell REF --out PATH [--resume] [--layout-name NAME]` → stages a
   prepared installer cell with the `tacklebox write-medium` engine. It never
   builds an ISO. `REF` is a registry ref or an OCI layout directory. Emits
   progress events, then
   `{"event":"done","path":"/abs/staged.img","bytes":N,"sha256":"...","manifest":"sha256:...","verified":true}`.
   The engine checks every chunk, the whole stream, and the read-back.
   `verified` covers the staged file; `write` checks the stick again. Pass
   the staged file to `write --iso` as the image. `--resume` keeps the target
   and skips chunks that already match. Before a byte is written, the engine
   checks the image's keyless Sigstore signature and its qualification
   receipt. The helper sets who must have signed it from the cell's
   repository (`helper/internal/engine/signers.go`) and passes the Sigstore
   trusted root it embeds. A cell from any other repository, or one whose
   signature or receipt does not check, fails with `verify-mismatch` and
   writes nothing.

5. `drives [--exclude PATH]` →
   `{"event":"drives","drives":[{"id":"stable id (disk serial/by-id path or Windows disk number+serial)","path":"/dev/sdb | /dev/disk4 | \\\\.\\PhysicalDrive2","name":"SanDisk Ultra","sizeBytes":N,"bus":"usb|sd|other","removable":true,"mounted":["/media/..."],"systemDisk":false}]}`.
   Never lists the system/boot disk or the disk that holds `--exclude PATH`
   (the ISO's own disk).

6. `write --iso PATH --device ID [--fd N] [--no-verify]` → re-resolves ID
   right before writing and refuses (`device-changed`) if path/size/serial no
   longer match; unmounts/locks/dismounts the disk's volumes (macOS
   `diskutil unmountDisk`, Windows FSCTL_LOCK_VOLUME + FSCTL_DISMOUNT_VOLUME
   on every volume of the disk, Linux: the GUI unmounts via udisks2), writes
   the raw ISO (macOS `/dev/rdiskN`, Windows `\\.\PhysicalDriveN`, 4 MiB
   aligned writes), fsyncs, reads back and compares SHA-256 (`verify` phase)
   unless `--no-verify`, ejects when done. `--fd N` = write to an
   already-open, inherited writable file descriptor instead of opening the
   path (Linux Flatpak: the GUI gets the fd from udisks2
   `Block.OpenDevice("w")` with polkit and passes it). Emits
   `{"event":"done","device":"...","bytes":N,"verified":true}`.

7. `check-image (--image REF [SIGNER] | --bootables OWNER/ID) [--platform linux/amd64|linux/arm64]` → checks that `SIGNER` signed the
   image `REF`. `REF` is `ghcr.io/owner/name[:tag]` or
   `quay.io/owner/name[:tag]`; the tag defaults to `latest`. The helper
   reads no other registry. It downloads only manifests, signatures and the
   key file (tuna-os/escape-hatch#212, #236). `SIGNER` is one of these:

   - `--signed-by OWNER/REPO`: a keyless signature by a workflow of the
     GitHub repository `OWNER/REPO` on its `main` branch.
   - `--signed-by OWNER/REPO@BRANCH`: the same, on the branch `BRANCH`
     only. Use it when the repository signs from a branch other than
     `main`. A signature from `main` does not pass.
   - `--signed-by-key OWNER/REPO@BRANCH:PATH --key-sha256 HEX`: a cosign
     signature made with the key pair whose public key is the file `PATH`
     on the branch `BRANCH` of `OWNER/REPO`. `HEX` is the SHA-256 of that
     file, 64 hex digits.

   Without `SIGNER`, the image `ghcr.io/OWNER/REPO` must have the signature
   that `--signed-by OWNER/REPO` asks for. An image on `quay.io`, or with
   a longer path, has no default: the helper gives a `usage` error.

   `--platform linux/amd64|linux/arm64` names the processor type of the
   computer that the stick is for (tuna-os/escape-hatch#946). Without it
   the helper uses `linux/amd64`. Any other value is a `usage` error. With
   it, the helper checks the signature for that entry of an index. For an
   image that is one manifest, the helper also reads the image
   configuration and checks the processor type. An image without that
   build is a `usage` error with `reason` `no-amd64` or `no-arm64`.

   A branch is one name of letters, digits, `.`, `_` and `-`, with no `/`.
   A path is names of the same letters, with `/` between them. `.` and
   `..` are not names.

   On success the helper emits

   ```
   {"event":"signature","image":"ghcr.io/owner/name:latest","signedBy":"owner/name",
    "signedByUrl":"https://github.com/owner/name","branch":"main","method":"keyless",
    "signedDigest":"sha256:...","platformDigest":"sha256:...","installer":true}
   ```

   `installer` is explained under `build --image` (item 3).

   A key signer adds the key fields, and `method` is `key`:

   ```
   {"event":"signature","image":"ghcr.io/ublue-os/bluefin:stable","signedBy":"ublue-os/bluefin",
    "signedByUrl":"https://github.com/ublue-os/bluefin","branch":"main","method":"key",
    "keyPath":"cosign.pub","keyUrl":"https://raw.githubusercontent.com/ublue-os/bluefin/refs/heads/main/cosign.pub",
    "keySha256":"...","signedDigest":"sha256:...","platformDigest":"sha256:...","installer":true}
   ```

   Show `signedBy` as the repository that signed the image. For a key,
   also say that the key comes from that repository. On failure the helper
   emits a `signature` error (see "Common events").

   The check for each signer:

   - The helper reads the tag once. It checks the manifest that the tag
     names: an index, or its entry for the processor type (`linux/amd64`
     without `--platform`) when only that is signed.
   - Keyless: the helper takes the Sigstore bundles that cosign stores as
     referrers of that digest (the referrers API, or the `sha256-<hex>`
     tag). A bundle passes only when it verifies against the Sigstore
     trusted root in the helper, with a transparency log entry. Its
     certificate must say all of these things. The identity is a workflow
     file in `.github/workflows/` of `OWNER/REPO` at `refs/heads/BRANCH`.
     GitHub Actions issued it. The run belonged to
     `https://github.com/OWNER/REPO` on `refs/heads/BRANCH`. Owner and
     repository names match without case, as on GitHub. A DSSE bundle must
     carry the cosign signature predicate
     (`https://sigstore.dev/cosign/sign/v1`), not another attestation.
     When no bundle passes, the helper also reads the classic cosign
     signatures in the tag `sha256-<hex>.sig` (tuna-os/escape-hatch#254).
     A classic keyless signature keeps its certificate and its transparency
     log entry in the layer annotations. It passes only when it meets the
     rules for a bundle, and it must also have a signed certificate
     timestamp. Its payload must name the digest and the repository, as for
     a key signature.
   - Key: before it reads the image, the helper downloads
     `https://raw.githubusercontent.com/OWNER/REPO/refs/heads/BRANCH/PATH`.
     The helper makes this address from the parts above. It takes no
     address from its caller, follows no redirect and reads at most 16 KiB.
     When the SHA-256 of the file is not `HEX`, the check stops with
     `key-changed`. The file must be a PEM file with one ECDSA key on the
     P-256 curve, as `cosign generate-key-pair` makes. Then the helper takes two
     kinds of signature of the digest. The first kind is the classic cosign
     signature: the tag `sha256-<hex>.sig`, with one simple signing payload
     in each layer and the signature in the layer annotation
     `dev.cosignproject.cosign/signature`. The second kind is a Sigstore
     bundle that names a public key, as cosign 3 writes. A classic
     signature passes when the key verifies it, and its payload has the
     type `cosign container image signature`, the digest that the helper
     checks, and the same repository (`HOST/OWNER/NAME`, a tag or digest
     after it is ignored). A bundle passes when the key verifies it and it
     signs the digest. A DSSE bundle must carry the cosign signature
     predicate.

   A workflow in `OWNER/REPO` that another repository calls (a reusable
   workflow) does not pass: the run must belong to `OWNER/REPO`. A keyless
   signature does not pass for a key signer, and a key signature does not
   pass for a keyless signer. An image that is not found or not public is a
   `usage` error. When the helper cannot read the registry or the key file,
   it reports a `network` error, never a `signature` error. The same applies
   when no signature passes and the registry sent signature data that is
   malformed (it cannot be read, or differs from its digest): such data
   does not tell who signed the image. A fault in the
   helper's own check, such as a trust root that does not load, is an
   `engine` error.

   The helper reads quay.io as it reads ghcr.io, without an account. When
   the registry has no `/token` address, its 401 answer names the token
   service (a Bearer challenge). The helper uses that service only when it
   is on the same scheme and host as the registry.

   Security notes:

   - These signers let the helper build more images than keyless signatures
     from `main` do. The caller decides which signer to trust. The Bootables
     catalog is such a caller: it names the key and its hash for each image.
   - The pinned hash makes a changed key file a refusal, not a new trust
     root. When a project changes its key, the caller must give the new
     hash.
   - A branch other than `main` can have less protection in its
     repository. The helper accepts one only when the caller names it.
   - A key signature does not need a transparency log entry, because many
     projects sign without one. Thus the helper cannot see when a key was
     used, and a stolen key signs images until the project changes it.
   - The helper reads images only from ghcr.io and quay.io, and key files
     only from raw.githubusercontent.com.

   `check-image --bootables OWNER/ID` gets the image and the signer from
   the Bootables catalog (item 8). It emits the `bootables` event, and then
   does the check above for that image and signer, with the digest that the
   catalog names. Then it emits the `signature` event, or the `signature`
   error.

8. Bootables listings (`--bootables OWNER/ID` of `check-image` and
   `build`, tuna-os/escape-hatch#226). [Bootables](https://github.com/tuna-os/bootables)
   is a public catalog of bootc images. A listing is the folder
   `images/OWNER/ID` in that repository. `OWNER` is a GitHub owner name
   (letters, digits and single `-`, at most 39). `ID` is lower-case letters,
   digits and `-`, 2 to 63, as `id` in `schema/image.schema.json`. The
   helper refuses all other text with a `usage` error.

   The helper downloads these two files. Their addresses are in the helper,
   and a caller cannot change them:

   - `https://tuna-os.github.io/bootables/v1/catalog.json`
   - `https://tuna-os.github.io/bootables/v1/catalog.json.sigstore.json`

   The second file is a Sigstore bundle for the first. The helper verifies
   it as `cosign verify-blob` does, against the Sigstore trusted root in the
   helper, with a transparency log entry.

   The certificate must say all of these things. The identity is
   `https://github.com/tuna-os/bootables/.github/workflows/publish.yml@refs/heads/main`.
   GitHub Actions issued it. The run belonged to
   `https://github.com/tuna-os/bootables` on `refs/heads/main`. If one of
   these checks fails, the helper stops with the `signature` error, reason
   `catalog`, and uses nothing from the catalog. When the helper cannot
   download a file, it reports a `network` error.

   Then the helper finds the entry whose `owner` is `OWNER` and whose `id`
   is `ID`. It refuses the listing with a `usage` error, with `reason` and
   `listing`, in these cases:

   - `unknown`: the catalog has no such entry, or has it two times.
   - `hidden`: the entry has `hidden` true.
   - `check-failed`: the entry has no `check`, or `check.ok` is false.
   - `no-amd64` or `no-arm64`: `architectures` does not have the processor
     type of `--platform` (`amd64` without it, item 7).
   - `not-offered`: `escapeHatch.signer` is missing or is not a signer that
     the helper accepts, or `escapeHatch.imageRef` is not
     `IMAGE@sha256:DIGEST` for the entry's own `image`.

   A catalog with a `schemaVersion` other than 1 is a `usage` error with
   reason `catalog-version`.

   `escapeHatch.signer` is `{"keyless": "OWNER/REPO[@BRANCH]"}` or
   `{"key": "OWNER/REPO@BRANCH:PATH", "keySha256": "HEX"}`. The helper
   reads these fields with the parsers of `--signed-by` and
   `--signed-by-key`. It does not read `args`.

   Then the helper emits

   ```
   {"event":"bootables","listing":"ublue-os/bazzite","name":"Bazzite","variant":"GNOME",
    "displayName":"Bazzite GNOME","image":"ghcr.io/ublue-os/bazzite:stable","digest":"sha256:...",
    "installer":true}
   ```

   `image` is the entry's `image` and `tag`. `digest` is the digest in
   `escapeHatch.imageRef`, which Bootables checked. The helper removes
   control characters from `name` and `variant`, and keeps at most 60
   characters. Show `displayName` as the name of the system.

   When `image` is an image of the TunaOS catalog, `build --bootables` builds
   it as `build --target` does (item 3). That gives the stick the TunaOS live
   session and installer, and the digest is the one that the TunaOS catalog
   pins, not `digest` above. An image that the TunaOS catalog knows but does
   not offer is a `usage` error.

   Security notes:

   - The Bootables catalog tells the helper which signer to expect for a
     listing. It does not replace the check of the image: the helper checks
     the image signature itself, for that signer. A catalog that names the
     wrong signer does not make the helper build an image that the signer
     did not sign.
   - Only a run of `publish.yml` on `main` of tuna-os/bootables can make a
     catalog that the helper accepts. A change to that workflow or to the
     listings needs a merge to `main` of that repository.
   - The helper does not check the date of the catalog. An old catalog that
     is still signed can name an old digest or an old key. The helper still
     checks the image signature, and the key file must have the hash that
     the catalog names.

   `listings` emits every listing that this item does not refuse without
   `--platform`, project by project in the order of the site. With
   `--all-platforms` it also emits the listings that have only an `arm64`
   build. `architectures` names the builds that this item does not refuse:
   `["amd64"]`, `["arm64"]` or `["amd64","arm64"]`. Pass the one for the
   stick as `--platform` to `check-image` and `build`:

   ```
   {"event":"listings","listings":[{"listing":"ublue-os/bazzite","name":"Bazzite","variant":"",
    "displayName":"Bazzite","summary":"...","variantNote":"...","desktop":"kde","desktopName":"KDE Plasma",
    "base":"Fedora","family":"universal-blue","familyName":"Universal Blue","familySummary":"...",
    "experimental":false,"recommended":true,"logo":"https://raw.githubusercontent.com/...",
    "logoDark":"","color":"#8a2be2","architectures":["amd64","arm64"]}]}
   ```

   The catalog gets the same check, with the same errors. Servers and base
   images have the desktop `none`. `logo` and `logoDark` (for a dark
   background) are `""` unless they are https links to an `.svg` or `.png` on
   `raw.githubusercontent.com`; an app still checks what it downloads. `color`
   is `#rrggbb` or `""`. The list only shows what there is: when the user
   picks a listing, run `check-image --bootables` before step 2.

   `moves` emits the Move catalog (`../catalog/catalog.json`, built into
   the helper) joined with the Bootables catalog. It takes no filter for an
   app or a computer, so every app gets the same list. All three apps read
   it: they take `displayName` (not for TunaOS systems), `logo`,
   `logoDark`, `color` and `preview`. The Linux app applies them to the
   systems of its own bundled catalog, by `id`. The Windows app applies an
   item to a system that its engine offers only when `id`, `listing` and the
   `windows-x86_64` `imageRef` all match. The macOS app does the same with the
   entries of its bundled catalog and the `macos-arm64` `imageRef`. A name
   does not change there during a review or an install.

   ```
   {"event":"moves","moves":[{"id":"bluefin","listing":"ublue-os/bluefin","noListing":"",
    "name":"Bluefin Classic","desktopName":"GNOME","distinguisher":"","base":"Universal Blue (Fedora)",
    "description":"...",
    "platforms":{"windows-x86_64":{"imageRef":"...","status":"green","evidence":{"ref":"https://...","date":"2026-08-22"}},
     "macos-arm64":{"imageRef":"...","verified":false},
     "linux":{"imageRef":"...","proven":[{"host":"bootc","ref":"https://..."}]}},
    "listed":{"displayName":"Bluefin","logo":"https://raw.githubusercontent.com/...","logoDark":"",
     "color":"#3550ec","signer":"ublue-os/bluefin","architectures":["amd64","arm64"],"preview":false}}]}
   ```

   There is one item for each entry that is not `held`, in the order of the
   catalog. The catalog gets the same check as for `listings`, with the same
   errors.

   - `id`, `listing`, `noListing`, `name`, `desktopName`, `distinguisher`,
     `base` and `description` come from the Move catalog. A field that the
     entry does not have is `""`.
   - `platforms` has only the platforms of the entry, each with its
     `imageRef` and its test result as recorded: `status` and `evidence`
     (Windows), `verified` and `evidence` (macOS), and `proven` for each
     kind of host (Linux). `evidence` and `proven` are absent when nothing
     is recorded. The helper does not merge or rank results.
   - `listed` comes from the Bootables catalog. It is `null` when the entry
     has no listing, the catalog has no such listing, or has it two times. A
     listing that this item refuses is still described. `displayName`,
     `logo`, `logoDark` and `color` follow the rules of `listings`. `signer`
     is written as for `--signed-by` (`OWNER/REPO[@BRANCH]`), or
     `OWNER/REPO@BRANCH:PATH` for a key. It is `""` when the catalog names
     no signer that the helper accepts. `architectures` are the processor
     types. `preview` is the listing's `experimental`.

   `listed` is for display only. It does not change which signer a build or
   a move trusts.

9. `systems` and `system --id ID [--out PATH]`: systems of the Bootables
   catalog that are not bootc images, such as Ubuntu Core Desktop and
   Vanilla OS. bootc cannot install them, so there is nothing to build. The
   helper downloads the project's own USB installer instead.

   The helper reads the catalog as in item 8, with the same check of the
   catalog's signature and the same errors. `ID` is the `id` of an item in
   the catalog's `systems`. `systems` emits every system with an installer
   that the helper takes:

   ```
   {"event":"systems","systems":[{"id":"vanilla-os","name":"Vanilla OS","summary":"...",
    "desktop":"gnome","base":"Debian","experimental":false,"note":"","from":"github.com/Vanilla-OS/live-iso",
    "file":"Vanilla-OS-3-stable-amd64.iso","bytes":1756446720,
    "logo":"https://raw.githubusercontent.com/...","logoDark":""}]}
   ```

   `from` is who serves the installer. `note` is what to tell the user
   before they start from the stick, or `""`. `logo` and `logoDark` follow the
  rules of item 8. `bytes` is about the size of
   the download; 0 means that the catalog does not say.

   `system --id ID` emits one of them as a `system` event with the same
   fields. With `--out` it then downloads the installer (`progress` events,
   phase `download`) and emits
   `{"event":"done","path":"/abs/file.iso","bytes":N,"sha256":"...","verified":true}`.
   Pass the file to `write --iso`.

   The helper refuses a system with a `usage` error, with `reason` and
   `listing` (the id): `unknown`, or `not-offered` when the catalog has no
   amd64 installer for it that the helper takes. Every address must be
   https, also after a redirect, and the installer and its checksum must
   come from the same place.

   The checksum of the whole file must match. The signed catalog has it when
   the project's address names one version. When the address always means the
   newest build, the helper reads the checksum from the project's own
   checksum file. A file that does not match, or that has no boot record, is
   deleted, and the error is `verify-mismatch`.

   Security note: this is weaker than an image signature. It proves that the
   file is the one that the project's site publishes. It does not prove who
   built it: a person who controls the project's site can replace the file
   and, for an address that means the newest build, its checksum. Say where
   the installer comes from before you write it.

## Opening the app on a target

The website opens Escape Hatch on the image the visitor picked. That is a
GUI contract, not a helper subcommand; all three apps implement it the same
way, except where this section names a difference.

```
tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64
<app> --target yellowfin:gnome:linux/amd64
```

- `target` is a catalog target id (the `id` of a `catalog` event target, the
  value `build --target` takes), URL-encoded in the link. An unencoded id is
  accepted too, and so are a slash before `?` (`build/?target=`) and any
  case in the scheme and action.
- Opening one selects that target exactly as if the user had picked it on
  step 1 and pressed Continue: the app shows step 2 (choose a USB stick or
  "Save ISO file only") and waits. It never starts a build or a write; the
  user still picks the drive and confirms the erase. Back returns to step 1
  with that desktop and base selected when step 1 offers them. Any catalog
  target is accepted, including other editions and platforms than step 1
  shows; the app builds exactly the linked id, or fetches the linked cell
  (see below). Test results count here too (item 2): a `withheld` target is
  refused with its `note`, also when the link names a `cell`. An `untested`
  one is accepted and labelled "Not tested".
- The link may name a cell: `...&cell=REF&digest=sha256:...`. `cell` names
  the prepared installer image to fetch instead of an ISO build. `digest`
  its manifest; the app refuses a staged file whose manifest differs. A
  `build-request.json` with a `cell` field behaves the same; requests
  without one keep the old builder.
- A link that arrives before the catalog has loaded is opened once it has.
- Refused, with a visible message and nothing selected: anything that is not
  `tunaos-media-writer://build` with exactly one `target`; an id not shaped
  `base:desktop:os/arch[/variant]` (lower-case `a-z 0-9 . _ -`); an id the
  catalog does not offer; any link while a build or write is running.
- Cell links add these refusals: more than one `cell` or `digest`; a
  `digest` without `cell`; a `digest` that is not `sha256:` plus 64 hex digits;
  a `cell` that is not a registry reference (`host/path:tag` or
  `host/path@sha256:...`, at most 1024 characters, so a folder, an option of
  the engine or a path with `..` is refused); and a `cell` outside the
  registry and organization of the catalog image of the target (`ghcr.io/tuna-os/`
  for `ghcr.io/tuna-os/yellowfin:gnome`). The app refuses the last one as soon
  as the target is known, before step 2: a link is not a source of trust.
  The helper still checks the signer, and it is the trust boundary.
- The 64 hex digits in a `cell` (`host/path@sha256:...`) are lower-case. The
  `digest` parameter may also use upper-case, and the app keeps its case.
- The target id has one pattern in all three apps:
  `[a-z0-9][a-z0-9._-]*:[a-z0-9][a-z0-9._-]*:[a-z0-9]+(/[a-z0-9._-]+)+`.
- The apps differ on a blank parameter (`cell=`) and on a bare one (`cell`,
  with no `=`). This applies to `target`, `cell`, `digest`, `image` and
  `switch`:

  | App | Blank (`name=`) | Bare (`name`) |
  |---|---|---|
  | Linux | ignored | ignored |
  | macOS | counted as a value | ignored |
  | Windows | counted as a value | counted as a blank value |

  A counted value makes a second `target`, `cell`, `digest`, `image` or
  `switch` a repeat, which is refused. When it is the only one, a blank
  `target`, `image` or `switch` is refused. A blank `cell` or `digest` then
  means none on macOS, and Windows refuses it. An ignored parameter is as if
  absent, so a link without another `target` or `image` is still refused.
  Two rules are the same in all three apps: `bootables` refuses a `target`,
  `cell` or `digest` next to it, and a migrate link refuses a `digest`, also
  when that parameter is blank or bare.
- The action is `build` or `migrate` as written. All three apps refuse a user
  name or a port around it, also an empty one (`//user@build`, `//build:80`,
  `//@build`, `//build:`), and a percent-encoded action (`//b%75ild`).
- This contract covers only links that are valid URLs and whose percent-escapes
  decode to UTF-8. For other text (a raw space, a control character, a
  character outside ASCII, a `%` without two hex digits, an escape that is not
  UTF-8 such as `%FF`) the apps may differ. For example, macOS ignores
  `cell=%FF` as if it were bare, and Linux and Windows refuse it.
- The contract is the case table `helper/testdata/launch-links.json`: each
  link with its outcome (`accept` with its fields, or `refuse`), and the
  platforms a case applies to when the apps differ. The Linux
  (`linux/tests/test_launch.py`), macOS (`LaunchLinkTests.swift`) and Windows
  (`LaunchLinkTests.cs`) suites each run every case against their own parser.
  The table records the outcome, never the text of a message. Change the
  grammar by changing the table first.

### A Bootables listing

The Bootables site opens Escape Hatch on one of its listings with this
link. The Linux, macOS and Windows apps accept it:

```
tunaos-media-writer://build?bootables=ublue-os%2Fbazzite
```

- `bootables` is a listing, `OWNER/ID`, as `--bootables` takes it (item 8
  of "Subcommands"). A link names a listing, never an image, a digest or a
  signer.
- The app runs `check-image --bootables OWNER/ID`. When the check passes,
  the app shows step 2, as for a `target` link. The app shows the
  `displayName` of the `bootables` event. On Linux and Windows it says that
  the image does not come from TunaOS. It names the repository that signed the image (the
  `signedBy` of the `signature` event). The app never starts a build or a
  write. The user still picks the drive and confirms the erase.
- The build is `build --bootables OWNER/ID`. The helper reads the catalog
  and checks the image again. If the `signedBy` of the build is not the
  repository that the app showed, the app does not write the image.
- The app refuses these links with a visible message, and selects
  nothing:
  - a link with `bootables` and `target`, or with `cell` or `digest`;
  - a link with more than one `bootables`;
  - a listing that is not `OWNER/ID`: `OWNER` is 1 to 39 of `A-Z a-z 0-9 -`,
    does not start with `-` and has no `--`; `ID` is 2 to 63 of `a-z 0-9 -`
    and does not start with `-`;
  - a listing that the helper refuses (item 8);
  - a listing whose image signature does not pass;
  - any link during a build or a write;
  - on Windows, any `bootables` link when the organization sets
    `AllowedImages` or the brand names its own `catalog`;
  - on Windows, any `bootables` link on an ARM PC, because the Windows app
    does not yet pass `--platform` (tuna-os/escape-hatch#946);
  - on macOS, any `bootables` link when the organization sets
    `DisableWriteMedia`, as for a `target` link, or sets `AllowedImages`, as
    on Windows.

Any web page can open a link, thus the link is not a source of trust. The
app takes only the name of a listing from it. The Bootables catalog names
the image and its signer. The helper checks the signature of the catalog and
of the image.

This proves who built the image. It does not prove that the image is safe or
that it starts on a computer. Thus the app says that the image does not come
from TunaOS.

### Another image-based system

All three apps also accept this link:

```
tunaos-media-writer://build?system=vanilla-os
```

- `system` is the `ID` of item 9 of "Subcommands": 2 to 63 of `a-z 0-9 -`,
  not starting with `-`. It goes alone: a link with another `system`, or
  with a `target`, `cell`, `digest` or `bootables`, is refused.
- The app runs `system --id ID`, then shows step 2. It says that the system
  does not come from TunaOS, where the installer comes from, and the `note`.
  The user still picks the drive and confirms the erase.
- An app whose choice of systems is limited by policy or by its brand refuses
  this link and does not list these systems. On Windows that is when the
  organization sets `AllowedImages` or the brand hides the custom image field.

| | Scheme registration | A link while the app runs |
|---|---|---|
| Linux | `MimeType=x-scheme-handler/tunaos-media-writer;` and `Exec=tunaos-media-writer %u` in the desktop file (Flatpak exports it) | `GApplication` is unique: the second launch forwards its command line to the running window and exits |
| macOS | `CFBundleURLTypes` in `Info.plist`; SwiftUI `onOpenURL` | Launch Services delivers it to the running app's one window |
| Windows | The MSI (and the setup) writes `HKLM\Software\Classes\tunaos-media-writer` (`URL Protocol`, `shell\open\command` = `"…\bundle\Wootc.Shell.exe" "%1"`); removal deletes the key while it still names that shell | A new instance (the app has no single-instance mode) |

`//migrate` (below) is a second action under the same scheme, not a new
scheme: the registration above serves both actions, and no platform
registers anything more for it.

## Migrating this computer from a link

The website opens Escape Hatch on the system the visitor wants to move
to. That is a GUI contract, not a helper subcommand; all three apps
implement it the same way, except for the blank and bare parameters that
"Opening the app on a target" describes. The rules there for the action and
for valid URLs apply here too.

```
tunaos-media-writer://migrate?image=ohio
<app> --migrate ohio
```

- `image` is a migrate-catalog entry id (the `id` of a
  `catalog/catalog.json` entry, e.g. `ohio`, `bazzite`,
  `yellowfin-gnome`), the entry's Bootables `listing` (`OWNER/ID` in the
  form `--bootables` takes, e.g. `ublue-os/bazzite`; the Linux and Windows
  apps) or a full OCI ref with a tag
  (`ghcr.io/tuna-os/ohio:stable`), URL-encoded in the link. An entry id
  matches `[a-z0-9][a-z0-9._-]*`. An OCI ref has the shape `cell` takes
  above, with a tag and no `@sha256:`, at most 1024 characters, no `..`,
  no local path. An OCI ref names the entry with the same host, path and
  tag.
- A migrate link selects "Move this computer". Once the probe finishes,
  the app lands on the choose step with the linked system marked. It
  never starts a move; the user still picks, checks, reviews and
  confirms. Back returns to the start page, where "Write a USB
  installer" is still there.
- The move installs the entry's own `imageRef` from the catalog. A link
  only marks an entry. It never changes the reference. The new system
  thus follows the catalog's tag for its updates.
- `switch` pre-selects the switch mode where the app shows one. Values:
  `keep` ("Switch now, keep the old system", the default), `replace`
  (the wholesale direct move), `try` ("Try first"). Any other value
  refuses the link. Where an app shows no switch mode, the app accepts
  and records the value. The review shows what will happen.
- A link that arrives before the probe finishes applies once the offers
  are known.
- Refused, with a visible message and nothing selected:
  - anything that is not `tunaos-media-writer://migrate` with exactly
    one `image`;
  - an entry id or listing the migrate catalog does not offer, or an OCI
    ref that names no offered system;
  - any `digest`, also a blank one, and any OCI ref with `@sha256:`;
  - more than one `switch`, or an unknown `switch` value (for a blank or
    bare parameter, see "Opening the app on a target");
  - any link while a build, write or migration runs;
  - a migrate link on a managed device with migration disabled.

  A link is not a source of trust. Any web page can open one. The
  catalog is.
- A bare `https://` ISO URL is not an image. The app has no flow that
  installs from one. A link must not turn the app into a generic
  downloader.

| | A migrate link while the app runs |
|---|---|
| Linux | `GApplication` forwards it to the running window, as for a build link |
| macOS | Launch Services delivers it to the running app's one window, as for a build link |
| Windows | A new instance (the app has no single-instance mode), as for a build link |

## Release assets

`release.yml` publishes, under stable names the website links as
`https://github.com/tuna-os/media-writer/releases/latest/download/<name>`:
`TunaOS-Media-Writer-macOS.dmg`, `TunaOS-Media-Writer-Windows-x64.msi`,
`TunaOS-Media-Writer-Linux-x86_64.flatpak`,
`TunaOS-Media-Writer-Linux-aarch64.flatpak` (when built), `SHA256SUMS` (over
the app assets) and `signing.json`. The unsigned Microsoft Store package `EscapeHatch.msix` is not a release
asset: `release.yml` keeps it as the workflow artifact
`TunaOS-Media-Writer-Windows-x64-msix`. It is not a website download, and
`signing.json` does not list it:

```
{"schemaVersion":1,"macos":"developer-id-notarized|adhoc","windows-x64":"authenticode|unsigned",
 "linux-x86_64":"unsigned","linux-aarch64":"unsigned"}
```

`linux-aarch64` is present only when that bundle is. The website shows
"first launch: right-click → Open" (macOS) / "More info → Run anyway"
(Windows) only for `adhoc` / `unsigned`.
The site tells users to check the download against the published SHA-256 checksum first.

The values record what the platform jobs actually did, never secret presence:
`macos-bootsahi-app-build.yml` uploads an artifact named `signing-macos` holding
`signing-macos.json` = `{"macos":"developer-id-notarized"}` only after
signing, notarization and stapling succeeded, else `{"macos":"adhoc"}`;
`windows-winui-preview.yml` (called with a brand) uploads `signing-windows-x64` holding
`signing-windows-x64.json` = `{"windows-x64":"authenticode"}` only after the
MSI's Authenticode signature verified, else `{"windows-x64":"unsigned"}`.
The release fails if either is missing or holds another value. Flatpak
bundles are not signed by any job.
