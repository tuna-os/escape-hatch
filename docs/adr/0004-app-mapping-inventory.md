# ADR 0004: one app catalog, and an inventory that stays on the computer

- Status: proposed (2027-01-01). No code changes with this record.
- Issue: [#1162](https://github.com/tuna-os/escape-hatch/issues/1162)

## Context

A person wants the Linux equivalents of the apps they have now, and wants to
choose them. This is what the code has today. It comes from reading the code,
not from a run.

| Part | Today |
|---|---|
| Windows table | [`app-flatpaks.json`](../../windows/app/data/app-flatpaks.json): 34 apps. The Windows app offers a choice per app. The deployer installs the chosen Flatpaks. |
| Shared catalog | [`apps.json`](../../bootc-migrate/catalog/apps.json): 36 apps, with rpm, deb, pacman, Windows and macOS names. The Mac import reads it. |
| Rust reader | `bootc_migrate_core::app_mapping`. Nothing outside the module calls it. |
| Windows inventory | The app reads the Uninstall keys to make the list. Each install also writes `wootc\install\programs.json`, with no separate question. It holds program names, paths, uninstall commands, startup command lines and the default browser and mail client. |
| macOS inventory | The exporter writes bundle ID, name and version to `macos/apps.json` in the moving box. |
| Linux inventory | Absent in the Linux app. |

The gaps:

- No entry can say "use the web version" or "there is no equivalent". An app
  that is not in a table is not shown. A person cannot tell "no equivalent"
  from "we do not know".
- The two tables disagree. The Flatpak for Teams and for PuTTY differs. The
  shared catalog offers Chrome for Edge. The Windows table never matches Edge,
  because its choices are checked at the start.
- The Windows names in the shared catalog match parts of words. `git` matches
  "Logitech Options", and `teams` matches "TeamSpeak". The longest match does
  not help when only one name matches.
- No rule says what of the inventory may leave the computer.

## Decision

1. **One catalog.** `bootc-migrate/catalog/apps.json` is the target. Windows
   moves to it only after its Windows names match whole words and the
   differences above are settled. Until then, `app-flatpaks.json` stays.
2. **Three answers per app.** A Flatpak, a listed answer without a Flatpak
   (`web` with an address, or `none` with a note), or "not known". Never show
   "not known" as "no equivalent". The listed answers go in a new list in the
   catalog, so a reader of `applications` still finds a Flatpak in each entry.
   They are data: a new answer needs no code change.
3. **The inventory stays local.** No app uploads it. It goes into no report or
   diagnostics file unless the person chooses that. An upload needs a new
   decision and an explicit choice by the person.
4. **Keep only what is used.** The app says that it reads the list of programs,
   and the person can refuse. A refusal does not stop the move. Files that go
   to Linux hold only the fields that the import reads.
5. **Try.** A chosen app is installed in the system that the person tries, and
   is still there after the direct start. This fits the Windows restart trial,
   which starts the installed system. It is unproven. Linux and macOS have no
   Try yet ([migrators](../migrators.md), #1160, #1161).
6. **Shared files** stay a separate piece of work (#953): only chosen folders,
   with a way to revoke.

The preservation contract of #1132 still applies. This record does not restate
it.

## Proof for each system

| System | Inventory and mapping | Chosen apps after the direct start | Nothing uploaded |
|---|---|---|---|
| Windows | unproven | unproven | unproven |
| macOS | unproven | unproven | unproven |
| Linux | not run (no inventory) | not run | not run |

## Order of work

Each item is one PR.

1. Add the `web` and `none` list to the catalog and its Rust reader, with
   tests. No screen changes. **This is next.** It is easy to revert.
2. Match Windows names as whole words, settle the differences, and move the
   Windows table to the catalog.
3. Windows: ask before the inventory, and cut `programs.json` to the fields
   that the import reads.
4. Windows: show the three answers.
5. Linux inventory and choice, then macOS choice, with their Try work.
6. The proof for each system.
