#!/usr/bin/env bash
# The fisherman-free install path: `bootc install to-filesystem`
# (docs/adr/0001). Off unless BOOTSAHI_INSTALL_BACKEND=bootc.
#
# Sourced by bootsahi-agent.sh, which defines log(), LOG_FILE and RUN_DIR.
# The sequence follows fisherman at the revision in
# bootstrap-image/fisherman.rev: its composefs path on Apple silicon, its
# ostree path on an Intel Mac.
#
# The caller tests bootc_install with `if`, which turns off `set -e` inside it.
# Thus each step here checks its own status.

BOOTC_TARGET=""
BOOTC_SCRATCH=""
BOOTC_MOUNTED=0
# Intel only: the scratch directory is on the target disk, and these are mounted.
BOOTC_SCRATCH_MOUNTED=0
BOOTC_STORE_MOUNTED=""

# bootsahi_install_backend platform: prints "fisherman" or "bootc". An unknown
# setting is refused.
bootsahi_install_backend() {
    local want="${BOOTSAHI_INSTALL_BACKEND:-fisherman}"
    case "$want" in
        fisherman | bootc) ;;
        *)
            log "unknown BOOTSAHI_INSTALL_BACKEND '$want' (use fisherman or bootc); refusing"
            return 1
            ;;
    esac
    case "$1" in
        apple-silicon | intel-mac) ;;
        *) want=fisherman ;;
    esac
    printf '%s\n' "$want"
}

# bootc_preflight cfg platform: every refusal of this path that needs no disk access.
bootc_preflight() {
    local fs tool
    fs=$(jq -r '.filesystem' "$1")
    case "$fs" in
        ext4 | btrfs) ;;
        *)
            log "the bootc install backend supports ext4 and btrfs only (got '$fs'); refusing"
            return 1
            ;;
    esac
    # An Intel Mac starts with GRUB, which reads /boot from the root. A btrfs
    # root installed here stopped at the GRUB prompt with "no such device"
    # (run 52907753695, yellowfin:gnome). The cause is not known.
    if [ "$fs" = btrfs ] && [ "${2:-}" = intel-mac ]; then
        log "the bootc install backend supports only ext4 on an Intel Mac (got 'btrfs'); refusing"
        return 1
    fi
    for tool in podman skopeo "mkfs.$fs" mount umount useradd chpasswd chroot; do
        if ! command -v "$tool" >/dev/null 2>&1; then
            log "the bootc install backend needs $tool, which is missing; refusing"
            return 1
        fi
    done
}

bootc_run() {
    log "+ $*"
    "$@" >>"$LOG_FILE" 2>&1
}

# Unmounts the target, then removes the scratch directory. Safe to call twice.
bootc_cleanup() {
    # What sits on the target goes first: the container store, then the
    # scratch directory that holds it.
    if [ -n "$BOOTC_STORE_MOUNTED" ]; then
        if ! bootc_run umount -R "$BOOTC_STORE_MOUNTED"; then
            log "could not unmount $BOOTC_STORE_MOUNTED"
            return 1
        fi
        BOOTC_STORE_MOUNTED=""
    fi
    if [ "$BOOTC_SCRATCH_MOUNTED" = 1 ]; then
        if ! bootc_run umount -R "$BOOTC_SCRATCH"; then
            log "could not unmount $BOOTC_SCRATCH"
            return 1
        fi
        BOOTC_SCRATCH_MOUNTED=0
        rm -rf "$BOOTC_SCRATCH" 2>/dev/null || log "warning: could not remove $BOOTC_SCRATCH"
        BOOTC_SCRATCH=""
    fi
    if [ "$BOOTC_MOUNTED" = 1 ]; then
        if ! bootc_run umount -R "$BOOTC_TARGET"; then
            log "could not unmount $BOOTC_TARGET"
            return 1
        fi
        BOOTC_MOUNTED=0
    fi
    if [ -n "$BOOTC_SCRATCH" ]; then
        rm -rf "$BOOTC_SCRATCH" 2>/dev/null || log "warning: could not remove $BOOTC_SCRATCH"
        BOOTC_SCRATCH=""
    fi
}

