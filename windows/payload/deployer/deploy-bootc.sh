# shellcheck shell=bash
# The fisherman-free install path of the deployer: `bootc install
# to-filesystem` (docs/adr/0001). Off unless wootc.backend=bootc, which nothing
# in the product sets. Passed, each on a PR head and not on main: ostree, grub2,
# no LUKS (run 52993141789 with the default root filesystem, and run 53021473291,
# f3997238, bonito:gnome, with a btrfs root), and composefs, systemd-boot, no
# LUKS (run 53048587827, 5fb076b8, dakota:stable).
#
# Two cases: ostree with grub2 on an xfs, ext4 or btrfs root, and composefs with
# systemd-boot on an ext4 or btrfs root. The ostree case also takes a disk
# passphrase (LUKS_TYPE=luks-passphrase), which passed in the cell
# el10-gnome-win11pro-luks-bootc-backend (run 53106557689, PR #1190's head
# 636a2cce, not on main). The ostree sequence follows
# fisherman at the revision of the windows/fisherman submodule. The composefs
# one follows bootsahi-agent-bootc.sh.
#
# Sourced by deploy.sh, which defines log(), err() and acquire_image() and
# sets the variables that the recipe is written from. wootc-go-native sources a
# copy in the installed system for its WOOTC_GN_BACKEND=bootc path; there
# LOOP_DEV is the whole target disk.

BOOTC_MOUNTED=0
# The mapper of an encrypted root while this path writes it.
BOOTC_CRYPT=wootc-bootc-root
BOOTC_CRYPT_OPEN=0

# bootc_check_backend <value of wootc.backend>
bootc_check_backend() {
    case "$1" in
        fisherman | bootc) ;;
        *)
            err "  [FAIL] unknown wootc.backend '$1' (use fisherman or bootc); refusing"
            return 1
            ;;
    esac
}

# Every refusal of this path. It reads only variables, so it runs before
# anything on LOOP_DEV is written.
bootc_preflight() {
    local why=""
    if [[ "$COMPOSEFS" == 0 && "$BOOTLOADER" != grub2 ]]; then
        why="the bootloader '$BOOTLOADER' with ostree"
    elif [[ "$COMPOSEFS" != 0 && "$BOOTLOADER" != systemd ]]; then
        why="the bootloader '$BOOTLOADER' with composefs"
    elif [[ "$COMPOSEFS" != 0 && "${WOOTC_OFFLINE:-0}" == 1 ]]; then
        why="composefs from an offline bundle"
    elif [[ "$LUKS_TYPE" != none && "$LUKS_TYPE" != luks-passphrase ]]; then
        why="disk encryption ($LUKS_TYPE)"
    elif [[ "$LUKS_TYPE" != none && "$COMPOSEFS" != 0 ]]; then
        why="disk encryption with composefs"
    elif [[ "$FILESYSTEM" != xfs && "$FILESYSTEM" != ext4 && "$FILESYSTEM" != btrfs ]]; then
        why="the filesystem '$FILESYSTEM'"
    elif [[ "$COMPOSEFS" != 0 && "$FILESYSTEM" == xfs ]]; then
        why="composefs on xfs, which has no fs-verity"
    elif [[ "${ROOTFS_SEALED:-0}" == 1 && "$FILESYSTEM" == xfs ]]; then
        why="a sealed rootfs on xfs, which has no fs-verity"
    fi
    [[ -z "$why" ]] && return 0
    err "  [FAIL] wootc.backend=bootc does not support ${why}; refusing"
    return 1
}

# bootc_part <number>: /dev/loop7p1 and /dev/nvme0n1p1, but /dev/sda1.
bootc_part() {
    local sep=""
    [[ "$LOOP_DEV" != *[0-9] ]] || sep=p
    printf '%s%s%s\n' "$LOOP_DEV" "$sep" "$1"
}

# The root is the last partition, where deploy.sh's verification looks for it.
bootc_root_partition() {
    if [[ "$COMPOSEFS" == 1 ]]; then
        bootc_part 2
    else
        bootc_part 3
    fi
}

# Where the root filesystem is: on the mapper when it is encrypted.
bootc_root_device() {
    if [[ "$LUKS_TYPE" != none ]]; then
        printf '/dev/mapper/%s\n' "$BOOTC_CRYPT"
    else
        bootc_root_partition
    fi
}

