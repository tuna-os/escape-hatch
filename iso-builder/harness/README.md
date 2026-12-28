# Strict qualification harness

This directory is the harness that `iso-builder-ci.yml` and
`iso-builder-strict-reuse.yml` run against an ISO: `scripts/iso-e2e.sh`, the installer and first-boot drivers in
`scripts/lib/`, and the files they read at run time.

## Where it came from

It was copied without changes from tunaOS commit
`371bd482959a3a192f190b23e1a25aef2c717648` (tunaOS#5078). Before,
the workflows checked out that commit as `tunaos-e2e` and `tunaos-e2e-current`.
tuna-os/iso-builder moved it in first (its #724) and fixed it in #726, #731,
#732, #734, #736, #740, #742, #745 and #769. This copy has all of these
changes. It runs at the same commit as the workflow that calls it.

The copy keeps tunaOS's layout, so every path that `iso-e2e.sh` builds from
`$SCRIPT_DIR` still resolves:

- `scripts/` holds the files that `iso-e2e.sh`, `extract-iso-payloads.py` and
  `lib/gnome_installer_driver.py` run, import or read.
- `tests/installer-screens.yaml` and `tests/install-pipeline-screens.yaml` are
  read at run time by `installer-walkthrough.py` and `install-checkpoints.py`.
- `tunaos.toml` is tunaOS's config at that commit. `lib/branding_ocr.py` reads
  it for each variant's product name and accent (report-mode branding OCR), and
  `tests/conftest.py` loads it. The loader at that commit refuses newer tunaOS
  configs (unknown keys `disk_images`, `flatpak_remotes`, `installer_medium`),
  so the copy stays at that commit.

## What changed in the move

The move itself did not change the harness files. The callers changed:

- `justfile`, `scripts/replay-strict-frames.py` and both workflows use
  `harness/` instead of a tunaOS checkout.
- A qualification receipt names the harness as `tuna-os/escape-hatch` at the
  producer commit (`GITHUB_SHA`). Receipts made before the move name
  `tuna-os/tunaOS` at the pinned commit.

`tunaos.toml` does not carry
`iso_delivery.retained_r2_isos` (an empty R2 inventory; iso-builder uses no
R2). `lib/tunaos_config.py` treats that key as optional, and still validates
it when a tunaOS config carries it.

## Compared with tunaOS `main`

Compared on 2026-12-23 with tunaOS `f4a95bff`. The commit above is not in the
history of `main`. `main` does not have the installer and first-boot drivers.
Its `scripts/iso-e2e.sh` is a different version without `--strict-offline-gui`. Two
changes there are not here, because both affect only the `--luks` mode, which
installs without the GUI:

- `1e1ad6a6` makes the install disk 64G, because fisherman refuses a disk of
  less than 50 GiB. The strict legs here already use 64G.
- `71d8d74c` removes the `live-iso-mode` marker when the ISO has no
  `media-input.json`.

## A new installer bundle

`scripts/lib/measured-bundles.json` lists the installer digests that can pass a
strict run. A driver walks the pages of an unlisted bundle and records the
result, but the run still fails. To add a digest:

1. Run the strict cell on both legs (plain and LUKS). Each leg must reach the
   done page and refuse only the digest.
2. From `iso-builder/`, read the evidence of that run:

   ```bash
   harness/scripts/measure-installer-bundle.py --de gnome --run RUN_ID --slug bonito-gnome-nvidia
   ```

3. Run it again with `--write`, and commit the changed list.

The strict cell of an unlisted bundle is red even when both legs reach the done
page. If a leg stops earlier, the bundle changed a page, and the digest cannot
be added yet. For GNOME, a summary-page refusal names what was read: check that
the installer changed the text on purpose, then add that exact spelling to the
driver with a test. Do not loosen the match to a pattern.

`--run` reads runs of tuna-os/escape-hatch. For an older run, add
`--repo tuna-os/iso-builder`. Pantheon carries GNOME's Flatpak, so
`--de pantheon` adds to the `gnome` list. Do not add a digest by hand.

## Tests

`tests/` holds the tunaOS tests that cover these files. The required
`qualification-contract` check runs them. To run them from `iso-builder/`:

```bash
just test-harness
```

`DESELECTED.txt` lists the tests that check tunaOS repository files (its
workflows, `build_scripts/`, `just/` recipes and `scripts/gen-matrix-status.py`),
not harness behaviour. They pass in tunaOS at the source commit and cannot pass
here. Tests that only exercise tunaOS's own workflows and live-ISO producer were
not copied.
