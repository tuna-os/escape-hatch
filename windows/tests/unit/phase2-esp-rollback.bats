#!/usr/bin/env bats
# Phase-2 staging deletes the deployer's initramfs from the ESP to make room
# (#716). When the staging then fails, Try again in Windows boots the deployer
# from that ESP, so every failure must put the deployer's files back, or tell
# Windows that a retry cannot work.
#
# These tests run the REAL ESP block and the REAL cleanup trap of deploy.sh
# with the REAL wootc-cfs-boot, against directories in place of the mounts.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    DEPLOY="$REPO_ROOT/payload/deployer/deploy.sh"
    WORK="$BATS_TEST_TMPDIR"
    export WORK REPO_ROOT
    ESP="$WORK/mnt/esp"
    INSTALL="$WORK/mnt/ntfs/wootc/install"
    TESP="$WORK/root/boot/efi"
    A=bootc_composefs-aaaa
    mkdir -p "$WORK/bin" "$WORK/tmp" "$WORK/modules" "$ESP/EFI/wootc" "$ESP/EFI/fedora" "$INSTALL" \
        "$TESP/loader/entries" "$TESP/EFI/Linux/$A"

    # What Windows left: the deployer pair on the ESP and its canonical copies.
    echo "deployer kernel" > "$INSTALL/deployer-vmlinuz"
    echo "deployer initramfs" > "$INSTALL/deployer-initramfs.img"
    cp "$INSTALL"/deployer-* "$ESP/EFI/wootc/"
    : > "$ESP/EFI/wootc/wootc-owned.txt"
    echo "# wootc deployer menu" > "$ESP/EFI/fedora/grub.cfg"
    echo "# wootc deployer menu" > "$ESP/EFI/wootc/grub.cfg"
    # An initrd that this attempt did not write.
    echo "older" > "$ESP/EFI/wootc/bootc_composefs-old-initrd"

    # What bootc installed.
    echo kernel > "$TESP/EFI/Linux/$A/vmlinuz"
    echo initrd > "$TESP/EFI/Linux/$A/initrd"
    printf 'title T\nlinux /EFI/Linux/%s/vmlinuz\ninitrd /EFI/Linux/%s/initrd\noptions root=UUID=1 rw\n' \
        "$A" "$A" > "$TESP/loader/entries/a.conf"

    {
        sed -n '/^cleanup() {/,/^}/p' "$DEPLOY"
        echo 'trap cleanup EXIT'
        awk '/vstage "before-esp-staging/ {on=1}
             /# The Linux equivalents of the Windows apps/ {exit}
             on {print}' "$DEPLOY"
    } | sed "s#/mnt/#$WORK/mnt/#g; s#/lib/modules#$WORK/modules#g
             s#/usr/lib/wootc/migration#$REPO_ROOT/payload/migration#g" > "$WORK/block.sh"
    grep -q 'before-esp-staging' "$WORK/block.sh"

    printf '#!/bin/sh\nexit 0\n' > "$WORK/bin/mount"
    printf '#!/bin/sh\necho "$1" >> "$WORK/umounts"\n' > "$WORK/bin/umount"
    printf '#!/bin/sh\ncase "$2" in "$WORK"/*) exit 0;; esac\nexit 1\n' > "$WORK/bin/mountpoint"
    printf '#!/bin/sh\necho AAAA-BBBB\n' > "$WORK/bin/blkid"
    # The state writer: the last argument is the file.
    printf '#!/bin/sh\ncat > "$WORK/state.json"\n' > "$WORK/bin/wootc-ntfs-state-write"
    # cp that runs out of space for the destinations matching $CP_FAILS: like
    # the real one, it leaves a short file.
    cat > "$WORK/bin/cp" <<'STUB'
#!/bin/bash
if [[ -n "${CP_FAILS:-}" && "${@: -1}" == $CP_FAILS ]]; then
    printf short > "${@: -1}"
    exit 1
