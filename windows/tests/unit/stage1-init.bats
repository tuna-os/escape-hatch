#!/usr/bin/env bats
# The boot logic of the small startup stage (ADR 0007, slice (b), part 1).
# The script is sourced, its paths are pointed into a scratch directory, and
# the outside commands are stubs that log their calls. A fake archive is one
# line that starts with the cpio magic; a fake compressed one has the zstd
# magic in front of such lines. Nothing here boots.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    INIT="$REPO_ROOT/payload/deployer/stage1-init.sh"
    T="$BATS_TEST_TMPDIR"
    STUBS="$T/bin"
    export LOG="$T/calls"
    VOL="$T/host"
    mkdir -p "$STUBS" "$VOL/wootc"
    : > "$LOG"
    printf '\n' > "$T/keys"
    echo "MemAvailable:    1000000 kB" > "$T/meminfo"

    printf '070701 overlay\n' > "$VOL/wootc/overlay.cpio"
    # A microcode-style uncompressed cpio, then a compressed archive.
    { printf '070701 ucode\n'; printf '\x28\xb5\x2f\xfd070701 image\n'; } > "$VOL/wootc/initrd.img"

    stub mount '[[ "$*" != *ntfs3* || -z "${MOUNT_FAIL:-}" ]]'
    stub umount '[[ -z "${UMOUNT_FAIL:-}" ]]'
    stub modprobe ':'
    stub udevadm ':'
    stub udevd ':'
    stub sleep ':'
    stub switch_root ':'
    stub blkid '[[ -z "${NO_VOLUME:-}" ]] && echo /dev/fake'
    stub cpio '[[ -z "${CPIO_FAIL:-}" ]] || exit 2; read -r _ name; echo "unpack $name" >> "$LOG"; : > init; chmod +x init'
    stub skipcpio 'tail -n +2 "$1"'
    stub zstd '[[ -z "${ZSTD_FAIL:-}" ]] || exit 1; tail -c +5 "${!#}"'
}

stub() {
    printf '#!/bin/bash\necho "%s $*" >> "$LOG"\n%s\n' "$1" "$2" > "$STUBS/$1"
    chmod +x "$STUBS/$1"
}

entry() { # <path on the volume>: path,size,sha256
    local sum
    sum=$(sha256sum < "$VOL$1")
    echo "$1,$(stat -c %s "$VOL$1"),${sum%% *}"
}

good_cmdline() {
    echo "root=UUID=1 wootc.host_uuid=ABCD1234 wootc.stage.mem=1048576" \
        "wootc.stage.overlay=$(entry /wootc/overlay.cpio)" \
        "wootc.stage.initrd=$(entry /wootc/initrd.img)" > "$T/cmdline"
}

# Replace (or with no value, remove) one argument of the command line.
set_arg() {
    local words word out=()
    read -ra words < "$T/cmdline"
    for word in "${words[@]}"; do
        [[ "$word" == "$1="* ]] || out+=("$word")
    done
    [[ -z "${2:-}" ]] || out+=("$1=$2")
    echo "${out[*]}" > "$T/cmdline"
}

stage() {
    PATH="$STUBS:$PATH" run bash -c '
        source "$1"
        T="$2"
        CMDLINE=$T/cmdline MEMINFO=$T/meminfo CONSOLE=$T/none KEYS=$T/keys
        SYSRQ=$T/sysrq KMSG=/dev/null UDEVD=udevd SKIPCPIO=skipcpio
        HOSTDIR=$T/host COPIES=$T/copies NEWROOT=$T/newroot
        park() { exit 90; }
        main' _ "$INIT" "$T"
}

line_of() { grep -n -m1 -- "$1" "$LOG" | cut -d: -f1; }

# The stage stopped: no new init, a restart was offered and taken.
stopped() {
    [ "$status" -eq 90 ] || { echo "status $status: $output"; return 1; }
    ! grep -q '^switch_root' "$LOG" || return 1
    [ "$(cat "$T/sysrq")" = b ]
}

