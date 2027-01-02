# E2E migration coverage

This page lists what wootc migrates from Windows and the code for each
capability. It also tells how the hosted E2E seeds each one on a real Windows
VM and checks it on the installed system. The hosted E2E is
`tests/e2e/run-e2e.sh`. It runs in the release gate's `bluefin:stable`
native-GUI Phase 1→2→3 cell and in the nightly.

The suite has these parts:

- `tests/e2e/oem/seed-profile.ps1`: the seed and the expected-state manifest.
- `tests/e2e/lib/migration.sh`: it stages the files, sets up Wi-Fi, runs the
  on-demand actions and records the results.
- `tests/e2e/migration-check.py`: the Linux-side checks. The guest agent runs
  them in Phase 2. `wootc-e2e-native-migration.service` runs them on the
  native disk.
- `tests/unit/test_migration_check.py`: the controls. Each comparison goes
  red on its regression.

Verdicts go into the run's result ledger as `migration-<phase>-<category>`
(`phase2`, `native`, `windows`). A `GAP` line is a capability that wootc
claims but does not have yet. The runner writes these lines to
`artifacts/<run>/migration-gaps.txt`. A `GAP` line never counts as a pass.

## Before this suite

The E2E put one file on Windows, `Documents\wootc-e2e-userdata.txt`. It
checked only that file, with two steps in `run-e2e.sh`: one in Phase 2 and
one on the native disk. `seed-profile.ps1` existed, but it had three problems:

- The runner staged it from a path that does not exist
  (`$SCRIPT_DIR/seed-profile.ps1`).
- The GUI path did not refresh `C:\OEM`.
- Its registry seed wrote the `HKCU` of SYSTEM, because QGA runs as SYSTEM.

No check read what it wrote.

## Inventory

Paths are relative to the repository. "P2" = Phase 2 (loop-mounted root.disk),
"P3" = native disk after `wootc-go-native migrate --to-disk`.

