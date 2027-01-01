#!/bin/bash
# VM prototype of the move beside the old system (#889, docs/side-by-side.md).
#
# On one disk image it
#   1. installs an old system on a LUKS2 ext4 root (the shape of a package
#      host: no fs-verity, an encrypted ext4 root),
#   2. shrinks the root in the order that keeps the old system whole after a
#      stop at any step boundary: filesystem, then LUKS mapping, then partition,
#   3. adds a second ESP and a new LUKS2 btrfs root in the freed space and
#      installs the target image there with `bootc install to-filesystem
#      --composefs-backend`,
#   4. boots the old system, then the new one (by setting the GPT attribute
#      NoBlockIOProtocol on the old ESP, so the firmware does not see it, which
#      is undone after), and checks which one answered.
#
# It changes nothing outside its own disk image. It is dispatched through
# E2E_MODE=side-by-side-prototype of tests/run-e2e.sh (workflow
# bootc-migrate-e2e-single.yml) and does not touch the production routes.
#
# Needs root, qemu, OVMF, podman, cryptsetup, e2fsprogs, btrfs-progs,
# dosfstools, sfdisk and ssh. The pure helpers below are unit-tested by
# tests/test_harness_regressions.py without any of them.
#
# Not tested here: a power loss in the middle of a step (only at the
# boundaries), the setup environment, devicetree machines and the start-once
# boot entry. docs/side-by-side.md lists them as open questions.
#
# Environment: BASE_IMAGE (old system), TARGET_IMAGE, DISK_SIZE (default 40G),
# SSH_PORT (default 2222), SBS_HEADROOM_MIB (free space left in the old root,
# default 2048), SBS_DRY_RUN=1 (print the disk commands, run nothing).

set -euo pipefail

MIB=$((1024 * 1024))
LUKS_HEADER_MIB=16
# Sizes of what is added beside the old system.
NEW_ESP_MIB=512
NEW_ROOT_MIN_MIB=8192
# Partition type.
TYPE_ESP=C12A7328-F81F-11D2-BA4B-00A0C93EC93B
# Partition numbers of the disk: the old ESP, /boot and root, then the new ESP and root.
OLD_ESP=1 OLD_BOOT=2 OLD_ROOT=3 NEW_ESP=4 NEW_ROOT=5
# The order of the steps. A stop between two of them leaves the old system
# complete, and sbs_verify_old checks that after each one.
SBS_STEPS=(shrink-fs shrink-mapping shrink-partition add-partitions install-beside)

# sbs_shrink_plan MIN_FS_BYTES: "FS_MIB MAPPING_SECTORS PARTITION_SECTORS" for
# the old root. The filesystem keeps 10% over its minimum plus the headroom,
# the mapping is as big as the filesystem, the partition adds the LUKS header.
sbs_shrink_plan() {
    local min_bytes=$1 headroom_mib=${SBS_HEADROOM_MIB:-2048} fs_mib
    if ! [[ "$min_bytes" =~ ^[0-9]+$ ]] || [ "$min_bytes" -eq 0 ]; then
        echo "sbs_shrink_plan: bad filesystem size '$min_bytes'" >&2
        return 1
    fi
    fs_mib=$(((min_bytes * 11 / 10 + MIB - 1) / MIB + headroom_mib))
    echo "$fs_mib $((fs_mib * 2048)) $(((fs_mib + LUKS_HEADER_MIB) * 2048))"
}

# sbs_check_room CURRENT_SECTORS NEW_SECTORS: succeeds when shrinking the
# partition frees room for the new ESP and the smallest new root.
sbs_check_room() {
    local current=$1 new=$2 need=$(((NEW_ESP_MIB + NEW_ROOT_MIN_MIB) * 2048))
    if [ "$new" -ge "$current" ] || [ $((current - new)) -lt "$need" ]; then
        echo "sbs_check_room: shrinking $current to $new sectors frees less than $need" >&2
        return 1
    fi
}

