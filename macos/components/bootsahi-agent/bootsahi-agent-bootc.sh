#!/usr/bin/env bash
# The fisherman-free install path: `bootc install to-filesystem` on Apple
# silicon (docs/adr/0001). Off unless BOOTSAHI_INSTALL_BACKEND=bootc.
#
# Sourced by bootsahi-agent.sh, which defines log(), LOG_FILE and RUN_DIR.
# The sequence follows fisherman's composefs path at the revision in
# bootstrap-image/fisherman.rev.
#
# The caller tests bootc_install with `if`, which turns off `set -e` inside it.
# Thus each step here checks its own status.

BOOTC_TARGET=""
BOOTC_SCRATCH=""
BOOTC_MOUNTED=0

# bootsahi_install_backend platform: prints "fisherman" or "bootc". An unknown
# setting is refused. Only Apple silicon can take the bootc path.
bootsahi_install_backend() {
    local want="${BOOTSAHI_INSTALL_BACKEND:-fisherman}"
    case "$want" in
        fisherman | bootc) ;;
        *)
            log "unknown BOOTSAHI_INSTALL_BACKEND '$want' (use fisherman or bootc); refusing"
            return 1
            ;;
    esac
    [ "$1" = "apple-silicon" ] || want=fisherman
    printf '%s\n' "$want"
}

# bootc_preflight cfg: every refusal of this path that needs no disk access.
bootc_preflight() {
    local fs tool
    fs=$(jq -r '.filesystem' "$1")
    if [ "$fs" != "ext4" ]; then
        log "the bootc install backend supports ext4 only (got '$fs'); refusing"
        return 1
    fi
    for tool in podman skopeo mkfs.ext4 mount umount useradd chpasswd; do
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

# bootc_create_user cfg deploy var: the account in the composefs deployment.
bootc_create_user() {
    local cfg="$1" deploy="$2" var="$3"
    local user fullname password groups ids home
    user=$(jq -r '.user.username // empty' "$cfg")
    [ -n "$user" ] || return 0
    fullname=$(jq -r '.user.fullname // empty' "$cfg")
    password=$(jq -r '.user.password // empty' "$cfg")
    groups=$(jq -r '.user.groups // [] | join(",")' "$cfg")

    # No --create-home: the deployment has no /home to create it in.
    local args=(--root "$deploy" --no-create-home --shell /bin/bash)
    [ -z "$fullname" ] || args+=(--comment "$fullname")
    [ -z "$groups" ] || args+=(--groups "$groups")
    log "creating user $user"
    bootc_run useradd "${args[@]}" -- "$user" || return 1

    # reject_plaintext_password has already required a crypt hash. It goes on
    # stdin so that it is in no argv and no log.
    if [ -n "$password" ]; then
        printf '%s:%s\n' "$user" "$password" |
            chpasswd --root "$deploy" -e >>"$LOG_FILE" 2>&1 || return 1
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

# bootc_install cfg root esp deploy_ref
bootc_install() {
    local cfg="$1" root="$2" esp="$3" deploy_ref="$4"
    local src target_ref local_image=0 oci
    case "$deploy_ref" in containers-storage:*) local_image=1 ;; esac
    src=$(bootc_source_ref "$deploy_ref")
    target_ref=$(jq -r '.targetImgref' "$cfg")
    target_ref="${target_ref#containers-storage:}"
    target_ref="${target_ref#docker://}"

    BOOTC_SCRATCH=$(mktemp -d "${BOOTSAHI_SCRATCH_PARENT:-/var}/bootsahi-tmp.XXXXXX") || return 1
    oci="$BOOTC_SCRATCH/oci-cache"
    BOOTC_TARGET="$RUN_DIR/target"

    # Fetch and export first: a network failure then leaves the disk untouched.
    if [ "$local_image" = 0 ]; then
        bootc_pull "$src" || return 1
    fi
    # The composefs backend needs the raw OCI blobs.
    TMPDIR="$BOOTC_SCRATCH" bootc_run skopeo copy "containers-storage:$src" "oci:$oci" || return 1

    # What follows is written into the installed system, so the agent's umask
    # 077 must not apply to it.
    umask 022

    # Only the root is formatted. The ESP holds the Apple firmware and m1n1.
    bootc_run mkfs.ext4 -F -O verity "$root" || return 1
    mkdir -p "$BOOTC_TARGET" || return 1
    bootc_run mount -t ext4 "$root" "$BOOTC_TARGET" || return 1
    BOOTC_MOUNTED=1
    mkdir -p "$BOOTC_TARGET/boot/efi" || return 1
    bootc_run mount -t vfat "$esp" "$BOOTC_TARGET/boot/efi" || return 1

    local run=(run --rm --privileged --pid=host --network host
        --security-opt label=disable -v /dev:/dev -v /sys:/sys)
    if [ -d /sys/firmware/efi/efivars ]; then
        run+=(-v /sys/firmware/efi/efivars:/sys/firmware/efi/efivars)
    fi
    run+=(--tmpfs /var/tmp -v "$oci:/run/bootsahi/oci-cache:ro"
        --mount "type=bind,src=$BOOTC_TARGET,dst=/target,bind-propagation=rslave")
    bootc_run podman "${run[@]}" "$src" \
        bootc install to-filesystem --target-imgref "$target_ref" \
        --composefs-backend --source-imgref oci:/run/bootsahi/oci-cache \
        --bootloader systemd --skip-finalize /target || return 1

    local deploys=("$BOOTC_TARGET"/state/deploy/*/etc)
    if [ "${#deploys[@]}" != 1 ] || [ ! -d "${deploys[0]}" ]; then
        log "expected one composefs deployment under state/deploy; refusing"
        return 1
    fi
    local deploy="${deploys[0]%/etc}"
    jq -r '.hostname' "$cfg" >"$deploy/etc/hostname" || return 1
    bootc_create_user "$cfg" "$deploy" "$BOOTC_TARGET/state/os/default/var" || {
        log "user creation failed"
        return 1
    }
    bootc_copy_wifi "$deploy"

    bootc_run fstrim --quiet-unsupported "$BOOTC_TARGET" || log "warning: fstrim failed"
    umask 077
    bootc_cleanup
}
