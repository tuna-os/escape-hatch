#!/usr/bin/env bats
# apply-look.bats — Windows-Style Mode exit-code contract (SPEC §4.4).
#
# Regression guard: a successful look-apply MUST exit 0 and write its once-only
# marker even when there are no taskbar pins / desktop shortcuts to place.
# Previously the script ended on `[[ $placed -gt 0 ]] && log …`, which returns
# non-zero when nothing was placed; under `set -e` that aborted the script
# before the marker was written — so look re-applied on every boot and any
# caller under `set -e` (the deployer, the integration suite) saw a failure.
#
# Dry-run mode needs only python3, so this runs on the host.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    AL="$REPO_ROOT/payload/migration/wootc-apply-look"
    SLURP="$BATS_TEST_TMPDIR/slurp"; mkdir -p "$SLURP"
    MARKER="$BATS_TEST_TMPDIR/marker"
    export HOME="$BATS_TEST_TMPDIR/home"; mkdir -p "$HOME"
    export WOOTC_DRYRUN=1 WOOTC_SLURP_DIR="$SLURP" WOOTC_LOOK_MARKER="$MARKER"
    # Never read the host's launchers (a runner may have Google Chrome).
    export WOOTC_DESKTOP_DIRS="$HOME/.local/share/applications:$HOME/.local/share/flatpak/exports/share/applications"
}

@test "GNOME look-apply exits 0 and writes the marker with no pins" {
    printf '{"wallpaper":"w.jpg","darkMode":"true","accentColor":"#E62D42"}\n' >"$SLURP/slurp.json"
    touch "$SLURP/w.jpg"
    XDG_CURRENT_DESKTOP=GNOME run bash "$AL"
    [ "$status" -eq 0 ]
    [ -f "$MARKER" ]
    grep -q "applied=gnome" "$MARKER"
    [[ "$output" == *"prefer-dark"* ]]
    [[ "$output" == *"accent-color red"* ]]
}

@test "no pins leave the GNOME dock and the KDE panel alone" {
    # A Mac moving box (and a Windows PC with no pins) has no taskbarApps.
    printf '{"darkMode":"true"}\n' >"$SLURP/slurp.json"
    XDG_CURRENT_DESKTOP=GNOME run bash "$AL"
    [ "$status" -eq 0 ]
    [[ "$output" != *"favorite-apps"* ]]
    rm -f "$MARKER"
    mkdir -p "$HOME/.config"
    printf '[Containments][2][Applets][7]\nplugin=org.kde.plasma.icontasks\n' \
        >"$HOME/.config/plasma-org.kde.plasma.desktop-appletsrc"
    XDG_CURRENT_DESKTOP=KDE run bash "$AL"
    [ "$status" -eq 0 ]
    [[ "$output" != *"launchers"* ]]
}

@test "KDE look-apply exits 0 with no pins" {
    printf '{"darkMode":"true"}\n' >"$SLURP/slurp.json"
    XDG_CURRENT_DESKTOP=KDE run bash "$AL"
    [ "$status" -eq 0 ]
    [ -f "$MARKER" ]
    grep -q "applied=kde" "$MARKER"
}

@test "unknown desktop still exits 0 and records the marker (mapped=none)" {
    printf '{"darkMode":"true"}\n' >"$SLURP/slurp.json"
    XDG_CURRENT_DESKTOP=SomeWM run bash "$AL"
    [ "$status" -eq 0 ]
    grep -q "applied=none" "$MARKER"
}

@test "the once-only marker suppresses a second apply" {
    printf '{"darkMode":"true"}\n' >"$SLURP/slurp.json"
    XDG_CURRENT_DESKTOP=GNOME run bash "$AL"
    [ "$status" -eq 0 ]
    XDG_CURRENT_DESKTOP=GNOME run bash "$AL"
    [ "$status" -eq 0 ]
    [[ "$output" == *"already applied"* ]]
}

@test "no slurp data is a clean exit 0" {
    XDG_CURRENT_DESKTOP=GNOME run bash "$AL"
    [ "$status" -eq 0 ]
    [[ "$output" == *"nothing to apply"* ]]
}

