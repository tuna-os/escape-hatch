# Shared Migrate catalog

One catalog for the "Move this computer" mode of every TunaOS Media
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
- `schema/preflight.v1.schema.json` — one preflight result, for every app
  ([ADR 0003](../docs/adr/0003-unified-preflight.md)). No app writes it yet.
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

## Bootables listing

Each entry has one of these two fields, never both:

- `listing` is the system's Bootables listing, as `OWNER/ID`. No two entries
  have the same one. The intake writes it.
- `noListing` tells in one sentence why the entry has no listing. Replace it
  with `listing` when Bootables lists the image.

`id` stays the name of the entry. Links (`migrate?image=ID`) and policies use
it, so never change or remove one.

## The helper

`tunaos-media-helper` embeds `catalog.json` (`go.mod` and `embed.go` here).
Its `moves` command joins it with the Bootables catalog
([`../helper/PROTOCOL.md`](../helper/PROTOCOL.md)). All three apps read
`moves`. They take the Bootables name, logos,
colour and Preview mark from it. Everything else comes from the Linux app's
bundled copy of `catalog.json`, from the macOS app's generated copy, or from
the Windows engine's list. A TunaOS system
keeps the title of "Display names", and two systems that would get the same
title keep their catalog names. Without the signed Bootables catalog, the list
is as bundled.

## The offer gate

An image is offered only when its platform block carries evidence:

- **Windows:** `status: green` requires `evidence.ref`. `experimental` is the fail-safe default.
- **macOS:** `verified: true` requires `evidence.ref`, `passRate` and `date`, and `passRate`
  must be a clean `N/N` with N > 0. `cosign` must name a signer in `trustedSigners`, because
  the bootstrap agent refuses any other at first boot, after the disk is repartitioned.
- Refs must carry an explicit tag or digest. An explicit `:latest` is fine, because many
  bootables.org projects publish no other rolling tag; a bare name is not.

- **Linux:** no gate. Every `linux` block is offered. Its optional `proven` list
  only ranks and labels the system in the Linux app. Without a result for the
  kind of computer in use, the app shows the system as "Not tested".

Never set `green` or `verified` or add a `proven` item from tag enumeration or a green build. Link the run.

To add a Linux result:

1. Move a computer to the image with the Linux app. A run of the engine alone,
   a branch run, or a result on Windows or macOS does not count.
2. Add `{ "host": "...", "ref": "<run URL>" }` to `platforms.linux.proven`.
   `host` is `bootc` for a computer that ran a bootc system, and `package` for a
   package-managed one (for example Fedora Cloud). A result counts for that
   kind only.
3. Copy `catalog.json` to `linux/tunaos_media_writer/data/catalog.json`.

## Hold an entry

An entry with a `held` field is in the catalog, but no app offers it. Use it
when the image is reviewed but its tag is not published yet. The value is the
reason. The generators and the Linux app skip a held entry on every platform.
The validator refuses a held entry that is `green` or `verified`.

To offer the entry:

1. Delete `held`.
2. Copy `catalog.json` to `linux/tunaos_media_writer/data/catalog.json`.
3. Run `python3 app/catalog_sync.py` in `windows/`.
4. Add the entry to `wantStatuses` in `windows/app/catalog_sources_test.go`.
5. If `bootc-migrate/catalog/` lists the image, set `published` to `true` in
   `sources.json` and `images.json`.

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
| `uncompressedSize` | With `--all-layers`: the sum of the file sizes in every layer, in bytes. Otherwise `null` |
| `minDiskGiB` | The catalog value from `uncompressedSize` (see "Disk size"), or `null` |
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

## Disk size

`minDiskGiB` in a Windows offer is the smallest Linux disk (`root.disk`), in
GiB, that the image installs into. The installer refuses a smaller disk
before it changes the computer, and it raises its own default disk to this
size. Without the field, the floor is 20 GiB.

Measure the image, then take the probe's `minDiskGiB`:

```bash
python3 scripts/probe_image.py --all-layers ghcr.io/ublue-os/bazzite:stable
```

The rule (`min_disk_gib` in `scripts/probe_image.py`), with U the
`uncompressedSize` in GiB:

```text
minDiskGiB = 5 × ceil((4 + 3 × U / 0.92) / 5), and at least 20
```

- **3 × U:** on `root.disk`, ostree keeps the files of each layer and also a
  merged copy with SELinux labels: 2 × U. The third U is room for the first
  update, the Flatpaks and the files of the person.
- **/ 0.92:** ext4 keeps 5% for root, and ostree stops when less than 3% is
  free.
- **+ 4:** fisherman puts a 2 GiB ESP and a 2 GiB `/boot` on `root.disk`.
- Round up to 5 GiB, the step of the disk size in the app.

The evidence: `aurora-dx:stable` (U = 14.4 GiB) failed in a 30 GB disk, with
a 26 GiB root, in E2E run
[49731242313](https://github.com/tuna-os/escape-hatch/actions/runs/49731242313).
ostree stopped when it wrote the merged copy, at its 3% limit of free space.
The rule gives the image 55.

Set the field when the rule gives more than 35. For a smaller image, the
default disk of the installer is enough: 40 GB in the app, 35 GB in the
E2E script path. For an image with `minDiskGiB`, the E2E harness makes a
Linux disk of that size. It also makes the disk of the Windows VM larger
(`windows/tests/e2e/image_disk.py`).

Measured on 2026-12-17:

| Image | Compressed | U | Rule | In the catalog |
|---|---|---|---|---|
| `ublue-os/aurora-dx:stable` | 5.25 GiB | 14.38 GiB | 55 | Not offered |
| `ublue-os/bazzite-nvidia-open:stable` | 4.57 GiB | 11.46 GiB | 45 | 45 |
| `ublue-os/bazzite-nvidia:stable` | 4.55 GiB | 11.14 GiB | 45 | 45 |
| `ublue-os/bazzite-deck:stable` | 4.84 GiB | 10.95 GiB | 40 | 40 |
| `projectbluefin/dakota-nvidia:stable` | 3.98 GiB | 10.33 GiB | 40 | 40 |
| `ublue-os/bazzite:stable` | 4.13 GiB | 9.97 GiB | 40 | 40 |
| `projectbluefin/dakota:stable` | 3.38 GiB | 8.63 GiB | 35 | No field |
| `ublue-os/aurora:stable` | 3.61 GiB | 8.31 GiB | 35 | No field |
| `ublue-os/bluefin-nvidia-open:stable` | 3.76 GiB | 7.69 GiB | 30 | No field |
| `ublue-os/bluefin:stable` | 3.20 GiB | 6.47 GiB | 30 | No field |
| `ublue-os/bluefin:lts` | 3.49 GiB | 6.40 GiB | 25 | No field |

`tuna-os/ohio-nvidia:testing` had 4.26 GiB compressed and U = 10.84 GiB on
2026-12-22, so its value is 40. We did not measure the other TunaOS images. The catalog intake probes with
`--all-layers`, so a new entry gets the field from the probe.

## Intake from bootables.org

The `Catalog intake` workflow (`.github/workflows/catalog-intake.yml`) adds
bootables.org listings to the Windows catalog. It runs each night, and you can
start it by hand. It opens a pull request only after an install run passes,
because a bot can merge a green pull request before its proof runs.

1. It downloads the bootables.org catalog and its Sigstore bundle. It stops
   if `publish.yml` of tuna-os/bootables on `main` did not sign the catalog.
2. It selects at most `max_candidates` listings (2 by default). A listing
   must have an amd64 image and must be available to Escape Hatch. No
   `imageRef` in the catalog can have its `image:tag`, and no entry can have
   its `OWNER/ID` as `listing`. The workflow does not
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
The Linux app then puts the systems that are proven for the kind of computer in
use first, and keeps the catalog order inside each group.

## Display names

Every app names a system with the same rule. One system has one name in every
app. Put the desktop first for TunaOS images. Put the product name first for
other products.

| Image | Title | Subtitle | Example |
|---|---|---|---|
| TunaOS (`imageRef` starts with `ghcr.io/tuna-os/`) | "TunaOS `desktopName` (`distinguisher` base)" | "Based on `base`" | "TunaOS GNOME (Fedora base)", "Based on Fedora 44" |
| TunaOS, the only image with its desktop | "TunaOS `desktopName`" | "Based on `base`" | "TunaOS Tuna Desktop", "Based on GNOME OS (composefs)" |
| Other products (Bluefin, Bluefin Classic, Aurora, Bazzite) | "`name`" | "`desktopName`, based on `base`" | "Bluefin Classic", "GNOME, based on Universal Blue (Fedora)" |

- `name` is the code name of a TunaOS image, for example "Bonito". It is never
  in the title or the subtitle. An app can show it as small detail text, for
  example "Code name: Bonito".
- `distinguisher` is a short, plain base name. Two TunaOS images with the same
  desktop each carry one. `validate-catalog.py` makes sure that each such
  image has one and that no two titles are the same. An image with a unique
  desktop has none.
- No entry is "recommended". The apps show all entries in the same way.
- "Write a USB installer" uses the same order: "TunaOS GNOME · based on Fedora 44".
  The desktop and base labels come from the helper's `catalog` event. A base
  that is not ready for everyone has its stage in the label: "TunaOS Tuna
  Desktop · based on GNOME OS (alpha)".
- Each projection keeps `name`, `desktopName`, `distinguisher` and `base`, so
  that each app can apply the rule.

## Logos and colours

Each entry can carry the official logo and brand colour that its Bootables
listing records (tuna-os/bootables, `docs/logos.md`):

- `logo` links the project's own logo file, pinned to one commit on
  raw.githubusercontent.com. It ends in `.svg` or `.png`.
- `logoDark` links the version for dark backgrounds, when the project has one.
- `color` is the project's brand colour as `#rrggbb`.

Escape Hatch ships no logo. The Windows and Linux apps load each logo from its
link and show the letter tile when the link fails to load. The window's accent
follows the picked system's colour, shaded so that labels stay readable in light
and dark mode. A system with no colour, and high contrast, keep the person's own
accent. The Linux app stores each loaded logo in its cache folder.

New entries take these fields from the listing at intake. To bring every
entry in line with bootables.org, run:

```
python3 catalog/scripts/intake_entry.py branding --repo . --bootables <catalog.json>
```

`<catalog.json>` is a downloaded copy of `https://bootables.org/v1/catalog.json`.
The command updates `catalog.json` and its generated copies.

## Notes

- Linux blocks need no gate field: `bootc-rebase scan` checks the host
  against the image before anything changes. `proven` (see "The offer gate")
  is not a gate: it only ranks and labels. A system offered on Windows is
  offered on Linux too. The bootables.org intake adds both blocks for an
  ostree image. For a composefs image it adds only the Windows block: the
  Linux engine refuses one whose signer is not in
  `../bootc-migrate/crates/bootc-migrate-core/src/image_signature.rs`.
- Windows blocks were seeded from wootc `app/data/catalog-policy.json` at
  tuna-os/wootc@7e93328: its `evidence.run` IDs became wootc run URLs. wootc
  kept `bluefin`, `aurora` and `bazzite` green with no recorded run; their
  evidence here is the run wootc `docs/status.md` links for each (GUI-driven
  runs from 2026-08-22, 2026-08-23 and 2026-10-15).
- Entry-level fields (`name`, `base`, `family`, `backend`) come from wootc.
  Bootsahi's wording is kept as `macos-arm64.description`. `grouper-gnome`'s
  `backend: composefs` is the amd64 image's; the Asahi build has not been
  probed.
