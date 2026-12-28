#!/usr/bin/env bats
# The small startup initramfs (ADR 0007, slice (a)). CI builds the real image;
# these tests run the parts that need no build: the dracut module, the
# Containerfile's build-and-check instruction and the CI size step, each with
# the outside commands replaced by stubs.

# The drivers for the Enter key of the restart offer, by module file name.
KEYBOARD="usbhid hid-generic i8042 atkbd hyperv-keyboard hid-hyperv virtio_input
    hid-logitech-dj"

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    MODULE="$REPO_ROOT/payload/deployer/stage1-module-setup.sh"
    CONTAINERFILE="$REPO_ROOT/payload/deployer/Containerfile"
    WORKFLOW="$REPO_ROOT/../.github/workflows/windows-ci.yml"
    STUBS="$BATS_TEST_TMPDIR/bin"
    LIST="$BATS_TEST_TMPDIR/lsinitrd.txt"
    mkdir -p "$STUBS"
}

# The RUN instruction that builds the small image, as the shell receives it.
stage1_run() {
    awk '
        /^[[:space:]]*#/ { next }
        !on && /^RUN / { on = 1; buf = ""; sub(/^RUN /, "") }
        on {
            cont = sub(/\\$/, "")
            buf = buf $0 (cont ? " " : "")
            if (!cont) { on = 0; if (buf ~ /\/out\/stage1-initramfs\.img/) print buf }
        }' "$CONTAINERFILE"
}

# A listing of a good image, in lsinitrd's form. $1 drops matching lines.
good_listing() {
    local f
    {
        for f in bash mount umount udevadm blkid cat stat mkdir cp rm sha256sum \
            cpio zstd gzip xz lz4 dd switch_root od sleep; do
            echo "-rwxr-xr-x 1 root root 1 Jan 1 00:00 usr/bin/$f"
        done
        echo "lrwxrwxrwx 1 root root 4 Jan 1 00:00 usr/bin/sh -> bash"
        echo "lrwxrwxrwx 1 root root 11 Jan 1 00:00 usr/sbin/modprobe -> ../bin/kmod"
        echo "-rwxr-xr-x 1 root root 1 Jan 1 00:00 usr/lib/dracut/skipcpio"
        echo "-rwxr-xr-x 1 root root 1 Jan 1 00:00 usr/lib/systemd/systemd-udevd"
        for f in ntfs3 nvme ahci sd_mod $KEYBOARD; do
            echo "-rw-r--r-- 1 root root 1 Jan 1 00:00 usr/lib/modules/1/kernel/x/$f.ko.xz"
        done
    } | grep -vE -- "${1:-^$}" > "$LIST"
}