# ── taskbar pins → dock/panel (SPEC §4.4) ──────────────────────────────────
# Install the .desktop files the pins resolve to so resolve_desktop finds them.
install_apps() {
    local appdir="$HOME/.local/share/applications"; mkdir -p "$appdir"
    printf '[Desktop Entry]\nName=%s\n' "$2" > "$appdir/$1.desktop"
}
slurp_with_pins() {
    printf '{"darkMode":"true","taskbarApps":[{"exe":"firefox.exe","name":"Firefox"},{"exe":"steam.exe","name":"Steam"}]}\n' >"$SLURP/slurp.json"
}

@test "GNOME dock favorites built from taskbar pins (refactor regression guard)" {
    slurp_with_pins; install_apps firefox Firefox; install_apps steam Steam
    XDG_CURRENT_DESKTOP=GNOME run bash "$AL"
    [ "$status" -eq 0 ]
    [[ "$output" == *"favorite-apps"* ]]
    [[ "$output" == *"'firefox.desktop'"* ]]
    [[ "$output" == *"'steam.desktop'"* ]]
    [[ "$output" == *"dock favorites set from 2 taskbar pins"* ]]
}

@test "KDE panel launchers built from the same pins, targeting the task-manager applet" {
    slurp_with_pins; install_apps firefox Firefox; install_apps steam Steam
    # a Plasma appletsrc whose task-manager applet lives at a non-default index
    mkdir -p "$HOME/.config"
    cat >"$HOME/.config/plasma-org.kde.plasma.desktop-appletsrc" <<'CFG'
[Containments][2][Applets][7]
plugin=org.kde.plasma.icontasks

[Containments][2][Applets][9]
plugin=org.kde.plasma.systemtray
CFG
    XDG_CURRENT_DESKTOP=KDE run bash "$AL"
    [ "$status" -eq 0 ]
    [[ "$output" == *"kwriteconfig6"* ]]
    # must target the discovered applet group, not a guessed one
    [[ "$output" == *"--group Containments --group 2 --group Applets --group 7 --group Configuration --group General"* ]]
    [[ "$output" == *"launchers applications:firefox.desktop,applications:steam.desktop"* ]]
    [[ "$output" == *"panel launchers set from 2 taskbar pins"* ]]
}

@test "KDE favorites fall back to a default group when no appletsrc exists" {
    slurp_with_pins; install_apps firefox Firefox; install_apps steam Steam
    XDG_CURRENT_DESKTOP=KDE run bash "$AL"
    [ "$status" -eq 0 ]
    [[ "$output" == *"task-manager applet not found"* ]]
    [[ "$output" == *"--group Containments --group 1 --group Applets --group 1"* ]]
}

@test "XFCE is retired (X11/out of scope) — clean exit, mapped=none" {
    printf '{"darkMode":"true"}\n' >"$SLURP/slurp.json"
    XDG_CURRENT_DESKTOP=XFCE run bash "$AL"
    [ "$status" -eq 0 ]
    [[ "$output" == *"X11/out of scope"* ]]
    grep -q "applied=none" "$MARKER"
    # never emit an xfconf command
    [[ "$output" != *"xfconf-query"* ]]
}

# ── migration-chooser gate (opt-out) ────────────────────────────────────────

@test "look turned OFF in the chooser is skipped" {
    printf '{"darkMode":"true"}\n' >"$SLURP/slurp.json"
    # Use the repo copy directly: BATS_TEST_TMPDIR may live on a noexec /tmp,
    # where a copied helper returns 126 and (correctly) fails open — which
    # would make this test silently pass for the wrong reason.
    export PATH="$REPO_ROOT/payload/migration:$PATH"
    export WOOTC_SELECTION="$BATS_TEST_TMPDIR/sel.json"
    python3 -c "import json,sys; json.dump({'version':1,'selection':{'A':{'look':{'on':False}}}}, open(sys.argv[1],'w'))" "$WOOTC_SELECTION"
    XDG_CURRENT_DESKTOP=GNOME run bash "$AL"
    [ "$status" -eq 0 ]
    [[ "$output" == *"skipped"* ]]
}