step() { printf '\033[1;36m[side-by-side %s]\033[0m %s\n' "$(date +%H:%M:%S)" "$*"; }

# run COMMAND...: the disk commands go through here so a dry run lists them.
run() {
    if [ "${SBS_DRY_RUN:-0}" = 1 ]; then
        echo "+ $*"
    else
        "$@"
    fi
}

# --- the steps, each one a function of the same name ------------------------

sbs_shrink_fs() {
    step "shrink the old filesystem to ${SBS_FS_MIB} MiB"
    sbs_open_old
    run e2fsck -f -y "/dev/mapper/$MAPPER_OLD" || [ $? -le 1 ]
    run resize2fs "/dev/mapper/$MAPPER_OLD" "${SBS_FS_MIB}M"
    sbs_close_old
}

sbs_shrink_mapping() {
    step "shrink the old LUKS mapping to ${SBS_MAPPING_SECTORS} sectors"
    sbs_open_old
    printf '%s' "$PASSPHRASE" | run cryptsetup resize --key-file - --size "$SBS_MAPPING_SECTORS" "$MAPPER_OLD"
    sbs_close_old
}

sbs_shrink_partition() {
    step "shrink partition $OLD_ROOT to ${SBS_PARTITION_SECTORS} sectors"
    run sfdisk --no-reread -N "$OLD_ROOT" "$LOOP" <<<",$SBS_PARTITION_SECTORS"
    run partx -u "$LOOP"
    run udevadm settle
}

sbs_add_partitions() {
    step "add a second ESP and a new root in the freed space"
    run sfdisk --no-reread --append "$LOOP" <<<"size=${NEW_ESP_MIB}MiB, type=$TYPE_ESP, name=\"EFI-SYSTEM-2\""
    run sfdisk --no-reread --append "$LOOP" <<<"type=linux, name=\"root-new\""
    run partx -u "$LOOP"
    run udevadm settle
}

sbs_install_beside() {
    step "install $TARGET_IMAGE beside the old system"
    local mnt=/var/tmp/sbs-new-root
    printf '%s' "$PASSPHRASE" | run cryptsetup luksFormat --batch-mode --type luks2 --key-file - "${LOOP}p$NEW_ROOT"
    printf '%s' "$PASSPHRASE" | run cryptsetup luksOpen --key-file - "${LOOP}p$NEW_ROOT" "$MAPPER_NEW"
    run mkfs.vfat -F32 "${LOOP}p$NEW_ESP"
    run mkfs.btrfs -f "/dev/mapper/$MAPPER_NEW"
    run mkdir -p "$mnt"
    run mount "/dev/mapper/$MAPPER_NEW" "$mnt"
    run mkdir -p "$mnt/boot"
    run mount "${LOOP}p$NEW_ESP" "$mnt/boot"
    local luks_uuid
    luks_uuid=$(run cryptsetup luksUUID "${LOOP}p$NEW_ROOT")
    # bootupd installs to the first ESP of the disk, which is the old one, so
    # the kernel forgets it for the install. The GPT on the disk is unchanged.
    run partx -d --nr "$OLD_ESP" "$LOOP"
    run podman run --privileged --pid=host --rm --security-opt label=disable \
        -v /dev:/dev -v /sys:/sys -v /var/tmp:/var/tmp \
        -v "$PWD":/workspace \
        --mount "type=bind,src=$mnt,dst=/target,bind-propagation=rslave" \
        "$TARGET_INSTALL_IMAGE" \
        bootc install to-filesystem --composefs-backend --bootloader systemd \
        --generic-image --skip-fetch-check \
        --karg "rd.luks.name=$luks_uuid=root" --karg rd.plymouth=0 --karg "plymouth.enable=0" \
        --karg "console=ttyS0,115200n8" --karg "console=tty0" \
        --root-ssh-authorized-keys /workspace/test_key.pub /target
    run partx -a --nr "$OLD_ESP" "$LOOP"
    run udevadm settle
    # Names only: the job log shows whether a loader and an entry were written.
    run find "$mnt/boot" -maxdepth 3 -printf '%P\n' || true
    run umount "$mnt/boot" "$mnt"
    run cryptsetup luksClose "$MAPPER_NEW"
}