# LUKS2 on the root partition, opened. The passphrase goes on stdin, so that it
# is in no argv and no log. As in fisherman, the header keeps the discard flag.
bootc_encrypt_root() {
    local part
    part=$(bootc_root_partition)
    printf '%s' "$LUKS_PASSPHRASE" |
        cryptsetup luksFormat --batch-mode --type=luks2 --key-file=- "$part"
    printf '%s' "$LUKS_PASSPHRASE" |
        cryptsetup open --key-file=- --allow-discards --persistent "$part" "$BOOTC_CRYPT"
    BOOTC_CRYPT_OPEN=1
}

# Safe to call twice. deploy.sh opens the partition again to verify it.
bootc_close_root() {
    [[ "$BOOTC_CRYPT_OPEN" == 1 ]] || return 0
    cryptsetup close "$BOOTC_CRYPT" || return 1
    BOOTC_CRYPT_OPEN=0
}

# The layouts of fisherman. grub2: p1 ESP, p2 /boot, p3 root. Composefs with
# systemd-boot: p1 ESP, p2 root, with the x86-64 root type.
bootc_partition() {
    local root rest=('size=2GiB, type=linux, name="boot"' 'type=linux, name="root"')
    [[ "$COMPOSEFS" != 1 ]] || rest=('type=4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709, name="root"')
    printf '%s\n' 'label: gpt' '' 'size=2GiB, type=uefi, name="EFI-SYSTEM"' "${rest[@]}" |
        sfdisk --wipe=always "$LOOP_DEV"
    # mkfs must not see the old partition table.
    partprobe "$LOOP_DEV"
    udevadm settle --timeout=30

    mkfs.fat -F32 -n EFI-SYSTEM "$(bootc_part 1)"
    [[ "$COMPOSEFS" == 1 ]] || mkfs.ext4 -F -L boot "$(bootc_part 2)"
    [[ "$LUKS_TYPE" == none ]] || bootc_encrypt_root
    root=$(bootc_root_device)
    case "$FILESYSTEM" in
        xfs) mkfs.xfs -f -L root "$root" ;;
        ext4) mkfs.ext4 -F -L root -O verity "$root" ;;
        # No subvolumes: deploy.sh reads the deployment at the top of the
        # filesystem and adds no rootflags.
        btrfs) mkfs.btrfs -f -L root "$root" ;;
    esac
}

# The targeted-policy label of /boot. Without it systemd-logind is denied
# access on the installed system. Best-effort, as in fisherman.
bootc_label_boot() {  # <path>
    setfattr -n security.selinux -v system_u:object_r:boot_t:s0 "$1" 2>/dev/null || true
}

# Every mount names its type: this initramfs cannot probe it, and took a fresh
# xfs root for ext4.
bootc_mount() {  # <target>
    mkdir -p "$1"
    mount -t "$FILESYSTEM" "$(bootc_root_device)" "$1"
    BOOTC_MOUNTED=1
    mkdir -p "$1/boot"
    # Composefs has no /boot partition: the kernels are on the ESP.
    [[ "$COMPOSEFS" == 1 ]] || mount -t ext4 "$(bootc_part 2)" "$1/boot"
    bootc_label_boot "$1/boot"
    mkdir -p "$1/boot/efi"
    # Before the ESP hides the directory.
    bootc_label_boot "$1/boot/efi"
    mount -t vfat "$(bootc_part 1)" "$1/boot/efi"
}

# Releases the target after a failure. Safe to call twice.
bootc_unmount() {  # <target>
    [[ "$BOOTC_MOUNTED" == 1 ]] || return 0
    umount -R "$1" 2>/dev/null || umount -Rl "$1" 2>/dev/null ||
        err "  [WARN] could not unmount $1"
    BOOTC_MOUNTED=0
}

# The composefs backend needs the raw OCI blobs. The layout goes on the scratch,
# which the container sees at the same path.
bootc_export_image() {  # <directory>
    timeout "${WOOTC_BOOTC_INSTALL_TIMEOUT:-3600}" skopeo copy "containers-storage:$IMAGE" "oci:$1"
}