# bootc_source_ref deploy_ref: the name podman knows the verified image by.
# skopeo takes no reference with both a tag and a digest, so the tag goes.
bootc_source_ref() {
    local ref="${1#containers-storage:}" name last dir=""
    ref="${ref#docker://}"
    case "$ref" in
        *@*)
            name="${ref%%@*}"
            last="${name##*/}"
            [ "$last" = "$name" ] || dir="${name%/*}/"
            ref="$dir${last%%:*}@${ref#*@}"
            ;;
    esac
    printf '%s\n' "$ref"
}

# bootc_pull ref: three tries, as fisherman has. The download is large and the
# Wi-Fi has often only just connected.
bootc_pull() {
    local attempt
    for attempt in 1 2 3; do
        TMPDIR="$BOOTC_SCRATCH" bootc_run podman pull "$1" && return 0
        [ "$attempt" = 3 ] && break
        log "image pull failed (try $attempt of 3); trying again"
        sleep $((attempt * 15))
    done
    log "image pull failed three times"
    return 1
}

# bootc_copy_wifi deploy: the installed system joins the network the user joined
# in the bootstrap, as fisherman arranges. The profiles hold the PSK, so only
# root may read them. A failure only warns: the system still starts.
bootc_copy_wifi() {
    local src="${BOOTSAHI_NM_CONNECTIONS_DIR:-/etc/NetworkManager/system-connections}"
    local dst="$1/etc/NetworkManager/system-connections" profile copied=0
    for profile in "$src"/*.nmconnection; do
        [ -e "$profile" ] || continue
        if mkdir -p "$dst" && bootc_run install -m 0600 "$profile" "$dst/"; then
            copied=1
        else
            log "warning: could not copy the Wi-Fi profile $profile"
        fi
    done
    [ "$copied" = 1 ] || return 0
    # Offline writes carry no SELinux labels. The first boot restores them.
    { mkdir -p "$1/etc/tmpfiles.d" &&
        echo 'Z /etc/NetworkManager/system-connections - - - -' \
            >"$1/etc/tmpfiles.d/bootsahi-wifi.conf"; } ||
        log "warning: could not arrange the relabel of the Wi-Fi profiles"
}

# bootc_create_user cfg deploy var layout: the account in the deployment.
# An ostree deployment is a full root, so its own useradd and chpasswd run in a
# chroot, as fisherman does: `--root` first starts the host's PAM and SELinux
# stack. A composefs deployment has no /usr to chroot into.
bootc_create_user() {
    local cfg="$1" deploy="$2" var="$3" layout="$4"
    local user fullname password groups ids home
    user=$(jq -r '.user.username // empty' "$cfg")
    [ -n "$user" ] || return 0
    fullname=$(jq -r '.user.fullname // empty' "$cfg")
    password=$(jq -r '.user.password // empty' "$cfg")
    groups=$(jq -r '.user.groups // [] | join(",")' "$cfg")

    # No --create-home: the deployment has no /home to create it in.
    local useradd=(useradd --root "$deploy") chpasswd=(chpasswd --root "$deploy")
    if [ "$layout" = ostree ]; then
        # The initramfs PATH has no sbin directory, where the image keeps both.
        local in_image=(chroot "$deploy" env PATH=/usr/sbin:/usr/bin:/sbin:/bin)
        useradd=("${in_image[@]}" useradd)
        chpasswd=("${in_image[@]}" chpasswd)
    fi
    local args=(--no-create-home --shell /bin/bash)
    [ -z "$fullname" ] || args+=(--comment "$fullname")
    [ -z "$groups" ] || args+=(--groups "$groups")
    log "creating user $user"
    bootc_run "${useradd[@]}" "${args[@]}" -- "$user" || return 1

    # reject_plaintext_password has already required a crypt hash. It goes on
    # stdin so that it is in no argv and no log.
    if [ -n "$password" ]; then
        printf '%s:%s\n' "$user" "$password" |
            "${chpasswd[@]}" -e >>"$LOG_FILE" 2>&1 || return 1
    fi

    ids=$(awk -F: -v u="$user" '$1 == u { print $3 ":" $4 }' "$deploy/etc/passwd") || return 1
    [ -n "$ids" ] || return 1
    home="$var/home/$user"
    mkdir -p "$home" || return 1
    if [ -d "$deploy/etc/skel" ]; then
        cp -a "$deploy/etc/skel/." "$home/" || return 1
    fi
    chmod 0700 "$home" || return 1
    bootc_run chown -R "$ids" "$home" || return 1
    # Offline writes carry no SELinux labels. The first boot restores them.
    mkdir -p "$deploy/etc/tmpfiles.d" || return 1
    printf 'Z /var/home/%s - %s %s -\n' "$user" "$user" "$user" \
        >"$deploy/etc/tmpfiles.d/bootsahi-home-$user.conf" || return 1
}

# bootc_mount_target cfg root esp: formats the root and mounts both under
# $BOOTC_TARGET. Only the root is formatted: the ESP holds the firmware files
# of the Mac (Apple silicon) or the running bootstrap (Intel).
bootc_mount_target() {
    local root="$2" esp="$3" fs mkfs
    fs=$(jq -r '.filesystem' "$1") || return 1
    # As fisherman does for a root in customMounts: no btrfs subvolumes and no
    # mount options. ext4 needs verity for composefs; btrfs always has it.
    case "$fs" in
        ext4) mkfs=(mkfs.ext4 -F -O verity) ;;
        btrfs) mkfs=(mkfs.btrfs -f) ;;
        *) return 1 ;;
    esac
    bootc_run "${mkfs[@]}" "$root" || return 1
    mkdir -p "$BOOTC_TARGET" || return 1
    bootc_run mount -t "$fs" "$root" "$BOOTC_TARGET" || return 1
    BOOTC_MOUNTED=1
    mkdir -p "$BOOTC_TARGET/boot/efi" || return 1
    bootc_run mount -t vfat "$esp" "$BOOTC_TARGET/boot/efi" || return 1
}

# bootc_container image podman_args... -- bootc_args...: runs bootc inside the
# image, with the target at /target.
bootc_container() {
    local image="$1"
    shift
    local run=(run --rm --privileged --pid=host --network host
        --security-opt label=disable -v /dev:/dev -v /sys:/sys)
    if [ -d /sys/firmware/efi/efivars ]; then
        run+=(-v /sys/firmware/efi/efivars:/sys/firmware/efi/efivars)
    fi
    while [ "$1" != -- ]; do
        run+=("$1")
        shift
    done
    shift
    run+=(--mount "type=bind,src=$BOOTC_TARGET,dst=/target,bind-propagation=rslave")
    bootc_run podman "${run[@]}" "$image" bootc "$@"
}

# bootc_finish cfg deploy var layout: what the agent itself writes into the
# installed system, then the unmount.
bootc_finish() {
    local cfg="$1" deploy="$2" var="$3" layout="$4"
    jq -r '.hostname' "$cfg" >"$deploy/etc/hostname" || return 1
    bootc_create_user "$cfg" "$deploy" "$var" "$layout" || {
        log "user creation failed"
        return 1
    }
    bootc_copy_wifi "$deploy"

    bootc_run fstrim --quiet-unsupported "$BOOTC_TARGET" || log "warning: fstrim failed"
    umask 077
    bootc_cleanup
}

# bootc_install_composefs cfg root esp src target_ref local_image: Apple
# silicon.
bootc_install_composefs() {
    local cfg="$1" root="$2" esp="$3" src="$4" target_ref="$5" local_image="$6" oci

    # A power cut skips bootc_cleanup. The scratch directory of that run holds
    # an image export, and the bootstrap partition has no room for two.
    local parent="${BOOTSAHI_SCRATCH_PARENT:-/var}" stale
    for stale in "$parent"/bootsahi-tmp.??????; do
        [ -d "$stale" ] || continue
        log "removing the scratch directory of a stopped run: $stale"
        rm -rf "$stale" || log "warning: could not remove $stale"
    done

    BOOTC_SCRATCH=$(mktemp -d "$parent/bootsahi-tmp.XXXXXX") || return 1
    oci="$BOOTC_SCRATCH/oci-cache"

    # Fetch and export first: a network failure then leaves the disk untouched.
    if [ "$local_image" = 0 ]; then
        bootc_pull "$src" || return 1
    fi
    # The composefs backend needs the raw OCI blobs.
    TMPDIR="$BOOTC_SCRATCH" bootc_run skopeo copy "containers-storage:$src" "oci:$oci" || return 1

    # What follows is written into the installed system, so the agent's umask
    # 077 must not apply to it.
    umask 022

    bootc_mount_target "$cfg" "$root" "$esp" || return 1

    bootc_container "$src" --tmpfs /var/tmp -v "$oci:/run/bootsahi/oci-cache:ro" -- \
        install to-filesystem --target-imgref "$target_ref" \
        --composefs-backend --source-imgref oci:/run/bootsahi/oci-cache \
        --bootloader systemd --skip-finalize /target || return 1

    local deploys=("$BOOTC_TARGET"/state/deploy/*/etc)
    if [ "${#deploys[@]}" != 1 ] || [ ! -d "${deploys[0]}" ]; then
        log "expected one composefs deployment under state/deploy; refusing"
        return 1
    fi
    bootc_finish "$cfg" "${deploys[0]%/etc}" "$BOOTC_TARGET/state/os/default/var" composefs
}

