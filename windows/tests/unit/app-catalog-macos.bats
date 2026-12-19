#!/usr/bin/env bats
# app-catalog-macos.bats — the Mac apps → Flatpak path (D13 in
# macos/docs/MIGRATION.md, issue #141).
#
# The Mac exporter writes macos/apps.json into the moving box. wootc-detect-apps
# matches each bundle ID against match.macosBundleId in the shared app catalog
# (bootc-migrate/catalog/apps.json) and records the app for the dashboard.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    DETECT="$REPO_ROOT/payload/migration/wootc-detect-apps"
    CATALOG="$REPO_ROOT/../bootc-migrate/catalog/apps.json"
    TMP="$BATS_TEST_TMPDIR"
    # Stubs must execute (a noexec /tmp, see go-native.bats).
    STUBDIR="$TMP/stubs"; mkdir -p "$STUBDIR"
    printf '#!/bin/bash\ntrue\n' >"$STUBDIR/.probe"; chmod +x "$STUBDIR/.probe"
    if ! "$STUBDIR/.probe" 2>/dev/null; then
        STUBDIR="$HOME/.cache/wootc-bats-stubs.$$"; mkdir -p "$STUBDIR"
        printf '#!/bin/bash\ntrue\n' >"$STUBDIR/.probe"; chmod +x "$STUBDIR/.probe"
        "$STUBDIR/.probe" 2>/dev/null || { echo "FATAL: stubs cannot execute" >&2; return 1; }
    fi
    CALLS="$TMP/calls"; : >"$CALLS"
    HOST="$TMP/box"; HOMEDIR="$TMP/home"
    mkdir -p "$HOST/Users/mover" "$HOST/macos" "$HOMEDIR"
    printf '#!/bin/bash\nexit 0\n' >"$STUBDIR/mountpoint"
    printf '#!/bin/bash\necho "mover:x:%s:%s::%s:/bin/bash"\n' "$(id -u)" "$(id -g)" "$HOMEDIR" >"$STUBDIR/getent"
    # The fake flatpak knows only VLC.
    printf '#!/bin/bash\necho "flatpak $*" >>"%s"\n[[ "$*" == "info --system org.videolan.VLC" ]]\n' "$CALLS" >"$STUBDIR/flatpak"
    chmod +x "$STUBDIR/mountpoint" "$STUBDIR/getent" "$STUBDIR/flatpak"
}

# detect_mac <apps.json apps array> [env...]: run wootc-detect-apps on a Mac box.
detect_mac() {
    printf '{"source":"macos","apps":%s}\n' "$1" >"$HOST/macos/apps.json"
    shift
    run env PATH="$STUBDIR:$PATH" WOOTC_HOST="$HOST" "$@" bash "$DETECT" mover mover
}

apps_json() { echo "$HOMEDIR/.config/wootc/bridge-apps.json"; }

@test "catalog: macOS bundle IDs are unique and belong to apps with a Flatpak" {
    run python3 - "$CATALOG" <<'PY'
import json, re, sys
apps = json.load(open(sys.argv[1], encoding="utf-8"))["applications"]
seen = {}
for app in apps:
    for bundle_id in app.get("match", {}).get("macosBundleId", []):
        assert re.fullmatch(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+", bundle_id), bundle_id
        key = bundle_id.lower()
        assert key not in seen, (bundle_id, seen.get(key), app["id"])
        seen[key] = app["id"]
        assert app.get("flatpak"), app["id"]
assert len(seen) >= 30, len(seen)
PY
    echo "$output"
    [ "$status" -eq 0 ]
}

@test "detect-apps matches Mac bundle IDs through the app catalog" {
    detect_mac '[{"bundleId":"org.videolan.vlc","name":"VLC","version":"3.0.21"},
                 {"bundleId":"com.spotify.client","name":"Spotify"},
                 {"bundleId":"com.apple.Safari","name":"Safari"},
                 {"bundleId":"com.example.unknown","name":"Unknown"}]'
    echo "$output"
    [ "$status" -eq 0 ]
    [ "$(jq -c '[.apps[] | {app, flatpak, installed, origin}] | sort_by(.app)' "$(apps_json)")" = \
      '[{"app":"spotify","flatpak":"com.spotify.Client","installed":false,"origin":"macos"},{"app":"vlc","flatpak":"org.videolan.VLC","installed":true,"origin":"macos"}]' ]
    # The catalog's portability and note describe the app.
    [ "$(jq -r '.apps[] | select(.app == "vlc") | .session' "$(apps_json)")" = \
      "$(jq -r '.applications[] | select(.id == "vlc") | .portability' "$CATALOG")" ]
    [ "$(jq -r '.apps[] | select(.app == "vlc") | .note' "$(apps_json)")" = \
      "$(jq -r '.applications[] | select(.id == "vlc") | .note' "$CATALOG" | tr -s '[:space:]' ' ' | sed 's/ $//')" ]
    [[ "$output" == *"macOS: org.videolan.vlc → vlc (org.videolan.VLC)"* ]]
    # One question per Flatpak, to the system installation.
    [ "$(grep -c '^flatpak info --system org.videolan.VLC$' "$CALLS")" -eq 1 ]
}