@test "a BROKEN selection helper must NOT block the migration (fail open)" {
    # rc 126/127 (noexec, missing) previously meant "skip" — silently dropping
    # migrations because a helper couldn't run. Only rc 1 means opted out.
    printf '{"darkMode":"true"}\n' >"$SLURP/slurp.json"
    mkdir -p "$BATS_TEST_TMPDIR/bin"
    printf '#!/bin/sh\nexit 126\n' >"$BATS_TEST_TMPDIR/bin/wootc-selection"
    chmod +x "$BATS_TEST_TMPDIR/bin/wootc-selection"
    export PATH="$BATS_TEST_TMPDIR/bin:$PATH"
    XDG_CURRENT_DESKTOP=GNOME run bash "$AL"
    [ "$status" -eq 0 ]
    [[ "$output" != *"skipped"* ]]
    [[ "$output" == *"prefer-dark"* ]]
}

@test "Windows wallpapers are handed to the safe import for GNOME and KDE" {
    printf '{"wallpapers":[{"file":"a-0123456789ab.jpg","name":"a","source":"history"}]}\n' >"$SLURP/slurp.json"
    mkdir -p "$SLURP/wallpapers"
    XDG_CURRENT_DESKTOP=GNOME run bash "$AL"
    [ "$status" -eq 0 ]
    [[ "$output" == *"DRYRUN: import Windows wallpapers for gnome"* ]]
    rm -f "$MARKER"
    XDG_CURRENT_DESKTOP=KDE run bash "$AL"
    [ "$status" -eq 0 ]
    [[ "$output" == *"DRYRUN: import Windows wallpapers for kde"* ]]
}

@test "no wallpapers folder means no wallpaper import" {
    printf '{"darkMode":"true"}\n' >"$SLURP/slurp.json"
    XDG_CURRENT_DESKTOP=GNOME run bash "$AL"
    [ "$status" -eq 0 ]
    [[ "$output" != *"import Windows wallpapers"* ]]
}

# niri keeps the wallpaper in a shell file that runs at each login, so the
# file name must never be able to add a command to it.
niri_with_swaybg() {
    mkdir -p "$BATS_TEST_TMPDIR/bin"
    printf '#!/bin/sh\nexit 0\n' >"$BATS_TEST_TMPDIR/bin/swaybg"
    chmod +x "$BATS_TEST_TMPDIR/bin/swaybg"
    WOOTC_DRYRUN=0 PATH="$BATS_TEST_TMPDIR/bin:$PATH" XDG_CURRENT_DESKTOP=niri run bash "$AL"
}

@test "niri: a wallpaper name with shell characters is not used" {
    printf '{"keyboardLayout":"us"}\n' >"$SLURP/slurp.json"
    touch "$SLURP/wallpaper.\$(touch ran).jpg" "$SLURP/wallpaper.\`touch ran\`" "$SLURP/wallpaper.a\"; touch ran; \"b"
    niri_with_swaybg
    [ "$status" -eq 0 ]
    [ ! -e "$HOME/.config/wootc/wallpaper.sh" ]
}

@test "niri: a plain wallpaper name is still used" {
    printf '{"keyboardLayout":"us"}\n' >"$SLURP/slurp.json"
    touch "$SLURP/wallpaper.\$(touch ran).jpg" "$SLURP/wallpaper.png"
    niri_with_swaybg
    [ "$status" -eq 0 ]
    grep -qxF "exec swaybg -m fill -i \"$SLURP/wallpaper.png\"" "$HOME/.config/wootc/wallpaper.sh"
    (cd "$BATS_TEST_TMPDIR" && PATH="$BATS_TEST_TMPDIR/bin:$PATH" sh "$HOME/.config/wootc/wallpaper.sh")
    [ ! -e "$BATS_TEST_TMPDIR/ran" ]
}

