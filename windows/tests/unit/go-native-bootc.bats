#!/usr/bin/env bats
# go-native-bootc.bats — the off-by-default `bootc install` path of graduate
# (WOOTC_GN_BACKEND=bootc, docs/adr/0001). Every disk, container and account
# tool is a stub that records its arguments; nothing here installs.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    export GN="$REPO_ROOT/payload/migration/wootc-go-native"
    export T="$BATS_TEST_TMPDIR" CALLS="$BATS_TEST_TMPDIR/calls" BIN="$BATS_TEST_TMPDIR/bin"
    export DEP="$T/mnt/ostree/deploy/default/deploy/abc.0"
    mkdir -p "$BIN" "$T/host"
    : >"$CALLS"

    local tool
    for tool in sfdisk partprobe udevadm mkfs.fat mkfs.ext4 mkfs.xfs mkfs.btrfs umount fstrim \
        setfattr truncate rsync chown chmod skopeo setfiles; do
        stub "$tool" 'true'
    done
    # Only below the test directory: the staged install also names /var and /run.
    stub mkdir 'for a; do case "$a" in "$T"*) /usr/bin/mkdir -p "$a" ;; esac; done'
    stub mount 'true'
    stub df 'case "$*" in *avail*) printf "Avail\n%s\n" $((500 << 30)) ;; *) printf "Used\n1M\n" ;; esac'
    stub blockdev 'echo "${SIZE:-$((64 << 30))}"'
    stub lsblk 'case "$*" in
        *"-dnro TYPE"*) echo "${DISKTYPE:-disk}" ;;
        *TYPE,MOUNTPOINT*) printf "%b\n" "${ROWS:-disk\npart}" ;;
        *PATH,SIZE,TYPE*) printf "/dev/fake1 100 part\n/dev/fake3 900 part\n" ;;
        *PATH,TYPE*) printf "/dev/fake1 part\n" ;;
    esac'
    stub blkid 'echo 1234-abcd'
    stub efibootmgr 'case "$1" in -v) echo "Boot0007* TunaOS HD(1,GPT,1234-abcd)" ;; esac'
    stub flatpak 'case "$1" in list) printf "%s" "${APPS:-}" ;; esac'
    stub getent 'echo "alice:x:1001:1001:Alice Smith,,,:/var/home/alice:/bin/bash"'
    # deployment: what an install leaves on the new disk.
    cat >"$BIN/deployment" <<'EOF'
#!/bin/bash
/usr/bin/mkdir -p "$DEP/etc/skel" "$DEP/etc/selinux/targeted/contexts/files" "$T/mnt/ostree/deploy/default/var"
: >"$DEP/etc/selinux/targeted/contexts/files/file_contexts"
echo "root:x:0:0::/root:/bin/bash" >"$DEP/etc/passwd"
echo "wheel:x:10:" >"$DEP/etc/group"
EOF
    /usr/bin/chmod +x "$BIN/deployment"
    stub fisherman '[ "$1" = validate ] || "$BIN/deployment"'
    # podman: the probe of the pulled image answers IMAGE_PROBE; `run … bootc`
    # leaves the deployment that bootc would create.
    stub podman 'case "$*" in
        "image exists"*) exit 1 ;;
        *" probe "*) echo "${IMAGE_PROBE-GRUB}" ;;
        *"install to-filesystem"*)
            [ -z "${BOOTC_FAILS:-}" ] || exit 1
            [ -n "${NO_DEPLOYMENT:-}" ] || "$BIN/deployment" ;;
    esac'
    stub chroot 'root=$1; shift 3
        case "$1" in
            useradd) for u; do :; done; echo "$u:x:1000:1000::/var/home/$u:/bin/bash" >>"$root/etc/passwd" ;;
            chpasswd) cat >"$T/chpasswd.stdin" ;;
        esac'
    # The staged child is a new process; it needs the stubs again, because
    # wootc-go-native puts the system directories first in PATH.
    cat >"$BIN/gn-self" <<'EOF'