# bootc_install_ostree cfg root esp src target_ref: an Intel Mac. The bootstrap
# runs from RAM, so the image store and the scratch files go on the target
# disk. The disk is therefore formatted before the pull.
bootc_install_ostree() {
    local cfg="$1" root="$2" esp="$3" src="$4" target_ref="$5"
    local store="${BOOTSAHI_CONTAINERS_DIR:-/var/lib/containers}"

    umask 022
    bootc_mount_target "$cfg" "$root" "$esp" || return 1

    # bootc wants an empty root and passes over mount points, so the scratch
    # directory is bound onto itself.
    BOOTC_SCRATCH="$BOOTC_TARGET/.bootsahi-scratch"
    mkdir -p "$BOOTC_SCRATCH" || return 1
    bootc_run mount --bind "$BOOTC_SCRATCH" "$BOOTC_SCRATCH" || return 1
    BOOTC_SCRATCH_MOUNTED=1
    mkdir -p "$BOOTC_SCRATCH/containers" "$BOOTC_SCRATCH/tmp" "$store" || return 1
    chmod 1777 "$BOOTC_SCRATCH/tmp" || return 1
    bootc_run mount --bind "$BOOTC_SCRATCH/containers" "$store" || return 1
    BOOTC_STORE_MOUNTED="$store"

    bootc_pull "$src" || return 1

    bootc_container "$src" -v "$store:/var/lib/containers" -v "$BOOTC_SCRATCH/tmp:/var/tmp" -- \
        install to-filesystem --target-imgref "$target_ref" \
        --skip-finalize /target || return 1

    # Only <stateroot>/deploy/<checksum>.N, as deployment_dirs in
    # bootsahi-intel.sh. backing/<checksum>.N is not a deployment.
    local deploys=("$BOOTC_TARGET"/ostree/deploy/*/deploy/*.[0-9])
    if [ "${#deploys[@]}" != 1 ] || [ ! -d "${deploys[0]}" ]; then
        log "expected one ostree deployment under ostree/deploy; refusing"
        return 1
    fi
    local stateroot="${deploys[0]%/deploy/*}"
    bootc_finish "$cfg" "${deploys[0]}" "$stateroot/var" ostree
}

# bootc_install cfg root esp deploy_ref
bootc_install() {
    local cfg="$1" root="$2" esp="$3" deploy_ref="$4"
    local src target_ref local_image=0 platform
    case "$deploy_ref" in containers-storage:*) local_image=1 ;; esac
    src=$(bootc_source_ref "$deploy_ref")
    target_ref=$(jq -r '.targetImgref' "$cfg")
    target_ref="${target_ref#containers-storage:}"
    target_ref="${target_ref#docker://}"
    platform=$(bootsahi_platform) || return 1
    BOOTC_TARGET="$RUN_DIR/target"

    if [ "$platform" = "intel-mac" ]; then
        # The store on the target disk is mounted over the default one, which
        # would hide a local image.
        if [ "$local_image" = 1 ]; then
            log "the bootc install backend takes only a registry image on an Intel Mac; refusing"
            return 1
        fi
        bootc_install_ostree "$cfg" "$root" "$esp" "$src" "$target_ref"
    else
        bootc_install_composefs "$cfg" "$root" "$esp" "$src" "$target_ref" "$local_image"
    fi
}
