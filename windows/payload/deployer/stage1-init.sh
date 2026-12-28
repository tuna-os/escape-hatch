#!/bin/bash
# wootc-stage1-init
# /init of the small startup initramfs (ADR 0007,
# docs/adr/0007-small-esp-first-stage.md). Only test runs write a boot entry
# that uses it. Run 51799757566 proves a boot that succeeds; the stops for a
# bad or missing file are UNPROVEN.
#
# It reads large boot files from the Windows volume (mounted read-only), checks
# a copy of each in memory, unpacks the copies into a new tmpfs and switches
# root into it. The kernel command line says which files (ADR 0007, section 5):
#
#   wootc.host_uuid=<UUID of the NTFS volume>
#   wootc.stage.mem=<bytes of free memory that this entry needs>
#   wootc.stage.overlay=<path>,<size in bytes>,<sha256>
#   wootc.stage.initrd=<path>,<size in bytes>,<sha256>   (repeats, in order)
#
# Every failure ends in fail(). The script never mounts read-write or with
# force, never uses an unchecked file, and never exits: the end of PID 1 is a
# kernel panic. It is only run as a whole; sourcing it defines the functions,
# for the unit tests.

CMDLINE=/proc/cmdline
MEMINFO=/proc/meminfo
CONSOLE=/dev/console
KEYS=/dev/console
SYSRQ=/proc/sysrq-trigger
KMSG=/dev/kmsg
UDEVD=/usr/lib/systemd/systemd-udevd
SKIPCPIO=/usr/lib/dracut/skipcpio
HOSTDIR=/wootc/host
COPIES=/wootc/copies
NEWROOT=/newroot

MOUNTED=""

say() {
    echo "wootc: $*"
    echo "<3>wootc: $*" > "$KMSG" 2>/dev/null || true
}

park() {
    while :; do sleep 3600; done
}

fail() {
    trap - EXIT
    [[ -z "$MOUNTED" ]] || umount "$HOSTDIR" 2>/dev/null
    say "STOPPED: $*"
    say "Linux did not start. Windows was not changed."
    say "Press Enter to restart. If the keyboard does not answer, hold the power button."
    # No input at all must not become a restart loop.
    if read -r _ < "$KEYS"; then
        echo b > "$SYSRQ"
    fi
    park
}