#!/bin/bash
source "$GN"
PATH="$BIN:$PATH"
GN_SELF="$GN"
shift
cmd_staged_install "$@"
EOF
    chmod +x "$BIN/gn-self"

    # This system: an ostree boot of a grub2 image.
    echo 'BOOT_IMAGE=/vmlinuz ostree=/ostree/boot.1/default/abc/0 rw' >"$T/cmdline"
    mkdir -p "$T/root/usr/lib/bootupd/updates/EFI/fedora" "$T/root/usr/lib/ostree"
    : >"$T/root/usr/lib/bootupd/updates/EFI/fedora/grubx64.efi"
    mkdir -p "$T/etc/NetworkManager/system-connections" "$T/flatpak/app"
    echo fishbox >"$T/etc/hostname"
    ln -s /usr/share/zoneinfo/Europe/Berlin "$T/etc/localtime"
    echo 'LANG=de_DE.UTF-8' >"$T/etc/locale.conf"
    printf 'KEYMAP=de-nodeadkeys\nXKBLAYOUT=de\nXKBVARIANT=nodeadkeys\n' >"$T/etc/vconsole.conf"
    echo secret >"$T/etc/NetworkManager/system-connections/home.nmconnection"
    command chmod 0600 "$T/etc/NetworkManager/system-connections/home.nmconnection"
    echo 'alice:$6$salt$SECRETHASH:1::::::' >"$T/shadow"
    printf 'SOURCE_IMAGE_REF=ghcr.io/tuna-os/yellowfin:gnome\nSOURCE_FILESYSTEM=xfs\n' >"$T/host.conf"

    export WOOTC_GN_HOSTCONF="$T/host.conf" WOOTC_GN_CMDLINE="$T/cmdline" WOOTC_GN_ROOT="$T/root"
    export WOOTC_GN_ETC="$T/etc" WOOTC_GN_SHADOW="$T/shadow" WOOTC_GN_FLATPAK_DIR="$T/flatpak"
    export WOOTC_GN_HOST_DIR="$T/host" WOOTC_GN_RECIPE="$T/recipe.json"
    export WOOTC_GN_MNT="$T/mnt" WOOTC_GN_TARGET_MNT="$T/target"
    export WOOTC_GN_BACKEND=bootc
}

# stub <name> <body>: records "<name> <args>", then runs the body.
stub() {
    printf '#!/bin/bash\necho "%s $*" >>"$CALLS"\n%s\n' "$1" "$2" >"$BIN/$1"
    /usr/bin/chmod +x "$BIN/$1"
}

graduate() {
    run bash -c '
        source "$GN"
        PATH="$BIN:$PATH"
        GN_SELF="$BIN/gn-self"
        DISK=/dev/windows
        gn_is_block() { true; }
        graduate_to_disk_execute /dev/fake
    '
    echo "$output"
    cat "$CALLS"
}

line_of() { grep -nF -- "$1" "$CALLS" | head -1 | cut -d: -f1; }

absent() {
    if grep -qE -- "$1" "$CALLS"; then
        echo "unexpected call: $1"
        return 1
    fi
}

# refused <message>: it failed, and nothing was pulled or written.
refused() {
    [ "$status" -ne 0 ]
    [[ "$output" == *"$1"* ]]
    absent '^(podman pull|sfdisk|mkfs|truncate|fisherman)'
}

@test "the default backend still runs fisherman with a recipe, and no bootc" {
    unset WOOTC_GN_BACKEND
    graduate
    [ "$status" -eq 0 ]
    grep -qxF "fisherman validate $T/recipe.json" "$CALLS"
    grep -qxF "fisherman $T/recipe.json" "$CALLS"
    absent '^sfdisk|install to-filesystem'
}

@test "an unknown backend is refused" {
    export WOOTC_GN_BACKEND=Bootc
    graduate
    refused "unknown WOOTC_GN_BACKEND"
}

@test "an unknown backend is refused on a dry run too" {
    WOOTC_GN_BACKEND=other WOOTC_GN_DISK=/dev/sda WOOTC_GN_NTFS=/dev/sda2 \
        run bash "$GN" migrate --dual-boot
    [ "$status" -ne 0 ]
    [[ "$output" == *"unknown WOOTC_GN_BACKEND"* ]]
}

