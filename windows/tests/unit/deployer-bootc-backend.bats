#!/usr/bin/env bats
# deployer-bootc-backend.bats — the off-by-default `bootc install` path of the
# deployer (wootc.backend=bootc, docs/adr/0001). Every disk, container and
# account tool is a stub that records its arguments; nothing here installs.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    DEPLOY="$REPO_ROOT/payload/deployer/deploy.sh"
    export LIB="${WOOTC_DEPLOY_BOOTC_FILE:-$REPO_ROOT/payload/deployer/deploy-bootc.sh}"
    export T="$BATS_TEST_TMPDIR" CALLS="$BATS_TEST_TMPDIR/calls"
    export DEPLOYMENT="$T/target/ostree/deploy/default/deploy/abc123.0"
    export CFS_DEPLOYMENT="$T/target/state/deploy/abc123"
    export WOOTC_BOOTC_SCRATCH_PARENT="$T/scratch"
    mkdir -p "$T/scratch"
    : >"$CALLS"
    mkdir -p "$T/bin"
    local tool
    for tool in setfattr sfdisk mkfs.fat mkfs.ext4 mkfs.xfs mkfs.btrfs partprobe udevadm mount umount fstrim chown skopeo; do
        printf '#!/bin/sh\necho "%s $*" >>"$CALLS"\n' "$tool" >"$T/bin/$tool"
    done
    cat >>"$T/bin/sfdisk" <<'EOF'
cat >"$T/sfdisk.stdin"
EOF
    # podman run: leave behind the deployment bootc would create. A composefs
    # deployment has an etc and no /usr; the image's files are asked of podman.
    cat >"$T/bin/podman" <<'EOF'
#!/bin/sh
echo "podman $*" >>"$CALLS"
[ -z "${PODMAN_FAILS:-}" ] || exit 1
case "$*" in
    *" test -e /usr/share/zoneinfo/Europe/Berlin") exit 0 ;;
    *" test -e "*) exit 1 ;;
    *" cat /usr/share/systemd/kbd-model-map") echo 'de-latin1 de pc105 - -'; exit 0 ;;
    *--composefs-backend*)
        DEPLOYMENT=$CFS_DEPLOYMENT
        mkdir -p "$DEPLOYMENT/etc/skel"
        ;;
esac
if [ "$DEPLOYMENT" != "$CFS_DEPLOYMENT" ]; then
    mkdir -p "$DEPLOYMENT/etc/skel" "$DEPLOYMENT/usr/share/zoneinfo/Europe" "$T/target/ostree/deploy/default/var"
    : >"$DEPLOYMENT/usr/share/zoneinfo/Europe/Berlin"
fi
echo skel >"$DEPLOYMENT/etc/skel/.bashrc"
printf 'root:x:0:0::/root:/bin/bash\n' >"$DEPLOYMENT/etc/passwd"
printf 'root:x:0:\n%s' "${NO_WHEEL-wheel:x:10:}" >"$DEPLOYMENT/etc/group"
if [ -n "${VCONSOLE:-}" ]; then printf '%s\n' "$VCONSOLE" >"$DEPLOYMENT/etc/vconsole.conf"; fi
EOF
    # chroot <deployment> env PATH=... <command>
    cat >"$T/bin/chroot" <<'EOF'
#!/bin/sh
echo "chroot $*" >>"$CALLS"
root=$1
shift 3
case "$1" in
    useradd)
        for user; do :; done
        echo "$user:x:1000:1000::/var/home/$user:/bin/bash" >>"$root/etc/passwd"
        ;;
    chpasswd) cat >"$T/chpasswd.stdin" ;;
esac
EOF
    # SELinux labels: what is written offline has none (FILES_LABELLED=1: all
    # have one). A directory's label reads as its parent's after the copy.
    cat >"$T/bin/getfattr" <<'EOF'
#!/bin/sh
case "$*" in
    *--only-values*) printf 'system_u:object_r:etc_t:s0' ;;
    *) [ -n "${FILES_LABELLED:-}" ] || exit 1 ;;
esac
EOF
    # useradd and chpasswd --root <deployment>, as the composefs path runs them.
    cat >"$T/bin/useradd" <<'EOF'
