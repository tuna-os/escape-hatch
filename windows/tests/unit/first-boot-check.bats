#!/usr/bin/env bats
# The first-boot arrival page (#1133): network, files, apps, sound, the Windows
# boot entry and updates, each ok, problem, unknown or (updates) pending, with a recovery step chosen by id.
# A probe that cannot be read must never report ok.

CHECK="$BATS_TEST_DIRNAME/../../payload/migration/wootc-first-boot-check"

fake() { # fake <name> <script body>
    printf '#!/bin/bash\n%s\n' "$2" > "$T/bin/$1"
    chmod +x "$T/bin/$1"
}

mounted() { # mounted <folder>...  — the mount table of a bridged home
    : > "$T/mountinfo"
    local folder
    for folder in "$@"; do
        mkdir -p "$HOME/$folder"
        printf '90 30 8:3 / %s rw - ntfs3 /dev/sda3 rw\n' "$HOME/$folder" >> "$T/mountinfo"
    done
}

setup() {
    T="$BATS_TEST_TMPDIR"
    export HOME="$T/home" XDG_STATE_HOME="$T/state"
    mkdir -p "$T/bin" "$HOME"
    export WOOTC_NMCLI_BIN="$T/bin/nmcli" EFIBOOTMGR="$T/bin/efibootmgr"
    export WOOTC_SYSTEMCTL_BIN="$T/bin/systemctl" WOOTC_MOUNTINFO="$T/mountinfo"
    export WOOTC_BUSCTL_BIN="$T/bin/busctl" WOOTC_HOST="$T/host"
    export WOOTC_SELECTION="$T/selection.json" WOOTC_RW_OFFER="$T/offer.json"
    export WOOTC_WPCTL_BIN="$T/bin/wpctl" WOOTC_FLATPAK_BIN="$T/bin/flatpak"
    export WOOTC_FLATPAK_RECEIPT="$T/flatpak-install.json"
    mkdir -p "$WOOTC_HOST/Users"
    fake wpctl 'printf "id 50, type PipeWire:Interface:Node\n  * node.name = \"alsa_output.pci\"\n"'
    # Only org.gimp.GIMP is installed.
    fake flatpak 'case "$1" in
list) echo org.gimp.GIMP ;;
*) exit 1 ;;
esac'
    fake busctl 'printf "b true\nb true\n"'
    fake nmcli 'case "$*" in
*connectivity*) echo full ;;
*device*) echo wifi:connected ;;
esac'
    fake efibootmgr 'printf "BootCurrent: 0001\nBootOrder: 0001,0000\n"
printf "Boot0000* Windows Boot Manager\tHD(1)/File(\\\\EFI\\\\Microsoft\\\\Boot\\\\bootmgfw.efi)\n"
printf "Boot0001* wootc\tHD(1)/File(\\\\EFI\\\\fedora\\\\shimx64.efi)\n"'
    fake systemctl 'case "${!#}" in
uupd.timer) echo ActiveState=active ;;
uupd.service) printf "LoadState=loaded\nActiveState=inactive\nResult=success\nExecMainStartTimestamp=Thu 2026-12-31 10:00:00 UTC\n" ;;
*.timer) echo ActiveState=inactive ;;
*) printf "LoadState=not-found\nActiveState=inactive\nResult=success\nExecMainStartTimestamp=\n" ;;
esac'
    mounted Documents Pictures Downloads Music Videos Desktop
    : > "$HOME/Documents/letter.odt"
}

# result <check id> — "status recovery-id"
result() {
    python3 -c 'import json,sys
check = next(c for c in json.loads(sys.argv[1])["checks"] if c["id"] == sys.argv[2])
print(check["status"], check["recovery"] or "-")' "$output" "$1"
}

run_check() {
    run python3 "$CHECK" --json
    [ "$status" -eq 0 ]
}