fi
exec /usr/bin/cp "$@"
STUB
    chmod +x "$WORK"/bin/*
}

# stage: run the block; "STAGED" only when the deploy may go on.
stage() {
    run env PATH="$WORK/bin:$PATH" TMPDIR="$WORK/tmp" bash -c '
        set -Eeuo pipefail
        log() { echo "$*"; }; err() { echo "$*"; }; vstage() { :; }
        source "$REPO_ROOT/payload/deployer/phase2-overlay.sh"
        source <(sed "s#/mnt/#$WORK/mnt/#g" "$REPO_ROOT/payload/deployer/lifecycle.sh")
        wootc_diagnostic_finish() { :; }; splash_stop() { :; }; unmount_ntfs() { :; }
        find_phase2_esp() { ESP_DEV=/dev/null; }
        phase2_lsm_karg() { :; }
        phase2_host_loader() { echo "${LOADER:-GRUB 2.12}"; }
        stage_wootc_overlay() { :; }; stage_ntfs3g_closure() { :; }
        write_host_esp_conf() { :; }
        build_phase2_initrd() { echo overlay > "$3"; [[ -z "${BUILD_FAILS:-}" ]]; }
        JOURNAL_STREAM_PID= HEARTBEAT_PID= VERIFY_CRYPT= VERIFY_LOOP= SCRATCH_LOOP= LOOP_DEV=
        DEBUG=1 DEPLOY_ROOT="$WORK/root" COMPOSEFS=1 BOOTLOADER="${BL:-systemd}" DISTRO_NAME=T HOST_UUID=1
        PHASE2_KARGS= PHASE2_CONSOLE_FULL= PHASE2_CONSOLE_BASIC=
        source "$WORK/block.sh"
        DEPLOY_OK=1
        echo STAGED'
    echo "$output"
}

# The ESP is as Windows left it, and a retry is offered.
rolled_back() {
    [ "$status" -eq 1 ]
    [[ "$output" != *STAGED* ]]
    cmp "$INSTALL/deployer-vmlinuz" "$ESP/EFI/wootc/deployer-vmlinuz"
    cmp "$INSTALL/deployer-initramfs.img" "$ESP/EFI/wootc/deployer-initramfs.img"
    [ "$(cat "$ESP/EFI/fedora/grub.cfg")" = "# wootc deployer menu" ]
    [ "$(cat "$ESP/EFI/wootc/grub.cfg")" = "# wootc deployer menu" ]
    [ ! -e "$ESP/EFI/redhat/grub.cfg" ]
    [ ! -e "$ESP/loader/entries/wootc.conf" ]
    [ "$(cat "$ESP/EFI/wootc/bootc_composefs-old-initrd")" = older ]
    local left
    left=$(cd "$ESP/EFI/wootc" && ls -d phase2-* "$A"* ./*.new 2>/dev/null || true)
    [ -z "$left" ]
    grep -qx "$ESP" "$WORK/umounts"
    [ "$(jq -r .state "$WORK/state.json")" = failed ]
    [ "$(jq -r .retryBlocked "$WORK/state.json")" = null ]
}

@test "staging that succeeds keeps the Phase-2 files" {
    stage
    [ "$status" -eq 0 ]
    [[ "$output" == *STAGED* ]]
    [ -s "$ESP/EFI/wootc/phase2-overlay.cpio" ]
    [ -s "$ESP/EFI/wootc/$A-initrd" ]
    [ ! -e "$ESP/EFI/wootc/deployer-initramfs.img" ]
    grep -q 'phase2-overlay.cpio' "$ESP/EFI/fedora/grub.cfg"
}

@test "a failed overlay build restores the deployer" {
    BUILD_FAILS=1 stage
    rolled_back
}

@test "an ESP too full for the entry's initrd restores the deployer" {
    CP_FAILS="*/$A-initrd.new" stage
    rolled_back
}

@test "a menu write that fails half way restores the deployer's menu" {
    # A directory in the way of the second menu, after the first is written.
    mkdir -p "$ESP/EFI/redhat/grub.cfg.new"
    stage
    rmdir "$ESP/EFI/redhat/grub.cfg.new" 2>/dev/null || true
    rolled_back
}

@test "a failed initrd build on a systemd-boot chain restores the deployer" {
    LOADER=systemd-boot BUILD_FAILS=1 stage
    rolled_back
}

@test "a full ESP at the systemd-boot kernel copy restores the deployer" {
    LOADER=systemd-boot CP_FAILS="*/phase2-vmlinuz" stage
    rolled_back
}

@test "the ostree path restores the deployer kernel too" {
    BL=grub2 stage   # no kernel under /boot: the staging fails
    rolled_back
}

@test "a restore that fails blocks the retry and says why" {
    BUILD_FAILS=1 CP_FAILS="*/deployer-initramfs.img" stage
    [ "$status" -eq 1 ]
    [ "$(jq -r .state "$WORK/state.json")" = failed ]
    [ "$(jq -r .retryBlocked "$WORK/state.json")" = true ]
    [ -n "$(jq -r .error "$WORK/state.json")" ]
}

@test "a missing canonical copy blocks the retry" {
    rm "$INSTALL/deployer-initramfs.img"
    BUILD_FAILS=1 stage
    [ "$status" -eq 1 ]
    [ "$(jq -r .retryBlocked "$WORK/state.json")" = true ]
}