#!/bin/sh
echo "useradd $*" >>"$CALLS"
[ -z "${USERADD_FAILS:-}" ] || exit 9
root=$2
for user; do :; done
echo "$user:x:1000:1000::/var/home/$user:/bin/bash" >>"$root/etc/passwd"
EOF
    cat >"$T/bin/chpasswd" <<'EOF'
#!/bin/sh
echo "chpasswd $*" >>"$CALLS"
cat >"$T/chpasswd.stdin"
EOF
    # cryptsetup: keeps what it got on stdin, by subcommand.
    cat >"$T/bin/cryptsetup" <<'EOF'
#!/bin/sh
echo "cryptsetup $*" >>"$CALLS"
[ "${CRYPT_FAILS:-}" != "$1" ] || exit 2
case "$1" in
    luksFormat | open) cat >"$T/$1.stdin" ;;
    luksUUID) echo 1111-2222 ;;
esac
EOF
    chmod +x "$T/bin/"*
    export PATH="$T/bin:$PATH"

    export LOOP_DEV=/dev/loop7 IMAGE=ghcr.io/tuna-os/yellowfin:gnome
    export SOURCE_IMAGE="$IMAGE" COMPOSEFS=0 BOOTLOADER=grub2 FILESYSTEM=xfs
    export LUKS_TYPE=none ROOTFS_SEALED=0 GENERIC_IMAGE=0 HOSTNAME=fishbox
    export VAULT_USER=alice VAULT_PASSWORD_HASH='$6$salt$SECRETHASH' VAULT_FULL_NAME='Alice Smith'
    export SETTINGS_JSON=$'"timezone": "Europe/Berlin",\n"locale": "de_DE.UTF-8",\n"keyboard": {"layout": "de"},'
    export WOOTC_BOOTC_TARGET="$T/target"
}

# install — bootc_install under the shell options of deploy.sh. `run` turns
# errexit off, so it gets a shell of its own.
install_bootc() {
    run bash -c '
        set -Eeuo pipefail
        log() { echo "log: $*"; }
        err() { echo "err: $*" >&2; }
        acquire_image() { echo "acquire_image $*" >>"$CALLS"; }
        source "$LIB"
        bootc_install
    '
}

# absent <extended regex> — no recorded call matches it. A bare `! grep` does
# not fail a bats test unless it is the last command.
absent() {
    if grep -qE -- "$1" "$CALLS"; then
        echo "unexpected call: $1"
        return 1
    fi
}

line_of() { grep -nF -- "$1" "$CALLS" | head -1 | cut -d: -f1; }

# backend_of <cmdline> — what deploy.sh reads and accepts from that cmdline.
backend_of() {
    printf '%s\n' "$1" >"$T/cmdline"
    bash -c '
        set -Eeuo pipefail
        err() { echo "err: $*" >&2; }
        source "$LIB"
        eval "$(sed -n "/^read_cmdline() {/,/^}/p" "$1")"
        eval "$(grep "^INSTALL_BACKEND=" "$1" | sed "s|)\"\$| \"\$2\")\"|")"
        bootc_check_backend "$INSTALL_BACKEND"
        echo "$INSTALL_BACKEND"
    ' _ "$DEPLOY" "$T/cmdline"
}

# dispatch <backend> — deploy.sh's own install step.
dispatch() {
    INSTALL_BACKEND="$1" RECIPE="$T/recipe.json" run bash -c '
        set -Eeuo pipefail
        phase() { :; }
        log() { :; }
        check_fault_injection() { :; }
        fisherman() { echo "fisherman $*"; }
        bootc_install() { echo bootc_install; }
        eval "$(sed -n "/^# ── Run fisherman/,/^LOOP_DEV=\"\"\$/p" "$1" | grep -v "^losetup")"
    ' _ "$DEPLOY"
}

@test "without wootc.backend the deployer runs fisherman on the recipe" {
    [ "$(backend_of 'wootc.image=x quiet')" = fisherman ]
    dispatch fisherman
    [ "$status" -eq 0 ]
    [ "$output" = "fisherman $T/recipe.json" ]
}

