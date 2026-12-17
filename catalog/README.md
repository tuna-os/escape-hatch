# Shared Migrate catalog

One catalog for the "Move this computer to TunaOS" mode of every TunaOS Media
Writer app: one logical image per entry, offered per platform.

| Platform key | App | Consumes it through |
|---|---|---|
| `windows-x86_64` | `../windows/` (wootc) | `windows/app/catalog_sync.py` → `windows/app/data/images.json` |
| `macos-arm64` | `../macos/` (Bootsahi) | `macos/scripts/sync-catalog.py` → app `catalog.json` + `docs/harness-results.json` |
| `linux` | `../linux/` (bootc-migrate) | embedded as `linux/tunaos_media_writer/data/catalog.json` |

Each consumer's generator has a `--check` mode, so a catalog edit that is not
regenerated fails that app's CI. The "Write a USB installer" targets do not
live here: the helper's `catalog` subcommand reads them from iso.tunaos.org.

## Contents

- `schema/catalog.schema.json` — catalog shape.
- `catalog.json` — the catalog. Seeded from wootc's `app/data/images.json`,
  Bootsahi's `catalog.json` + `docs/harness-results.json`, and the published
  images of bootc-migrate `catalog/sources.json` at `8c9b551` (the `linux` blocks).
- `scripts/validate-catalog.py` — schema plus the rules a schema cannot express.
- `scripts/probe_image.py` — reads an image from its registry and says what a
  Windows offer of it needs. See "Probe an image".

```bash
pip install -r requirements.txt
just check        # validate + tests
```

## The offer gate

An image is offered only when its platform block carries evidence:

- **Windows:** `status: green` requires `evidence.ref`. `experimental` is the fail-safe default.
- **macOS:** `verified: true` requires `evidence.ref`, `passRate` and `date`, and `passRate`
  must be a clean `N/N` with N > 0. `cosign` must name a signer in `trustedSigners`, because
  the bootstrap agent refuses any other at first boot, after the disk is repartitioned.
- Refs must carry an explicit tag or digest. An explicit `:latest` is fine, because many
  bootables.org projects publish no other rolling tag; a bare name is not.

Never set `green` or `verified` from tag enumeration or a green build. Link the run.

## Probe an image

Set `mokEnroll` and `bootloader` from the image, not from its name:

```bash
python3 scripts/probe_image.py ghcr.io/ublue-os/bluefin:stable
```

The output is one JSON object. It reads the manifest for `--arch`
(default `amd64`) and the layers that can hold the kernel or a MOK
certificate. When the layers have no package annotations, it reads all of
them. It writes nothing to disk. It needs `openssl`, and Python 3.14 or the
`zstd` command for zstd layers.

| Key | Value |
|---|---|
| `imageRef`, `digest`, `arch` | The image that was read |
| `bootc` | `true` when the image has the label `containers.bootc=1` |
| `backend`, `bootloader` | `ostree` and `grub2`, or `composefs` and `systemd-boot` |
| `backendEvidence` | The file or label that decided `backend` |
| `kernelPath` | The path of `vmlinuz`, or `null` |
| `signers` | The subjects of the certificates in the kernel's Authenticode signature |
| `certs` | The MOK certificates the Windows deployer can import, path to subject |
| `mokEnroll` | `"universalblue"` or `null`: the catalog value |
| `offerable` | `false` when the image cannot start under Secure Boot after a move from Windows |
| `reason` | One sentence that tells why |
| `compressedSize` | The sum of the layer sizes in the manifest, in bytes |
| `migrationTools` | `flatpak` and `cups`: `true`, `false` or `null` (unknown). The E2E migration checks need both |
| `firstBootReboot` | The enabled units in the layers that the probe read that restart the computer at the first boot to set kernel arguments |

The backend comes from the files in the image, in the same order as the
backend probe of the Windows deployer (`deploy.sh`):

1. A bootupd GRUB payload gives `ostree`.
2. Else, `[composefs] enabled` in `prepare-root.conf` gives `composefs`.
3. Else, `systemd-bootx64.efi` gives `composefs`.

The image labels decide only when the probe finds none of these files.

The rule for `mokEnroll`:

- If shim trusts the kernel signer (Fedora, Red Hat, CentOS, AlmaLinux and
  others), no key is necessary. The image can also have the akmods key of
  Universal Blue. Then `mokEnroll` is `universalblue`: without that key, the
  kernel refuses its modules.
- If the key of Universal Blue signs the kernel, the image must have that key
  where the deployer reads it. Then `mokEnroll` is `universalblue`.
- An unsigned kernel, an unknown signer or a key the deployer cannot import
  makes `offerable` false. Do not add that image.

Exit 0 means that the probe finished. Exit 2 means that the image could not be
read, and the output is `{"imageRef", "error"}`. Automation calls this
script, so keep its arguments and its keys. Add keys, but do not rename or
remove them. A probe result does not prove an install: an image that it adds
is `experimental` until an install run passes.