# bootc runs inside the target image, which is in the deployer's own store (the
# scratch that deploy.sh bound over /var/lib/containers and /var/tmp).
bootc_run_install() {  # <target> [OCI layout, for composefs]
    local run=(run --rm --privileged --pid=host --network host
        --security-opt label=disable -v /dev:/dev -v /sys:/sys)
    if [[ -d /sys/firmware/efi/efivars ]]; then
        run+=(-v /sys/firmware/efi/efivars:/sys/firmware/efi/efivars)
    fi
    run+=(-v /var/lib/containers:/var/lib/containers
        -v "${WOOTC_BOOTC_VARTMP:-/var/tmp}:/var/tmp"
        --mount "type=bind,src=$1,dst=/target,bind-propagation=rslave")
    # SOURCE_IMAGE, not IMAGE: a derived localhost/ image must never become the
    # reference for updates.
    local args=(install to-filesystem --target-imgref "$SOURCE_IMAGE")
    [[ "$GENERIC_IMAGE" != 1 ]] || args+=(--generic-image)
    if [[ "$COMPOSEFS" == 1 ]]; then
        args+=(--composefs-backend --source-imgref "oci:$2" --bootloader systemd)
    fi
    if [[ "$LUKS_TYPE" != none ]]; then
        # bootc sees only the open mapper, so it writes no unlock argument. The
        # name "root" is fisherman's; root=UUID stays bootc's default.
        local uuid
        uuid=$(cryptsetup luksUUID "$(bootc_root_partition)")
        if [[ -z "$uuid" ]]; then
            err "  [FAIL] the LUKS container has no UUID"
            return 1
        fi
        args+=(--karg "rd.luks.name=$uuid=root")
    fi
    args+=(--skip-finalize /target)
    timeout "${WOOTC_BOOTC_INSTALL_TIMEOUT:-3600}" podman "${run[@]}" "$IMAGE" bootc "${args[@]}"
}

# The reference that the installed system boots, for the first-boot evidence.
# This path gives bootc SOURCE_IMAGE as the target reference, also when it
# installs a derived local IMAGE. fisherman keeps the name of IMAGE.
installed_image_ref() {
    if [[ "$INSTALL_BACKEND" == bootc ]]; then
        printf '%s\n' "$SOURCE_IMAGE"
    else
        printf '%s\n' "$IMAGE"
    fi
}

# The wheel account. An ostree deployment is a full root, so the image's own
# useradd and chpasswd run in a chroot. A composefs deployment has no /usr, so
# the initramfs tools work on it with --root.
bootc_create_user() {  # <deployment> <stateroot var>
    local deploy="$1" var="$2" ids home
    [[ -n "$VAULT_USER" && -n "$VAULT_PASSWORD_HASH" ]] || return 0
    if [[ "$VAULT_PASSWORD_HASH" != \$* ]]; then
        err "  [FAIL] the vault's password is not a crypt hash; refusing"
        return 1
    fi
    # The initramfs PATH has no sbin directory, where the image keeps both.
    local useradd=(useradd --root "$deploy") chpasswd=(chpasswd --root "$deploy")
    if [[ "$COMPOSEFS" != 1 ]]; then
        local in_image=(chroot "$deploy" env PATH=/usr/sbin:/usr/bin:/sbin:/bin)
        useradd=("${in_image[@]}" useradd)
        chpasswd=("${in_image[@]}" chpasswd)
    fi
    # No home: /home is a link to a var that is not mounted here.
    local args=(--no-create-home --shell /bin/bash)
    # useradd fails on a group the image does not have. As in fisherman, leave
    # it out with a warning. An unreadable group file leaves useradd to decide.
    if [[ ! -r "$deploy/etc/group" ]] || grep -q '^wheel:' "$deploy/etc/group"; then
        args+=(--groups wheel)
    else
        err "  [WARN] the image has no wheel group; ${VAULT_USER} is created without it"
    fi
    [[ -z "$VAULT_FULL_NAME" ]] || args+=(--comment "$VAULT_FULL_NAME")
    log "  creating user ${VAULT_USER}"
    "${useradd[@]}" "${args[@]}" -- "$VAULT_USER"
    # On stdin, so that the hash is in no argv and no log.
    printf '%s:%s\n' "$VAULT_USER" "$VAULT_PASSWORD_HASH" | "${chpasswd[@]}" -e

    ids=$(awk -F: -v u="$VAULT_USER" '$1 == u { print $3 ":" $4 }' "$deploy/etc/passwd")
    if [[ -z "$ids" ]]; then
        err "  [FAIL] useradd left no passwd entry for ${VAULT_USER}"
        return 1
    fi
    home="$var/home/$VAULT_USER"
    mkdir -p "$home"
    if [[ -d "$deploy/etc/skel" ]]; then
        cp -a "$deploy/etc/skel/." "$home/"
    fi
    chmod 0700 "$home"
    chown -R "$ids" "$home"
    # Offline writes carry no SELinux labels. The first boot restores them.
    mkdir -p "$deploy/etc/tmpfiles.d"
    printf 'Z /var/home/%s - %s %s -\n' "$VAULT_USER" "$VAULT_USER" "$VAULT_USER" \
        >"$deploy/etc/tmpfiles.d/wootc-home-${VAULT_USER}.conf"
}

