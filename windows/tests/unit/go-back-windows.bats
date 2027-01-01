#!/usr/bin/env bats
#
# "Go Back to Windows" in the installed system (#1164,
# payload/migration/wootc-go-back-windows): one restart into Windows, and no
# restart when that cannot be set. Sentences are not pinned. Fake tools only:
# the round trip on a real computer is unproven.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    TOOL="$REPO_ROOT/payload/migration/wootc-go-back-windows"
    WORK="$(mktemp -d)"
    export CALLS="$WORK/calls" NEXT="$WORK/next"
    : > "$CALLS"
    export ENTRIES="present" DISKS="ntfs" WRITE="ok"
    export WOOTC_RW_STATE="$WORK/remove-windows.json"
    export EFIBOOTMGR="$WORK/efibootmgr" WOOTC_LSBLK_BIN="$WORK/lsblk"
    export WOOTC_SYSTEMCTL_BIN="$WORK/systemctl"
    cat > "$EFIBOOTMGR" <<'SH'
#!/usr/bin/env bash
if [ "$1" = --bootnext ]; then
    echo "bootnext $2" >> "$CALLS"
    [ "$WRITE" = fail ] && { echo "RAW-TOOL-ERROR" >&2; exit 1; }
    [ "$WRITE" = ignored ] || echo "$2" > "$NEXT"
    exit 0
fi
[ "$ENTRIES" = unreadable ] && { echo "RAW-TOOL-ERROR" >&2; exit 2; }
[ -e "$NEXT" ] && echo "BootNext: $(cat "$NEXT")"
echo "BootCurrent: 0001"
printf 'Boot0001* TunaOS\tHD(1)/File(\\EFI\\fedora\\shimx64.efi)\n'
[ "$ENTRIES" = present ] &&
    printf 'Boot0003* Windows Boot Manager\tHD(1)/File(\\EFI\\Microsoft\\Boot\\bootmgfw.efi)\n'
exit 0
SH
    cat > "$WOOTC_LSBLK_BIN" <<'SH'
#!/usr/bin/env bash
[ "$DISKS" = unreadable ] && exit 1
printf 'vfat\n%s\n' "$DISKS"
SH
    printf '#!/usr/bin/env bash\necho "systemctl $*" >> "$CALLS"\n' > "$WORK/systemctl"
    chmod +x "$EFIBOOTMGR" "$WOOTC_LSBLK_BIN" "$WORK/systemctl"
}

teardown() {
    rm -rf "$WORK"
}

field() {
    python3 -c 'import json,sys; print(json.loads(sys.argv[1])[sys.argv[2]])' "$output" "$1"
}

refuses() {  # <state> <drive>
    run python3 "$TOOL" --go
    [ "$status" -ne 0 ]
    [ "$(field state)" = "$1" ]
    [ "$(field drive)" = "$2" ]
    [ -n "$(field message)" ]
    [[ "$output" != *RAW-TOOL-ERROR* ]]
    ! grep -q reboot "$CALLS"
}

@test "sets a one-time start of Windows and restarts" {
    run python3 "$TOOL" --go
    [ "$status" -eq 0 ]
    [ "$(field state)" = restarting ]
    [ "$(cat "$CALLS")" = "$(printf 'bootnext 0003\nsystemctl reboot')" ]
}

@test "a missing entry: no restart, and says whether a Windows drive is found" {
    ENTRIES=missing refuses entry-missing found
    ENTRIES=missing DISKS=BitLocker refuses entry-missing found
    ENTRIES=missing DISKS=ext4 refuses entry-missing none
    ENTRIES=missing DISKS=unreadable refuses entry-missing unknown
}

@test "an unreadable startup list: no restart" {
    ENTRIES=unreadable refuses list-unreadable found
}

@test "a write that fails or does not read back: no restart" {
    WRITE=fail refuses write-failed found
    WRITE=ignored refuses write-failed found
}

@test "after Remove Windows deleted Windows, nothing is written" {
    echo '{"stage": "var-moved"}' > "$WOOTC_RW_STATE"
    refuses removed none
    [ ! -s "$CALLS" ]
}

@test "the deployer carries and installs the command, its entry and its permission" {
    for file in wootc-go-back-windows wootc-go-back-windows.desktop; do
        grep -qF "inst /usr/lib/wootc/migration/$file" "$REPO_ROOT/payload/deployer/module-setup.sh"
        grep -qE "mig_opt [0-9]+ $file " "$REPO_ROOT/payload/deployer/deploy.sh"
    done
    grep -qF '/var/usrlocal/bin/wootc-go-back-windows' "$REPO_ROOT/payload/migration/org.tunaos.wootc.policy"
}