@test "bootc partitions the disk and installs inside the image, without fisherman or a recipe" {
    graduate
    [ "$status" -eq 0 ]
    absent '^fisherman'
    [ ! -e "$T/recipe.json" ]
    [ "$(line_of 'podman pull')" -lt "$(line_of 'sfdisk')" ]
    grep -qxF "sfdisk --wipe=always /dev/fake" "$CALLS"
    grep -qxF "mkfs.fat -F32 -n EFI-SYSTEM /dev/fake1" "$CALLS"
    grep -qxF "mkfs.ext4 -F -L boot /dev/fake2" "$CALLS"
    grep -qxF "mkfs.xfs -f -L root /dev/fake3" "$CALLS"
    local run
    run=$(grep 'install to-filesystem' "$CALLS")
    [[ "$run" == *"-v /var/fisherman-tmp/var-tmp:/var/tmp "* ]]
    [[ "$run" == *"ghcr.io/tuna-os/yellowfin:gnome bootc install to-filesystem --target-imgref ghcr.io/tuna-os/yellowfin:gnome --skip-finalize /target" ]]
    # The staged child's own cleanup.
    grep -qxF "umount -R /var/fisherman-tmp" "$CALLS"
}

@test "bootc carries the account, settings, network profiles and Flatpaks" {
    export APPS=$'org.mozilla.firefox\n'
    echo app >"$T/flatpak/app/marker"
    graduate
    [ "$status" -eq 0 ]
    [ "$(cat "$DEP/etc/hostname")" = fishbox ]
    grep -q "useradd --no-create-home --shell /bin/bash --groups wheel --comment Alice Smith -- alice" "$CALLS"
    [ "$(cat "$T/chpasswd.stdin")" = 'alice:$6$salt$SECRETHASH' ]
    absent 'SECRETHASH'
    [[ "$output" != *SECRETHASH* ]]
    grep -qx 'LANG=de_DE.UTF-8' "$DEP/etc/locale.conf"
    grep -qx 'KEYMAP=de-nodeadkeys' "$DEP/etc/vconsole.conf"
    grep -qx 'XKBVARIANT=nodeadkeys' "$DEP/etc/vconsole.conf"
    grep -q 'Option "XkbVariant" "nodeadkeys"' "$DEP/etc/X11/xorg.conf.d/00-keyboard.conf"
    [ "$(readlink "$DEP/etc/localtime")" = ../usr/share/zoneinfo/Europe/Berlin ] ||
        [[ "$output" == *"no time zone Europe/Berlin"* ]]
    [ "$(stat -c %a "$DEP/etc/NetworkManager/system-connections/home.nmconnection")" = 600 ]
    [ -f "$T/mnt/ostree/deploy/default/var/lib/flatpak/app/marker" ]
    grep -qx "chown -R 1000:1000 $T/mnt/ostree/deploy/default/var/home/alice" "$CALLS"
    grep -qx 'efibootmgr -n 0007' "$CALLS"
}

@test "bootc creates a UEFI entry outside BootOrder when none names the new ESP" {
    stub efibootmgr 'case "$1" in
        -C) : >"$T/created" ;;
        -v) [ ! -e "$T/created" ] || echo "Boot0009* TunaOS HD(1,GPT,1234-abcd)" ;;
    esac'
    /usr/bin/mkdir -p "$T/target/EFI/fedora"
    : >"$T/target/EFI/fedora/shimx64.efi"
    graduate
    [ "$status" -eq 0 ]
    grep -qxF 'efibootmgr -C -d /dev/fake -p 1 -L TunaOS -l \EFI\fedora\shimx64.efi' "$CALLS"
    grep -qx 'efibootmgr -n 0009' "$CALLS"
}

@test "bootc unmounts the target and the scratch when the install fails" {
    export BOOTC_FAILS=1
    graduate
    [ "$status" -ne 0 ]
    grep -qxF "umount -R $T/target" "$CALLS"
    grep -qxF "umount -R /var/fisherman-tmp" "$CALLS"
}

@test "bootc unmounts the new disk when a step after the install fails" {
    stub chroot 'exit 9'
    graduate
    [ "$status" -ne 0 ]
    [ "$(grep -cxF "mount /dev/fake3 $T/mnt" "$CALLS")" -eq 1 ]
    grep -qxF "umount -R $T/mnt" "$CALLS"
    absent '^efibootmgr -n'
}

@test "bootc says so, and unmounts, when the install left no deployment" {
    export NO_DEPLOYMENT=1
    graduate
    [ "$status" -ne 0 ]
    [[ "$output" == *"no ostree deployment"* ]]
    grep -qxF "umount -R $T/mnt" "$CALLS"
}