# bootc_set_key <file> <key> [value]: keeps the file's other lines. Without a
# value the key is removed.
bootc_set_key() {
    local kept=""
    [[ ! -f "$1" ]] || kept=$(grep -vE "^[[:space:]]*$2=" "$1" || true)
    {
        [[ -z "$kept" ]] || printf '%s\n' "$kept"
        [[ -z "${3:-}" ]] || printf '%s=%s\n' "$2" "$3"
    } >"$1"
}

# The console keymap of the first layout, from the image's copy of systemd's
# table (keymap layout model variant options), as fisherman picks it: a row
# may list several layouts and variants, and the first of each counts. A row
# without a variant wins. Without a row it is the layout's own name.
bootc_console_keymap() {  # <deployment> <layout>
    local map="${WOOTC_BOOTC_KBD_MAP:-$1/usr/share/systemd/kbd-model-map}" keymap=""
    if [[ -f "$map" ]]; then
        keymap=$(awk -v l="$2" '$1 !~ /^#/ && NF >= 4 {
            split($2, layouts, ",")
            if (layouts[1] != l) next
            if (first == "") first = $1
            split($4, variants, ",")
            if (variants[1] == "-" || variants[1] == "") { plain = $1; exit }
        } END { print plain != "" ? plain : first }' "$map")
    fi
    printf '%s\n' "${keymap:-$2}"
}

# What the settings read from the image's /usr, which a composefs deployment
# does not have: copied or marked under <directory>.
bootc_image_usr() {  # <directory> <time zone>
    local run=(timeout 120 podman run --rm --network=none "$IMAGE")
    local map=usr/share/systemd/kbd-model-map zone="usr/share/zoneinfo/$2"
    mkdir -p "$1/${map%/*}"
    "${run[@]}" cat "/$map" >"$1/$map" || rm -f "$1/$map"
    if [[ -n "$2" ]] && "${run[@]}" test -e "/$zone"; then
        mkdir -p "$1/${zone%/*}"
        : >"$1/$zone"
    fi
}

# Time zone, language and keyboard, from the recipe members that
# slurp_recipe_settings left in SETTINGS_JSON. It has dropped every bad value.
bootc_write_settings() {  # <deployment> [root that has the image's /usr]
    local etc="$1/etc" usr="${2:-$1}" json tz locale layout
    [[ -n "${SETTINGS_JSON:-}" ]] || return 0
    json="{${SETTINGS_JSON%,}}"
    tz=$(jq -r '.timezone // empty' <<<"$json")
    locale=$(jq -r '.locale // empty' <<<"$json")
    layout=$(jq -r '.keyboard.layout // empty' <<<"$json")

    if [[ -n "$locale" ]]; then
        bootc_set_key "$etc/locale.conf" LANG "$locale"
    fi
    if [[ -n "$layout" ]]; then
        bootc_set_key "$etc/vconsole.conf" KEYMAP "$(bootc_console_keymap "$usr" "${layout%%,*}")"
        bootc_set_key "$etc/vconsole.conf" XKBLAYOUT "$layout"
        # Windows gives a layout only. The image's variant and model belong
        # to the image's layout.
        bootc_set_key "$etc/vconsole.conf" XKBVARIANT
        bootc_set_key "$etc/vconsole.conf" XKBMODEL
        mkdir -p "$etc/X11/xorg.conf.d"
        printf '%s\n' 'Section "InputClass"' \
            '        Identifier "system-keyboard"' \
            '        MatchIsKeyboard "on"' \
            "        Option \"XkbLayout\" \"$layout\"" \
            'EndSection' >"$etc/X11/xorg.conf.d/00-keyboard.conf"
    fi
    if [[ -n "$tz" ]]; then
        if [[ -e "$usr/usr/share/zoneinfo/$tz" ]]; then
            ln -sfn "../usr/share/zoneinfo/$tz" "$etc/localtime"
        else
            err "  [WARN] the image has no time zone ${tz}; left out"
        fi
    fi
}