# check_entry <path,size,sha256>
check_entry() {
    local re='^/[A-Za-z0-9._+/-]+,[1-9][0-9]{0,11},[0-9a-f]{64}$'
    [[ "$1" =~ $re && "/${1%%,*}/" != */../* ]] ||
        fail "bad file argument on the kernel command line: $1"
}

# read_cmdline: HOST_UUID, MEM and FILES (the overlay, then each initrd).
read_cmdline() {
    local words word overlay="" initrds=()
    HOST_UUID="" MEM=""
    read -r -d '' -a words < "$CMDLINE"
    for word in "${words[@]}"; do
        case "$word" in
            wootc.host_uuid=*) HOST_UUID="${word#*=}" ;;
            wootc.stage.mem=*) MEM="${word#*=}" ;;
            wootc.stage.overlay=*) overlay="${word#*=}" ;;
            wootc.stage.initrd=*) initrds+=("${word#*=}") ;;
        esac
    done
    [[ "$HOST_UUID" =~ ^[A-Fa-f0-9-]+$ ]] || fail "wootc.host_uuid= is missing or bad"
    [[ "$MEM" =~ ^[1-9][0-9]{0,11}$ ]] || fail "wootc.stage.mem= is missing or bad"
    [[ -n "$overlay" ]] || fail "wootc.stage.overlay= is missing"
    ((${#initrds[@]})) || fail "wootc.stage.initrd= is missing"
    FILES=("$overlay" "${initrds[@]}")
    local file total=0 size
    for file in "${FILES[@]}"; do
        check_entry "$file"
        size="${file#*,}"
        total=$((total + ${size%,*}))
    done
    ((MEM >= total)) || fail "wootc.stage.mem=$MEM is less than the $total bytes of the files"
}

mount_pseudo() {
    mkdir -p /proc /sys /dev /run &&
        mount -t proc -o nosuid,noexec,nodev proc /proc &&
        mount -t sysfs -o nosuid,noexec,nodev sysfs /sys &&
        mount -t devtmpfs -o mode=755,nosuid,noexec devtmpfs /dev &&
        mount -t tmpfs -o mode=755,nosuid,nodev tmpfs /run
}

# The PS/2 and laptop keyboard, for the restart offer of fail(). Loaded by
# name and early: udev has not started yet. USB and virtual keyboards come with
# the udev triggers of find_volume.
load_keyboard() {
    modprobe -a -q i8042 atkbd || true
}

# Load the storage drivers for this PC and wait for the Windows volume.
find_volume() {
    local tries
    "$UDEVD" --daemon || fail "udev did not start"
    udevadm trigger --type=subsystems --action=add
    udevadm trigger --type=devices --action=add
    for ((tries = 0; tries < 60; tries++)); do
        udevadm settle --timeout=3
        DEVICE=$(blkid -U "$HOST_UUID" || blkid -U "${HOST_UUID^^}" || blkid -U "${HOST_UUID,,}")
        [[ -z "$DEVICE" ]] || return 0
        sleep 1
    done
    fail "the Windows volume $HOST_UUID was not found"
}

mount_volume() {
    mkdir -p "$HOSTDIR"
    modprobe ntfs3 2>/dev/null
    mount -t ntfs3 -o ro,nosuid,nodev,noexec "$DEVICE" "$HOSTDIR" ||
        fail "the Windows volume $HOST_UUID could not be mounted read-only"
    MOUNTED=1
    # A hibernated Windows keeps "hibr" at the start of this file; a resumed
    # one changes it. A file that cannot be read counts as hibernated.
    if [[ -e "$HOSTDIR/hiberfil.sys" ]]; then
        local magic
        magic=$(od -An -v -tx1 -N4 "$HOSTDIR/hiberfil.sys") ||
            fail "hiberfil.sys cannot be read; start Windows and shut it down fully"
        case "${magic//[[:space:]]/}" in
            68696272 | 48494252)
                fail "Windows is hibernated; start Windows and shut it down fully"
                ;;
        esac
    fi
}

check_memory() {
    local key value rest free=0
    while read -r key value rest; do
        [[ "$key" != MemAvailable: ]] || free="$value"
    done < "$MEMINFO"
    ((free * 1024 >= MEM)) ||
        fail "too little memory: $MEM bytes are needed, $((free * 1024)) are free"
}

# record_memory <point>: one sample of the free memory, for the serial log. A
# sample is not the peak. A reading that fails never stops the boot.
record_memory() {
    local key value rest free="not read"
    {
        while read -r key value rest; do
            [[ "$key" != MemAvailable: || ! "$value" =~ ^[0-9]+$ ]] || free="$value kB"
        done < "$MEMINFO"
    } 2>/dev/null
    say "memory sample $1: wootc.stage.mem=$MEM bytes, MemAvailable=$free"
}

# Copy every file to memory and check each copy, before any is unpacked.
copy_files() {
    local index=0 file path size sum source copy got
    mkdir -p "$COPIES" &&
        mount -t tmpfs -o "mode=700,size=$MEM" tmpfs "$COPIES" ||
        fail "no memory file system for the copies"
    for file in "${FILES[@]}"; do
        IFS=, read -r path size sum <<< "$file"
        source="$HOSTDIR$path"
        copy="$COPIES/$index"
        [[ -f "$source" && ! -L "$source" ]] || fail "$path is missing on the Windows volume"
        got=$(stat -c %s "$source") && [[ "$got" == "$size" ]] ||
            fail "$path has the wrong size"
        cp "$source" "$copy" || fail "$path could not be read"
        got=$(sha256sum < "$copy") && [[ "${got%% *}" == "$sum" ]] ||
            fail "$path has the wrong SHA-256"
        index=$((index + 1))
    done
}

# unpack <copy> <name>: as the kernel does, take every archive in the file in
# turn: a plain cpio, or a compressed stream that holds more of them. Consumes
# the copy.
unpack() {
    local file="$1" name="$2" next magic tool step=0
    while [[ -s "$file" ]]; do
        step=$((step + 1))
        next="$1.$step"
        magic=$(od -An -v -tx1 -N6 "$file") || fail "$name cannot be read"
        magic="${magic//[[:space:]]/}"
        case "$magic" in
            303730373031 | 303730373032) tool="" ;;
            1f8b*) tool=gzip ;;
            28b52ffd*) tool=zstd ;;
            fd377a585a00) tool=xz ;;
            02214c18* | 04224d18*) tool=lz4 ;;
            *) fail "$name has an archive of an unknown format" ;;
        esac
        if [[ -n "$tool" ]]; then
            "$tool" -dc "$file" > "$next" || fail "$name could not be decompressed"
        else
            (cd "$NEWROOT" && cpio -idum --quiet) < "$file" || fail "$name could not be unpacked"
            "$SKIPCPIO" "$file" > "$next" || fail "$name could not be unpacked past its first archive"
            (($(stat -c %s "$next") < $(stat -c %s "$file"))) ||
                fail "$name could not be unpacked past its first archive"
        fi
        rm -f "$file"
        file="$next"
    done
    rm -f "$file"
}

switch_to_new_root() {
    local dir
    [[ -L "$NEWROOT/init" || -x "$NEWROOT/init" ]] || fail "the unpacked system has no /init"
    # The new system starts its own udev.
    udevadm control --exit
    udevadm info --cleanup-db
    for dir in dev proc sys run; do
        mkdir -p "$NEWROOT/$dir" && mount --move "/$dir" "$NEWROOT/$dir" ||
            fail "/$dir could not be moved to the new system"
        [[ "$dir" != proc ]] || SYSRQ="$NEWROOT$SYSRQ"
    done
    shopt -s execfail
    exec switch_root "$NEWROOT" /init
    fail "the switch to the new system failed"
}

main() {
    local index
    trap 'fail "unexpected end of the startup script"' EXIT
    mount_pseudo || fail "/proc, /sys, /dev or /run could not be mounted"
    if [[ -c "$CONSOLE" ]]; then
        exec < "$CONSOLE" > "$CONSOLE" 2>&1
    fi
    say "small startup stage (unproven)"
    load_keyboard
    read_cmdline
    find_volume
    mount_volume
    check_memory
    record_memory "after check_memory"
    copy_files
    record_memory "after copy_files"
    umount "$HOSTDIR" || fail "the Windows volume could not be unmounted"
    MOUNTED=""
    mkdir -p "$NEWROOT" &&
        mount -t tmpfs -o "mode=755,size=$MEM" tmpfs "$NEWROOT" ||
        fail "no memory file system for the new system"
    for index in "${!FILES[@]}"; do
        unpack "$COPIES/$index" "${FILES[index]%%,*}"
        record_memory "after unpack ${FILES[index]%%,*}"
    done
    umount "$COPIES" || fail "the copies could not be removed from memory"
    switch_to_new_root
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    export PATH=/usr/sbin:/usr/bin:/sbin:/bin
    main
fi