@test "a Desktop that refuses chmod (Windows NTFS bind) still writes the marker" {
    # Run 49823357377: ~/Desktop is the Windows Desktop on NTFS, chmod there
    # fails with EPERM, and `cp && chmod` under set -e ended the script
    # before the marker. Run for real (not dry-run) with a refusing chmod.
    unset WOOTC_DRYRUN
    printf '{"desktopApps":[{"exe":"firefox.exe","name":"Firefox"}]}\n' >"$SLURP/slurp.json"
    install_apps org.mozilla.firefox Firefox
    mkdir -p "$HOME/Desktop" "$BATS_TEST_TMPDIR/bin"
    printf '#!/bin/sh\necho "chmod: Operation not permitted" >&2\nexit 1\n' >"$BATS_TEST_TMPDIR/bin/chmod"
    for tool in gsettings gio dconf; do printf '#!/bin/sh\nexit 0\n' >"$BATS_TEST_TMPDIR/bin/$tool"; done
    chmod +x "$BATS_TEST_TMPDIR/bin/"*
    PATH="$BATS_TEST_TMPDIR/bin:$PATH" XDG_CURRENT_DESKTOP=SomeWM run bash "$AL"
    [ "$status" -eq 0 ]
    [ -f "$HOME/Desktop/org.mozilla.firefox.desktop" ]
    [ -f "$MARKER" ]
}

# ── friendly names match on whole words ────────────────────────────────────

@test "a 1Password pin and desktop shortcut do not resolve to Writer" {
    unset WOOTC_DRYRUN
    printf '{"taskbarApps":[{"exe":"1password.exe","name":"1Password"}],"desktopApps":[{"exe":"1password.exe","name":"1Password"}]}\n' >"$SLURP/slurp.json"
    install_apps org.libreoffice.LibreOffice-writer Writer
    mkdir -p "$HOME/Desktop" "$BATS_TEST_TMPDIR/bin"
    for tool in gsettings gio dconf; do printf '#!/bin/sh\necho "%s $*"\n' "$tool" >"$BATS_TEST_TMPDIR/bin/$tool"; done
    chmod +x "$BATS_TEST_TMPDIR/bin/"*
    PATH="$BATS_TEST_TMPDIR/bin:$PATH" XDG_CURRENT_DESKTOP=GNOME run bash "$AL"
    echo "$output"
    [ "$status" -eq 0 ]
    [[ "$output" != *"favorite-apps"* ]]
    [ ! -e "$HOME/Desktop/org.libreoffice.LibreOffice-writer.desktop" ]
}

@test "a Microsoft Word pin and desktop shortcut still resolve to Writer" {
    unset WOOTC_DRYRUN
    printf '{"taskbarApps":[{"exe":"app.exe","name":"Microsoft Word"}],"desktopApps":[{"exe":"app.exe","name":"Word 2016"}]}\n' >"$SLURP/slurp.json"
    install_apps org.libreoffice.LibreOffice-writer Writer
    mkdir -p "$HOME/Desktop" "$BATS_TEST_TMPDIR/bin"
    for tool in gsettings gio dconf; do printf '#!/bin/sh\necho "%s $*"\n' "$tool" >"$BATS_TEST_TMPDIR/bin/$tool"; done
    chmod +x "$BATS_TEST_TMPDIR/bin/"*
    PATH="$BATS_TEST_TMPDIR/bin:$PATH" XDG_CURRENT_DESKTOP=GNOME run bash "$AL"
    echo "$output"
    [ "$status" -eq 0 ]
    [[ "$output" == *"favorite-apps ['org.libreoffice.LibreOffice-writer.desktop']"* ]]
    [ -f "$HOME/Desktop/org.libreoffice.LibreOffice-writer.desktop" ]
}

# ── every Windows program of the shared app catalog ───────────────────────
# The catalog (bootc-migrate/catalog/apps.json) says which Flatpak the
# installer puts on the machine for each Windows program. A pin or a desktop
# shortcut for that program must resolve to that Flatpak's launcher, or the
# person's taskbar and desktop lose the app that was installed for them.
CATALOG_JSON="$BATS_TEST_DIRNAME/../../../bootc-migrate/catalog/apps.json"

# catalog_programs — "id<TAB>flatpak<TAB>first Windows name" for each app that
# has a Windows name.
catalog_programs() {
    jq -r '.applications[] | select(.match.windowsDisplayName | length > 0)
           | [.id, .flatpak, .match.windowsDisplayName[0]] | @tsv' "$CATALOG_JSON"
}