@test "detect-apps: two bundle IDs of one app give one entry" {
    detect_mac '[{"bundleId":"com.microsoft.teams2"},{"bundleId":"com.microsoft.teams"},{"bundleId":"COM.MICROSOFT.TEAMS"}]'
    echo "$output"
    [ "$status" -eq 0 ]
    [ "$(jq -c '[.apps[] | .app]' "$(apps_json)")" = '["teams"]' ]
}

@test "detect-apps copies no Windows app data for a Mac app" {
    # An OBS folder in the Windows shape must not be copied for the Mac OBS.
    mkdir -p "$HOST/Users/mover/AppData/Roaming/obs-studio"
    detect_mac '[{"bundleId":"com.obsproject.obs-studio"}]'
    echo "$output"
    [ "$status" -eq 0 ]
    # The AppData scan found OBS first; the Mac list does not add it again.
    [ "$(jq -c '[.apps[] | select(.app == "obs")] | length' "$(apps_json)")" = 1 ]
    rm -rf "$HOST/Users/mover/AppData" "$HOMEDIR/.config" "$HOMEDIR/.var"
    detect_mac '[{"bundleId":"com.obsproject.obs-studio"}]'
    [ "$status" -eq 0 ]
    [ "$(jq -c '[.apps[] | {app, origin, copied}]' "$(apps_json)")" = '[{"app":"obs","origin":"macos","copied":false}]' ]
    [ ! -e "$HOMEDIR/.var/app/com.obsproject.Studio" ]
}

@test "detect-apps ignores a list that is not from a Mac, and a broken list" {
    printf '{"source":"windows","apps":[{"bundleId":"org.videolan.vlc"}]}\n' >"$HOST/macos/apps.json"
    run env PATH="$STUBDIR:$PATH" WOOTC_HOST="$HOST" bash "$DETECT" mover mover
    [ "$status" -eq 0 ]
    [ "$(jq -c '.apps' "$(apps_json)")" = '[]' ]
    printf 'not json' >"$HOST/macos/apps.json"
    run env PATH="$STUBDIR:$PATH" WOOTC_HOST="$HOST" bash "$DETECT" mover mover
    [ "$status" -eq 0 ]
    [ "$(jq -c '.apps' "$(apps_json)")" = '[]' ]
}

@test "detect-apps without the app catalog says why Mac apps are missing" {
    mkdir -p "$TMP/bin/lib"
    cp "$DETECT" "$TMP/bin/wootc-detect-apps"
    cp "$REPO_ROOT/payload/migration/lib/wootc_import_safety.py" "$TMP/bin/lib/"
    [ ! -e /usr/lib/wootc/migration/lib/app-catalog.json ] || skip "this host has an installed app catalog"
    DETECT="$TMP/bin/wootc-detect-apps" detect_mac '[{"bundleId":"org.videolan.vlc"}]'
    echo "$output"
    [ "$status" -eq 0 ]
    [[ "$output" == *"the app catalog is not installed"* ]]
    [ "$(jq -c '.apps' "$(apps_json)")" = '[]' ]
}

@test "detect-apps takes the app catalog from WOOTC_APP_CATALOG first" {
    printf '{"version":1,"applications":[{"id":"fixture","flatpak":"org.example.Fixture","portability":"portable","note":"Fixture.","match":{"macosBundleId":["org.videolan.vlc"]}}]}\n' >"$TMP/catalog.json"
    detect_mac '[{"bundleId":"org.videolan.vlc"}]' WOOTC_APP_CATALOG="$TMP/catalog.json"
    echo "$output"
    [ "$status" -eq 0 ]
    [ "$(jq -c '[.apps[] | {app, flatpak, session}]' "$(apps_json)")" = '[{"app":"fixture","flatpak":"org.example.Fixture","session":"portable"}]' ]
}