# As flatpak-install.sh writes it: each requested id is installed or failed.
receipt() { # receipt <requested JSON list> [failed id JSON list]
    jq -nc --argjson requested "$1" --argjson failed "${2:-[]}" '{schemaVersion: 1,
        requested: $requested, installed: ($requested - $failed),
        failed: [$failed[] | {id: ., error: "x"}]}' > "$WOOTC_FLATPAK_RECEIPT"
}

# ids <python expression over report> — sorted ids, space separated
ids() {
    python3 -c 'import json,sys
report = json.loads(sys.argv[1])
print(" ".join(sorted(eval(sys.argv[2]))))' "$output" "$1"
}

# A report without "arrival" must not read as "nothing was claimed".
arrival() { ids '[c["id"] for c in report["arrival"]]' || echo "no arrival"; }

@test "all good: every check is ok and needs no recovery step" {
    receipt '["org.gimp.GIMP"]'
    run_check
    for id in network files apps sound windows-entry updates; do
        [ "$(result $id)" = "ok -" ]
    done
    [ "$(arrival)" = "apps files windows" ]
}

@test "a missing app is named from the staged app catalog, and by its Flatpak ID without one" {
    # Where the deployer puts them: bin/ beside lib/wootc/app-catalog.json.
    mkdir -p "$T/inst/bin" "$T/inst/lib/wootc"
    cp "$CHECK" "$T/inst/bin/wootc-first-boot-check"
    printf '{"version":1,"applications":[{"id":"teams","name":"Teams for Linux","flatpak":"com.github.IsmaelMartinez.teams_for_linux"},{"id":"chrome","name":"Google Chrome","flatpak":"com.google.Chrome"},{"id":"edge","name":"Microsoft Edge Name","flatpak":"com.google.Chrome"}]}\n' >"$T/inst/lib/wootc/app-catalog.json"
    receipt '["org.gimp.GIMP","com.github.IsmaelMartinez.teams_for_linux","com.google.Chrome"]'
    run python3 "$T/inst/bin/wootc-first-boot-check" --json
    [ "$status" -eq 0 ]
    [ "$(result apps)" = "problem apps-missing" ]
    [[ "$(detail apps)" == *"Teams for Linux"* ]]
    # Two entries for one Flatpak: the first names it.
    [[ "$(detail apps)" == *"Google Chrome"* ]]
    [[ "$(detail apps)" != *"Edge Name"* ]]
    [[ "$(detail apps)" != *"com.github"* ]]
    rm "$T/inst/lib/wootc/app-catalog.json"
    run python3 "$T/inst/bin/wootc-first-boot-check" --json
    [ "$status" -eq 0 ]
    [[ "$(detail apps)" == *"com.github.IsmaelMartinez.teams_for_linux"* ]]
}

@test "only the dummy sound output is a problem; a failed probe is unknown" {
    fake wpctl 'printf "  * node.name = \"auto_null\"\n"'
    run_check
    [ "$(result sound)" = "problem sound-none" ]
    [ -n "$(ids 'report["recovery"]["sound-none"]["steps"]')" ]
    for body in 'exit 1' 'echo nothing'; do
        fake wpctl "$body"
        run_check
        [ "$(result sound)" = "unknown sound-unknown" ]
        [ -n "$(ids 'report["recovery"]["sound-unknown"]["steps"]')" ]
    done
}

@test "a requested app that is not installed is a problem and is not claimed" {
    receipt '["org.gimp.GIMP","org.audacityteam.Audacity"]'
    run_check
    [ "$(result apps)" = "problem apps-missing" ]
    [[ "$(detail apps)" == *Audacity* ]]
    [[ "$(detail apps)" != *GIMP* ]]
    [ "$(arrival)" = "files windows" ]
}

# A "flatpak info" that fails or times out says nothing about the app, so the
# list of installed apps decides.
@test "an app is installed or missing by the list of installed apps" {
    receipt '["org.gimp.GIMP"]'
    run_check
    [ "$(result apps)" = "ok -" ]
    fake flatpak 'case "$1" in list) echo org.gimp.GIMP.Devel ;; esac'
    run_check
    [ "$(result apps)" = "problem apps-missing" ]
}