@test "wootc.backend=bootc runs the bootc path and not fisherman" {
    [ "$(backend_of 'wootc.backend=bootc')" = bootc ]
    dispatch bootc
    [ "$status" -eq 0 ]
    [ "$output" = bootc_install ]
}

@test "an unknown or empty wootc.backend is refused" {
    run backend_of 'wootc.backend=fishermand'
    [ "$status" -ne 0 ]
    [[ "$output" == *"fishermand"* ]]
    run backend_of 'wootc.backend='
    [ "$status" -ne 0 ]
}

@test "each unsupported case is refused before anything touches the disk" {
    local case
    for case in COMPOSEFS=1 BOOTLOADER=systemd FILESYSTEM=f2fs \
        LUKS_TYPE=tpm2-luks LUKS_TYPE=tpm2-luks-passphrase ROOTFS_SEALED=1; do
        : >"$CALLS"
        export "${case?}"
        install_bootc
        if [[ "$status" -eq 0 || "$output" != *"wootc.backend=bootc"*refusing* ]]; then
            echo "not refused: $case"
            return 1
        fi
        absent '^(sfdisk|mkfs|mount|podman|setfattr|cryptsetup)' || { echo "touched the disk: $case"; return 1; }
        export COMPOSEFS=0 BOOTLOADER=grub2 FILESYSTEM=xfs LUKS_TYPE=none ROOTFS_SEALED=0
    done
}

@test "the refusals run after the backend probe and before the recipe" {
    local probe check recipe
    probe=$(grep -n '^\[\[ "\$COMPOSEFS"  == auto \]\] && COMPOSEFS=0' "$DEPLOY" | cut -d: -f1)
    check=$(grep -n 'bootc_preflight' "$DEPLOY" | head -1 | cut -d: -f1)
    recipe=$(grep -n '^cat > "\$RECIPE"' "$DEPLOY" | cut -d: -f1)
    [ "$probe" -lt "$check" ]
    [ "$check" -lt "$recipe" ]
}