run_build() {
    printf '#!/bin/sh\nexit 0\n' > "$STUBS/dracut"
    # lsinitrd <image> lists it; lsinitrd -f init <image> prints that file.
    printf '#!/bin/sh\nif [ "$1" = -f ]; then cat "%s"; else cat "%s"; fi\n' \
        "${INIT_IN_IMAGE:-$REPO_ROOT/payload/deployer/stage1-init.sh}" "$LIST" > "$STUBS/lsinitrd"
    printf '#!/bin/sh\necho "${MODINFO_ANSWER:-/lib/modules/1/x.ko.xz}"\n' > "$STUBS/modinfo"
    printf '#!/bin/sh\nexit 0\n' > "$STUBS/chmod"
    chmod +x "$STUBS"/*
    local script
    script="$(stage1_run)"
    [ -n "$script" ] || return 99
    PATH="$STUBS:$PATH" run sh -c "$script"
}

@test "the small image build accepts an image with everything in it" {
    good_listing
    run_build
    [ "$status" -eq 0 ]
}

@test "the small image build fails without a required tool or ntfs3" {
    local missing
    for missing in bash /sh mount umount udevadm blkid modprobe stat cp sha256sum \
        cpio zstd gzip xz lz4 switch_root od sleep udevd skipcpio ntfs3 nvme; do
        case "$missing" in
            /sh) good_listing '/sh -> ' ;;
            skipcpio) good_listing 'skipcpio$' ;;
            udevd) good_listing 'systemd-udevd$' ;;
            ntfs3 | nvme) good_listing "/$missing\.ko" ;;
            *) good_listing "bin/$missing( -> .*)?\$" ;;
        esac
        run_build
        [ "$status" -ne 0 ] || { echo "build passed without $missing"; return 1; }
        [[ "$output" == *FATAL* ]]
    done
}

@test "the small image build fails without a keyboard driver" {
    local module
    for module in $KEYBOARD; do
        good_listing "/$module\.ko"
        run_build
        [ "$status" -ne 0 ] || { echo "build passed without $module"; return 1; }
        [[ "$output" == *"FATAL: keyboard driver $module "* ]]
    done
}

@test "a keyboard driver built into the kernel need not be in the image" {
    good_listing '/(usbhid|i8042|atkbd)\.ko'
    MODINFO_ANSWER='(builtin)' run_build
    [ "$status" -eq 0 ]
}

@test "the small image build fails if /init is not the stage script" {
    good_listing
    echo "#!/bin/sh" > "$BATS_TEST_TMPDIR/dracut-init"
    INIT_IN_IMAGE="$BATS_TEST_TMPDIR/dracut-init" run_build
    [ "$status" -ne 0 ]
    [[ "$output" == *FATAL* ]]
}

@test "a storage driver built into the kernel need not be in the image" {
    good_listing '/nvme\.ko'
    MODINFO_ANSWER='(builtin)' run_build
    [ "$status" -eq 0 ]
}

@test "the small image build fails if the deployer's installer tools are in it" {
    local tool
    for tool in podman skopeo fisherman; do
        good_listing
        echo "-rwxr-xr-x 1 root root 1 Jan 1 00:00 usr/bin/$tool" >> "$LIST"
        run_build
        [ "$status" -ne 0 ] || { echo "build passed with $tool"; return 1; }
        [[ "$output" == *FATAL* ]]
    done
}

@test "the small module is in an image only when it is asked for by name" {
    # 255: a --no-hostonly build such as the deployer's must not pick it up.
    run bash -c 'source "$1"; check' _ "$MODULE"
    [ "$status" -eq 255 ]
}

@test "the small module installs ntfs3 and no network or installer tools" {
    run bash -c '
        inst_multiple() { printf "%s\n" "$@"; }
        inst() { echo "$1"; }
        instmods() { printf "%s\n" "$@"; }
        dracutbasedir=/usr/lib/dracut moddir=/module initdir=$2
        inst_simple() { echo "$1"; }
        chmod() { :; }
        source "$1"
        depends; installkernel; install' _ "$MODULE" "$BATS_TEST_TMPDIR"
    [ "$status" -eq 0 ]
    grep -qx ntfs3 <<<"$output"
    grep -qx udev-rules <<<"$output"
    local module
    for module in $KEYBOARD; do
        grep -qx -- "$module" <<<"$output" || { echo "no $module"; return 1; }
    done
    # Named drivers only, so that the image stays small.
    run grep -E '=drivers/(hid|input|usb)' <<<"$output"
    [ "$status" -ne 0 ]
    run grep -E 'network|podman|skopeo|fisherman|wootc-deploy|curl|NetworkManager' <<<"$output"
    [ "$status" -ne 0 ]
}

@test "CI reports the small image's compressed and unpacked size" {
    head -c 100000 /dev/zero > "$BATS_TEST_TMPDIR/plain"
    zstd -q "$BATS_TEST_TMPDIR/plain" -o "$BATS_TEST_TMPDIR/image"
    printf '#!/bin/sh\ncat "%s"\n' "$BATS_TEST_TMPDIR/image" > "$STUBS/podman"
    chmod +x "$STUBS/podman"
    script="$(awk '
        /- name: Report the small startup image size/ { step = 1; next }
        step && /run: \|/ { body = 1; next }
        body && /^      - / { exit }
        body { sub(/^          /, ""); print }' "$WORKFLOW")"
    [ -n "$script" ]
    cd "$BATS_TEST_TMPDIR"
    PATH="$STUBS:$PATH" GITHUB_STEP_SUMMARY="$BATS_TEST_TMPDIR/summary" run bash -c "$script"
    [ "$status" -eq 0 ]
    packed="$(stat -c %s "$BATS_TEST_TMPDIR/image")"
    for text in "$output" "$(cat "$BATS_TEST_TMPDIR/summary")"; do
        [[ "$text" == *"compressed: $packed bytes"* ]]
        [[ "$text" == *"unpacked: 100000 bytes"* ]]
    done
}

# The menu writer (ADR 0007, b2.1) uses an image on the ESP, and only the
# deployer's test-only switch wootc.stage1_sha256= puts it there. Nothing in
# the app, the packaging, the platform, the payload or the release names the
# image or sets that switch. Only the opt-in E2E harness sets it.
@test "only the test-only delivery and its E2E harness use the small image and its switch" {
    cd "$REPO_ROOT"
    run grep -rl --exclude='*_test.go' 'stage1-initramfs' app packaging platform payload \
        ../.github/workflows tests/e2e
    [ "$(LC_ALL=C sort <<<"$output")" = "../.github/workflows/windows-ci.yml
payload/deployer/Containerfile
payload/deployer/deploy.sh
payload/deployer/phase2-overlay.sh
payload/migration/wootc-cfs-boot
tests/e2e/lib/boot-artifacts.sh
tests/e2e/lib/stage1.sh
tests/e2e/run-e2e.sh
tests/e2e/setup-wootc.ps1" ]
    run grep -rl 'wootc\.stage1_sha256' app packaging platform ../.github/workflows tests/e2e
    [ "$(LC_ALL=C sort <<<"$output")" = "tests/e2e/lib/stage1.sh
tests/e2e/setup-wootc.ps1" ]
}