# --- disk helpers -----------------------------------------------------------

sbs_open_old() {
    printf '%s' "$PASSPHRASE" | run cryptsetup luksOpen --key-file - "${LOOP}p$OLD_ROOT" "$MAPPER_OLD"
}

sbs_close_old() {
    run cryptsetup luksClose "$MAPPER_OLD"
}

# sbs_verify_old AFTER: the old system is whole. Opened and read only: a clean
# filesystem check and the marker the build wrote.
sbs_verify_old() {
    step "the old system is whole after $1"
    local mnt=/var/tmp/sbs-old-root
    sbs_open_old
    e2fsck -f -n "/dev/mapper/$MAPPER_OLD"
    mkdir -p "$mnt"
    mount -o ro "/dev/mapper/$MAPPER_OLD" "$mnt"
    [ -f "$mnt/sbs-marker" ] || { umount "$mnt"; sbs_close_old; echo "FAIL: the old root lost its marker after $1"; return 1; }
    umount "$mnt"
    sbs_close_old
}

# --- everything below needs the tools of the CI host ------------------------

sbs_cleanup() {
    [ -z "${QEMU_PID:-}" ] || kill "$QEMU_PID" 2>/dev/null || true
    [ -z "${INJECTOR_PID:-}" ] || kill "$INJECTOR_PID" 2>/dev/null || true
    umount /var/tmp/sbs-new-root/boot /var/tmp/sbs-new-root /var/tmp/sbs-old-root 2>/dev/null || true
    cryptsetup luksClose "$MAPPER_NEW" 2>/dev/null || true
    cryptsetup luksClose "$MAPPER_OLD" 2>/dev/null || true
    [ -z "${LOOP:-}" ] || losetup -d "$LOOP" 2>/dev/null || true
    rm -f "${FIFO:-}" test_key test_key.pub
}

# A Containerfile that makes the image answer SSH on port 22 as root, the way
# the other E2E cells do (their comments say why a socket-activated sshd).
# The host keys are made here, because a fresh install has none to carry over
# and `sshd -i` fails without them. The journal goes to the serial console, so
# the log of a failed boot shows what sshd and its units said.
sbs_ssh_image() {
    podman build -q -t "$2" --build-arg "IMAGE=$1" -f - . >/dev/null <<'CONTAINERFILE'
ARG IMAGE
FROM ${IMAGE}
RUN mkdir -p /etc/ssh /etc/systemd/system/sockets.target.wants /etc/systemd/system/sshd-keygen.target.wants /etc/systemd/journald.conf.d && \
    ssh-keygen -A && \
    printf '%s\n' '[Journal]' 'ForwardToConsole=yes' 'TTYPath=/dev/ttyS0' 'MaxLevelConsole=info' \
        > /etc/systemd/journald.conf.d/90-e2e-console.conf && \
    printf '%s\n' 'PermitRootLogin yes' 'PasswordAuthentication no' >> /etc/ssh/sshd_config && \
    (systemctl disable firewalld ufw SuSEfirewall2 2>/dev/null || true) && \
    for key in rsa ecdsa ed25519; do \
        ln -sf /usr/lib/systemd/system/sshd-keygen@.service \
            "/etc/systemd/system/sshd-keygen.target.wants/sshd-keygen@${key}.service"; \
    done && \
    printf '%s\n' '[Unit]' 'Description=E2E SSH socket' '[Socket]' 'ListenStream=22' 'Accept=yes' \
        '[Install]' 'WantedBy=sockets.target' > /etc/systemd/system/e2e-sshd.socket && \
    printf '%s\n' '[Unit]' 'Description=E2E SSH per connection' 'Wants=sshd-keygen.target' \
        'After=sshd-keygen.target' '[Service]' 'ExecStart=-/usr/sbin/sshd -i' 'StandardInput=socket' \
        > /etc/systemd/system/e2e-sshd@.service && \
    ln -sf /etc/systemd/system/e2e-sshd.socket /etc/systemd/system/sockets.target.wants/e2e-sshd.socket
CONTAINERFILE
}