@test "mounts read-only, unpacks overlay then image, unmounts and switches root" {
    good_cmdline
    stage
    [ "$status" -eq 0 ] || { echo "$output"; return 1; }
    grep -q '^mount -t ntfs3 -o ro,[a-z,]* /dev/fake ' "$LOG"
    run grep -E '^mount .*(force|[ ,]rw)' "$LOG"
    [ "$status" -ne 0 ]
    [ "$(grep '^unpack' "$LOG" | tr '\n' ' ')" = "unpack overlay unpack ucode unpack image " ]
    [ "$(line_of '^umount ')" -lt "$(line_of '^unpack overlay')" ]
    for m in dev proc sys run; do
        [ "$(line_of "^mount --move /$m $T/newroot/$m")" -lt "$(line_of '^switch_root')" ]
    done
    [ "$(tail -n 1 "$LOG")" = "switch_root $T/newroot /init" ]
}

@test "several image initrds are unpacked in the order given" {
    good_cmdline
    printf '070701 extra\n' > "$VOL/wootc/extra.img"
    echo "$(cat "$T/cmdline") wootc.stage.initrd=$(entry /wootc/extra.img)" > "$T/cmdline"
    stage
    [ "$status" -eq 0 ]
    [ "$(grep '^unpack' "$LOG" | tail -n 2 | tr '\n' ' ')" = "unpack image unpack extra " ]
}

@test "a missing or malformed argument stops before the volume is mounted" {
    local arg value
    for arg in wootc.host_uuid wootc.stage.mem wootc.stage.overlay wootc.stage.initrd; do
        good_cmdline
        set_arg "$arg"
        : > "$LOG"
        stage
        stopped
        ! grep -q ntfs3 "$LOG" || return 1
    done
    local sum
    sum=$(printf 'x' | sha256sum)
    sum=${sum%% *}
    for value in "/wootc/initrd.img,5" "wootc/initrd.img,5,$sum" "/wootc/../x,5,$sum" \
        "/wootc/initrd.img,0x5,$sum" "/wootc/initrd.img,5,abc" "/wootc/initrd.img,5,$sum,x"; do
        good_cmdline
        set_arg wootc.stage.initrd "$value"
        : > "$LOG"
        stage
        stopped || { echo "accepted $value"; return 1; }
        ! grep -q ntfs3 "$LOG" || return 1
    done
}

# A PS/2 keyboard does not depend on udev to load its drivers.
@test "the PS/2 keyboard drivers are loaded before the command line is read" {
    good_cmdline
    set_arg wootc.stage.mem
    stage
    stopped
    grep -qx 'modprobe -a -q i8042 atkbd' "$LOG"
}

@test "a keyboard driver that cannot be loaded does not stop" {
    good_cmdline
    stub modprobe 'exit 1'
    stage
    [ "$status" -eq 0 ] || { echo "$output"; return 1; }
    grep -qx 'modprobe -a -q i8042 atkbd' "$LOG"
}

@test "a missing volume stops" {
    good_cmdline
    NO_VOLUME=1 stage
    stopped
    ! grep -q ntfs3 "$LOG" || return 1
}

@test "a volume that does not mount stops, with no second attempt" {
    good_cmdline
    MOUNT_FAIL=1 stage
    stopped
    [ "$(grep -c 'ntfs3 -o' "$LOG")" -eq 1 ]
}

@test "a hibernated volume stops" {
    local magic
    for magic in hibr HIBR; do
        good_cmdline
        echo "$magic-rest" > "$VOL/hiberfil.sys"
        : > "$LOG"
        stage
        stopped
        ! grep -q '^unpack' "$LOG" || return 1
        grep -q '^umount' "$LOG"
    done
}

@test "a hibernation file of a resumed Windows does not stop" {
    good_cmdline
    echo "wake-rest" > "$VOL/hiberfil.sys"
    stage
    [ "$status" -eq 0 ]
}

@test "too little free memory stops before anything is copied" {
    good_cmdline
    echo "MemAvailable:    1023 kB" > "$T/meminfo"
    stage
    stopped
    [ -z "$(ls "$T/copies")" ]
}

@test "a memory figure below the size of the files stops" {
    good_cmdline
    set_arg wootc.stage.mem 10
    stage
    stopped
}