# flatpak-install.sh records an app without SELinux labels as failed: flatpak
# finds it, but it cannot run.
@test "an app that the installer recorded as failed is not ok and is not claimed" {
    receipt '["org.gimp.GIMP"]' '["org.gimp.GIMP"]'
    run_check
    [ "$(result apps)" = "unknown apps-unknown" ]
    [[ "$(detail apps)" == *GIMP* ]]
    [ "$(arrival)" = "files windows" ]
}

@test "a missing app is a problem that also names a present app recorded as failed" {
    receipt '["org.gimp.GIMP","org.audacityteam.Audacity"]' \
        '["org.gimp.GIMP","org.audacityteam.Audacity"]'
    run_check
    [ "$(result apps)" = "problem apps-missing" ]
    [[ "$(detail apps)" == *Audacity* ]]
    [[ "$(detail apps)" == *GIMP* ]]
    [ "$(arrival)" = "files windows" ]
}

@test "an unreadable app receipt or no usable flatpak is unknown" {
    local asked='{"requested":["org.gimp.GIMP"]'
    for body in 'not json' '[]' '{"requested":"org.gimp.GIMP","failed":[]}' \
        '{"requested":[1],"failed":[]}' "$asked}" "$asked,\"failed\":\"x\"}" \
        "$asked,\"failed\":{}}" "$asked,\"failed\":[1]}" "$asked,\"failed\":[{}]}" \
        "$asked,\"failed\":[{\"id\":[]}]}"; do
        printf '%s' "$body" > "$WOOTC_FLATPAK_RECEIPT"
        run_check
        [ "$(result apps)" = "unknown apps-unknown" ]
    done
    receipt '["org.gimp.GIMP"]'
    fake flatpak 'exit 1'
    run_check
    [ "$(result apps)" = "unknown apps-unknown" ]
    [ "$(arrival)" = "files windows" ]
}

@test "no receipt or an empty request means no apps check and no apps claim" {
    for make in true "receipt []"; do
        $make
        run_check
        [ "$(ids '[c["id"] for c in report["checks"]]')" = \
            "files network sound updates windows-entry" ]
        [ "$(arrival)" = "files windows" ]
    done
}

@test "the arrival claims only what a check found" {
    mounted
    no_windows_entry
    run_check
    [ "$(arrival)" = "" ]
    choose '{"on": false}'
    run_check
    [ "$(result files)" = "ok -" ]
    [ "$(arrival)" = "" ]
}

@test "an updater that has not run yet since boot is pending" {
    fake systemctl 'case "${!#}" in
uupd.timer) echo ActiveState=active ;;
uupd.service) printf "LoadState=loaded\nActiveState=inactive\nResult=success\nExecMainStartTimestamp=\n" ;;
*.timer) echo ActiveState=inactive ;;
*) echo LoadState=not-found ;;
esac'
    run_check
    [ "$(result updates)" = "pending -" ]
}

@test "an update run that is going on now is pending" {
    fake systemctl 'case "${!#}" in
uupd.timer) echo ActiveState=active ;;
uupd.service) printf "LoadState=loaded\nActiveState=activating\nResult=success\nExecMainStartTimestamp=x\n" ;;
*.timer) echo ActiveState=inactive ;;
*) echo LoadState=not-found ;;
esac'
    run_check
    [ "$(result updates)" = "pending -" ]
    # Waiting to be restarted after a failure is not a run that is going on.
    fake systemctl 'case "${!#}" in
uupd.timer) echo ActiveState=active ;;
uupd.service) printf "LoadState=loaded\nActiveState=activating\nResult=exit-code\nExecMainStartTimestamp=x\n" ;;
*.timer) echo ActiveState=inactive ;;
*) echo LoadState=not-found ;;
esac'
    run_check
    [ "$(result updates)" = "unknown updates-unknown" ]
}

@test "every recovery id that a result names has steps, and going back is always there" {
    fake nmcli 'echo none'
    run_check
    python3 -c 'import json,sys
report = json.loads(sys.argv[1])
wanted = report["always"] + [c["recovery"] for c in report["checks"] if c["recovery"]]
assert {"go-back", "linux-does-not-start", "network-offline"} <= set(wanted), wanted
for key in wanted:
    assert report["recovery"][key]["steps"], key' "$output"
}