@test "the supported case partitions, formats and mounts as fisherman does for grub2" {
    install_bootc
    [ "$status" -eq 0 ]
    grep -qxF 'sfdisk --wipe=always /dev/loop7' "$CALLS"
    [ "$(cat "$T/sfdisk.stdin")" = 'label: gpt

size=2GiB, type=uefi, name="EFI-SYSTEM"
size=2GiB, type=linux, name="boot"
type=linux, name="root"' ]
    grep -qxF 'mkfs.fat -F32 -n EFI-SYSTEM /dev/loop7p1' "$CALLS"
    grep -qxF 'mkfs.ext4 -F -L boot /dev/loop7p2' "$CALLS"
    grep -qxF 'mkfs.xfs -f -L root /dev/loop7p3' "$CALLS"
    [ "$(line_of 'partprobe /dev/loop7')" -lt "$(line_of mkfs.fat)" ]
    [ "$(line_of "mount -t xfs /dev/loop7p3 $T/target")" -lt "$(line_of "mount -t ext4 /dev/loop7p2 $T/target/boot")" ]
    [ "$(line_of "mount -t ext4 /dev/loop7p2 $T/target/boot")" -lt "$(line_of "mount -t vfat /dev/loop7p1 $T/target/boot/efi")" ]
    [ "$(line_of "fstrim $T/target")" -lt "$(line_of "umount -R $T/target")" ]
}

@test "an ext4 root is formatted with verity" {
    export FILESYSTEM=ext4 ROOTFS_SEALED=1
    install_bootc
    [ "$status" -eq 0 ]
    grep -qxF 'mkfs.ext4 -F -L root -O verity /dev/loop7p3' "$CALLS"
    grep -qxF "mount -t ext4 /dev/loop7p3 $T/target" "$CALLS"
}

@test "a btrfs root is formatted and mounted by name, and /boot stays ext4" {
    export FILESYSTEM=btrfs
    install_bootc
    [ "$status" -eq 0 ]
    grep -qxF 'mkfs.btrfs -f -L root /dev/loop7p3' "$CALLS"
    grep -qxF 'mkfs.ext4 -F -L boot /dev/loop7p2' "$CALLS"
    grep -qxF "mount -t btrfs /dev/loop7p3 $T/target" "$CALLS"
    absent '^mkfs\.(xfs|ext4) .*p3'
}

@test "a sealed rootfs installs on btrfs, which has fs-verity" {
    export FILESYSTEM=btrfs ROOTFS_SEALED=1
    install_bootc
    [ "$status" -eq 0 ]
    grep -qxF 'mkfs.btrfs -f -L root /dev/loop7p3' "$CALLS"
}

@test "btrfs does not lift the other refusals" {
    export FILESYSTEM=btrfs
    local case
    for case in COMPOSEFS=1 BOOTLOADER=systemd LUKS_TYPE=tpm2-luks; do
        : >"$CALLS"
        export "${case?}"
        install_bootc
        [ "$status" -ne 0 ]
        [[ "$output" == *"wootc.backend=bootc"*refusing* ]]
        absent '^(sfdisk|mkfs|mount|podman)'
        export COMPOSEFS=0 BOOTLOADER=grub2 LUKS_TYPE=none
    done
}

@test "/boot and the ESP mountpoint get fisherman's boot_t label" {
    install_bootc
    [ "$status" -eq 0 ]
    local label='setfattr -n security.selinux -v system_u:object_r:boot_t:s0'
    # /boot after its filesystem is mounted, /boot/efi before the ESP covers it.
    [ "$(line_of "mount -t ext4 /dev/loop7p2")" -lt "$(line_of "$label $T/target/boot")" ]
    [ "$(line_of "$label $T/target/boot/efi")" -lt "$(line_of "mount -t vfat /dev/loop7p1")" ]
}

@test "a filesystem that refuses the label does not stop the install" {
    printf '#!/bin/sh\nexit 1\n' >"$T/bin/setfattr"
    install_bootc
    [ "$status" -eq 0 ]
}

@test "bootc installs from inside the local image and keeps the target writable" {
    install_bootc
    [ "$status" -eq 0 ]
    [ "$(line_of acquire_image)" -lt "$(line_of 'podman run')" ]
    absent '^podman pull'
    local run
    run=$(grep '^podman run' "$CALLS")
    [[ "$run" == *"--privileged --pid=host --network host"* ]]
    [[ "$run" == *"-v /var/lib/containers:/var/lib/containers -v /var/tmp:/var/tmp"* ]]
    [[ "$run" == *"src=$T/target,dst=/target,bind-propagation=rslave $IMAGE bootc install to-filesystem --target-imgref $IMAGE --skip-finalize /target" ]]
}

@test "a derived local image never becomes the update source; --generic-image is passed on" {
    export IMAGE=localhost/wootc-ntfs-injected:latest GENERIC_IMAGE=1
    install_bootc
    [ "$status" -eq 0 ]
    grep '^podman run' "$CALLS" |
        grep -qF "$IMAGE bootc install to-filesystem --target-imgref $SOURCE_IMAGE --generic-image --skip-finalize /target"
}

@test "the installed system gets the hostname, the wheel user and the Windows settings" {
    install_bootc
    [ "$status" -eq 0 ]
    [ "$(cat "$DEPLOYMENT/etc/hostname")" = fishbox ]
    grep -qF -- '--no-create-home --shell /bin/bash --groups wheel --comment Alice Smith -- alice' "$CALLS"
    [ "$(cat "$T/target/ostree/deploy/default/var/home/alice/.bashrc")" = skel ]
    grep -qxF 'Z /var/home/alice - alice alice -' "$DEPLOYMENT/etc/tmpfiles.d/wootc-home-alice.conf"
    [ "$(readlink "$DEPLOYMENT/etc/localtime")" = ../usr/share/zoneinfo/Europe/Berlin ]
    grep -qxF 'LANG=de_DE.UTF-8' "$DEPLOYMENT/etc/locale.conf"
    grep -qxF 'KEYMAP=de' "$DEPLOYMENT/etc/vconsole.conf"
    grep -qxF 'XKBLAYOUT=de' "$DEPLOYMENT/etc/vconsole.conf"
    grep -qF 'Option "XkbLayout" "de"' "$DEPLOYMENT/etc/X11/xorg.conf.d/00-keyboard.conf"
}

@test "the files written offline get their parent directory's SELinux label" {
    install_bootc
    [ "$status" -eq 0 ]
    local path
    for path in hostname locale.conf vconsole.conf localtime X11 X11/xorg.conf.d \
        X11/xorg.conf.d/00-keyboard.conf tmpfiles.d tmpfiles.d/wootc-home-alice.conf; do
        grep -qxF "setfattr -h -n security.selinux -v system_u:object_r:etc_t:s0 $DEPLOYMENT/etc/$path" "$CALLS" ||
            { echo "no label: $path"; return 1; }
    done
}

@test "a file that already has a label keeps it" {
    export FILES_LABELLED=1
    install_bootc
    [ "$status" -eq 0 ]
    absent '^setfattr -h'
}

@test "the printed recipe has neither the passphrase nor the password; the file keeps both" {
    local recipe="$T/recipe.json" printed
    echo '{"encryption":{"type":"luks","passphrase":"SECRETPASS"},"user":{"username":"alice","password":"SECRETHASH"}}' >"$recipe"
    cp "$recipe" "$recipe.orig"
    printed=$(RECIPE="$recipe" bash -c 'eval "$(grep "^jq .*\"\$RECIPE\"$" "$1")"' _ "$DEPLOY")
    [[ "$printed" != *SECRETPASS* && "$printed" != *SECRETHASH* ]]
    [[ "$printed" == *alice* ]]
    cmp "$recipe" "$recipe.orig"
}

@test "a recipe without a user or passphrase is printed as it is" {
    local printed
    echo '{"encryption":{"type":"none"}}' >"$T/recipe.json"
    printed=$(RECIPE="$T/recipe.json" bash -c 'eval "$(grep "^jq .*\"\$RECIPE\"$" "$1")"' _ "$DEPLOY")
    [ "$(jq -c . <<<"$printed")" = '{"encryption":{"type":"none"}}' ]
}

@test "the initramfs has getfattr for the labels" {
    grep -q 'setfattr getfattr ' "$REPO_ROOT/payload/deployer/Containerfile"
    grep -q 'setfattr getfattr ' "$REPO_ROOT/payload/deployer/module-setup.sh"
}

@test "the initramfs build fails without mkfs.btrfs" {
    sed -n '/^RUN for bin in wootc-json-check/,/; do/p' "$REPO_ROOT/payload/deployer/Containerfile" |
        grep -q ' mkfs\.btrfs '
}

@test "an image without a wheel group still gets the user, with a warning" {
    export NO_WHEEL=
    install_bootc
    [ "$status" -eq 0 ]
    grep -qF 'useradd --no-create-home --shell /bin/bash --comment Alice Smith -- alice' "$CALLS"
    absent '--groups'
    [[ "$output" == *"wheel"* ]]
}

@test "old XKB variant and model do not outlive the Windows layout" {
    export VCONSOLE=$'FONT=eurlatgr\nKEYMAP=us\nXKBLAYOUT=us\nXKBVARIANT=intl\n  XKBMODEL=pc105'
    install_bootc
    [ "$status" -eq 0 ]
    [ "$(cat "$DEPLOYMENT/etc/vconsole.conf")" = $'FONT=eurlatgr\nKEYMAP=de\nXKBLAYOUT=de' ]
}

@test "the console keymap matches rows that list several layouts or variants" {
    export SETTINGS_JSON='"keyboard": {"layout": "mk"},'
    export WOOTC_BOOTC_KBD_MAP="$T/kbd-model-map"
    printf '%s\n' 'mk-phon mk,us pc105 phonetic,basic -' 'mk-utf mk,us pc105 - terminate' \
        >"$WOOTC_BOOTC_KBD_MAP"
    install_bootc
    [ "$status" -eq 0 ]
    grep -qxF 'KEYMAP=mk-utf' "$DEPLOYMENT/etc/vconsole.conf"
}

@test "the console keymap is the image's name for the first layout" {
    export SETTINGS_JSON='"keyboard": {"layout": "gb,us"},'
    export WOOTC_BOOTC_KBD_MAP="$T/kbd-model-map"
    printf '# keymap layout model variant options\nuk gb pc105 - -\n' >"$WOOTC_BOOTC_KBD_MAP"
    install_bootc
    [ "$status" -eq 0 ]
    grep -qxF 'KEYMAP=uk' "$DEPLOYMENT/etc/vconsole.conf"
}

@test "a time zone the image does not have is left out, not fatal" {
    export SETTINGS_JSON='"timezone": "Mars/Olympus",'
    install_bootc
    [ "$status" -eq 0 ]
    [ ! -e "$DEPLOYMENT/etc/localtime" ]
    [[ "$output" == *"Mars/Olympus"* ]]
}

# recorded_ref <backend> — what deploy.sh writes to installed-image-ref, which
# first boot compares with the reference that the system boots.
recorded_ref() {
    mkdir -p "$T/root/etc/wootc"
    INSTALL_BACKEND="$1" DEPLOY_ROOT="$T/root" bash -c '
        set -Eeuo pipefail
        source "$LIB"
        eval "$(grep "etc/wootc/installed-image-ref\"\$" "$1")"
    ' _ "$DEPLOY"
    cat "$T/root/etc/wootc/installed-image-ref"
}