| Category | Implemented (where) | When | Seeded | Asserted P2 | Asserted P3 |
|---|---|---|---|---|---|
| Account: name, admin, password | `app/vault_windows.go:58` → `payload/deployer/deploy.sh` vault ingest (~987) + recipe `user` (~1571); P3 `wootc-go-native` graduate (~535) | deployer; P3 recipe | directive username/password | `account`: uid≥1000, owns home, wheel, `sudo -l` ALL, shadow hash verifies, real PAM `su` login as an unprivileged user + wrong password refused | same, on the native disk |
| Login keyring (#230) | the image: `gdm-password` runs `pam_oo7.so` (Dakota) or `pam_gnome_keyring.so` in auth and session | first login | the password chosen on Windows | `login-keyring`: the PAM stack; on oo7, `oo7-daemon --login` opens the Login keyring with that password and keeps it locked for a wrong one. The video login types the password into GDM, then `login-keyring-open` reads the session keyring | same, on the native disk |
| Hostname | vault/cmdline → recipe `hostname`; P3 hardcoded `"wootc"` (bug) | deployer; P3 | directive `hostname` | `hostname` | `hostname` |
| Full name | claimed `payload/migration/wootc-identity`; never collected (`slurp/look.go` has no field) | — | — | GAP `account-fullname` | GAP |
| Account picture | `wootc-identity apply` from `wootc-mount-user-dirs` | P2 every boot | real PNG in `AccountPictures` | `identity-picture` (~/.face bytes), `identity-accountsservice` | `identity-picture` |
| Secondary Windows profiles → locked accounts | `deploy.sh` ~1779 | deployer | not seeded | — | — |
| Known folders (Documents, Pictures, Music, Videos, Desktop, Downloads) | `wootc-host-bind.service`, `wootc-mount-user-dirs` (binds), `wootc-copy-windows-documents` (BitLocker) | P2 every boot; P3 `rsync -aHAX /home` | corpus: nested dirs, unicode + emoji names, 0 B … 64 MiB, fixed old mtimes | `folders` (size, sha256, mtime, read as the user), `folders-bridge` (all six bound, user can write) | `folders` (+ owned by the user) |
| Windows volume from Linux | `/etc/wootc/host-view` (`payload/migration/wootc-host-view`) | P2 | canary | `windows-volume` (ro, `wootc/` masked, canary readable) | n/a (no Windows mount natively) |
| Convert a folder to native (stage 4) | `payload/migration/wootc-convert-dir` | on demand | Music corpus | `convert` (no bind, marker) + Music under `folders` | Music under `folders` |
| Office dictionary, templates, AutoCorrect | `wootc-office-bridge` → `lib/wootc_import_safety.py` `office()` | P2 every boot | CUSTOM.DIC, 3 templates, default.acl | `office-dictionary`, `office-templates`, `office-autocorrect` | same |
| Per-user fonts | same `office()` | P2 every boot | a real TrueType copy | `fonts` (bytes), `fonts-usable` (fontconfig lists it for the user) | same |
| App detection → Flathub IDs | `wootc-detect-apps` (AppData + `programs.json`) | P2 every boot | HKLM uninstall keys + AppData footprints | `apps-detected` (11 mapped IDs) | same report |
| App data: VS Code, Telegram, OBS | `wootc-detect-apps` `migrate()` | P2 every boot | settings/snippets/tdata/scenes | `apps-vscode`, `apps-vscode-extensions`, `apps-telegram`, `apps-obs` | same |
| Windows apps → Flatpak install | claimed SPEC §4.3; being implemented (deployer installs the user-confirmed IDs; shell opt-out) | deployer; P3 carries `/var/lib/flatpak` | Audacity, Inkscape selected; GIMP deselected | `apps-flatpak-install`: `flatpak info --system`, `flatpak run --command=true` as the user (waits up to 30 s for `/run/user/<uid>`, then uses a private runtime directory when there is none; a directory that goes away during a failed launch earns one more launch; the message gives the runtime directory state of every failed launch), deselected absent, receipt | same (no receipt) |
| Steam libraries | `wootc-steam-bridge` | P2 every boot | two libraries + VDF | `steam` (both found); GAP `steam-registered` until Linux Steam initialised | `steam` |
| Games outside Steam (#79) | `wootc-games-bridge`, `wootc-games-gui`, `wootc-games-adopt`, `wootc-games-overlay.service` | inventory and mounts of adopted games: P2 every boot (nothing adopts a game at boot); page and adoption: on demand | a mock GOG game and a save file under `Documents\My Games\Wootc Quest\` | `games-inventory`; `games-page` (the installed page lists the inventory for the user, the menu entry starts it, GTK loads; the window is not opened, and the authorization prompt is not tested); `games-adopt` (only the game with the id from the installed report is adopted; Heroic entry, overlay mount); `games-remount` (a stop and a start of the unit release and mount the adopted game; a real reboot, the access of the Heroic Flatpak to the game folder and a real start in Heroic are unproven); `games-copy` (`wootc-go-native check` blocks on the adopted game, `wootc-games-overlay copy` runs, the launcher entry leads to `native/`, the check passes; then the copy is deleted; no VM run yet, so unproven; the Copy to Linux window and its authorization prompt are not tested). **Opt-in `gui_games` E2E gate (`WOOTC_E2E_GUI_GAMES=1`, `gui_games: true` on `windows-e2e-nightly.yml` / `windows-e2e-hosted.yml`, weekly lane `windows-e2e-gui-games.yml` on Tuesdays 10:17 UTC, `tests/e2e/gui-games-proof.py`, `tests/e2e/gui-games-guest.py`, `tests/e2e/lib/gui-games.sh` — run 52559603508 failed in the first-boot gate; run 52594805202 failed there too, because GTK 4 named the buttons by their visible labels (`Prepare`, `Open Heroic`) and not by the accessible names the proof waits for. The app now sets those names, no run has passed with it, so Case A is still unproven):** provisions `com.heroicgameslauncher.hgl` from Flathub, drives the real `wootc-games-gui` window via AT-SPI and QMP across Prepare (polkit cancel + accept, overlay mount, copied save in prefix), Allow Access (cancel + confirm, real Heroic Flatpak sandbox read/write of `merged/` and `prefix/`, Heroic launch probe without faking a game start), a second Phase-2 boot via `bcdedit /set {fwbootmgr} bootsequence` without requiring BitLocker (`wootc-games-overlay.service` remount + save marker persistence), Copy to Linux (`native/`, `heroic-sideload.json`, `wootc-go-native check`), and Windows-unchanged verification; a real game start in Heroic and store-account cases B1–B3 and C1–C4 remain unproven | — |
| Browsers (Chrome, Edge, Firefox) | `payload/migration/wootc-import-browser` | on demand only; no deployed UI reaches it for the internal disk (`wootc-import scan` excludes the boot disk) | Chrome/Edge Bookmarks+History, Firefox profile | `browsers-chrome`, `browsers-edge`, `browsers-firefox` after running the importer | same files |
| Wi-Fi | `app/slurp_windows.go` `collectWifi` → `deploy.sh` ~2474 → `wootc-wifi-import.service` → `wootc-wifi-bridge` | P1 export, P2 first boot | 4 netsh-format exports (WPA2-PSK, WPA3-SAE with unicode SSID, open, enterprise) at the collector's output (QEMU has no WLAN device for `netsh` to export from) | `wifi` (keyfile per network, key-mgmt, passphrase, 0600, NM loaded it, enterprise not imported), `wifi-cleartext` (no cleartext export left on Linux or NTFS), `wifi-connect` SKIP without `mac80211_hwsim` | `wifi` |
| Time zone | `slurp.json` (`collectLook`) with Windows-Style Mode on, else `clock.json` (every install) → `deploy.sh` `slurp_recipe_settings` | P1 + deployer | Tokyo Standard Time | `timezone`, on the `slurp.json` path. The `clock.json` path has a check in the `locale` cells: not run (note below) | `timezone`, on the `slurp.json` path only |
| Locale | `slurp.json` (`collectLook`) with Windows-Style Mode on, else `locale.json` (every install) → `deploy.sh` `slurp_recipe_settings` | P1 + deployer | de-DE language list; ru-RU in one `locale` cell | `locale`, on the `slurp.json` path. The `locale.json` path has `locale-handoff` and `locale` in the `locale` cells: not run (note below) | `locale`, on the `slurp.json` path only |
| Keyboard | system: the same two paths as Locale; `wootc-apply-look` per user (GNOME/KDE/niri) when Windows-Style Mode is on | P1 + deployer, first login | de-DE; ru-RU in one `locale` cell | `keyboard` (system), on the `slurp.json` path; `look-applied` (user input sources). The `locale.json` path, and `us` before a layout without Latin letters, have a check in the `locale` cells: not run (note below) | `keyboard`, on the `slurp.json` path only |
| Wallpaper, dark mode, accent | `collectLook` → `/usr/share/wootc/slurp` → `wootc-apply-look` autostart | P1 + first login | real JPEG wallpaper, dark, ColorizationColor 0xC4E62D42 | `look-collected` (Windows side), `look-applied` (autostart Exec run in the user's manager, gsettings read back) | — |
| User-added wallpapers (history, custom themes, slideshow, cached copies) | `collectLook` → `slurp/wallpapers/` → `wootc-apply-look` → `wootc_import_safety.py wallpapers` | P1 + first login | a PNG in `BackgroundHistoryPath1` and a JPEG in a custom theme's `DesktopBackground` folder | `wallpaper-gallery` (ADVISORY: the seeded images are in `~/.local/share/gnome-background-properties/wootc-windows.xml`). Not run on a Windows VM yet. | — |
| Printers | claimed SPEC §4.6; no code | — | — | GAP `printers` | GAP |
| Windows-native SSH keys, git config | claimed SPEC (developer setup); only the on-demand WSL bridge copies them | — | `.gitconfig` | GAP `dev-ssh-git` | GAP |
| Cloud drives | disclosure only (`wootc-mount-user-dirs` journal) | P2 | — | — | — |
| BitLocker | `bitlocker_windows.go`, `wootc-mount-user-dirs` unlock + Documents copy | P2 | BitLocker nightly cell | existing BitLocker assertions; `folders` maps Documents to `Documents/From Windows` | — |
| Phase 1/2/3 transitions | `install_engine.go`, deployer, `wootc-go-native` | — | — | existing boot/lifecycle gates | existing native-boot + health gates |
| Windows coexistence | binds are read-write into the Windows profile | P2 | corpus | `migration-windows-intact` re-hashes every seeded file on Windows after the return (non-Phase-3 cells) | not re-entered after P3 |
| Uninstall / rollback | `installer_windows.go` `uninstallWith` | Windows | — | existing opt-in `uninstall_check` (non-Phase-3) | — |
| Upgrades | `wootc-esp-sync` after `bootc upgrade`; no app self-update | P2 | — | not covered | not covered |

With Windows-Style Mode on, the values in `slurp.json` win, so `clock.json` and
`locale.json` do not decide the result. Two cells of `tests/e2e/matrix.tsv`
(full tier) turn the mode off in the GUI install, so the engine itself writes
the two records and no `slurp.json`:

| Cell | Windows language | Expected locale | Expected system keyboard |
|---|---|---|---|
| `el10-gnome-win11pro-locale-de` | de-DE | `de_DE.UTF-8` | `de` |
| `el10-gnome-win11pro-locale-ru` | ru-RU | `ru_RU.UTF-8` | `us,ru` |

`locale-handoff` checks the record that the engine wrote, and it fails when
there is a `slurp.json`. Then `timezone`, `locale` and `keyboard` check the
installed system. The run needs `locale-handoff`, `locale` and `keyboard` to
pass; a missing check is a failure. No run has done these cells yet, so this
path is unproven. To start them, dispatch `windows-e2e-matrix.yml` with
`tier=full` and `grep=locale`.

These gaps remain:

- The two cells do not run Phase 3, so no cell checks this path on the native
  disk.
- `migration-check.py` skips the three checks for an install from a standard
  account, where the mode is off too.
- The OEM harness (`run-wootc-e2e.ps1`) writes `clock.json` but not
  `locale.json`.

The unit tests of the two paths are `tests/unit/settings-carry.bats`,
`tests/unit/deployer-rtc-clock.bats` and `app/locale_handoff_test.go`.

## Gate runs

Two runs apply the checks above. One is the release gate's E2E
(`release.yml` → `e2e-hosted.yml`, `bluefin:stable`, `gui_install: true`,
`gui_frontend: native`, `phase3: true`). The other is the nightly.
`docs/RELEASING.md` gives the command for a probe run.

The first gate-equivalent run to pass the full suite was probe
[44911373316](https://github.com/tuna-os/wootc/actions/runs/44911373316)
(`main` at `4e715a1c`, 2026-11-21): every Phase-2 and native-disk check above
passed, with 0 failures.

## Arrival check on the installed system

`run-e2e.sh` runs `wootc-first-boot-check --json` as the user `wootc` while
Phase 2 is up, and saves `first-boot-check.json`, `first-boot-check.stderr` and
`first-boot-check-report.txt` in the run's artifacts. `tests/e2e/lib/first_boot_check_report.py`
lists each check and any mismatch with what the harness knows. It is
report-only: it never fails the run. A missing command, a timeout, a failed
guest call or bad JSON is written to `first-boot-check-report.txt` as "not run"
with the reason. After "Remove Windows" the tool reports no `windows-entry`
check and no `go-back`, and the helper does not count that as a mismatch. The
helper and the function are covered by `tests/unit/test_first_boot_check_report.py`
and `tests/unit/test_first_boot_check_observe.py`. The hosted workflow appends
the report to the step summary and uploads the three files as the small artifact
`first-boot-check-<case>-<run id>-<attempt>`.

Run 53218270404 of `windows-e2e-matrix.yml` (head 5d2bafee) uploaded the small
`first-boot-check-*` artifact for five cells. This is VM observation only: no
real hardware, no newcomer, no screen was seen.

| Cell (artifact attempt) | JSON and report | Checks | stderr |
|---|---|---|---|
| el10-gnome-win11pro (1) | present | files ok, windows-entry ok, updates pending, network unknown, sound unknown | empty |
| el10-gnome-win11pro-bootc-backend (1) | present | same | empty |
| fedora-gnome-win11pro-btrfs-bootc-backend (1) | present | same | empty |
| el10-gnome-win11pro-luks-bootc-backend (2) | present | same | empty |
| bluefin-dakota-win11pro-bootc-backend (2) | present | same | empty |

The five `first-boot-check.json` files are byte-identical. No cell says "not run",
and no report lists a mismatch line. So the harness ran the tool and saved its
output in every cell; no harness fault was found and none was patched.

- Proven (VM observation): `wootc-first-boot-check --json` runs as `wootc` in
  all five cells and prints valid JSON with `files` ok and `windows-entry` ok.
  The JSON also carries the `always` entries `login`, `go-back` and
  `linux-does-not-start`.
- Proven: the Dakota cell produced the same output as the others, so its
  no-`runuser` path works. Unproven: which fallback (`setpriv` or
  `systemd-run`) it used; the artifact does not record it.
- Unproven: why `network` and `sound` are `unknown`. The likely cause is that a
  headless VM has no network or audio service to read, but nothing in the
  artifacts shows it. Unknown is reported, never ok, as the design asks.
- Not run: `login`, `go-back` and `linux-does-not-start` as tried by a person;
  `windows-entry` after "Remove Windows"; the failure cases (no Wi-Fi, missing
  boot entry); real hardware; screenshots.

## Go back to Windows after "switch and keep" (#1164)

`tests/e2e/lib/switch-keep.sh` (`WOOTC_E2E_SWITCH_KEEP=1`) now also runs
`wootc-go-back-windows` in the Phase-2 guest, after both `switch-keep-default` and `switch-keep-restart` passed.
Each check has its own verdict, and the run requires all three:

- `switch-keep-go-back-refusal`: the program, its menu entry and its polkit
  action are installed. `--go` against an `EFIBOOTMGR` stub with no Windows entry,
  and with an inactive one, exits non-zero and leaves the real BootNext unset.
  Its JSON answer must report the state of the stub (`entry-missing` or
  `entry-broken`) and the Windows drive as found. Its message must equal the
  installed program's own `explain(state, drive)` for that state and drive, which
  the check loads from `/var/usrlocal/bin/wootc-go-back-windows` without running
  `main`. The message must have three paragraphs, differ from `explain()` of the
  other state, and hold no raw tool output. A firmware that cannot be read fails
  this check. The check pins no sentence.
- `switch-keep-go-back`: with the guest network confirmed off, `--go` starts
  Windows. The network is off when `NetworkManager.service` is stopped, every
  interface except `lo` is taken down with `ip link set`, and `ip -o link show
  up` lists only `lo`. Nothing is written that a reboot keeps (no
  `nmcli networking off`), so a Windows that does not return to Linux leaves the
  next Linux boot online. When offline cannot be confirmed the check fails and
  does not go on to the round trip. The links come up and NetworkManager starts
  again after the round trip or a failed go back.
- `switch-keep-round-trip`: a plain Windows restart (`shutdown.exe /r /t 1 /f`)
  starts Linux again, with Linux first in BootOrder and no BootNext pending.

Not run: no VM run has used these checks yet. The unit test
`tests/unit/test_switch_keep_check.py` covers them against a fake firmware. The
round trip stays unproven until a hosted run passes all three verdicts.