@test "deploy.sh installs the bootc helpers where the installed wootc-go-native finds them" {
    local deploy="$REPO_ROOT/payload/deployer/deploy.sh"
    export DEPLOY_ROOT="$T/installed"
    mkdir -p "$T/migration"
    cp "$GN" "$T/migration/wootc-go-native"
    : >"$T/fisherman"
    # deploy.sh's own install step: mig_opt, then the Phase 3 files.
    {
        sed -n '/^    mig_opt() {/,/^    }/p' "$deploy"
        sed -n '/install .*\/usr\/bin\/fisherman /,/mig_opt 755 wootc-go-native-gui /p' "$deploy"
    } | sed "s#/usr/lib/wootc/migration#$T/migration#g; s#/usr/bin/fisherman#$T/fisherman#g" >"$T/install.sh"
    WOOTC_DEPLOY_BOOTC_FILE="$REPO_ROOT/payload/deployer/deploy-bootc.sh" \
        bash -euo pipefail -c 'log() { :; }; source "$T/install.sh"'
    run bash -c 'source "$DEPLOY_ROOT/var/usrlocal/bin/wootc-go-native"
        gn_load_bootc_lib && declare -F bootc_partition'
    echo "$output"
    [ "$status" -eq 0 ]
}

@test "bootc refuses composefs before any pull or write" {
    echo 'composefs=abc rw' >"$T/cmdline"
    graduate
    refused "does not support composefs"
}

@test "bootc refuses a system it cannot tell is ostree" {
    echo 'root=UUID=1 rw' >"$T/cmdline"
    graduate
    refused "cannot tell that this is an ostree system"
}

@test "bootc refuses systemd-boot" {
    echo BOOTLOADER=systemd >>"$T/host.conf"
    graduate
    refused "does not support the bootloader"
}

@test "bootc refuses an image without grub from bootupd" {
    rm -r "$T/root/usr/lib/bootupd"
    graduate
    refused "needs an image with grub2"
}

@test "bootc refuses a sealed image on xfs" {
    printf '[composefs]\nenabled = yes\n' >"$T/root/usr/lib/ostree/prepare-root.conf"
    graduate
    refused "sealed image on xfs"
}

@test "bootc refuses an image reference that cannot be the update source" {
    echo 'SOURCE_IMAGE_REF=localhost/injected:latest' >"$T/host.conf"
    graduate
    refused "cannot be the update source"
}

@test "bootc refuses an account whose password hash it cannot read" {
    : >"$T/shadow"
    graduate
    refused "cannot read a password hash"
}

@test "bootc says why when there is no shadow file to read" {
    rm "$T/shadow"
    graduate
    refused "cannot read a password hash"
}

@test "bootc refuses when it cannot tell which disk is Windows" {
    # uutils readlink (Ubuntu's coreutils) resolves "" to the working
    # directory and succeeds; GNU readlink fails. Stand in for the former.
    stub readlink '[ -n "${!#}" ] || { pwd; exit 0; }; exec /usr/bin/readlink "$@"'
    run bash -c 'source "$GN"; PATH="$BIN:$PATH"; gn_is_block() { true; }; DISK=; graduate_to_disk_execute /dev/fake'
    refused "cannot tell which disk is Windows"
}

@test "bootc refuses a target that is not a block device" {
    run bash -c 'source "$GN"; DISK=/dev/windows; graduate_to_disk_execute "$T/etc/hostname"'
    refused "not a block device"
}

@test "bootc refuses a link to the Windows disk" {
    : >"$T/windows"
    ln -s "$T/windows" "$T/by-id"
    run bash -c 'source "$GN"; gn_is_block() { true; }; DISK="$T/windows"; graduate_to_disk_execute "$T/by-id"'
    refused "onto the Windows disk"
}

@test "bootc refuses a partition" {
    export DISKTYPE=part
    graduate
    refused "not a whole disk"
}

@test "bootc refuses a target under 50 GiB" {
    export SIZE=$(( (50 << 30) - 1 ))
    graduate
    refused "under the 50 GiB minimum"
}

@test "bootc refuses a mounted target" {
    export ROWS='disk\npart /mnt/data'
    graduate
    refused "mounted or in use"
}

@test "bootc refuses a target with a mapper on it" {
    export ROWS='disk\npart\ncrypt'
    graduate
    refused "mounted or in use"
}

@test "bootc asks the pulled image too, and writes nothing to the disk when it differs" {
    export IMAGE_PROBE=
    graduate
    [ "$status" -ne 0 ]
    absent '^(sfdisk|mkfs\.fat)|install to-filesystem'
}
