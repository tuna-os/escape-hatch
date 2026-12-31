#!/usr/bin/env bats
# The first-boot check page (#1133): network, files, the Windows boot entry
# and updates, each ok, problem or unknown, with a recovery step chosen by id.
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
    mkdir -p "$WOOTC_HOST/Users"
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

@test "all good: every check is ok and needs no recovery step" {
    run_check
    for id in network files windows-entry updates; do
        [ "$(result $id)" = "ok -" ]
    done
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
# restarts to come back to Linux must also give the way back.
@test "every recovery that restarts Linux gives the same way back from Windows" {
    run_check
    python3 -c 'import json,sys
recovery = json.loads(sys.argv[1])["recovery"]
ids = ("files-missing", "files-partial", "updates-failed", "updates-unknown",
       "windows-entry-unknown")
shared = set.intersection(*(set(recovery[key]["steps"]) for key in ids))
assert shared, "no common way back"' "$output"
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

@test "a failed update run is a problem; a timer that never ran is unknown" {
    fake systemctl 'case "${!#}" in
uupd.timer) echo ActiveState=active ;;
uupd.service) printf "LoadState=loaded\nActiveState=failed\nResult=exit-code\nExecMainStartTimestamp=x\n" ;;
*.timer) echo ActiveState=inactive ;;
*) echo LoadState=not-found ;;
esac'
    run_check
    [ "$(result updates)" = "problem updates-failed" ]
    fake systemctl 'case "${!#}" in
uupd.timer) echo ActiveState=active ;;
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
    export WOOTC_MOUNTINFO="$T/no-such-file"
    run_check
    [ "$(result network)" = "unknown network-unknown" ]
    [ "$(result files)" = "unknown files-unknown" ]
    [ "$(result windows-entry)" = "unknown windows-entry-unknown" ]
    [ "$(result updates)" = "unknown updates-unknown" ]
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