@test "first boot expects the reference that bootc made the system boot" {
    export IMAGE=localhost/wootc-ntfs-injected:latest
    install_bootc
    [ "$status" -eq 0 ]
    grep -qF -- "--target-imgref $SOURCE_IMAGE " "$CALLS"
    [ "$(recorded_ref bootc)" = "$SOURCE_IMAGE" ]
    # fisherman makes the system boot the image it was given.
    [ "$(recorded_ref fisherman)" = "$IMAGE" ]
}

@test "the password hash is in no argv and no log" {
    install_bootc
    [ "$status" -eq 0 ]
    [ "$(cat "$T/chpasswd.stdin")" = 'alice:$6$salt$SECRETHASH' ]
    absent SECRETHASH
    [[ "$output" != *SECRETHASH* ]]
}

@test "the recipe block gets no password hash on the bootc path" {
    grep -qF 'if [[ "$INSTALL_BACKEND" == fisherman && -n "$VAULT_USER" && -n "$VAULT_PASSWORD_HASH" ]]; then' "$DEPLOY"
}

@test "a failed bootc install stops the deploy and unmounts the target" {
    export PODMAN_FAILS=1
    install_bootc
    [ "$status" -ne 0 ]
    grep -qF "umount -R $T/target" "$CALLS"
    absent '^chroot'
}