## Intake from bootables.org

The `Catalog intake` workflow (`.github/workflows/catalog-intake.yml`) adds
bootables.org listings to the Windows catalog. It runs each night, and you can
start it by hand. It opens a pull request only after an install run passes,
because a bot can merge a green pull request before its proof runs.

1. It downloads the bootables.org catalog and its Sigstore bundle. It stops
   if `publish.yml` of tuna-os/bootables on `main` did not sign the catalog.
2. It selects at most `max_candidates` listings (2 by default). A listing
   must have an amd64 image and must be available to Escape Hatch. No
   `imageRef` in the catalog can have its `image:tag`. The workflow does not
   select these listings:
   - images without an explicit tag, and images that are not on ghcr.io
   - images without a desktop, and images for Apple T2 or server hardware
   - listings in `intake-skip.json`, before their `recheck` date
   - listings with an open intake issue or pull request
3. For each listing, it runs `scripts/probe_image.py`. Then
   `scripts/intake_entry.py apply` stops the listing in these conditions:
   - the probe says that the Windows installer cannot offer the image
   - the image is larger than the disk budget of the E2E (5 GiB compressed)
   - the image enables a unit that restarts the computer at the first boot
   - the image has no flatpak or no CUPS (the E2E migration checks use them)
   - the E2E installer does not offer the image
4. It adds the entry as `experimental` on the branch `intake/<id>`, from
   `main`. It updates the generated copies and the tests that pin the Windows
   catalog. It runs the catalog checks and pushes the branch.
5. It runs the Windows install E2E through the installer GUI on that commit.
6. If the run passes, it opens the pull request. The run is the evidence. If
   the run fails, it deletes the branch and opens or updates one issue for the
   listing.

The organization secret `BST_BOT_TOKEN` pushes the branch and opens the pull
request, so the pull request starts CI. Without that secret, GITHUB_TOKEN does
these steps, and the pull request starts no CI. Then close and reopen the pull
request to run CI. An open intake issue stops the selection of its listing.
Close the issue to try the listing again.

`intake-skip.json` holds listings out until a date. Give each entry a
`reason`, the run that is the `evidence`, and a `recheck` date. After that
date, the next run selects the listing again.

To try one listing now, start the workflow with `listing` set to `OWNER/ID`.
The skip list and open issues do not apply to that listing.

## Order

The apps show entries in catalog order. Put the most proven entries first:
entries that are `green` on Windows, then entries that are `verified` on macOS,
then all other entries (experimental). Keep the order inside each group.
`validate-catalog.py` fails when an entry comes after a less proven one.

## Display names

Every app names a system with the same rule. One system has one name in every
app. Put the desktop first for TunaOS images. Put the product name first for
other products.

| Image | Title | Subtitle | Example |
|---|---|---|---|
| TunaOS (`imageRef` starts with `ghcr.io/tuna-os/`) | "TunaOS `desktopName` (`distinguisher` base)" | "Based on `base`" | "TunaOS GNOME (Fedora base)", "Based on Fedora 44" |
| TunaOS, the only image with its desktop | "TunaOS `desktopName`" | "Based on `base`" | "TunaOS Tuna Desktop", "Based on GNOME OS (composefs)" |
| Other products (Bluefin, Aurora, Bazzite, Dakota) | "`name`" | "`desktopName`, based on `base`" | "Bluefin", "GNOME, based on Universal Blue (Fedora)" |

- `name` is the code name of a TunaOS image, for example "Bonito". It is never
  in the title or the subtitle. An app can show it as small detail text, for
  example "Code name: Bonito".
- `distinguisher` is a short, plain base name. Two TunaOS images with the same
  desktop each carry one. `validate-catalog.py` makes sure that each such
  image has one and that no two titles are the same. An image with a unique
  desktop has none.
- No entry is "recommended". The apps show all entries in the same way.
- "Write a USB installer" uses the same order: "TunaOS GNOME · based on Fedora 44".
  The desktop and base labels come from the helper's `catalog` event.
- Each projection keeps `name`, `desktopName`, `distinguisher` and `base`, so
  that each app can apply the rule.

## Notes

- Linux blocks need no gate field: `bootc-rebase scan` checks the host
  against the image before anything changes.
- Windows blocks were seeded from wootc `app/data/catalog-policy.json` at
  tuna-os/wootc@7e93328: its `evidence.run` IDs became wootc run URLs. wootc
  kept `bluefin`, `aurora` and `bazzite` green with no recorded run; their
  evidence here is the run wootc `docs/status.md` links for each (GUI-driven
  runs from 2026-08-22, 2026-08-23 and 2026-10-15).
- Entry-level fields (`name`, `base`, `family`, `backend`) come from wootc.
  Bootsahi's wording is kept as `macos-arm64.description`. `grouper-gnome`'s
  `backend: composefs` is the amd64 image's; the Asahi build has not been
  probed.