sbs_os_id() {
    podman run --rm "$1" sh -c '. /etc/os-release; echo "$ID"'
}

sbs_build_old() {
    step "build the old system: ESP, /boot and a LUKS2 ext4 root"
    rm -f disk.raw
    truncate -s "$DISK_SIZE" disk.raw
    LOOP=$(losetup --show -f -P disk.raw)
    sfdisk "$LOOP" <<SFDISK
label: gpt
size=512MiB, type=$TYPE_ESP, name="EFI-SYSTEM"
size=1GiB, type=linux, name="boot"
type=linux, name="root"
SFDISK
    partx -u "$LOOP"
    udevadm settle
    printf '%s' "$PASSPHRASE" | cryptsetup luksFormat --batch-mode --type luks2 --key-file - "${LOOP}p$OLD_ROOT"
    local luks_uuid
    luks_uuid=$(cryptsetup luksUUID "${LOOP}p$OLD_ROOT")
    sbs_open_old
    mkfs.ext4 -F -q "/dev/mapper/$MAPPER_OLD"
    mkfs.ext4 -F -q "${LOOP}p$OLD_BOOT"
    mkfs.vfat -F32 "${LOOP}p$OLD_ESP" >/dev/null
    local mnt=/var/tmp/sbs-old-root
    mkdir -p "$mnt"
    mount "/dev/mapper/$MAPPER_OLD" "$mnt"
    mkdir -p "$mnt/boot"
    mount "${LOOP}p$OLD_BOOT" "$mnt/boot"
    mkdir -p "$mnt/boot/efi"
    mount "${LOOP}p$OLD_ESP" "$mnt/boot/efi"
    podman run --privileged --pid=host --rm --security-opt label=disable \
        -v /dev:/dev -v /sys:/sys -v /var/tmp:/var/tmp -v "$PWD":/workspace \
        --mount "type=bind,src=$mnt,dst=/target,bind-propagation=rslave" \
        "$BASE_INSTALL_IMAGE" \
        bootc install to-filesystem --generic-image --skip-fetch-check \
        --bootloader=none \
        --root-ssh-authorized-keys /workspace/test_key.pub /target
    mount -o remount,rw "$mnt/boot" 2>/dev/null || true
    mount -o remount,rw "$mnt/boot/efi" 2>/dev/null || true
    mount -o remount,rw "$mnt" 2>/dev/null || true
    # UEFI-only GPT (no BIOS boot partition): install only the EFI bootloader.
    podman run --privileged --pid=host --rm --security-opt label=disable \
        -v /dev:/dev \
        --mount "type=bind,src=$mnt,dst=/target,bind-propagation=rslave" \
        "$BASE_INSTALL_IMAGE" \
        bootupctl backend install --write-uuid --component EFI --device "$LOOP" /target
    for bls in "$mnt"/boot/loader/entries/*.conf; do
        [ -f "$bls" ] || continue
        sed -i "s|^\(options .*\)|\1 rd.luks.name=$luks_uuid=root rd.plymouth=0 plymouth.enable=0 console=ttyS0,115200n8 console=tty0|" "$bls"
    done
    date -u >"$mnt/sbs-marker"
    umount "$mnt/boot/efi" "$mnt/boot" "$mnt"
    sbs_close_old
}

# sbs_plan: from the minimum size resize2fs reports for the old filesystem.
sbs_plan() {
    local min_blocks block_size current
    sbs_open_old
    e2fsck -f -y "/dev/mapper/$MAPPER_OLD" || [ $? -le 1 ]
    min_blocks=$(resize2fs -P "/dev/mapper/$MAPPER_OLD" 2>/dev/null | sed -n 's/.*: //p')
    block_size=$(tune2fs -l "/dev/mapper/$MAPPER_OLD" | sed -n 's/^Block size: *//p')
    sbs_close_old
    read -r SBS_FS_MIB SBS_MAPPING_SECTORS SBS_PARTITION_SECTORS \
        < <(sbs_shrink_plan $((min_blocks * block_size)))
    current=$(blockdev --getsz "${LOOP}p$OLD_ROOT")
    sbs_check_room "$current" "$SBS_PARTITION_SECTORS"
    step "old root: ${current} sectors now, ${SBS_PARTITION_SECTORS} after (filesystem ${SBS_FS_MIB} MiB)"
}