@test "the initramfs check accepts a symlinked tool and also wants its target" {
    local file="$REPO_ROOT/payload/deployer/Containerfile" pattern list
    list=$(sed -n '/^RUN for bin in wootc-json-check/,/; do/p' "$file")
    [[ "$list" == *" gawk "* ]]
    [[ "$list" == *" setfattr "* ]]
    pattern=$(grep -A1 'timeout; do' "$file" | sed -n 's/.*grep -q[E]* "\([^"]*\)".*/\1/p')
    pattern=${pattern//'${bin}'/awk}
    echo 'lrwxrwxrwx 1 root root 4 Jan 1 00:00 usr/bin/awk -> gawk' | grep -qE "$pattern"
    echo '-rwxr-xr-x 1 root root 4 Jan 1 00:00 usr/bin/awk' | grep -qE "$pattern"
}

@test "deploy-bootc.sh is sourced by deploy.sh and shipped in the initramfs" {
    grep -Fxq 'source "${WOOTC_DEPLOY_BOOTC_FILE:-/usr/libexec/wootc-deploy-bootc.sh}"' "$DEPLOY"
    grep -Fxq 'COPY payload/deployer/deploy-bootc.sh /usr/libexec/wootc-deploy-bootc.sh' "$REPO_ROOT/payload/deployer/Containerfile"
    grep -Fq 'wootc-deploy-bootc.sh' <(grep 'for module in wootc-initramfs-lib.sh' "$REPO_ROOT/payload/deployer/Containerfile")
    grep -Fxq '    inst_simple /usr/libexec/wootc-deploy-bootc.sh' "$REPO_ROOT/payload/deployer/module-setup.sh"
}

composefs() {
    export COMPOSEFS=1 BOOTLOADER=systemd FILESYSTEM=ext4 ROOTFS_SEALED=1
    export IMAGE=ghcr.io/projectbluefin/dakota:stable SOURCE_IMAGE=ghcr.io/projectbluefin/dakota:stable
}

@test "composefs with systemd-boot installs on ext4 and on btrfs" {
    local fs
    for fs in ext4 btrfs; do
        : >"$CALLS"
        rm -rf "$T/target"
        composefs
        export FILESYSTEM=$fs
        install_bootc
        [ "$status" -eq 0 ] || { echo "$fs: $output"; return 1; }
        grep -q "^mkfs.$fs .* /dev/loop7p2$" "$CALLS"
    done
}

@test "composefs refuses xfs, LUKS and an offline bundle before it touches the disk" {
    local case
    for case in FILESYSTEM=xfs LUKS_TYPE=luks-passphrase LUKS_TYPE=tpm2-luks \
        LUKS_TYPE=tpm2-luks-passphrase WOOTC_OFFLINE=1; do
        : >"$CALLS"
        composefs
        export LUKS_TYPE=none WOOTC_OFFLINE=0
        export "${case?}"
        install_bootc
        [ "$status" -ne 0 ] || { echo "not refused: $case"; return 1; }
        [[ "$output" == *"wootc.backend=bootc"*refusing* ]]
        absent '^(sfdisk|mkfs|mount|podman|skopeo|setfattr|cryptsetup)'
    done
}

@test "an offline ostree install is not refused" {
    export WOOTC_OFFLINE=1
    install_bootc
    [ "$status" -eq 0 ]
}

@test "composefs has two partitions: the ESP and the root, mounted at /boot/efi" {
    composefs
    install_bootc
    [ "$status" -eq 0 ]
    [ "$(cat "$T/sfdisk.stdin")" = 'label: gpt

size=2GiB, type=uefi, name="EFI-SYSTEM"
type=4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709, name="root"' ]
    grep -qxF 'mkfs.ext4 -F -L root -O verity /dev/loop7p2' "$CALLS"
    absent 'loop7p3|-L boot'
    [ "$(line_of "mount -t ext4 /dev/loop7p2 $T/target")" -lt "$(line_of "mount -t vfat /dev/loop7p1 $T/target/boot/efi")" ]
}

@test "composefs exports the image to an OCI layout and passes bootc its flags" {
    composefs
    install_bootc
    [ "$status" -eq 0 ]
    local oci
    oci=$(sed -n "s|^skopeo copy containers-storage:$IMAGE oci:||p" "$CALLS")
    [[ "$oci" == "$T/scratch/"* ]]
    [ ! -e "$oci" ]
    [ "$(line_of 'skopeo copy')" -lt "$(line_of sfdisk)" ]
    grep '^podman run' "$CALLS" |
        grep -qF -- "$IMAGE bootc install to-filesystem --target-imgref $SOURCE_IMAGE --composefs-backend --source-imgref oci:$oci --bootloader systemd --skip-finalize /target"
}

@test "composefs configures the deployment under state/deploy and its var" {
    composefs
    install_bootc
    [ "$status" -eq 0 ]
    local dep="$CFS_DEPLOYMENT"
    [ "$(cat "$dep/etc/hostname")" = fishbox ]
    grep -qxF "useradd --root $dep --no-create-home --shell /bin/bash --groups wheel --comment Alice Smith -- alice" "$CALLS"
    grep -qxF "chpasswd --root $dep -e" "$CALLS"
    absent '^chroot'
    absent SECRETHASH
    [ "$(cat "$T/target/state/os/default/var/home/alice/.bashrc")" = skel ]
    grep -qxF 'Z /var/home/alice - alice alice -' "$dep/etc/tmpfiles.d/wootc-home-alice.conf"
    [ "$(readlink "$dep/etc/localtime")" = ../usr/share/zoneinfo/Europe/Berlin ]
    grep -qxF 'LANG=de_DE.UTF-8' "$dep/etc/locale.conf"
    grep -qxF 'KEYMAP=de-latin1' "$dep/etc/vconsole.conf"
    [ ! -e "$dep/usr" ]
}

@test "composefs leaves out a time zone the image does not have" {
    composefs
    export SETTINGS_JSON='"timezone": "Mars/Olympus",'
    install_bootc
    [ "$status" -eq 0 ]
    [ ! -e "$CFS_DEPLOYMENT/etc/localtime" ]
    [[ "$output" == *"Mars/Olympus"* ]]
}

@test "composefs fails the deploy when the user cannot be created" {
    composefs
    export USERADD_FAILS=1
    install_bootc
    [ "$status" -ne 0 ]
    grep -qF "umount -R $T/target" "$CALLS"
}

@test "the initramfs build fails without useradd and chpasswd" {
    sed -n '/^RUN for bin in wootc-json-check/,/; do/p' "$REPO_ROOT/payload/deployer/Containerfile" |
        grep -q ' useradd chpasswd '
}

luks() {
    export LUKS_TYPE=luks-passphrase LUKS_PASSPHRASE='SECRETPASS with space'
}

@test "a passphrase root: LUKS on p3, the filesystem on the mapper, ESP and /boot plain" {
    luks
    install_bootc
    [ "$status" -eq 0 ] || { echo "$output"; return 1; }
    grep -qxF 'cryptsetup luksFormat --batch-mode --type=luks2 --key-file=- /dev/loop7p3' "$CALLS"
    grep -qxF 'cryptsetup open --key-file=- --allow-discards --persistent /dev/loop7p3 wootc-bootc-root' "$CALLS"
    grep -qxF 'mkfs.xfs -f -L root /dev/mapper/wootc-bootc-root' "$CALLS"
    grep -qxF "mount -t xfs /dev/mapper/wootc-bootc-root $T/target" "$CALLS"
    grep -qxF 'mkfs.fat -F32 -n EFI-SYSTEM /dev/loop7p1' "$CALLS"
    grep -qxF 'mkfs.ext4 -F -L boot /dev/loop7p2' "$CALLS"
    absent '^(mkfs\.[a-z0-9]+|mount) .*loop7p3'
    [ "$(line_of "umount -R $T/target")" -lt "$(line_of 'cryptsetup close wootc-bootc-root')" ]
}

@test "bootc gets the karg that unlocks the container as /dev/mapper/root" {
    luks
    install_bootc
    [ "$status" -eq 0 ]
    grep '^podman run' "$CALLS" | grep -qF -- '--karg rd.luks.name=1111-2222=root --skip-finalize /target'
}

@test "the disk passphrase goes on stdin and into no argv and no log" {
    luks
    install_bootc
    [ "$status" -eq 0 ]
    [ "$(cat "$T/luksFormat.stdin")" = "$LUKS_PASSPHRASE" ]
    [ "$(cat "$T/open.stdin")" = "$LUKS_PASSPHRASE" ]
    absent SECRETPASS
    [[ "$output" != *SECRETPASS* ]]
}

@test "the mapper is closed after a failure, after the target is unmounted" {
    luks
    export PODMAN_FAILS=1
    install_bootc
    [ "$status" -ne 0 ]
    [ "$(line_of "umount -R $T/target")" -lt "$(line_of 'cryptsetup close wootc-bootc-root')" ]
}

@test "a mapper that does not open, or has no UUID, stops the install" {
    luks
    export CRYPT_FAILS=open
    install_bootc
    [ "$status" -ne 0 ]
    absent '^(mount|podman)|^cryptsetup close|mkfs\.xfs'
    : >"$CALLS"
    export CRYPT_FAILS=luksUUID
    install_bootc
    [ "$status" -ne 0 ]
    absent '^podman run'
    grep -qxF 'cryptsetup close wootc-bootc-root' "$CALLS"
}

@test "a mapper that does not close fails the deploy" {
    luks
    export CRYPT_FAILS=close
    install_bootc
    [ "$status" -ne 0 ]
}

@test "an unencrypted install never calls cryptsetup and adds no karg" {
    install_bootc
    [ "$status" -eq 0 ]
    absent '^cryptsetup|--karg'
}