# A file written from this initramfs, which has no SELinux policy, gets no
# label and boots as unlabeled_t. As fisherman does, give it the label of its
# directory. A file that has a label keeps it. Best-effort.
bootc_inherit_label() {  # <path>
    local label
    [[ -e "$1" || -L "$1" ]] || return 0
    ! getfattr -h -n security.selinux "$1" >/dev/null 2>&1 || return 0
    label=$(getfattr -h --only-values -n security.selinux "${1%/*}" 2>/dev/null | tr -d '\0') || return 0
    [[ -z "$label" ]] || setfattr -h -n security.selinux -v "$label" "$1" 2>/dev/null || true
}

# What the deployer itself writes into the installed system.
bootc_configure() {  # <target>
    local deploy var usr
    if [[ "$COMPOSEFS" == 1 ]]; then
        local etcs=("$1"/state/deploy/*/etc)
        if [[ "${#etcs[@]}" != 1 || ! -d "${etcs[0]}" ]]; then
            err "  [FAIL] expected one composefs deployment under state/deploy"
            return 1
        fi
        deploy="${etcs[0]%/etc}"
        var="$1/state/os/default/var"
    else
        # Only <stateroot>/deploy/<checksum>.N. backing/ is not a deployment.
        local deploys=("$1"/ostree/deploy/*/deploy/*.[0-9])
        if [[ "${#deploys[@]}" != 1 || ! -d "${deploys[0]}" ]]; then
            err "  [FAIL] expected one ostree deployment under ostree/deploy"
            return 1
        fi
        deploy="${deploys[0]}"
        var="${deploy%/deploy/*}/var"
    fi
    printf '%s\n' "$HOSTNAME" >"$deploy/etc/hostname"
    bootc_create_user "$deploy" "$var"
    if [[ "$COMPOSEFS" == 1 && -n "${SETTINGS_JSON:-}" ]]; then
        usr=$(mktemp -d)
        bootc_image_usr "$usr" "$(jq -r '.timezone // empty' <<<"{${SETTINGS_JSON%,}}")"
        bootc_write_settings "$deploy" "$usr"
        rm -rf "$usr"
    else
        bootc_write_settings "$deploy"
    fi
    # A new directory comes before what is in it.
    local path
    for path in hostname locale.conf vconsole.conf localtime X11 X11/xorg.conf.d \
        X11/xorg.conf.d/00-keyboard.conf tmpfiles.d "tmpfiles.d/wootc-home-${VAULT_USER}.conf"; do
        bootc_inherit_label "$deploy/etc/$path"
    done
}

# Installs onto LOOP_DEV and leaves it unmounted, ready for verification. It
# must be called as a plain command: `set -e` stops the deploy at a failed
# step, and a condition would turn that off.
bootc_install() {
    local target="${WOOTC_BOOTC_TARGET:-/mnt/bootc-target}"
    bootc_preflight
    acquire_image "bootc install"
    # A subshell, so that its EXIT trap unmounts on every way out without
    # replacing the trap of deploy.sh.
    (
        oci=""
        trap 'bootc_unmount "$target"; bootc_close_root || err "  [WARN] could not close $BOOTC_CRYPT"; [[ -z "$oci" ]] || rm -rf "$oci"' EXIT
        # Before the disk is written, so that a full scratch leaves it alone.
        if [[ "$COMPOSEFS" == 1 ]]; then
            oci=$(mktemp -d "${WOOTC_BOOTC_SCRATCH_PARENT:-/var/tmp}/wootc-bootc-oci.XXXXXX")
            bootc_export_image "$oci"
        fi
        bootc_partition
        bootc_mount "$target"
        bootc_run_install "$target" "$oci"
        bootc_configure "$target"
        fstrim "$target" || err "  [WARN] fstrim failed"
        umount -R "$target"
        BOOTC_MOUNTED=0
        bootc_close_root
    )
}
