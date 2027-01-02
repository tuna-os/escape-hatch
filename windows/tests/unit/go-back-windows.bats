#!/usr/bin/env bats
#
# "Go back" in the installed system (#1164,
# payload/migration/wootc-go-back-windows): one restart into Windows, and no
# restart when that cannot be set. Sentences are not pinned. Fake tools only:
# the round trip on a real computer is unproven.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    TOOL="$REPO_ROOT/payload/migration/wootc-go-back-windows"
    WORK="$(mktemp -d)"
    export CALLS="$WORK/calls" NEXT="$WORK/next"
    : > "$CALLS"
    export ENTRIES="present" DISKS="ntfs" WRITE="ok" ORDER=""
    export ESP="11111111-aaaa-1111-1111-111111111111"
    export GONE="99999999-9999-9999-9999-999999999999"
    export WOOTC_RW_STATE="$WORK/remove-windows.json"
    export EFIBOOTMGR="$WORK/efibootmgr" WOOTC_LSBLK_BIN="$WORK/lsblk"
    export WOOTC_SYSTEMCTL_BIN="$WORK/systemctl"
    cat > "$EFIBOOTMGR" <<'SH'
#!/usr/bin/env bash
if [ "$1" = --bootnext ]; then
    echo "bootnext $2" >> "$CALLS"
    [ "$WRITE" = fail ] && { echo "RAW-TOOL-ERROR" >&2; exit 1; }
    [ "$WRITE" = ignored ] || echo "$2" > "$NEXT"
    [ "$WRITE" = stored-but-failed ] && exit 1
    exit 0
fi
if [ "$1" = --delete-bootnext ]; then
    [ "$WRITE" = stuck ] && exit 1
    [ -e "$NEXT" ] || exit 1
    rm "$NEXT"
    exit 0
fi
[ "$ENTRIES" = unreadable ] && { echo "RAW-TOOL-ERROR" >&2; exit 2; }
# The read-back (no -v) fails after the write.
[ -z "$1" ] && [[ "$WRITE" = unverifiable || "$WRITE" = stuck ]] && exit 1
entry() {  # <number> <active mark> <partition GUID>
    printf 'Boot%s%s Windows Boot Manager\tHD(1,GPT,%s,0x800,0x32000)/File(\\EFI\\Microsoft\\Boot\\bootmgfw.efi)\n' "$@"
}
[ -e "$NEXT" ] && echo "BootNext: $(cat "$NEXT")"
echo "BootCurrent: 0001"
echo "BootOrder: ${ORDER:-0001,0003}"
printf 'Boot0001* TunaOS\tHD(1,GPT,%s,0x800,0x32000)/File(\\EFI\\fedora\\shimx64.efi)\n' "$ESP"
case "$ENTRIES" in
    present) entry 0003 '*' "${ESP^^}" ;;
    inactive) entry 0003 ' ' "$ESP" ;;
    stale) entry 0002 '*' "$GONE" ;;
    stale+live) entry 0002 '*' "$GONE"; entry 0005 '*' "$ESP" ;;
    two-live) entry 0002 '*' "$ESP"; entry 0005 '*' "$ESP" ;;
esac
exit 0
SH
    cat > "$WOOTC_LSBLK_BIN" <<'SH'
#!/usr/bin/env bash
[ "$DISKS" = unreadable ] && exit 1
printf ' \nvfat %s\n%s 22222222-2222-2222-2222-222222222222\n' "$ESP" "$DISKS"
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

@test "a write that fails or does not read back: no restart, nothing left set" {
    for write in fail ignored stored-but-failed unverifiable; do
        rm -f "$NEXT"
        WRITE=$write refuses write-failed found
        [ ! -e "$NEXT" ]
    done
}

@test "a write that can be neither read back nor cleared is reported as maybe set" {
    WRITE=stuck refuses next-unknown found
    [ -e "$NEXT" ]
}

@test "no Windows drive, or disks that cannot be read: nothing is written" {
    DISKS=ext4 refuses drive-missing none
    DISKS=unreadable refuses disks-unreadable unknown
    [ ! -s "$CALLS" ]
}

@test "an entry that is turned off or points to a partition that is gone: nothing is written" {
    ENTRIES=stale refuses entry-broken found
    ENTRIES=inactive refuses entry-broken found
    [ ! -s "$CALLS" ]
}

@test "a stale entry is skipped for the live one" {
    ENTRIES=stale+live ORDER=0002,0005,0001 run python3 "$TOOL" --go
    [ "$status" -eq 0 ]
    grep -qx 'bootnext 0005' "$CALLS"
}

@test "of two live entries, BootOrder decides" {
    ENTRIES=two-live ORDER=0005,0001,0002 run python3 "$TOOL" --go
    [ "$status" -eq 0 ]
    grep -qx 'bootnext 0005' "$CALLS"
}

@test "the disks are not read after the restart was requested" {
    printf '#!/usr/bin/env bash\necho lsblk >> "$CALLS"\nprintf "vfat %%s\\nntfs x\\n" "$ESP"\n' > "$WOOTC_LSBLK_BIN"
    run python3 "$TOOL" --go
    [ "$status" -eq 0 ]
    [ "$(tail -n 1 "$CALLS")" = "systemctl reboot" ]
}

ask() {  # <body of a fake pkexec>; prints the state the window gets
    mkdir -p "$WORK/bin"
    printf '#!/bin/sh\n%s\n' "$1" > "$WORK/bin/pkexec"
    chmod +x "$WORK/bin/pkexec"
    PATH="$WORK/bin:$PATH" python3 -c '
import importlib.machinery, sys, types
loader = importlib.machinery.SourceFileLoader("tool", sys.argv[1])
tool = types.ModuleType("tool")
tool.__file__ = sys.argv[1]
sys.dont_write_bytecode = True
loader.exec_module(tool)
print(tool.ask_root()[0])' "$TOOL"
}

@test "the window asks for the password again only when pkexec says so" {
    [ "$(ask 'exit 126')" = permission ]
    [ "$(ask 'exit 127')" = permission ]
    [ "$(ask 'echo Traceback >&2; exit 1')" = no-answer ]
    [ "$(ask 'exit 0')" = no-answer ]
    [ "$(ask 'kill -TERM $$')" = no-answer ]
    [ "$(ask 'echo "[]"')" = no-answer ]
    [ "$(ask 'echo "{\"state\": \"entry-broken\", \"message\": \"m\"}"; exit 1')" = entry-broken ]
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

@test "the Linux-side controls carry the shared names" {
    local back remove
    back="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["afterMove"]["goBack"])' "$REPO_ROOT/../brand/strings.json")"
    remove="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["afterMove"]["removeOldSystem"])' "$REPO_ROOT/../brand/strings.json")"
    grep -qxF "Name=$back" "$REPO_ROOT/payload/migration/wootc-go-back-windows.desktop"
    grep -qF "_(\"$back\")" "$REPO_ROOT/payload/migration/wootc-go-back-windows"
    grep -qF "_(\"$remove\")" "$REPO_ROOT/payload/migration/wootc-go-native-gui"
    grep -qF "_(\"$remove\")" "$REPO_ROOT/payload/migration/wootc-remove-windows-notice"
}