@test "no Wi-Fi selects the offline network step" {
    fake nmcli 'case "$*" in *connectivity*) echo none ;; *device*) echo wifi:disconnected ;; esac'
    run_check
    [ "$(result network)" = "problem network-offline" ]
}

@test "online by cable with Wi-Fi not connected does not claim that Wi-Fi works" {
    fake nmcli 'case "$*" in *connectivity*) echo full ;; *device*) printf "ethernet:connected\nwifi:disconnected\n" ;; esac'
    run_check
    [ "$(result network)" = "unknown network-wifi-untested" ]
}

@test "full from a disabled or unconfigured connectivity check is only a guess" {
    for answer in 'b true\nb false\n' 'b false\nb true\n'; do
        fake busctl "printf '$answer'"
        run_check
        [ "$(result network)" = "unknown network-unknown" ]
    done
    fake busctl 'exit 1'
    run_check
    [ "$(result network)" = "unknown network-unknown" ]
}

@test "a problem from a cached state does not outlive a fresh probe" {
    fake nmcli 'case "$*" in
"networking connectivity check") echo full ;;
*connectivity*) echo portal ;;
*device*) echo wifi:connected ;;
esac'
    run_check
    [ "$(result network)" = "ok -" ]
}

@test "no Wi-Fi adapter is not reported as working Wi-Fi" {
    fake nmcli 'case "$*" in *connectivity*) echo full ;; *device*) echo ethernet:connected ;; esac'
    run_check
    [ "$(result network)" = "unknown network-no-wifi" ]
}

@test "Wi-Fi with only a local connection is not tested by the cable" {
    fake nmcli 'case "$*" in *connectivity*) echo full ;; *device*) printf "ethernet:connected\nwifi:connected (local only)\n" ;; esac'
    run_check
    [ "$(result network)" = "unknown network-wifi-untested" ]
}

# A plain restart starts Windows on a default install, so every step that
# restarts to come back to Linux must also give the way back, and give it first.
# "go-back" and "linux-does-not-start" start in Windows on purpose.
@test "every recovery that restarts Linux gives the way back before the restart" {
    run_check
    python3 -c 'import json,re,sys
recovery = json.loads(sys.argv[1])["recovery"]
ids = ("files-missing", "files-partial", "updates-failed", "updates-unknown",
       "windows-entry-missing", "windows-entry-unknown", "sound-none", "sound-unknown")
shared = set.intersection(*(set(recovery[key]["steps"]) for key in ids))
assert len(shared) == 1, "no single common way back"
way_back = shared.pop()
restarts = {key: [n for n, step in enumerate(entry["steps"])
                  if step != way_back and re.search(r"\brestart\b", step, re.I)]
            for key, entry in recovery.items() if key not in ("go-back", "linux-does-not-start")}
assert set(ids) == {key for key, found in restarts.items() if found}, restarts
for key in ids:
    assert recovery[key]["steps"].index(way_back) < restarts[key][0], key' "$output"
}

# With BitLocker, the drive behind "Windows drive" holds no profiles.
@test "file steps name the Users folder only when the Windows drive has one" {
    named() {
        python3 -c 'import json,sys
recovery = json.loads(sys.argv[1])["recovery"]
print(sum(any("Users" in step for step in recovery[key]["steps"])
          for key in ("files-missing", "files-partial", "files-unknown")))' "$output"
    }
    run_check
    [ "$(named)" = 3 ]
    rmdir "$WOOTC_HOST/Users"
    run_check
    [ "$(named)" = 0 ]
}

@test "a missing Windows boot entry selects its recovery step" {
    fake efibootmgr 'printf "BootOrder: 0001\nBoot0001* wootc\tHD(1)/File(\\\\EFI\\\\fedora\\\\shimx64.efi)\n"'
    run_check
    [ "$(result windows-entry)" = "problem windows-entry-missing" ]
}