# place_pin <exe> <name> <flatpak> — a taskbar pin and a desktop shortcut, with
# only that Flatpak's launcher installed. Dry run: what the script would do.
place_pin() {
    rm -rf "$HOME/.local/share/applications" "$HOME/Desktop"; mkdir -p "$HOME/Desktop"
    install_apps "$3" "$3"
    printf '{"taskbarApps":[{"exe":"%s","name":"%s"}],"desktopApps":[{"exe":"%s","name":"%s"}]}\n' \
        "$1" "$2" "$1" "$2" >"$SLURP/slurp.json"
    rm -f "$MARKER"
    XDG_CURRENT_DESKTOP=GNOME run bash "$AL"
}

# pin_resolves <flatpak>: the last place_pin put the pin and the shortcut on
# that Flatpak's launcher.
pin_resolves() {
    [ "$status" -eq 0 ]
    [[ "$output" == *"favorite-apps ['$1.desktop']"* ]]
    [[ "$output" == *"DRYRUN: install desktop launcher $1.desktop"* ]]
}

@test "the catalog has Windows programs to check, each with a Flatpak launcher name" {
    [ "$(catalog_programs | wc -l)" -ge 30 ]
    run catalog_programs
    while IFS=$'\t' read -r id flatpak alias; do
        [[ "$flatpak" =~ ^[A-Za-z][A-Za-z0-9_-]*(\.[A-Za-z0-9_-]+){2,}$ ]]
        [[ -n "$alias" ]]
    done <<<"$output"
}

@test "a pin and a desktop shortcut for every Windows program of the catalog resolve to its Flatpak, by friendly name" {
    local checked=0 id flatpak alias
    while IFS=$'\t' read -r id flatpak alias; do
        # The exe says nothing here, only the shortcut's name does.
        place_pin "app.exe" "${alias^}" "$flatpak"
        echo "$id: $alias -> $flatpak"
        echo "$output"
        pin_resolves "$flatpak"
        checked=$((checked + 1))
    done < <(catalog_programs)
    [ "$checked" -ge 30 ]
}

@test "a pin and a desktop shortcut resolve to the catalog's Flatpak by the program's exe" {
    # The exe that Windows gives each program; the name says nothing, except
    # for Discord, whose updater shares an exe name with other programs.
    local -A exes=(
        [firefox]=firefox.exe [chrome]=chrome.exe [edge]=msedge.exe [brave]=brave.exe [vivaldi]=vivaldi.exe
        [opera]=opera.exe [gimp]=gimp-2.10.exe [krita]=krita.exe [inkscape]=inkscape.exe [blender]=blender.exe
        [audacity]=audacity.exe [vlc]=vlc.exe [handbrake]=handbrake.exe [obs]=obs64.exe
        [qbittorrent]=qbittorrent.exe [discord]=discord.exe [slack]=slack.exe [spotify]=spotify.exe
        [telegram]=telegram.exe [signal]=signal.exe [zoom]=zoom.exe [element]=element.exe [teams]=ms-teams.exe
        [bitwarden]=bitwarden.exe [vscode]=code.exe [notepad++]=notepad++.exe [sublime]=sublime_text.exe
        [git]=git-gui.exe [steam]=steam.exe [epic]=epicgameslauncher.exe [minecraft]=minecraftlauncher.exe
        [thunderbird]=thunderbird.exe [libreoffice]=soffice.exe [acrobat]=acrobat.exe [7zip]=7zfm.exe
        [putty]=putty.exe
    )
    local checked=0 id flatpak alias name
    while IFS=$'\t' read -r id flatpak alias; do
        [[ -n "${exes[$id]:-}" ]] || { echo "no exe for $id"; return 1; }
        name="Shortcut"
        [[ "$id" != discord ]] || name="Discord"
        place_pin "${exes[$id]}" "$name" "$flatpak"
        echo "$id: ${exes[$id]} -> $flatpak"
        echo "$output"
        pin_resolves "$flatpak"
        checked=$((checked + 1))
    done < <(catalog_programs)
    [ "$checked" -ge 30 ]
    # Chromium has no Windows name in the catalog; its Flatpak still resolves.
    place_pin app.exe "Chromium" org.chromium.Chromium
    pin_resolves org.chromium.Chromium
    place_pin chrome.exe "Chrome" org.chromium.Chromium
    pin_resolves org.chromium.Chromium
}