sbs_find_ovmf() {
    local pair
    for pair in /usr/share/OVMF/OVMF_CODE_4M.fd:/usr/share/OVMF/OVMF_VARS_4M.fd \
        /usr/share/OVMF/OVMF_CODE.fd:/usr/share/OVMF/OVMF_VARS.fd \
        /usr/share/edk2/ovmf/OVMF_CODE.fd:/usr/share/edk2/ovmf/OVMF_VARS.fd; do
        if [ -f "${pair%%:*}" ] && [ -f "${pair##*:}" ]; then
            OVMF_CODE=${pair%%:*} OVMF_VARS_TEMPLATE=${pair##*:}
            return 0
        fi
    done
    echo "ERROR: no matched OVMF CODE+VARS pair found" >&2
    return 1
}

# sbs_boot LABEL EXPECTED_ID EXPECTED_VAR_FSTYPE: start the disk, answer the
# LUKS prompt over the serial console, ask the system over SSH who it is,
# check, and shut it down.
sbs_boot() {
    local label=$1 want_id=$2 want_fs=$3 log="qemu-${1//[^a-z0-9]/-}.log" answer=""
    local ssh_error=""
    local ssh_error_file=/tmp/sbs-ssh-error
    local ssh_opts=(-i ./test_key -p "$SSH_PORT" -o ConnectTimeout=2 -o StrictHostKeyChecking=no
        -o UserKnownHostsFile=/dev/null -o BatchMode=yes)
    step "boot the $label system"
    cp "$OVMF_VARS_TEMPLATE" ovmf_vars.fd
    local kvm=() cpu=(-cpu max)
    if [ -e /dev/kvm ]; then kvm=(-enable-kvm) cpu=(-cpu host); fi
    FIFO=/tmp/sbs-qemu-stdin
    rm -f "$FIFO"
    mkfifo "$FIFO"
    exec 9<>"$FIFO"
    : >"$log"
    # A forwarded journal line can repeat the prompt after the unlock. The extra
    # input then reaches the serial login prompt as a user name that fails,
    # which does not touch the SSH check.
    (
        injected=0
        while sleep 2; do
            prompts=$(grep -aic 'enter passphrase for disk' "$log" || true)
            if [ "${prompts:-0}" -gt "$injected" ]; then
                printf '%s\n' "$PASSPHRASE" >&9
                injected=$((injected + 1))
            fi
        done
    ) &
    INJECTOR_PID=$!
    qemu-system-x86_64 -machine q35 \
        -drive "if=pflash,format=raw,readonly=on,file=$OVMF_CODE" \
        -drive "if=pflash,format=raw,file=ovmf_vars.fd" \
        -m 4096 -smp 2 -nographic "${kvm[@]}" "${cpu[@]}" \
        -drive file=disk.raw,format=raw,if=virtio \
        -netdev user,id=n1,hostfwd=tcp::"$SSH_PORT"-:22 -device virtio-net-pci,netdev=n1 \
        <"$FIFO" >"$log" 2>&1 &
    QEMU_PID=$!
    for _ in $(seq 1 120); do
        if answer=$(ssh "${ssh_opts[@]}" root@localhost \
            '. /etc/os-release; echo "ID=$ID"; echo "VAR_FS=$(findmnt -no FSTYPE --target /var)"' 2>"$ssh_error_file"); then
            break
        fi
        kill -0 "$QEMU_PID" 2>/dev/null || break
        sleep 5
    done
    echo "$answer"
    # Read now: the poweroff below would add its own error.
    ssh_error=$(cat "$ssh_error_file" 2>/dev/null || true)
    rm -f "$ssh_error_file"
    ssh "${ssh_opts[@]}" root@localhost systemctl poweroff 2>/dev/null || true
    for _ in $(seq 1 30); do kill -0 "$QEMU_PID" 2>/dev/null || break; sleep 2; done
    kill "$QEMU_PID" 2>/dev/null || true
    wait "$QEMU_PID" 2>/dev/null || true
    kill "$INJECTOR_PID" 2>/dev/null || true
    exec 9>&-
    QEMU_PID="" INJECTOR_PID=""
    if ! grep -qx "ID=$want_id" <<<"$answer" || ! grep -qx "VAR_FS=$want_fs" <<<"$answer"; then
        echo "FAIL: the $label system should be ID=$want_id on $want_fs (see $log)"
        echo "SSH answer: ${answer:-<none>}"
        echo "--- last ssh error ---"
        echo "$ssh_error"
        echo "--- last 200 lines of $log ---"
        # Without the escape sequences, which would clear or recolour the job log.
        tail -n 200 "$log" | sed 's/\x1b\[[0-9;?]*[a-zA-Z]//g; s/\r//g'
        return 1
    fi
    echo "OK: the $label system answered as ID=$want_id on $want_fs"
}

sbs_main() {
    BASE_IMAGE=${BASE_IMAGE:-ghcr.io/ublue-os/bluefin:lts}
    TARGET_IMAGE=${TARGET_IMAGE:-ghcr.io/projectbluefin/dakota:stable}
    DISK_SIZE=${DISK_SIZE:-40G}
    SSH_PORT=${SSH_PORT:-2222}
    PASSPHRASE=testpassphrase
    MAPPER_OLD="sbs-old-$$" MAPPER_NEW="sbs-new-$$"
    BASE_INSTALL_IMAGE=localhost/sbs-base:latest TARGET_INSTALL_IMAGE=localhost/sbs-target:latest
    [ "$(id -u)" = 0 ] || { echo "ERROR: run as root"; exit 1; }
    for tool in qemu-system-x86_64 podman cryptsetup sfdisk partx mkfs.btrfs mkfs.vfat resize2fs ssh ssh-keygen; do
        command -v "$tool" >/dev/null || { echo "ERROR: $tool not found"; exit 1; }
    done
    cd "$(dirname "${BASH_SOURCE[0]}")/.."
    sbs_find_ovmf
    trap sbs_cleanup EXIT
    rm -f test_key test_key.pub
    ssh-keygen -q -t rsa -N "" -f ./test_key
    step "=== images: old $BASE_IMAGE, new $TARGET_IMAGE ==="
    local old_id new_id
    old_id=$(sbs_os_id "$BASE_IMAGE") new_id=$(sbs_os_id "$TARGET_IMAGE")
    sbs_ssh_image "$BASE_IMAGE" "$BASE_INSTALL_IMAGE"
    sbs_ssh_image "$TARGET_IMAGE" "$TARGET_INSTALL_IMAGE"
    sbs_build_old
    sbs_verify_old "the build"
    sbs_plan
    losetup -d "$LOOP"
    sbs_boot "old, before the move" "$old_id" ext4
    LOOP=$(losetup --show -f -P disk.raw)
    local name
    for name in "${SBS_STEPS[@]}"; do
        "sbs_${name//-/_}"
        sbs_verify_old "$name"
    done
    losetup -d "$LOOP"
    LOOP=""
    sbs_boot "old, after the move" "$old_id" ext4
    # The new system starts when the firmware cannot see the old ESP.
    sfdisk --part-attrs disk.raw "$OLD_ESP" NoBlockIOProtocol
    sbs_boot "new" "$new_id" btrfs
    sfdisk --part-attrs disk.raw "$OLD_ESP" ""
    step "=== SIDE-BY-SIDE PROTOTYPE PASSED: both systems start ==="
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    sbs_main "$@"
fi