@test "no bridged folder is a problem, some bridged folders are not ok" {
    mounted
    run_check
    [ "$(result files)" = "problem files-missing" ]
    mounted Documents
    run_check
    [ "$(result files)" = "unknown files-partial" ]
}

@test "bridged folders with nothing in them are not ok" {
    rm "$HOME/Documents/letter.odt"
    run_check
    [ "$(result files)" = "unknown files-unknown" ]
}

@test "a failed update run is a problem; a stopped update timer is unknown" {
    fake systemctl 'case "${!#}" in
uupd.timer) echo ActiveState=active ;;
uupd.service) printf "LoadState=loaded\nActiveState=failed\nResult=exit-code\nExecMainStartTimestamp=x\n" ;;
*.timer) echo ActiveState=inactive ;;
*) echo LoadState=not-found ;;
esac'
    run_check
    [ "$(result updates)" = "problem updates-failed" ]
    fake systemctl 'case "${!#}" in
uupd.service) printf "LoadState=loaded\nActiveState=inactive\nResult=success\nExecMainStartTimestamp=\n" ;;
*.timer) echo ActiveState=inactive ;;
*) echo LoadState=not-found ;;
esac'
    run_check
    [ "$(result updates)" = "unknown updates-unknown" ]
}

@test "an unreadable probe gives unknown, never ok" {
    fake nmcli 'exit 1'
    fake efibootmgr 'exit 1'
    fake systemctl 'exit 1'
    fake wpctl 'exit 1'
    export WOOTC_MOUNTINFO="$T/no-such-file"
    run_check
    [ "$(result network)" = "unknown network-unknown" ]
    [ "$(result files)" = "unknown files-unknown" ]
    [ "$(result windows-entry)" = "unknown windows-entry-unknown" ]
    [ "$(result updates)" = "unknown updates-unknown" ]
    [ "$(result sound)" = "unknown sound-unknown" ]
    [ "$(arrival)" = "" ]
}

@test "the result is saved on this computer" {
    run_check
    python3 -c 'import json,sys
saved = json.load(open(sys.argv[1]))
assert {c["id"]: c["status"] for c in saved["checks"]}["network"] == "ok"' \
        "$XDG_STATE_HOME/wootc/first-boot-check.json"
}

@test "the first login opens the check, and the deployer and initramfs ship it" {
    cd "$BATS_TEST_DIRNAME/../.."
    fake wootc-first-boot-check ": > '$T/offered'"
    fake wootc-manifest-gui 'sleep 1'
    WOOTC_HELPER_DIR="$T/bin" PATH="$T/bin:$PATH" run bash payload/migration/wootc-welcome
    [ "$status" -eq 0 ]
    [ -e "$T/offered" ]
    for name in wootc-first-boot-check wootc-first-boot-check.desktop; do
        grep -q "mig_opt [0-9]* $name " payload/deployer/deploy.sh
        grep -q "^ *inst /usr/lib/wootc/migration/$name\$" payload/deployer/module-setup.sh
    done
}

# The steps must use the buttons of the Windows app, by the app's own labels.
go_back_name() {
    python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["afterMove"]["goBack"])' \
        "$BATS_TEST_DIRNAME/../../../brand/strings.json"
}

label() { # label <constant> in Maintenance.cs
    sed -n "s/.*const string $1 = \"\([^\"]*\)\";.*/\1/p" \
        "$BATS_TEST_DIRNAME/../../shell/Wootc.Shell.Core/Maintenance.cs"
}

# named <text> <label>... — the text names each button
names() {
    local text="$1" name
    shift
    for name in "$@"; do
        [ -n "$name" ]
        [[ "$text" == *"$name"* ]] || { echo "missing '$name' in: $text"; return 1; }
    done
}

steps() { # steps <recovery id>
    python3 -c 'import json,sys
print(" ".join(json.loads(sys.argv[1])["recovery"][sys.argv[2]]["steps"]))' "$output" "$1"
}

