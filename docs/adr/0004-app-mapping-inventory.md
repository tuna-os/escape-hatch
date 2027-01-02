# ADR 0004: one app catalog, and an inventory that stays on the computer

- Status: proposed (2027-01-01). No screen changes with this record. Items 1
  to 4 of the order of work are done since.
- Issue: [#1162](https://github.com/tuna-os/escape-hatch/issues/1162)

## Context

A person wants the Linux equivalents of the apps they have now, and wants to
choose them. This is what the code has today. It comes from reading the code.
Where a run checked something, the record names the run.

### App maps

| Map | Today |
|---|---|
| [`apps.json`](../../bootc-migrate/catalog/apps.json), the shared catalog | 37 apps, with a name to show, rpm, deb, pacman, Windows and macOS names, and for each whether the Flatpak is the same app or a replacement. A separate list for answers without a Flatpak (web version, no equivalent) holds WhatsApp, and no other answer. The Windows app, the deployer, `wootc-detect-apps` and the Mac import read it, and so does the software report, through its Rust reader `bootc_migrate_core::app_mapping`. |
| [`app-catalog.json`](../../windows/app/data/app-catalog.json) and [`Resources/apps.json`](../../macos/macos-app/Bootsahi/Sources/Bootsahi/Resources/apps.json) | Byte copies of `apps.json`, for the Windows build and for the Bootsahi app. `catalog_sync.py` writes both and `--check` fails on a difference in either. The Windows copy replaces `app-flatpaks.json`, which is deleted. The Windows app offers a choice per app from it, and the deployer installs the chosen Flatpaks. |
| `flatpak_id` in [`software_report.rs`](../../bootc-migrate/crates/bootc-migrate-core/src/software_report.rs) | 22 package names for the package-host software report. The report asks the catalog first and falls back to this table. 10 of its Flatpaks, all GNOME apps, are not in the shared catalog. |
| AppData scan in [`wootc-detect-apps`](../../windows/payload/migration/wootc-detect-apps) | The folder checks, in code. The Flatpak, session and note of each app, and WhatsApp, come from the catalog. A browser detector maps Edge to Chrome through the catalog. So a Windows move does map Edge, although the install form does not offer it. Without the catalog, an AppData app is recorded with no Flatpak. |
| `map_candidates` in [`wootc-apply-look`](../../windows/payload/migration/wootc-apply-look) | Program and shortcut names to launchers, to restore taskbar pins and desktop shortcuts (it copies the launcher into `~/Desktop`). It installs nothing. A test takes each Windows program of the catalog and checks that its pin and its shortcut resolve to the Flatpak that the catalog installs. |

### Inventories

| System | Today |
|---|---|
| Windows | The app reads the Uninstall keys to make the list. Each install also writes `wootc\install\programs.json`, with no separate question. It holds program names, paths, uninstall commands, startup command lines and the default browser and mail client. |
| macOS | The exporter writes bundle ID, name and version to `macos/apps.json` in the moving box. |
| Linux, package host | The engine reads the installed packages, sorts out desktop applications and suggests Flatpaks (`software_report::gather_live`). The Linux app's check runs `bootc-rebase rebase --dry-run`, which prints this report. The app shows no app list and offers no choice. A real move writes `/var/lib/bootc-rebase/software-report.json` and `.md` without a separate question. The printed report also goes to `/var/log/bootc-rebase.log`. |
| Linux, bootc host | No inventory: `software_report` in `bootc-rebase scan --json` is empty. `/var` stays in the move, and the system Flatpaks with it. |

### Where app names can leave the computer

I found no code that uploads the inventory as a whole. App names can leave the
computer in these ways:

- **Download from Flathub.** The Windows deployer runs `flatpak install` for each
  app that the person kept checked
  ([`flatpak-install.sh`](../../windows/payload/deployer/flatpak-install.sh)).
  So Flathub learns which apps this computer asks for. Every box starts checked,
  and the Apps page says that the apps come from Flathub. With `-flatpaks` on
  the command line, only the named apps are installed.
- **Windows repair bundle. Fixed (item 2 of the order of work).** Each boot
  check writes a folder under `install\repair` to attach to a bug report, and
  people attach it to public issues. It copies the deployer's logs, and the
  deployer logs the ID of each chosen Flatpak there
  (`flatpak installed: <id>`, and the failed ones). `recovery-verdict.json`,
  also copied, can hold the last lines of that log.
  [`bundle_scrub.go`](../../windows/app/bundle_scrub.go) now removes app IDs
  from every file of the folder: the IDs of the app table, of `apps.json` and
  of the deployer's per-app lines. A bundle that an older build wrote still
  holds them.
- **Linux "Show details".** On the page for a failed move, it shows the whole
  output of the check and the move, with the software report of a package host
  in it, and has a Copy button. [Get help](../support.md) says to remove
  personal data before a post, and names app lists.
- **Text on screen.** The Windows page for a failed install can show the last
  lines of the deployer log. A photo of it can include app IDs.

### Gaps

- The catalog can say "use the web version" or "there is no equivalent", and
  it lists one such answer: WhatsApp (web). An app that is not in the catalog
  is not offered, and no screen shows a listed answer yet (item 7). A person
  cannot tell "no equivalent" from "we do not know" until then.
- **The maps disagreed. Fixed (item 4 of the order of work).** Teams is
  `com.github.IsmaelMartinez.teams_for_linux` and PuTTY is `app.devsuite.Ptyxis`
  everywhere, as in the catalog. The catalog keeps `edge` mapped to Chrome for
  the Mac, the package report and `wootc-detect-apps`. The Windows engine skips
  `edge` when it reads the Uninstall keys, because each Windows 11 PC has Edge
  and Chrome would be checked by default. `map_candidates` names the Flatpak of
  every Windows program in the catalog, for pins and for desktop shortcuts.
- Gaps that item 4 leaves: the Windows install form now offers every
  application with a Windows name, so it offers Gitg for a program named Git.
  `wootc-detect-apps` falls back to no Flatpak when it cannot read the
  catalog, where it used to hold the IDs in code. `map_candidates` is still a
  list in code that the test checks, not data. A pin with no target program
  (a Store app) does not resolve, because `pinned_lines` reads an empty program
  field as the name.
- **Names matched parts of words. Fixed (item 1 of the order of work).**
  "TeamSpeak" matched `teams`, "Adobe Photoshop Elements" matched `element`,
  "Logitech Options" matched `git`, and a "1Password" pin or shortcut matched
  `*word*` in `wootc-apply-look`. All four matchers now match whole words: no
  ASCII letter or digit directly before or after the name.
- Only a free-text note tells the same app (Firefox) from a replacement
  (Evince for Adobe Acrobat). `portability` is about the data, not about this.
- No rule in the code says what of the inventory may leave the computer.

## Decision

1. **One catalog.** `bootc-migrate/catalog/apps.json` is the one place that
   says which Linux app answers a host app.

   | Map | What happens to it |
   |---|---|
   | `app-flatpaks.json` | Moved to the catalog and deleted (item 4), after its differences were settled. |
   | `flatpak_id` | Moves. The report reads the catalog. |
   | AppData scan and browser detector | The Flatpaks and notes moved (item 4). The folder checks stay in the script, because they are code. WhatsApp moved to the `web` list. |
   | `map_candidates` | Stays, because it picks from the launchers that are installed. A test makes sure that it knows each Flatpak that the catalog installs for its programs (item 4). |

2. **Three answers per app.** A Flatpak, a listed answer without a Flatpak
   (`web` with an address, or `none` with a note), or "not known". Never show
   "not known" as "no equivalent". The listed answers go in a new list in the
   catalog, so a reader of `applications` still finds a Flatpak in each entry.
   They are data: after the readers know the list, a new answer needs no code
   change.
3. **Same app or replacement.** Each Flatpak entry gets a `relation`: `same`
   for the same program, or `replacement` for another program, an unofficial
   client included. There is no confidence score, because nothing would measure
   it. Confidence comes from these facts: a person wrote each entry, names
   match whole words, the note says what differs, and the screen shows the host
   app next to the answer.
4. **The inventory stays on the computer.** No app uploads it. It goes into no
   file that is meant to be shared, such as a support bundle, unless the person
   chooses that. The inventory includes what is derived from it: the IDs of the
   matched and chosen apps say which programs the person has.
   - **One exception: the download of a chosen app.** The request tells Flathub
     which app to send. It is allowed only for an app that the person confirmed,
     and for what that app needs to run. Before the install starts, the screen
     shows the list and says that the apps come from Flathub. A box that stays
     checked on that screen is a confirmed choice. On the command line, the IDs
     in `-flatpaks` are the choice. No request is made for an app that was
     matched but not chosen, and nothing else of the inventory is sent.
   - Local reports and logs are allowed, so the software report, the engine log
     and the deployer log stay as they are. A copy of one in a shared file is
     not local: no file of the repair bundle may hold app IDs. The bundle is
     written without a question, so the app removes them and does not ask. The
     rest of each line stays, a failure reason included.
   - Text that the app only shows is allowed. "Show details" shows the whole
     text, and the person presses Copy, so that is their choice.
     [Get help](../support.md) must name app lists as a thing to remove.
   - Any other upload needs a new decision and an explicit choice by the person.
5. **Keep only what is used.** The app says that it reads the list of programs,
   and the person can refuse. A refusal does not stop the move. Files that the
   Windows or macOS side hands to Linux hold only the fields that the import
   reads.
6. **Try.** A chosen app is installed in the system that the person tries, and
   is still there after the direct start. There are two Windows trials:
   - **Linux in a VM**, the [accepted first phase](../../windows/docs/adr/0004-restore-vm-first-product.md).
     The chosen apps do not reach it today: `PrepareVM` takes the image and the
     account, and the [VM helper](../../windows/payload/builder/README.md) has no
     Flatpak step. The apps must go on the VM disk, which the direct start then
     keeps. Whether the helper installs them or the first boot does is open.
   - **The restart trial**, which starts the installed system. The deployer
     installs the chosen Flatpaks in it. The
     [data contract](../data-contract.md) marks this as carried ("Windows,
     keep", "Apps"). The limits of that run are under the proof table.

   Linux and macOS have no Try yet ([migrators](../migrators.md), #1160, #1161).
7. **Shared files** stay a separate piece of work (#953): only chosen folders,
   with a way to revoke.

The preservation contract of #1132 still applies. This record does not restate
it.

## Proof for each system

The last column uses decision 4. A Flathub download of a confirmed app passes.
A request for any other app, any other upload of the inventory, or app IDs in a
shared file fail. A network capture shows the servers, not the app names inside
HTTPS. So the proof also compares the list that the installer requested with the
confirmed choice. The repair bundle no longer holds app IDs, which a unit test
checks. No run has checked the Windows restart trial against this column.

| System | Inventory and mapping | Chosen apps after the direct start | Nothing uploaded or put in a shared file |
|---|---|---|---|
| Windows, VM trial | unproven | not run (no code) | unproven |
| Windows, restart trial | unproven | proven in a VM for one case (see below) | unproven |
| macOS | unproven | not run (no code) | unproven |
| Linux, package host | unproven (no choice in the app) | not run (no code) | unproven |
| Linux, bootc host | not run (no inventory) | not run | not run |

The one case is run
[44911373316](https://github.com/tuna-os/wootc/actions/runs/44911373316)
(2026-11-21). The result here comes from the data contract and the
[coverage table](../../windows/docs/e2e-coverage.md). I did not open the run's
files for this record.

- `check_flatpaks` in
  [`migration-check.py`](../../windows/tests/e2e/migration-check.py) found the
  two chosen apps (Audacity and Inkscape) in the started system, before and
  after the move to its own disk. Each started headless for the user. The
  unchecked app (GIMP) was absent.
- The limits: a VM, one image (`bluefin:stable`), Windows still installed,
  seeded program entries, and a choice made by the test and not by a person.
  Other images and real hardware are unproven.
- The same run checked `apps-detected` with seeded program entries and folders
  only. So it does not prove the mapping of a real computer's inventory.

## Order of work

Each item is one PR or more.

1. **Done.** Fix the live matching fault: match whole words in
   `app_flatpaks.go`, `wootc-detect-apps`, `app_mapping` and
   `wootc-apply-look`, with tests. The tests for `wootc-apply-look` cover
   taskbar pins and desktop shortcuts.
2. **Done.** Remove the app IDs from every file of the Windows repair bundle,
   with a test that puts them in the deployer logs and in
   `recovery-verdict.json`. Name app lists in [Get help](../support.md).
3. **Done.** Add `relation` and the `web` and `none` list to the catalog and its
   Rust reader, with tests. The reader refuses unknown fields, so both changed
   together. The listed-answer list is empty until item 4.
4. **Done.** Settle Teams, PuTTY and Edge. Move the Windows table and the
   AppData maps to the catalog, and add the test for `map_candidates`, for pins
   and desktop shortcuts. Every catalog entry has a `name`, WhatsApp is the
   first listed answer, and `windows/app/data/app-catalog.json` and
   `macos/macos-app/Bootsahi/Sources/Bootsahi/Resources/apps.json` are checked
   copies of the catalog, and `catalog_sync.py` writes and checks both. No proof
   cell changed: the tests use fixtures, not the inventory of a real computer.
5. **This is next.** Add the apps of `flatpak_id` to the catalog, and make the software report
   read it.
6. Windows: ask before the inventory, and cut `programs.json` to the fields
   that the import reads.
7. Windows: show the three answers, and "same app" or "replacement".
8. Windows: install the chosen apps on the VM disk.
9. Linux: build the choice on the software report, which already is the
   inventory of a package host. Then the Try work.
10. macOS: the choice and the Try work.
11. The proof for each cell that is not proven, and for wider cases than the one
    above.
