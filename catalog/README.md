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
- Refs must carry an explicit tag or digest, never `:latest`.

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
