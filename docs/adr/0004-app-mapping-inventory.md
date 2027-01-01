# ADR 0004: one app catalog, and an inventory that stays on the computer

- Status: proposed (2027-01-01). No code changes with this record.
- Issue: [#1162](https://github.com/tuna-os/escape-hatch/issues/1162)

## Context

A person wants the Linux equivalents of the apps they have now, and wants to
choose them. This is what the code has today. It comes from reading the code,
not from a run.

### App maps

| Map | Today |
|---|---|
| [`app-flatpaks.json`](../../windows/app/data/app-flatpaks.json) | 34 apps, matched on Windows program names. The Windows app offers a choice per app, and the deployer installs the chosen Flatpaks. `wootc-detect-apps` reads it too. |
| [`apps.json`](../../bootc-migrate/catalog/apps.json), the shared catalog | 36 apps, with rpm, deb, pacman, Windows and macOS names. The Mac import reads it. Its Rust reader, `bootc_migrate_core::app_mapping`, has no caller outside its own module. |
| `flatpak_id` in [`software_report.rs`](../../bootc-migrate/crates/bootc-migrate-core/src/software_report.rs) | 22 package names for the package-host software report. 10 of its Flatpaks, all GNOME apps, are not in the shared catalog. The [catalog README](../../bootc-migrate/catalog/README.md) says that the report uses the catalog. It does not. |
| AppData scan in [`wootc-detect-apps`](../../windows/payload/migration/wootc-detect-apps) | Its own list of folders and Flatpaks, and a browser detector that maps Edge to Chrome. So a Windows move does map Edge, although `app-flatpaks.json` does not. |
| `map_candidates` in [`wootc-apply-look`](../../windows/payload/migration/wootc-apply-look) | Program and shortcut names to launchers, to restore taskbar pins and desktop shortcuts (it copies the launcher into `~/Desktop`). It installs nothing. |

### Inventories

| System | Today |
|---|---|
| Windows | The app reads the Uninstall keys to make the list. Each install also writes `wootc\install\programs.json`, with no separate question. It holds program names, paths, uninstall commands, startup command lines and the default browser and mail client. |
| macOS | The exporter writes bundle ID, name and version to `macos/apps.json` in the moving box. |
| Linux, package host | The engine reads the installed packages, sorts out desktop applications and suggests Flatpaks (`software_report::gather_live`). The Linux app's check runs `bootc-rebase rebase --dry-run`, which prints this report. The app shows no app list and offers no choice. A real move writes `/var/lib/bootc-rebase/software-report.json` and `.md` without a separate question. The printed report also goes to `/var/log/bootc-rebase.log`. |
| Linux, bootc host | No inventory: `software_report` in `bootc-rebase scan --json` is empty. `/var` stays in the move, and the system Flatpaks with it. |

### Where app names can leave the computer

I found no code that uploads the inventory. A person can share it in these
ways:

- **Windows repair bundle.** Each boot check writes a folder under
  `install\repair` to attach to a bug report, and people attach it to public
  issues. It copies the deployer's logs, and the deployer logs the ID of each
  chosen Flatpak there (`flatpak installed: <id>`, and the failed ones).
  `recovery-verdict.json`, also copied, can hold the last lines of that log.
  [`bundle_scrub.go`](../../windows/app/bundle_scrub.go) removes secrets and
  names of people and computers, but not app IDs. So the bundle lists apps
  that were matched from the person's Windows programs, and nothing asks first.
- **Linux "Show details".** On the page for a failed move, it shows the whole
  output of the check and the move, with the software report of a package host
  in it, and has a Copy button. [Get help](../support.md) says to remove
  personal data before a post, and does not name app lists.
- **Text on screen.** The Windows page for a failed install can show the last
  lines of the deployer log. A photo of it can include app IDs.

### Gaps

- Neither JSON table can say "use the web version" or "there is no
  equivalent". An app that is not in them is not offered. A person cannot tell
  "no equivalent" from "we do not know". One entry outside the tables does say
  it: WhatsApp in `wootc-detect-apps` has no Flatpak, and its note sends the
  person to web.whatsapp.com.
- The maps disagree. The Flatpak for Teams and for PuTTY differs between the
  two JSON tables. The shared catalog offers Chrome for Edge. The Windows table
  never matches Edge. The `map_candidates` entry for Teams does not include the
  Flatpak that the Windows table installs, so neither the taskbar pin nor the
  desktop shortcut is restored.
- **Names match parts of words today.** In the Windows table and in the shared
  catalog, "TeamSpeak" matches `teams` and "Adobe Photoshop Elements" matches
  `element`. So a person with TeamSpeak is offered Microsoft Teams, with the
  box already checked. The shared catalog also matches `git` in "Logitech
  Options". In `wootc-apply-look`, "1Password" matches `*word*`. When Writer
  is installed, a "1Password" pin becomes a Writer pin, and a "1Password"
  desktop shortcut puts a Writer launcher on the desktop.
- Only a free-text note tells the same app (Firefox) from a replacement
  (Evince for Adobe Acrobat). `portability` is about the data, not about this.
- No rule says what of the inventory may leave the computer, and the repair
  bundle already puts chosen app IDs into a file meant to be shared.

## Decision

1. **One catalog.** `bootc-migrate/catalog/apps.json` is the one place that
   says which Linux app answers a host app.

   | Map | What happens to it |
   |---|---|
   | `app-flatpaks.json` | Moves to the catalog, after its differences are settled. Until then it stays, with the word matching fixed. |
   | `flatpak_id` | Moves. The report reads the catalog. |
   | AppData scan and browser detector | The Flatpaks and notes move. The folder checks stay in the script, because they are code. WhatsApp moves to the `web` list. |
   | `map_candidates` | Stays, because it picks from the launchers that are installed. A test makes sure that it knows each Flatpak that the catalog installs for its programs. |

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
   - Local reports and logs are allowed, so the software report, the engine log
     and the deployer log stay as they are. A copy of one in a shared file is
     not local: no file of the repair bundle may hold app IDs. The bundle is
     written without a question, so the app removes them and does not ask. The
     rest of each line stays, a failure reason included.
   - Text that the app only shows is allowed. "Show details" shows the whole
     text, and the person presses Copy, so that is their choice.
     [Get help](../support.md) must name app lists as a thing to remove.
   - An upload needs a new decision and an explicit choice by the person.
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
     installs the chosen Flatpaks in it. This is unproven.

   Linux and macOS have no Try yet ([migrators](../migrators.md), #1160, #1161).
7. **Shared files** stay a separate piece of work (#953): only chosen folders,
   with a way to revoke.

The preservation contract of #1132 still applies. This record does not restate
it.

## Proof for each system

The last column covers uploads and shared files. The Windows restart trial
cannot pass it while the repair bundle holds app IDs.

| System | Inventory and mapping | Chosen apps after the direct start | Nothing uploaded or put in a shared file |
|---|---|---|---|
| Windows, VM trial | unproven | not run (no code) | unproven |
| Windows, restart trial | unproven | unproven | unproven |
| macOS | unproven | unproven | unproven |
| Linux, package host | unproven (no choice in the app) | not run (no code) | unproven |
| Linux, bootc host | not run (no inventory) | not run | not run |

## Order of work

Each item is one PR or more.

1. Fix the live matching fault: match whole words in `app_flatpaks.go`,
   `wootc-detect-apps`, `app_mapping` and `wootc-apply-look`, with tests. The
   tests for `wootc-apply-look` cover taskbar pins and desktop shortcuts.
   **This is next.**
2. Remove the app IDs from every file of the Windows repair bundle, with a test
   that puts them in the deployer logs and in `recovery-verdict.json`. Name app
   lists in [Get help](../support.md).
3. Add `relation` and the `web` and `none` list to the catalog and its Rust
   reader, with tests. The reader refuses unknown fields, so both change
   together.
4. Settle Teams, PuTTY and Edge. Move the Windows table and the AppData maps to
   the catalog, and add the test for `map_candidates`, for pins and
   desktop shortcuts.
5. Add the apps of `flatpak_id` to the catalog, and make the software report
   read it.
6. Windows: ask before the inventory, and cut `programs.json` to the fields
   that the import reads.
7. Windows: show the three answers, and "same app" or "replacement".
8. Windows: install the chosen apps on the VM disk.
9. Linux: build the choice on the software report, which already is the
   inventory of a package host. Then the Try work.
10. macOS: the choice and the Try work.
11. The proof for each system.