guide() { # guide <bullet title> — one bullet of the printable part of the user guide
    awk -v start="- **$1" 'index($0, start) == 1 {on=1; print; next}
        on && /^(- |#)/ {exit} on' "$BATS_TEST_DIRNAME/../../docs/user-guide.md"
}

# The Manage screen shows "Restart into" only after the details were read.
@test "every way back to Linux reads the installation details before Restart into" {
    run_check
    for id in files-missing files-partial windows-entry-missing windows-entry-unknown \
              updates-failed updates-unknown sound-none sound-unknown; do
        names "$(steps $id)" "$(label ReadDetails)" "Restart into" "$(label Continue)"
    done
    names "$(guide 'Come back to Linux')" "$(label ReadDetails)" "Restart into" "$(label Continue)"
}

# A finished install that does not start opens the Manage screen, which has no
# "Keep Windows only" button.
@test "the steps for a Linux that does not start use the Manage screen's buttons" {
    run_check
    for text in "$(steps linux-does-not-start)" "$(guide 'Linux does not start')"; do
        names "$text" "$(label Continue)" "$(label ReadDetails)" "$(go_back_name)" \
            "$(label DeleteData)" "$(label KeepWindows)"
    done
}

choose() { # choose <files selection JSON>
    printf '{"selection": {"alice": {"files": %s}}}' "$1" > "$WOOTC_SELECTION"
}

@test "Files turned off is the user's choice and not a problem" {
    choose '{"on": false}'
    mounted
    run_check
    [ "$(result files)" = "ok -" ]
}

@test "a folder that was turned off is not expected to be connected" {
    choose '{"on": true, "items": {"Music": false}}'
    mounted Documents Pictures Downloads Videos Desktop
    run_check
    [ "$(result files)" = "ok -" ]
    mounted Documents
    run_check
    [ "$(result files)" = "unknown files-partial" ]
    mounted
    run_check
    [ "$(result files)" = "problem files-missing" ]
}

@test "a turned-off folder with files does not stand in for empty connected ones" {
    choose '{"on": true, "items": {"Music": false}}'
    mounted Documents Pictures Downloads Videos Desktop
    rm "$HOME/Documents/letter.odt"
    mkdir -p "$HOME/Music"
    : > "$HOME/Music/song.ogg"
    run_check
    [ "$(result files)" = "unknown files-unknown" ]
}

# With BitLocker, Documents is copied once instead of connected.
@test "a finished Documents copy counts as a folder that is there" {
    mounted Pictures Downloads Music Videos Desktop
    mkdir -p "$HOME/Documents" "$HOME/.local/state/wootc"
    printf 'version=2\nstate=complete\n' > "$HOME/.local/state/wootc/bitlocker-documents-import-v2-abc"
    run_check
    [ "$(result files)" = "ok -" ]
}

no_windows_entry() {
    fake efibootmgr 'printf "BootOrder: 0001\nBoot0001* wootc\tHD(1)/File(\\\\EFI\\\\fedora\\\\shimx64.efi)\n"'
}

copied() { # copied <folder>...  — the record wootc-convert-dir leaves for a copy
    local folder
    mkdir -p "$HOME/.config/wootc"
    for folder in "$@"; do : > "$HOME/.config/wootc/converted-$folder"; done
}

all_copied() { copied Documents Pictures Downloads Music Videos Desktop; }

detail() { # detail <check id>
    python3 -c 'import json,sys
print(next(c for c in json.loads(sys.argv[1])["checks"] if c["id"] == sys.argv[2])["detail"])' \
        "$output" "$1"
}

removal() { # removal <stage of "Remove Windows">
    printf '{"offered": false, "stage": "%s", "bridged": []}' "$1" > "$WOOTC_RW_OFFER"
}

@test "after Remove Windows nothing reports Windows as missing or starts it" {
    no_windows_entry
    mounted
    all_copied
    for stage in windows-deleted "done"; do
        removal $stage
        run_check
        [ "$(result files)" = "ok -" ]
        python3 -c 'import json,sys
report = json.loads(sys.argv[1])
assert "windows-entry" not in [c["id"] for c in report["checks"]]
assert not {"go-back", "windows-entry-missing", "windows-entry-unknown"} & set(report["recovery"])
assert "go-back" not in report["always"]
assert "windows" not in [c["id"] for c in report["arrival"]]
for key, entry in report["recovery"].items():
    for step in entry["steps"]:
        for gone in ("Windows Boot Manager", "Restart into", "start Windows", "In Windows"):
            assert gone not in step, (key, step)' "$output"
    done
}

@test "after Remove Windows, empty folders are not ok and need no Windows step" {
    mounted
    rm "$HOME/Documents/letter.odt"
    all_copied
    removal "done"
    run_check
    [ "$(result files)" = "unknown files-unknown" ]
}

# Between the copy and the deletion, the folders are on Linux but Windows starts.
@test "a removal that copied the files still checks the Windows boot entry" {
    no_windows_entry
    mounted
    all_copied
    removal converted
    run_check
    [ "$(result files)" = "ok -" ]
    [ "$(result windows-entry)" = "problem windows-entry-missing" ]
}

# The removal copies only the folders that are connected then. A file in the
# home does not show that anything came from Windows.
@test "after the removal, Files turned off is not reported as a copy" {
    mounted
    all_copied
    removal "done"
    run_check
    local after_copy
    after_copy="$(detail files)"
    rm -r "$HOME/.config/wootc"
    choose '{"on": false}'
    for stage in converted "done"; do
        removal $stage
        run_check
        [ "$(result files)" = "ok -" ]
        [ "$(detail files)" != "$after_copy" ]
    done
}

@test "after the removal, a folder without a record of a copy is unknown and named" {
    mounted
    copied Documents Pictures Downloads Videos Desktop
    for stage in converted "done"; do
        removal $stage
        run_check
        [ "$(result files)" = "unknown files-unknown" ]
        [[ "$(detail files)" == *Music* ]]
        [[ "$(detail files)" != *Pictures* ]]
    done
    rm -r "$HOME/.config/wootc"
    run_check
    [ "$(result files)" = "unknown files-unknown" ]
}

@test "after the removal, only the copied folders are claimed and looked into" {
    choose '{"on": true, "items": {"Music": false}}'
    mounted
    copied Documents Pictures Downloads Videos Desktop
    removal "done"
    run_check
    [ "$(result files)" = "ok -" ]
    [[ "$(detail files)" == *Documents* ]]
    [[ "$(detail files)" != *Music* ]]
    rm "$HOME/Documents/letter.odt"
    mkdir -p "$HOME/Music"
    : > "$HOME/Music/song.ogg"
    run_check
    [ "$(result files)" = "unknown files-unknown" ]
}

@test "after the removal, a finished Documents copy is a record of a copy" {
    mounted
    copied Pictures Downloads Music Videos Desktop
    mkdir -p "$HOME/.local/state/wootc"
    printf 'version=2\nstate=complete\n' > "$HOME/.local/state/wootc/bitlocker-documents-import-v2-abc"
    removal "done"
    run_check
    [ "$(result files)" = "ok -" ]
}

# The app menu entry is the way back that does not depend on the boot default.
@test "going back names the app entry, and after Remove Windows nothing does" {
    local entry
    entry="$(sed -n 's/^Name=//p' \
        "$BATS_TEST_DIRNAME/../../payload/migration/wootc-go-back-windows.desktop")"
    [ -n "$entry" ]
    run_check
    names "$(steps go-back)" "$entry" "Windows Boot Manager"
    names "$(steps windows-entry-unknown)" "$entry" "Windows Boot Manager"
    removal "done"
    run_check
    python3 -c 'import json,sys
for key, item in json.loads(sys.argv[1])["recovery"].items():
    assert not any(sys.argv[2] in step for step in item["steps"]), key' "$output" "$entry"
}

@test "the opt-in count of the first-boot outcome behaves" {
    run python3 -m unittest discover -s "$BATS_TEST_DIRNAME" -p test_first_boot_check_count.py
    [ "$status" -eq 0 ]
}