@test "WOOTC_DESKTOP_DIRS decides which host launchers the lookup sees" {
    local sys="$BATS_TEST_TMPDIR/sysapps"; mkdir -p "$sys"
    printf '[Desktop Entry]\nName=Chrome\n' >"$sys/google-chrome.desktop"
    # Lookup is candidate-first, so a listed google-chrome launcher wins over Chromium.
    export WOOTC_DESKTOP_DIRS="$HOME/.local/share/applications:$sys"
    place_pin chrome.exe "Chrome" org.chromium.Chromium
    [[ "$output" == *"favorite-apps ['google-chrome.desktop']"* ]]
    # Unlisted, it is invisible and the catalog's Flatpak resolves.
    export WOOTC_DESKTOP_DIRS="$HOME/.local/share/applications"
    place_pin chrome.exe "Chrome" org.chromium.Chromium
    pin_resolves org.chromium.Chromium
}

@test "Teams and PuTTY resolve to the Flatpaks that the catalog installs" {
    place_pin ms-teams.exe "Microsoft Teams" com.github.IsmaelMartinez.teams_for_linux
    pin_resolves com.github.IsmaelMartinez.teams_for_linux
    place_pin putty.exe "PuTTY" app.devsuite.Ptyxis
    pin_resolves app.devsuite.Ptyxis
    # The terminal of the image still answers a terminal pin when Ptyxis is the older id.
    place_pin wt.exe "Terminal" org.gnome.Ptyxis
    pin_resolves org.gnome.Ptyxis
    place_pin wt.exe "Terminal" app.devsuite.Ptyxis
    pin_resolves app.devsuite.Ptyxis
    # Notepad++ goes to Notepadqq, plain Notepad does not.
    place_pin notepad++.exe "Notepad++" com.notepadqq.Notepadqq
    pin_resolves com.notepadqq.Notepadqq
    place_pin notepad.exe "Notepad" com.notepadqq.Notepadqq
    [[ "$output" != *"favorite-apps"* ]]
}

@test "names that only hold a catalog name inside a word do not resolve to its Flatpak" {
    # TeamSpeak, Logitech Options, 1Password and Adobe Photoshop Elements hold
    # teams, git, word and element, but not as words.
    local flatpak
    for flatpak in com.github.IsmaelMartinez.teams_for_linux org.gnome.gitg org.libreoffice.LibreOffice-writer \
            im.riot.Riot com.slack.Slack org.signal.Signal us.zoom.Zoom com.valvesoftware.Steam; do
        install_apps "$flatpak" "$flatpak"
    done
    mkdir -p "$HOME/Desktop"
    printf '{"taskbarApps":[{"exe":"ts3client_win64.exe","name":"TeamSpeak"},{"exe":"logioptionsplus.exe","name":"Logitech Options"},{"exe":"1password.exe","name":"1Password"},{"exe":"photoshop.exe","name":"Adobe Photoshop Elements"},{"exe":"x.exe","name":"SteamCMD2"},{"exe":"y.exe","name":"Slacker"}],"desktopApps":[{"exe":"ts3client_win64.exe","name":"TeamSpeak"},{"exe":"logioptionsplus.exe","name":"Logitech Options"},{"exe":"1password.exe","name":"1Password"},{"exe":"photoshop.exe","name":"Adobe Photoshop Elements"},{"exe":"x.exe","name":"SteamCMD2"},{"exe":"y.exe","name":"Slacker"}]}\n' >"$SLURP/slurp.json"
    XDG_CURRENT_DESKTOP=GNOME run bash "$AL"
    echo "$output"
    [ "$status" -eq 0 ]
    [[ "$output" != *"favorite-apps"* ]]
    [[ "$output" != *"install desktop launcher"* ]]
}