# The serial console's copy of each sample; the kernel log goes to /dev/null.
samples() { grep -o 'memory sample .*' <<< "$output"; }

@test "memory is sampled after the check, after the copies and after each unpack" {
    good_cmdline
    stage
    [ "$status" -eq 0 ] || { echo "$output"; return 1; }
    local rest=": wootc.stage.mem=1048576 bytes, MemAvailable=1000000 kB"
    [ "$(samples)" = "memory sample after check_memory$rest
memory sample after copy_files$rest
memory sample after unpack /wootc/overlay.cpio$rest
memory sample after unpack /wootc/initrd.img$rest" ]
}

@test "a memory reading that fails does not stop the boot" {
    local broken
    for broken in 'rm -f "$T/meminfo"' 'echo "MemAvailable: x kB" > "$T/meminfo"' ': > "$T/meminfo"'; do
        good_cmdline
        echo "MemAvailable:    1000000 kB" > "$T/meminfo"
        # The first check has passed by the time the files are copied.
        T="$T" stub cp "/usr/bin/cp \"\$@\"; T='$T'; $broken"
        stage
        [ "$status" -eq 0 ] || { echo "$broken: $output"; return 1; }
        [[ "$(samples)" == *"after copy_files: wootc.stage.mem=1048576 bytes, MemAvailable=not read"* ]]
    done
}

@test "a missing file stops and is named" {
    good_cmdline
    rm "$VOL/wootc/initrd.img"
    stage
    stopped
    ! grep -q '^unpack' "$LOG" || return 1
    [[ "$output" == */wootc/initrd.img* ]]
}

@test "a wrong size stops and is named" {
    good_cmdline
    echo more >> "$VOL/wootc/initrd.img"
    stage
    stopped
    ! grep -q '^unpack' "$LOG" || return 1
    [[ "$output" == */wootc/initrd.img* ]]
}

@test "a wrong hash stops, and nothing at all is unpacked" {
    good_cmdline
    # Same size, other content, in the last file that is checked.
    sed -i 's/image/imagf/' "$VOL/wootc/initrd.img"
    stage
    stopped
    ! grep -qE '^(unpack|cpio|skipcpio|zstd)' "$LOG" || return 1
    [[ "$output" == */wootc/initrd.img* ]]
}

@test "the copy is hashed, not the file on the volume" {
    good_cmdline
    # A copy that goes wrong while the file on the volume stays good.
    stub cp '/usr/bin/cp "$@"; echo x | dd of="${!#}" conv=notrunc status=none'
    stage
    stopped
    ! grep -q '^unpack' "$LOG" || return 1
}

@test "an unpack error stops" {
    local var
    for var in CPIO_FAIL ZSTD_FAIL; do
        good_cmdline
        : > "$LOG"
        export "$var=1"
        stage
        unset "$var"
        stopped
    done
}

@test "an archive of an unknown format stops" {
    echo "not an archive" > "$VOL/wootc/initrd.img"
    good_cmdline
    stage
    stopped
}

@test "a volume that does not unmount stops before anything is unpacked" {
    good_cmdline
    UMOUNT_FAIL=1 stage
    stopped
    ! grep -q '^unpack' "$LOG" || return 1
}

@test "an unpacked tree without /init stops" {
    good_cmdline
    stub cpio ':'
    stage
    stopped
}

@test "the dracut module installs the script as /init" {
    run bash -c '
        inst_multiple() { :; }
        inst() { :; }
        inst_simple() { /usr/bin/cp "$1" "$initdir$2"; }
        moddir="$2" initdir="$3" dracutbasedir=/usr/lib/dracut
        echo "dracut init" > "$initdir/init"
        source "$1"
        install
        cmp "$moddir/init.sh" "$initdir/init" && [ -x "$initdir/init" ]' _ \
        "$REPO_ROOT/payload/deployer/stage1-module-setup.sh" "$(module_dir)" "$(mktemp -d "$T/initdir.XXXX")"
    [ "$status" -eq 0 ] || { echo "$output"; return 1; }
}

# The module directory as the Containerfile lays it out.
module_dir() {
    mkdir -p "$T/moddir"
    cp "$INIT" "$T/moddir/init.sh"
    echo "$T/moddir"
}
