# Published catalogs

`catalog/sources.json` is the reviewed list of primary choices, image families,
desktop and hardware tag patterns, and target backends. Edit it when an upstream
image family or tag rule changes. CI probes candidate tags in GHCR and adds
the ones currently published. A primary choice stays visible but becomes
unselectable if its tag disappears. Utah is listed as "Utah (pre-alpha)" with its
`:testing` tag, the only tag it publishes. Set `published` to `false` for an image
whose tag does not exist yet: the probe never turns it on.

`python3 catalog/generate.py --probe` composes `images.json` using `skopeo`
manifest checks. The `Published catalogs` workflow
(`.github/workflows/bootc-migrate-catalog.yml` at the monorepo root) runs on
source changes and daily, then publishes both JSON files to the
`bootc-migrate-catalog-feed` branch of `tuna-os/media-writer`:

- `images.json`: <https://raw.githubusercontent.com/tuna-os/media-writer/bootc-migrate-catalog-feed/images.json>
- `apps.json`: <https://raw.githubusercontent.com/tuna-os/media-writer/bootc-migrate-catalog-feed/apps.json>

Binaries released before the move into `tuna-os/media-writer` (v0.6.0 and
older) fetch the old feed,
`https://raw.githubusercontent.com/tuna-os/bootc-migrate/catalog-feed/images.json`.
Nothing publishes to it any more, so they keep reading that frozen copy while
GitHub serves it, and fall back to their cached copy and then their packaged
snapshot once it is gone. Upgrading the binary moves them to the live feed.

The migrator fetches the image feed at startup, caches the last valid copy, and
uses the packaged JSON snapshot when the network is unavailable. The picker
supports arrows, Page Up, Page Down, Home, End, and first-letter jumps for the
larger edition list.

The backend field determines the migration route: `composefs` uses
`bootc-migrate`, while `ostree` uses `bootc-rebase`. Check this against the
upstream image's boot configuration before adding an entry. Registry presence
alone does not prove a specific host can boot an image; preflight and the
migration engine still perform their own checks.

## Application replacement catalog

`catalog/apps.json` is the shared application-to-Flatpak mapping for the
package-host software report and wootc. Each record has a stable app `id`, a
`name`, a Flatpak ID, a portability classification, a user-facing note, and
aliases under `match` for Windows display names and rpm, deb, and pacman
package names.

The `name` is the Linux app that a screen shows, for example "Teams for Linux"
for `teams`, or "WhatsApp" for the listed answer `whatsapp`. The bundled file
has a `name` on every record. The Rust reader takes it as optional and refuses
a blank name, a name of more than 128 bytes, or one with a control character.

Windows and macOS read the same file through two byte copies:
`windows/app/data/app-catalog.json` and
`macos/macos-app/Bootsahi/Sources/Bootsahi/Resources/apps.json`. Run
`python3 app/catalog_sync.py` from `windows/` after an edit here to refresh both,
and `python3 app/catalog_sync.py --check` fails on a difference in either. The
Bootsahi test `testBundledAppsCatalogIsTheMigrationCatalog` checks the macOS
copy too. The Windows engine embeds the copy and the deployer installs from
it. `wootc-detect-apps` reads the Flatpak, portability and note of the AppData
and browser apps from it, and takes WhatsApp from `listedAnswers`. The folders
that show an app on a Windows profile stay in the script. The engine never
offers the `edge` record: every Windows 11 PC lists Edge, and Chrome would be
checked by default. The other readers keep mapping it. An application may have
an empty `windowsDisplayName` (Chromium has no Windows name).

The optional `macosBundleId` list holds the macOS bundle IDs of the app
(`CFBundleIdentifier`). The Mac exporter writes the bundle IDs of the installed
apps to `macos/apps.json` in the moving box. A match is exact, and the case of
the letters does not count. Each bundle ID is unique in the catalog.

Package aliases are exact and unique within their package ecosystem. Windows
display-name aliases are lowercase words or phrases; consumers match them
case-insensitively on whole words (no ASCII letter or digit directly before or
after the alias) and choose the longest match. `portability` is `portable`
when app state can move as files, `signin` when account sign-in restores the
useful state, and `none` when the Flatpak is a replacement rather than a state
migration target.

The schema is versioned. Consumers must reject versions they do not implement.
Version 1 stays, because `relation`, `listedAnswers` and `name` are additive for the
readers that ship with this file: the Swift, jq and Python readers ignore unknown
keys, and the Rust reader is compiled together with the bundled file. Nothing in
this repository fetches the published `apps.json` into a Rust binary. The Rust
reader requires `relation` on every application and refuses unknown keys, so a
Rust binary built before this change cannot read this file and this reader
cannot read a file without `relation`. The reader treats an absent
`listedAnswers` as empty.
The Rust reader in `bootc_migrate_core::app_mapping` validates the bundled file
and provides deterministic lookup for all four source inventories. The package-host
software report asks it first and falls back to its own table.

Every record in `applications` has a required `relation`: `same` when the
Flatpak is the same program as the host app, `replacement` when it is another
program or an unofficial client. `applications` lists only apps with a Flatpak.

The top-level `listedAnswers` list holds host apps with no Flatpak. Each item
has a stable `id`, a `name`, a `kind`, a `note` and the same `match` object as an
application. The bundled list holds WhatsApp (`web`, `https://web.whatsapp.com`). `kind` is `web` with an https `url`, or `none` with no `url`. The `url` has a
DNS-style host of at least two labels whose last label starts with a letter (no IPv4 or IPv6 literal, no user name) and, if present, a decimal port from 1 to 65535.
Ids and match aliases are unique across both lists. The reader's lookups by
package name, Windows display name and macOS bundle ID return a Flatpak, a listed
answer or not known. Not known is not the same as `none`: the catalog says `none`
only for an app it lists. A Windows display name takes the longest alias across
both lists.

Source references:

- [Project Bluefin images](https://docs.projectbluefin.io/images/)
- [TunaOS variants and tags](https://github.com/tuna-os/tunaOS#choose-your-image)
- [Zirconium repository](https://github.com/zirconium-dev/zirconium)
- [Bazzite rebase guide](https://docs.bazzite.gg/Installing_and_Managing_Software/Updates_Rollbacks_and_Rebasing/rebase_guide/)
