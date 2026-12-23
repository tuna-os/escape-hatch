#!/usr/bin/env bats
# The deployer must stage Phase 2 on the ESP that Windows recorded, or stop
# before it reports state=deployed (#606). It used to take partition 1 of the
# disk with root.disk, and only warned when that was wrong.
#
# These tests run the REAL ESP block of deploy.sh, without the staging itself,
# against fake devices: each device is a file, with its GPT type in <dev>.type
# and its FAT contents in <dev>.fs.

ESP_TYPE=c12a7328-f81f-11d2-ba4b-00a0c93ec93b
DATA_TYPE=ebd0a0a2-b9e5-4433-87c0-68b6b72699c7
WINRE_TYPE=de94bba4-06d1-4d40-a16a-bfd50179d6ac
GUID=12345678-1234-5678-abcd-123456789abc

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    DEPLOY="$REPO_ROOT/payload/deployer/deploy.sh"
    WORK="$(mktemp -d)"
    export WORK
    mkdir -p "$WORK/bin" "$WORK/dev" "$WORK/by-partuuid" "$WORK/mnt/ntfs/wootc/install" "$WORK/root"
    INSTALL="$WORK/mnt/ntfs/wootc/install"

    {
        sed -n '/^find_phase2_esp()/,/^}/p' "$DEPLOY"
        # From the start of ESP staging to the verdict, minus the staging.
        awk '/vstage "before-esp-staging/ {on=1}
             /# Refuse foreign contents BEFORE/ {on=0}
             /umount \/mnt\/esp .*could not unmount/ {on=1}
             /# The Linux equivalents of the Windows apps/ {exit}
             on {print}' "$DEPLOY"
    } | sed "s#/dev/disk/by-partuuid#$WORK/by-partuuid#g; s#/mnt/#$WORK/mnt/#g
             s#/usr/lib/wootc/migration#$REPO_ROOT/payload/migration#g; s#-b \"#-e \"#g" > "$WORK/block.sh"
    grep -q 'before-esp-staging' "$WORK/block.sh"
    grep -q 'could not unmount' "$WORK/block.sh"

    cat > "$WORK/bin/mount" <<'STUB'
#!/bin/bash
dev=$(readlink -f "${@: -2:1}"); at="${@: -1}"
[[ -d "$dev.fs" ]] || exit 32
rmdir "$at" && ln -s "$dev.fs" "$at"
STUB
    cat > "$WORK/bin/umount" <<'STUB'
#!/bin/bash
rm "$1" && mkdir "$1"
STUB
    cat > "$WORK/bin/blkid" <<'STUB'
#!/bin/bash
cat "$(readlink -f "${@: -1}").type"
STUB
    printf '#!/bin/sh\nexit 0\n' > "$WORK/bin/udevadm"
    chmod +x "$WORK"/bin/*
}

teardown() { rm -rf "$WORK"; }

# device <name> <gpt-type> [fat]
device() {
    : > "$WORK/dev/$1"
    printf '%s\n' "$2" > "$WORK/dev/$1.type"
    [[ -z "${3:-}" ]] || mkdir -p "$WORK/dev/$1.fs"
}
manifest() { mkdir -p "$WORK/dev/$1.fs/EFI/wootc"; : > "$WORK/dev/$1.fs/EFI/wootc/wootc-owned.txt"; }
record() { printf '{"espPartitionGuid":"%s"}' "$2" > "$INSTALL/$1.json"; }
partuuid() { ln -s "$WORK/dev/$1" "$WORK/by-partuuid/$GUID"; }

# stage <partition with root.disk>; prints "DEPLOYED on <dev>" when the block
# lets the deploy go on to state=deployed.
stage() {
    PATH="$WORK/bin:$PATH" NTFS_PART="$WORK/dev/$1" run bash -c '
        set -Eeuo pipefail
        log() { echo "$*"; }; err() { echo "$*"; }; vstage() { :; }
        phase2_lsm_karg() { :; }
        sync() { :; }; install() { :; }
        DEPLOY_ROOT="$WORK/root" PHASE2_KARGS=""
        source "$WORK/block.sh"
        echo "DEPLOYED on $(basename "$(readlink -f "$ESP_DEV")")"'
    echo "$output"
}

deployed_on() { [[ "$status" -eq 0 && "$output" == *"DEPLOYED on $1" ]]; }
refused() { [[ "$status" -ne 0 && "$output" == *"[FAIL]"* && "$output" != *DEPLOYED* ]]; }

@test "root.disk on a second disk: the ESP comes from the recorded GUID" {
    device sda1 "$ESP_TYPE" fat; manifest sda1; partuuid sda1
    device sdb1 "$DATA_TYPE" fat   # a FAT partition 1 that must stay untouched
    device sdb2 "$DATA_TYPE"
    record installation "$GUID"
    stage sdb2
    deployed_on sda1
    [[ -z "$(ls -A "$WORK/dev/sdb1.fs")" ]]
}

@test "WinRE is partition 1 and the ESP is partition 2" {
    device nvme0n1p1 "$WINRE_TYPE"
    device nvme0n1p2 "$ESP_TYPE" fat; manifest nvme0n1p2; partuuid nvme0n1p2
    device nvme0n1p4 "$DATA_TYPE"
    record installation "$GUID"
    stage nvme0n1p4
    deployed_on nvme0n1p2
}

@test "armed.json serves when installation.json is absent; braces and case do not matter" {
    device sda1 "$WINRE_TYPE"
    device sda2 "$ESP_TYPE" fat; manifest sda2; partuuid sda2
    record armed "{${GUID^^}}"
    stage sda4
    deployed_on sda2
}

@test "a recorded ESP that is missing stops the deploy, even with a usable partition 1" {
    device sda1 "$ESP_TYPE" fat; manifest sda1
    record installation "$GUID"
    stage sda3
    refused
}

@test "a recorded partition that is not an ESP by GPT type stops the deploy" {
    device sda2 "$DATA_TYPE" fat; manifest sda2; partuuid sda2
    record installation "$GUID"
    stage sda3
    refused
}

@test "an ESP that does not mount stops the deploy" {
    device sda1 "$ESP_TYPE"; partuuid sda1
    record installation "$GUID"
    stage sda3
    refused
}

@test "an ESP without wootc's files stops the deploy and is not written to" {
    device sda1 "$ESP_TYPE" fat; partuuid sda1
    record installation "$GUID"
    stage sda3
    refused
    [[ -z "$(ls -A "$WORK/dev/sda1.fs")" ]]
}

@test "the scripted Phase 1 writes no manifest: its marked grub.cfg proves the ESP" {
    device sda1 "$ESP_TYPE" fat; partuuid sda1
    mkdir -p "$WORK/dev/sda1.fs/EFI/fedora"
    echo '# wootc deployer' > "$WORK/dev/sda1.fs/EFI/fedora/grub.cfg"
    record installation "$GUID"
    stage sda3
    deployed_on sda1
}

@test "no recorded GUID: partition 1 serves only when it is a wootc ESP" {
    device sda1 "$ESP_TYPE" fat; manifest sda1
    stage sda3
    deployed_on sda1

    device sdb1 "$DATA_TYPE" fat; manifest sdb1
    stage sdb2
    refused

    stage sdc2   # no partition 1 at all
    refused
}
