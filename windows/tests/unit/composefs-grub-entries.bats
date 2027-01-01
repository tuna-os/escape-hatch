#!/usr/bin/env bats
#
# bootc on an installed composefs system reads LoaderInfo to decide where its
# boot entries live. Phase 2 boots through the Windows installer's signed
# Fedora GRUB, so bootc looks in /sysroot/boot; `bootc install --bootloader
# systemd` had put them on root.disk's ESP, and `bootc status` stopped with
# "Getting sorted Type1 boot entries: No such file or directory" (grouper run
# 44788137298, flounder:gnome-sid run 44788412620). wootc-cfs-boot moves the
# entries to the GRUB layout and renders them as the Windows ESP's GRUB menu.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    CFS="$REPO_ROOT/payload/migration/wootc-cfs-boot"
    DEPLOY="$REPO_ROOT/payload/deployer/deploy.sh"
    export WOOTC_ESP_OWN="$REPO_ROOT/payload/migration/wootc-esp-own"
    T="$BATS_TEST_TMPDIR"
    # Never the host's own variable: without it there is no own-kernel entry.
    export WOOTC_SECURE_BOOT_VAR="$T/SecureBoot"
    IMG_ESP="$T/image-esp"     # root.disk's ESP, as bootc installed it
    BOOT="$T/sysroot/boot"     # the physical root's /boot
    HOST_ESP="$T/windows-esp"  # the Windows ESP
    mkdir -p "$BOOT" "$HOST_ESP/EFI/wootc"
    : > "$HOST_ESP/EFI/wootc/wootc-owned.txt"
    echo kernel > "$HOST_ESP/EFI/wootc/deployer-vmlinuz"
    echo overlay > "$HOST_ESP/EFI/wootc/phase2-overlay.cpio"
    A=bootc_composefs-$(printf 'a%.0s' {1..128})
    B=bootc_composefs-$(printf 'b%.0s' {1..128})
}

# image_entry <dir> <file> <version>: an entry as `bootc install --bootloader
# systemd` writes it, with the deployer's loop arguments already appended.
image_entry() {
    local dir="$1" file="$2" version="$3"
    mkdir -p "$IMG_ESP/loader/entries" "$IMG_ESP/EFI/Linux/$dir"
    echo "vmlinuz $dir" > "$IMG_ESP/EFI/Linux/$dir/vmlinuz"
    echo "initrd $dir" > "$IMG_ESP/EFI/Linux/$dir/initrd"
    cat > "$IMG_ESP/loader/entries/$file" <<EOF
title Grouper GNOME
version $version
sort-key bootc-ubuntu-0
linux /EFI/Linux/$dir/vmlinuz
initrd /EFI/Linux/$dir/initrd
options root=UUID=1234 rw composefs=${dir#bootc_composefs-} splash quiet \$tuned_params wootc.host_uuid=0123456789ABCDEF loop=/wootc/disks/root.disk
EOF
}

# boot_entry <dir> <file>: an entry as bootc writes it in the GRUB layout.
boot_entry() {
    local dir="$1" file="$2"
    mkdir -p "$BOOT/loader/entries" "$BOOT/$dir"
    echo "initrd $dir" > "$BOOT/$dir/initrd"
    cat > "$BOOT/loader/entries/$file" <<EOF
title Grouper GNOME
version 1
linux /boot/$dir/vmlinuz
initrd /boot/$dir/initrd
options root=UUID=1234 rw composefs=${dir#bootc_composefs-} loop=/wootc/disks/root.disk
EOF
}

menu_composefs() {  # the composefs= of each Linux menu entry, in order
    grep -o 'composefs=[a-z0-9]*' "$HOST_ESP/EFI/fedora/grub.cfg" | cut -c11-11
}

@test "adopt moves bootc's entry and kernel directory into /boot, the GRUB layout" {
    image_entry "$A" bootc_ubuntu-26.04-1.conf 26.04
    run bash "$CFS" adopt --esp "$IMG_ESP" --boot "$BOOT" \
        --kargs "loop=/wootc/disks/root.disk wootc.host_uuid=0123456789ABCDEF console=ttyS0,115200 selinux=0" \
        --drop "quiet rhgb"
    [ "$status" -eq 0 ]
    local entry="$BOOT/loader/entries/bootc_ubuntu-26.04-1.conf"
    [ -f "$entry" ]
    [ "$(cat "$BOOT/$A/vmlinuz")" = "vmlinuz $A" ]
    [ "$(cat "$BOOT/$A/initrd")" = "initrd $A" ]
    grep -qx "linux /boot/$A/vmlinuz" "$entry"
    grep -qx "initrd /boot/$A/initrd" "$entry"
    # bootc lists GRUB entries only when /boot/grub2 exists.
    [ -d "$BOOT/grub2" ]
    # Nothing left where bootc no longer looks.
    [ ! -e "$IMG_ESP/loader/entries/bootc_ubuntu-26.04-1.conf" ]
    [ ! -e "$IMG_ESP/EFI/Linux/$A" ]
}

@test "adopt adds the Phase-2 arguments once and drops quiet and unexpanded variables" {
    image_entry "$A" bootc_ubuntu-26.04-1.conf 26.04
    bash "$CFS" adopt --esp "$IMG_ESP" --boot "$BOOT" \
        --kargs "loop=/wootc/disks/root.disk wootc.host_uuid=0123456789ABCDEF selinux=0 rd.timeout=120" \
        --drop "quiet rhgb"
    local options
    options=$(sed -n 's/^options //p' "$BOOT/loader/entries/bootc_ubuntu-26.04-1.conf")
    [ "$options" = "root=UUID=1234 rw composefs=$(printf 'a%.0s' {1..128}) splash wootc.host_uuid=0123456789ABCDEF loop=/wootc/disks/root.disk selinux=0 rd.timeout=120" ]
}

@test "adopt leaves root.disk's ESP untouched when an entry is not a bootc Type 1 entry" {
    image_entry "$A" bootc_ubuntu-26.04-1.conf 26.04
    printf 'title other\nlinux /vmlinuz\ninitrd /initrd\noptions ro\n' > "$IMG_ESP/loader/entries/other.conf"
    run bash "$CFS" adopt --esp "$IMG_ESP" --boot "$BOOT"
    [ "$status" -ne 0 ]
    [[ "$output" == *"not a bootc Type 1 path"* ]]
    [ -f "$IMG_ESP/loader/entries/bootc_ubuntu-26.04-1.conf" ]
    [ -d "$IMG_ESP/EFI/Linux/$A" ]
    [ ! -e "$BOOT/loader" ]
}

@test "adopt refuses an entry whose initrd is missing, before moving anything" {
    image_entry "$A" bootc_ubuntu-26.04-1.conf 26.04
    rm "$IMG_ESP/EFI/Linux/$A/initrd"
    run bash "$CFS" adopt --esp "$IMG_ESP" --boot "$BOOT"
    [ "$status" -ne 0 ]
    [ -f "$IMG_ESP/loader/entries/bootc_ubuntu-26.04-1.conf" ]
    [ ! -e "$BOOT/$A" ]
}

@test "deploy-time sync claims and writes all three wootc grub.cfg paths" {
    boot_entry "$A" bootc_ubuntu-1-1.conf
    run bash "$CFS" sync --install --boot "$BOOT" --esp "$HOST_ESP"
    [ "$status" -eq 0 ]
    local rel
    for rel in EFI/fedora/grub.cfg EFI/redhat/grub.cfg EFI/wootc/grub.cfg; do
        [ "$(head -c 7 "$HOST_ESP/$rel")" = "# wootc" ]
        grep -qx "$(tr 'A-Z' 'a-z' <<<"$rel")" "$HOST_ESP/EFI/wootc/wootc-owned.txt"
    done
    # The entry's initrd is on the ESP and claimed, so uninstall removes it.
    [ "$(cat "$HOST_ESP/EFI/wootc/$A-initrd")" = "initrd $A" ]
    grep -qx "efi/wootc/$A-initrd" "$HOST_ESP/EFI/wootc/wootc-owned.txt"
    local cfg="$HOST_ESP/EFI/fedora/grub.cfg"
    grep -q "linux /EFI/wootc/deployer-vmlinuz root=UUID=1234 rw composefs=a" "$cfg"
    # The overlay loads first, as when it was prepended to one file.
    grep -qx "    initrd /EFI/wootc/phase2-overlay.cpio /EFI/wootc/$A-initrd" "$cfg"
    grep -q "^menuentry 'Windows'" "$cfg"
    grep -q 'chainloader /EFI/Microsoft/Boot/bootmgfw.efi' "$cfg"
}

@test "an upgrade's new entry becomes the default and the booted one the rollback" {
    boot_entry "$A" bootc_ubuntu-1-1.conf
    bash "$CFS" sync --install --boot "$BOOT" --esp "$HOST_ESP"
    # bootc's finalize: the new deployment is "-1" (primary), the booted "-0".
    mv "$BOOT/loader/entries/bootc_ubuntu-1-1.conf" "$BOOT/loader/entries/bootc_ubuntu-1-0.conf"
    boot_entry "$B" bootc_ubuntu-2-1.conf
    run bash "$CFS" sync --boot "$BOOT" --esp "$HOST_ESP"
    [ "$status" -eq 0 ]
    [ "$(menu_composefs | tr -d '\n')" = "ba" ]
    grep -q "^menuentry 'Grouper GNOME (rollback)'" "$HOST_ESP/EFI/fedora/grub.cfg"
    [ -f "$HOST_ESP/EFI/wootc/$A-initrd" ]
    [ -f "$HOST_ESP/EFI/wootc/$B-initrd" ]
}

@test "a rollback reorders the menu, and a deleted deployment's initrd leaves the ESP" {
    # Two builds of one release: bootc's file names differ only in priority.
    boot_entry "$A" bootc_ubuntu-26.04-0.conf
    boot_entry "$B" bootc_ubuntu-26.04-1.conf
    bash "$CFS" sync --install --boot "$BOOT" --esp "$HOST_ESP"
    [ "$(menu_composefs | tr -d '\n')" = "ba" ]
    # `bootc rollback` rewrites the whole directory (rollback.rs names both
    # entries for os id "bootc"): the rollback target gets priority 1.
    rm "$BOOT/loader/entries/"*.conf
    boot_entry "$A" bootc_bootc-26.04-1.conf
    boot_entry "$B" bootc_bootc-26.04-0.conf
    bash "$CFS" sync --boot "$BOOT" --esp "$HOST_ESP"
    [ "$(menu_composefs | tr -d '\n')" = "ab" ]
    # bootc's garbage collection drops B's entry.
    rm "$BOOT/loader/entries/bootc_bootc-26.04-0.conf"
    bash "$CFS" sync --boot "$BOOT" --esp "$HOST_ESP"
    [ "$(menu_composefs | tr -d '\n')" = "a" ]
    [ ! -e "$HOST_ESP/EFI/wootc/$B-initrd" ]
    [ -f "$HOST_ESP/EFI/wootc/$A-initrd" ]
}

@test "the menu follows bootc's GRUB order: file name, descending" {
    # get_sorted_type1_boot_entries orders GRUB entries by file name
    # (bootc-dev/bootc#2221), so a higher version sorts first whatever its
    # priority; the menu must agree with what bootc reports, not improve on it.
    boot_entry "$A" bootc_ubuntu-26.04.1-0.conf
    boot_entry "$B" bootc_ubuntu-26.04-1.conf
    bash "$CFS" sync --install --boot "$BOOT" --esp "$HOST_ESP"
    [ "$(menu_composefs | tr -d '\n')" = "ab" ]
}

@test "without --install only wootc-marked grub.cfg files are rewritten" {
    boot_entry "$A" bootc_ubuntu-1-1.conf
    mkdir -p "$HOST_ESP/EFI/fedora" "$HOST_ESP/EFI/redhat"
    echo '# wootc Phase 2 (old)' > "$HOST_ESP/EFI/fedora/grub.cfg"
    echo 'menuentry "RHEL" {}' > "$HOST_ESP/EFI/redhat/grub.cfg"
    run bash "$CFS" sync --boot "$BOOT" --esp "$HOST_ESP"
    [ "$status" -eq 0 ]
    grep -q phase2-overlay.cpio "$HOST_ESP/EFI/fedora/grub.cfg"
    [ "$(cat "$HOST_ESP/EFI/redhat/grub.cfg")" = 'menuentry "RHEL" {}' ]
    [ ! -e "$HOST_ESP/EFI/wootc/grub.cfg" ]
}

@test "a default entry that cannot be published leaves the ESP as it was" {
    boot_entry "$A" bootc_ubuntu-1-1.conf
    mkdir -p "$HOST_ESP/EFI/fedora"
    echo '# wootc previous menu' > "$HOST_ESP/EFI/fedora/grub.cfg"
    rm "$BOOT/$A/initrd"
    run bash "$CFS" sync --boot "$BOOT" --esp "$HOST_ESP"
    [ "$status" -ne 0 ]
    [ "$(cat "$HOST_ESP/EFI/fedora/grub.cfg")" = '# wootc previous menu' ]
}

@test "sync refuses an ESP without the deployer kernel or the overlay" {
    boot_entry "$A" bootc_ubuntu-1-1.conf
    rm "$HOST_ESP/EFI/wootc/phase2-overlay.cpio"
    run bash "$CFS" sync --install --boot "$BOOT" --esp "$HOST_ESP"
    [ "$status" -ne 0 ]
    [[ "$output" == *"phase2-overlay.cpio is missing"* ]]
    [ ! -e "$HOST_ESP/EFI/fedora/grub.cfg" ]
}

@test "wootc-esp-sync hands a composefs install to wootc-cfs-boot" {
    boot_entry "$A" bootc_ubuntu-1-1.conf
    mkdir -p "$HOST_ESP/EFI/fedora"
    echo '# wootc' > "$HOST_ESP/EFI/fedora/grub.cfg"
    echo "root=UUID=1234 loop=/wootc/disks/root.disk" > "$T/cmdline"
    run env WOOTC_ESP_DIR="$HOST_ESP" WOOTC_BOOT_DIR="$BOOT" PHASE2_BOOT=composefs-bls \
        WOOTC_CFS_BOOT="$CFS" WOOTC_CMDLINE="$T/cmdline" WOOTC_HOST_DIR="$T/no-host" WOOTC_RW_DIR="$T/no-rw" \
        bash "$REPO_ROOT/payload/migration/wootc-esp-sync"
    [ "$status" -eq 0 ]
    grep -q "initrd /EFI/wootc/phase2-overlay.cpio /EFI/wootc/$A-initrd" "$HOST_ESP/EFI/fedora/grub.cfg"
    # The kernel-pair route never ran.
    [ ! -e "$HOST_ESP/EFI/wootc/phase2-vmlinuz" ]
}

@test "a composefs boot without loop= and without a move record leaves the menu alone" {
    # The native system, with the Windows volume gone (as at a late shutdown):
    # its entries must not replace the way back as Phase 2 entries.
    boot_entry "$A" bootc_ubuntu-1-1.conf
    mkdir -p "$HOST_ESP/EFI/fedora"
    echo '# wootc previous menu' > "$HOST_ESP/EFI/fedora/grub.cfg"
    echo "root=UUID=5678 rw" > "$T/cmdline"
    run env WOOTC_ESP_DIR="$HOST_ESP" WOOTC_BOOT_DIR="$BOOT" PHASE2_BOOT=composefs-bls \
        WOOTC_CFS_BOOT="$CFS" WOOTC_CMDLINE="$T/cmdline" WOOTC_HOST_DIR="$T/no-host" WOOTC_RW_DIR="$T/no-rw" \
        bash "$REPO_ROOT/payload/migration/wootc-esp-sync"
    [ "$status" -eq 0 ]
    [ "$(cat "$HOST_ESP/EFI/fedora/grub.cfg")" = '# wootc previous menu' ]
}

@test "the shutdown sync runs after bootc or ostree finalizes a staged deployment" {
    local unit="$REPO_ROOT/payload/migration/wootc-esp-sync-shutdown.service"
    # Units stop in reverse order: Before= stops this one after the finalize.
    # ostree's matters too (#265): a karg-only change flips the bootversion.
    grep -qx 'Before=bootc-finalize-staged.service ostree-finalize-staged.service' "$unit"
    grep -qx 'ExecStop=/var/usrlocal/bin/wootc-esp-sync' "$unit"
    grep -qx 'RemainAfterExit=yes' "$unit"
    # bootc-finalize-staged.service is Before=basic.target; default
    # dependencies (After=basic.target) would make that an ordering cycle.
    grep -qx 'DefaultDependencies=no' "$unit"
    grep -qx 'RequiresMountsFor=/sysroot /boot /var/usrlocal/bin' "$unit"
}

# loader_info <string>: LoaderInfo as efivarfs presents it, 4 attribute
# bytes and a NUL-terminated UTF-16LE string.
loader_info() {
    { printf '\x06\x00\x00\x00'; printf '%s\0' "$1" | iconv -f UTF-8 -t UTF-16LE; } > "$T/LoaderInfo"
}

@test "the deployer reads its own loader from LoaderInfo" {
    eval "$(sed -n '/^phase2_host_loader() {/,/^}/p' "$DEPLOY")"
    loader_info "GRUB 2.12"
    [ "$(WOOTC_LOADER_INFO="$T/LoaderInfo" phase2_host_loader)" = grub ]
    loader_info "systemd-boot 258.2-1"
    [ "$(WOOTC_LOADER_INFO="$T/LoaderInfo" phase2_host_loader)" = systemd-boot ]
    [ "$(WOOTC_LOADER_INFO="$T/absent" phase2_host_loader)" = unknown ]
}

@test "only a systemd-boot chain keeps bootc's entries on root.disk's ESP" {
    grep -q '\[\[ "$PHASE2_HOST_LOADER" != systemd-boot \]\] || CFS_GRUB=0' "$DEPLOY"
    grep -q 'wootc-cfs-boot adopt --esp "$TESP" --boot /mnt/verify/boot' "$DEPLOY"
    grep -q "PHASE2_BOOT=composefs-bls" "$DEPLOY"
    # The deployer initramfs carries the helper and the unit it installs.
    grep -q 'inst /usr/lib/wootc/migration/wootc-cfs-boot' "$REPO_ROOT/payload/deployer/module-setup.sh"
    grep -q 'inst /usr/lib/wootc/migration/wootc-esp-sync-shutdown.service' "$REPO_ROOT/payload/deployer/module-setup.sh"
}

# "Replace Windows" (#35) on a composefs system: payload/graduate moved the
# root of root.disk (UUID 1234) to its own partition (UUID NATIVE).
NATIVE=0a0a0a0a-1111-4111-8111-111111111111
PHASE2_ROOT=0f0f0f0f-2222-4222-8222-222222222222

# graduated_entry <dir> <file> <root>: an entry of the moved system.
graduated_entry() {
    local dir="$1" file="$2" root="$3" loop=" loop=/wootc/disks/root.disk"
    [ "$root" = "$PHASE2_ROOT" ] || loop=""
    mkdir -p "$BOOT/loader/entries" "$BOOT/$dir"
    echo "initrd $dir" > "$BOOT/$dir/initrd"
    cat > "$BOOT/loader/entries/$file" <<EOF2
title Bluefin
linux /boot/$dir/vmlinuz
initrd /boot/$dir/initrd
options root=UUID=$root rw composefs.digest=v1-sha512-12:${dir#bootc_composefs-} wootc.host_uuid=0123456789ABCDEF$loop
EOF2
}

cfg() { cat "$HOST_ESP/EFI/fedora/grub.cfg"; }

@test "every composefs menu carries the one-time move hook that wootc.exe graduate checks for" {
    boot_entry "$A" bootc_ubuntu-1-1.conf
    bash "$CFS" sync --install --boot "$BOOT" --esp "$HOST_ESP"
    # app/linux_graduation.go grubConfigCanGraduate
    cfg | grep -qF 'load_env -f /EFI/wootc/grubenv wootc_graduate'
    cfg | grep -qF 'linux /EFI/wootc/deployer-vmlinuz root=UUID=1234 rw composefs=a'
    cfg | grep -F 'deployer-vmlinuz' | grep -qF '${wootc_graduate_args}'
    cfg | grep -qx 'set default=0'
    ! cfg | grep -q 'wootc-native' || false
}

@test "the Phase 2 boot after the move adds a native entry and makes it the default" {
    graduated_entry "$A" bootc_bluefin-1-1.conf "$PHASE2_ROOT"
    bash "$CFS" sync --install --boot "$BOOT" --esp "$HOST_ESP"
    run bash "$CFS" sync --boot "$BOOT" --esp "$HOST_ESP" --native-root "$PHASE2_ROOT:$NATIVE"
    [ "$status" -eq 0 ]
    cfg | grep -qx 'set default=wootc-native'
    cfg | grep -q "^menuentry 'Bluefin (from the Windows drive)' {"
    cfg | grep -q "^menuentry 'Bluefin' --id wootc-native {"
    native=$(cfg | sed -n '/--id wootc-native {/,/^}/p')
    grep -qF "linux /EFI/wootc/deployer-vmlinuz root=UUID=$NATIVE rw composefs.digest=v1-sha512-12:" <<<"$native"
    grep -qF '${wootc_native_args}' <<<"$native"
    grep -qF "wootc.host_uuid=0123456789ABCDEF" <<<"$native"
    ! grep -q 'loop=' <<<"$native" || false
    grep -qx "    initrd /EFI/wootc/phase2-overlay.cpio /EFI/wootc/$A-initrd" <<<"$native"
    # The way back: the Phase 2 entry still boots root.disk, and Windows stays.
    cfg | grep -q "linux /EFI/wootc/deployer-vmlinuz root=UUID=$PHASE2_ROOT rw .* loop=/wootc/disks/root.disk "
    cfg | grep -q "^menuentry 'Windows'"
    # One copy of the initrd serves both entries.
    [ "$(find "$HOST_ESP/EFI/wootc" -name 'bootc_composefs-*' | wc -l)" -eq 1 ]
}

@test "a native boot renders its own entries and keeps the Phase 2 entries as they are" {
    graduated_entry "$A" bootc_bluefin-1-1.conf "$PHASE2_ROOT"
    bash "$CFS" sync --install --boot "$BOOT" --esp "$HOST_ESP" --native-root "$PHASE2_ROOT:$NATIVE"
    phase2_before=$(cfg | sed -n "/^menuentry 'Bluefin (from the Windows drive)'/,/^}/p")
    [ -n "$phase2_before" ]
    # The native /sysroot/boot: the copy, after a bootc upgrade on the native system.
    rm -rf "$BOOT"; mkdir -p "$BOOT"
    graduated_entry "$A" bootc_bluefin-1-0.conf "$NATIVE"
    graduated_entry "$B" bootc_bluefin-2-1.conf "$NATIVE"
    run bash "$CFS" sync --boot "$BOOT" --esp "$HOST_ESP" --native-root "$PHASE2_ROOT:$NATIVE" --booted native
    [ "$status" -eq 0 ]
    [ "$(cfg | sed -n "/^menuentry 'Bluefin (from the Windows drive)'/,/^}/p")" = "$phase2_before" ]
    cfg | grep -q "^menuentry 'Bluefin' --id wootc-native {"
    cfg | grep -q "^menuentry 'Bluefin (rollback)' --id wootc-native-1 {"
    cfg | sed -n '/--id wootc-native {/,/^}/p' | grep -qF "/EFI/wootc/$B-initrd"
    [ -f "$HOST_ESP/EFI/wootc/$A-initrd" ] && [ -f "$HOST_ESP/EFI/wootc/$B-initrd" ]
}

@test "a native boot without a Phase 2 entry to keep leaves the menu as it is" {
    graduated_entry "$A" bootc_bluefin-1-1.conf "$NATIVE"
    mkdir -p "$HOST_ESP/EFI/fedora"
    echo '# wootc previous menu' > "$HOST_ESP/EFI/fedora/grub.cfg"
    run bash "$CFS" sync --boot "$BOOT" --esp "$HOST_ESP" --native-root "$PHASE2_ROOT:$NATIVE" --booted native
    [ "$status" -eq 0 ]
    [ "$(cfg)" = '# wootc previous menu' ]
}

@test "stage 4 drops the bridge argument, then Windows and the Phase 2 entries" {
    graduated_entry "$A" bootc_bluefin-1-1.conf "$PHASE2_ROOT"
    bash "$CFS" sync --install --boot "$BOOT" --esp "$HOST_ESP" --native-root "$PHASE2_ROOT:$NATIVE"
    rm -rf "$BOOT"; mkdir -p "$BOOT"
    graduated_entry "$A" bootc_bluefin-1-1.conf "$NATIVE"
    bash "$CFS" sync --boot "$BOOT" --esp "$HOST_ESP" --native-root "$PHASE2_ROOT:$NATIVE" --booted native --detached
    cfg | sed -n '/--id wootc-native {/,/^}/p' | grep -q 'root=UUID='"$NATIVE"
    ! cfg | sed -n '/--id wootc-native {/,/^}/p' | grep -q 'wootc.host_uuid=' || false
    cfg | grep -q "^menuentry 'Windows'"
    run bash "$CFS" sync --boot "$BOOT" --esp "$HOST_ESP" --native-root "$PHASE2_ROOT:$NATIVE" --booted native --gone
    [ "$status" -eq 0 ]
    ! cfg | grep -q "^menuentry 'Windows'" || false
    ! cfg | grep -q 'loop=' || false
    ! cfg | grep -q 'wootc.host_uuid=' || false
    cfg | grep -qx 'set default=wootc-native'
    # The stage 4 /var move still reaches the native entry.
    cfg | grep -qF 'set wootc_native_args="wootc.varmove=${wootc_varmove}"'
    [ -f "$HOST_ESP/EFI/wootc/$A-initrd" ]
}

@test "sync refuses a native boot without the root of the move" {
    graduated_entry "$A" bootc_bluefin-1-1.conf "$NATIVE"
    run bash "$CFS" sync --boot "$BOOT" --esp "$HOST_ESP" --booted native
    [ "$status" -ne 0 ]
    run bash "$CFS" sync --boot "$BOOT" --esp "$HOST_ESP" --native-root "not-a-uuid:$NATIVE"
    [ "$status" -ne 0 ]
}

@test "wootc-esp-sync gives wootc-cfs-boot the move and the stage 4 state" {
    graduated_entry "$A" bootc_bluefin-1-1.conf "$PHASE2_ROOT"
    bash "$CFS" sync --install --boot "$BOOT" --esp "$HOST_ESP"
    host="$T/host"; rw="$T/rw"
    mkdir -p "$host/wootc/install" "$rw"
    printf '{"schemaVersion":1,"state":"graduated","sourceRootUuid":"%s","nativeRootUuid":"%s","sourceBootUuid":"","nativeBootUuid":""}' \
        "$PHASE2_ROOT" "$NATIVE" > "$host/wootc/install/linux-graduation.json"
    printf '# GRUB Environment Block\nwootc_graduate=x,y\n' > "$HOST_ESP/EFI/wootc/grubenv"
    echo "root=UUID=$PHASE2_ROOT loop=/wootc/disks/root.disk" > "$T/cmdline"
    run env WOOTC_ESP_DIR="$HOST_ESP" WOOTC_BOOT_DIR="$BOOT" PHASE2_BOOT=composefs-bls WOOTC_CFS_BOOT="$CFS" \
        WOOTC_HOST_DIR="$host" WOOTC_RW_DIR="$rw" WOOTC_CMDLINE="$T/cmdline" \
        bash "$REPO_ROOT/payload/migration/wootc-esp-sync"
    [ "$status" -eq 0 ]
    cfg | grep -qx 'set default=wootc-native'
    cfg | sed -n '/--id wootc-native {/,/^}/p' | grep -q "root=UUID=$NATIVE"
    # The boot that carried the one-time move clears it, as on ostree.
    ! grep -q '^wootc_graduate=.' "$HOST_ESP/EFI/wootc/grubenv" || false
    # Stage 4 after Windows is deleted: a native boot, native entries only.
    rm -rf "$BOOT"; mkdir -p "$BOOT"
    graduated_entry "$A" bootc_bluefin-1-1.conf "$NATIVE"
    echo '{"stage":"done"}' > "$rw/remove-windows.json"
    echo "root=UUID=$NATIVE rw" > "$T/cmdline"
    run env WOOTC_ESP_DIR="$HOST_ESP" WOOTC_BOOT_DIR="$BOOT" PHASE2_BOOT=composefs-bls WOOTC_CFS_BOOT="$CFS" \
        WOOTC_HOST_DIR="$host" WOOTC_RW_DIR="$rw" WOOTC_CMDLINE="$T/cmdline" \
        bash "$REPO_ROOT/payload/migration/wootc-esp-sync"
    [ "$status" -eq 0 ]
    ! cfg | grep -q "^menuentry 'Windows'" || false
    ! cfg | grep -q 'wootc.host_uuid=' || false
}

# The own-kernel entry (#717): with Secure Boot off, one extra entry boots the
# default deployment's own kernel, and it is the default until a try fails.

# secure_boot <printf bytes>: the SecureBoot variable as efivarfs presents it.
secure_boot() { printf "$1" > "$WOOTC_SECURE_BOOT_VAR"; }
SB_OFF='\x06\x00\x00\x00\x00'
SB_ON='\x06\x00\x00\x00\x01'

# kernel_entry <dir> <file>: boot_entry with the deployment's kernel.
kernel_entry() {
    boot_entry "$1" "$2"
    echo "vmlinuz $1" > "$BOOT/$1/vmlinuz"
}

cfs_sync() { bash "$CFS" sync --boot "$BOOT" --esp "$HOST_ESP" "$@"; }
own_entry() { cfg | sed -n '/^menuentry .*own kernel/,/^}/p'; }
no_own_kernel() {  # neither an entry nor a copy
    [ -z "$(own_entry)" ] && [ -z "$(find "$HOST_ESP/EFI/wootc" -name '*-vmlinuz*' ! -name deployer-vmlinuz)" ]
}

# stub_df <KiB>: the ESP's free space. Each kernel copy on it takes 20 MiB.
stub_df() {
    mkdir -p "$T/bin"
    cat > "$T/bin/df" <<EOF2
#!/bin/bash
copies=\$(find "$HOST_ESP/EFI/wootc" -name 'bootc_composefs-*-vmlinuz' | wc -l)
printf 'Filesystem 1024-blocks Used Available Capacity Mounted\nesp 1 1 %s 1%% /esp\n' "\$(($1 - copies * 20480))"
EOF2
    chmod +x "$T/bin/df"
    PATH="$T/bin:$PATH"
}

@test "Secure Boot off adds one own-kernel entry before Windows and changes nothing else" {
    kernel_entry "$A" bootc_ubuntu-1-0.conf
    kernel_entry "$B" bootc_ubuntu-2-1.conf
    cfs_sync --install
    no_own_kernel
    cfg > "$T/normal"
    secure_boot "$SB_OFF"
    run cfs_sync
    [ "$status" -eq 0 ]
    [ "$(cfg | grep -c 'own kernel, experimental')" -eq 1 ]
    cfg | grep -qx 'set default=0'
    own_entry | head -n 1 | grep -qx "menuentry '.*' --id wootc-own-kernel {"
    [ "$(cfg | grep '^menuentry' | cut -d"'" -f2 | tr '\n' '|')" = "Grouper GNOME|Grouper GNOME (rollback)|Grouper GNOME (own kernel, experimental)|Windows|" ]
    cfg | grep -m1 '^    linux ' | grep -q '/EFI/wootc/deployer-vmlinuz '
    # A stable id to select it by; the default stays the first entry.
    own_entry | head -n 1 | grep -qxF "menuentry 'Grouper GNOME (own kernel, experimental)' --id wootc-own-kernel {"
    own_entry | grep -qx "    linux /EFI/wootc/$B-vmlinuz root=UUID=1234 rw composefs=${B#bootc_composefs-} loop=/wootc/disks/root.disk"
    own_entry | grep -qx "    initrd /EFI/wootc/phase2-overlay.cpio /EFI/wootc/$B-initrd"
    [ "$(cat "$HOST_ESP/EFI/wootc/$B-vmlinuz")" = "vmlinuz $B" ]
    [ ! -e "$HOST_ESP/EFI/wootc/$A-vmlinuz" ]
    # Uninstall removes what the ownership list names.
    grep -qx "efi/wootc/$B-vmlinuz" "$HOST_ESP/EFI/wootc/wootc-owned.txt"
    # Without the extra entry and its default the menu is the normal one.
    diff <(cfg | sed '/^# The own kernel/,/^# End of the own kernel/d;/^menuentry .*own kernel/,/^}/d' | cat -s) <(cat -s "$T/normal")
}

@test "Secure Boot on, missing or malformed adds no own-kernel entry" {
    kernel_entry "$A" bootc_ubuntu-1-1.conf
    cfs_sync --install
    cfg > "$T/normal"
    local value
    for value in "$SB_ON" '\x06\x00\x00\x00' '' '\x06\x00\x00\x00\x02' '\x06\x00\x00\x000' '\x06\x00\x00\x00\x00\x00'; do
        secure_boot "$value"
        cfs_sync
        no_own_kernel
        cfg | cmp - "$T/normal"
    done
    rm "$WOOTC_SECURE_BOOT_VAR"
    mkdir "$WOOTC_SECURE_BOOT_VAR"   # there, but not readable as a file
    cfs_sync
    no_own_kernel
    cfg | cmp - "$T/normal"
}

@test "the own-kernel entry follows an update and a rollback, and the old copy goes" {
    secure_boot "$SB_OFF"
    kernel_entry "$A" bootc_ubuntu-1-1.conf
    cfs_sync --install
    own_entry | grep -qF "linux /EFI/wootc/$A-vmlinuz "
    mv "$BOOT/loader/entries/bootc_ubuntu-1-1.conf" "$BOOT/loader/entries/bootc_ubuntu-1-0.conf"
    kernel_entry "$B" bootc_ubuntu-2-1.conf
    cfs_sync
    own_entry | grep -qF "linux /EFI/wootc/$B-vmlinuz "
    [ -f "$HOST_ESP/EFI/wootc/$B-vmlinuz" ]
    [ ! -e "$HOST_ESP/EFI/wootc/$A-vmlinuz" ]
    rm "$BOOT/loader/entries/"*.conf
    kernel_entry "$A" bootc_bootc-2-1.conf
    kernel_entry "$B" bootc_bootc-2-0.conf
    cfs_sync
    own_entry | grep -qF "linux /EFI/wootc/$A-vmlinuz "
    [ -f "$HOST_ESP/EFI/wootc/$A-vmlinuz" ]
    [ ! -e "$HOST_ESP/EFI/wootc/$B-vmlinuz" ]
}

@test "turning Secure Boot on removes the own-kernel entry and its copy" {
    secure_boot "$SB_OFF"
    kernel_entry "$A" bootc_ubuntu-1-1.conf
    cfs_sync --install
    [ -f "$HOST_ESP/EFI/wootc/$A-vmlinuz" ]
    secure_boot "$SB_ON"
    cfs_sync
    no_own_kernel
    [ -f "$HOST_ESP/EFI/wootc/$A-initrd" ]
}

@test "an own kernel that is missing or not under /boot leaves only its entry out" {
    secure_boot "$SB_OFF"
    boot_entry "$A" bootc_ubuntu-1-1.conf
    local entry="$BOOT/loader/entries/bootc_ubuntu-1-1.conf" line
    echo kernel > "$T/sysroot/vmlinuz"
    for line in "linux /boot/$A/vmlinuz" "linux /boot/$A/../../vmlinuz" "linux /vmlinuz" ""; do
        sed -i '/^linux/d' "$entry"
        echo "$line" >> "$entry"
        run cfs_sync --install
        [ "$status" -eq 0 ]
        [[ "$output" == *WARNING* ]]
        no_own_kernel
        cfg | grep -q "^menuentry 'Grouper GNOME' {"
    done
}

@test "the own kernel is copied only when the ESP keeps 16 MiB free after it" {
    secure_boot "$SB_OFF"
    kernel_entry "$A" bootc_ubuntu-1-1.conf
    truncate -s 20M "$BOOT/$A/vmlinuz"
    truncate -s 30M "$BOOT/$A/initrd"
    stub_df $(((20 + 16) * 1024 - 1))
    run cfs_sync --install
    [ "$status" -eq 0 ]
    [[ "$output" == *WARNING* ]]
    # The journal has the needed and the free size.
    grep WARNING <<<"$output" | grep -w '36 MiB' | grep -qw '35 MiB'
    no_own_kernel
    cfg | grep -q "^menuentry 'Grouper GNOME' {"
    stub_df $(((20 + 16) * 1024))
    cfs_sync
    [ -n "$(own_entry)" ]
    # The copy that is there already needs no second one.
    cfs_sync
    [ -n "$(own_entry)" ]
    # The next deployment's kernel fits once the old copy is gone.
    kernel_entry "$B" bootc_ubuntu-2-1.conf
    truncate -s 20M "$BOOT/$B/vmlinuz"
    truncate -s 30M "$BOOT/$B/initrd"
    cfs_sync
    own_entry | grep -qF "linux /EFI/wootc/$B-vmlinuz "
    [ ! -e "$HOST_ESP/EFI/wootc/$A-vmlinuz" ]
    # Something else fills the ESP: the reserve comes first.
    stub_df $(((20 + 16) * 1024 - 1))
    cfs_sync
    no_own_kernel
}

@test "Bluefin Dakota's initrd does not keep the own-kernel entry off a 512 MiB ESP" {
    # The initrd size of #715 and the free space of E2E run 51560840500.
    secure_boot "$SB_OFF"
    kernel_entry "$A" bootc_bluefin-1-1.conf
    truncate -s 20M "$BOOT/$A/vmlinuz"
    truncate -s 224791268 "$BOOT/$A/initrd"
    stub_df $((187781120 / 1024))
    run cfs_sync --install
    [ "$status" -eq 0 ]
    [ "$(cfg | grep -c 'own kernel, experimental')" -eq 1 ]
    own_entry | grep -qF "linux /EFI/wootc/$A-vmlinuz "
}

@test "an own kernel that cannot be copied leaves the normal menu" {
    secure_boot "$SB_OFF"
    kernel_entry "$A" bootc_ubuntu-1-1.conf
    mkdir -p "$T/bin"
    printf '#!/bin/bash\n[[ "$1" != */vmlinuz ]] || exit 1\nexec %s "$@"\n' "$(command -v cp)" > "$T/bin/cp"
    chmod +x "$T/bin/cp"
    PATH="$T/bin:$PATH" run cfs_sync --install
    [ "$status" -eq 0 ]
    [[ "$output" == *WARNING* ]]
    no_own_kernel
    cfg | grep -q "^menuentry 'Grouper GNOME' {"
}

@test "an own-kernel copy makes room for an initrd that does not fit" {
    secure_boot "$SB_OFF"
    kernel_entry "$A" bootc_ubuntu-1-1.conf
    cfs_sync --install
    [ -f "$HOST_ESP/EFI/wootc/$A-vmlinuz" ]
    kernel_entry "$B" bootc_ubuntu-2-1.conf
    # The ESP is full for as long as A's kernel is on it.
    mkdir -p "$T/bin"
    printf '#!/bin/bash\n[[ "$1" != */initrd || ! -e "%s" ]] || exit 1\nexec %s "$@"\n' \
        "$HOST_ESP/EFI/wootc/$A-vmlinuz" "$(command -v cp)" > "$T/bin/cp"
    chmod +x "$T/bin/cp"
    PATH="$T/bin:$PATH" run cfs_sync
    [ "$status" -eq 0 ]
    [ "$(cat "$HOST_ESP/EFI/wootc/$B-initrd")" = "initrd $B" ]
    [ ! -e "$HOST_ESP/EFI/wootc/$A-vmlinuz" ]
    [ "$(menu_composefs | head -1)" = b ]
}

# phase2_boot_entries / native_boot_entries: /boot of the system that booted,
# before and after "Replace Windows".
phase2_boot_entries() {
    rm -rf "$BOOT"; mkdir -p "$BOOT"
    graduated_entry "$A" bootc_bluefin-1-1.conf "$PHASE2_ROOT"
    echo kernel > "$BOOT/$A/vmlinuz"
}
native_boot_entries() {
    rm -rf "$BOOT"; mkdir -p "$BOOT"
    graduated_entry "$A" bootc_bluefin-1-1.conf "$NATIVE"
    echo kernel > "$BOOT/$A/vmlinuz"
}
# moved: the first Phase 2 boot after the move, then /boot of the native system.
moved() {
    phase2_boot_entries
    cfs_sync --install --native-root "$PHASE2_ROOT:$NATIVE"
    native_boot_entries
}
native_sync() { cfs_sync --native-root "$PHASE2_ROOT:$NATIVE" --booted native "$@"; }
native_entry() { cfg | sed -n '/--id wootc-native {/,/^}/p'; }
# The tester's opt-in for the native own-kernel entry; nothing in the product
# creates this file.
native_opt_in() { touch "$HOST_ESP/EFI/wootc/native-own-kernel"; }

@test "after the move a Phase 2 boot keeps its own-kernel entry" {
    secure_boot "$SB_OFF"
    phase2_boot_entries
    cfs_sync --install --native-root "$PHASE2_ROOT:$NATIVE"
    cfg | grep -qx 'set default=wootc-native'
    [ "$(cfg | grep '^menuentry' | tail -2 | cut -d"'" -f2 | head -1)" = "Bluefin (from the Windows drive) (own kernel, experimental)" ]
    own_entry | grep -qF "root=UUID=$PHASE2_ROOT "
}

@test "a native boot without the opt-in marker has no own-kernel entry and no copy" {
    secure_boot "$SB_OFF"
    moved
    native_sync
    no_own_kernel
    native_entry | grep -qF "/EFI/wootc/$A-initrd"
    # Opted in, then out again: the next sync removes the entry and the copy.
    native_opt_in
    native_sync
    [ -n "$(own_entry)" ]
    [ -f "$HOST_ESP/EFI/wootc/$A-vmlinuz" ]
    [ -f "$HOST_ESP/EFI/wootc/native-own-kernel" ]
    rm "$HOST_ESP/EFI/wootc/native-own-kernel"
    native_sync
    no_own_kernel
    native_entry | grep -qF "/EFI/wootc/$A-initrd"
}

@test "an opted-in native boot with Secure Boot off adds an own-kernel entry that is not the default" {
    secure_boot "$SB_OFF"
    moved
    native_opt_in
    run native_sync
    [ "$status" -eq 0 ]
    [ "$(cfg | grep -c 'own kernel, experimental')" -eq 1 ]
    own_entry | head -n 1 | grep -qxF "menuentry 'Bluefin (own kernel, experimental)' --id wootc-own-kernel {"
    cfg | grep -qx 'set default=wootc-native'
    ! cfg | grep -qE 'set default=wootc-own-kernel|set fallback' || false
    # No try record and no one-time move on the experimental kernel.
    ! own_entry | grep -qE 'save_env|wootc_own_try|wootc_native_args' || false
    own_entry | grep -qE "^    linux /EFI/wootc/$A-vmlinuz root=UUID=$NATIVE "
    ! own_entry | grep -q 'loop=' || false
    # The options and initrds of the native entry, with the image's kernel.
    diff <(own_entry | sed '1d;s|/EFI/wootc/[^ ]*vmlinuz[^ ]*|KERNEL|') \
        <(native_entry | sed '1d;s|/EFI/wootc/deployer-vmlinuz|KERNEL|;s| \${wootc_native_args}||')
    [ "$(cat "$HOST_ESP/EFI/wootc/$A-vmlinuz")" = kernel ]
    native_entry | grep -qF '/EFI/wootc/deployer-vmlinuz '
    native_entry | grep -qF '${wootc_native_args}'
}

@test "a native boot with Secure Boot on or unknown has no own-kernel entry and no copy" {
    local value
    for value in "$SB_ON" ''; do
        secure_boot "$SB_OFF"
        moved
    native_opt_in
        native_sync
        [ -f "$HOST_ESP/EFI/wootc/$A-vmlinuz" ]
        secure_boot "$value"
        native_sync
        no_own_kernel
        [ -f "$HOST_ESP/EFI/wootc/$A-initrd" ]
    done
    rm "$WOOTC_SECURE_BOOT_VAR"
    native_sync
    no_own_kernel
}

@test "after Windows is deleted the native own-kernel entry is still there" {
    secure_boot "$SB_OFF"
    moved
    native_opt_in
    native_sync
    run native_sync --gone
    [ "$status" -eq 0 ]
    [ "$(cfg | grep '^menuentry' | cut -d"'" -f2 | tr '\n' '|')" = "Bluefin|Bluefin (own kernel, experimental)|" ]
    cfg | grep -qx 'set default=wootc-native'
    ! own_entry | grep -q 'wootc.host_uuid=' || false
    [ -f "$HOST_ESP/EFI/wootc/$A-vmlinuz" ]
}

@test "a native boot with too little ESP space leaves only the own-kernel entry out" {
    secure_boot "$SB_OFF"
    moved
    native_opt_in
    stub_df 1
    run native_sync
    [ "$status" -eq 0 ]
    [[ "$output" == *WARNING* ]]
    no_own_kernel
    native_entry | grep -qF "/EFI/wootc/$A-initrd"
    cfg | grep -q "^menuentry 'Bluefin (from the Windows drive)' {"
    cfg | grep -q "^menuentry 'Windows'"
}

@test "a later Phase 2 sync does not keep the native own-kernel entry as another kind" {
    secure_boot "$SB_OFF"
    moved
    native_opt_in
    native_sync
    # The next native sync does not take it for a Phase 2 entry to keep.
    native_sync
    [ "$(cfg | grep -c 'own kernel, experimental')" -eq 1 ]
    phase2_boot_entries
    cfs_sync --native-root "$PHASE2_ROOT:$NATIVE"
    [ "$(cfg | grep -c 'own kernel, experimental')" -eq 1 ]
    own_entry | grep -qF "root=UUID=$PHASE2_ROOT "
    [ "$(cfg | grep -c -- '--id wootc-native')" -eq 1 ]
    native_boot_entries
    native_sync
    secure_boot "$SB_ON"
    phase2_boot_entries
    cfs_sync --native-root "$PHASE2_ROOT:$NATIVE"
    no_own_kernel
}

# ── The own kernel as the default, and its fallback (#717) ───────────────────

# grub_boot [own] — run the generated menu up to the entry that it starts, with
# stubs for the GRUB commands, and set CHOSEN to it ("own" or "0"). "own"
# selects the own-kernel entry by hand. The kernel command line of the boot
# goes to $T/cmdline. SAVE_ENV=fail is a grubenv that GRUB cannot write.
# LOCKDOWN=y is what GRUB sets when it starts with Secure Boot on.
grub_boot() {
    CHOSEN=$(SELECT="${1:-}" bash -c '
        ENV_FILE="$1/EFI/wootc/grubenv"
        load_env() {
            shift 2
            local name value
            for name in "$@"; do
                value=$(sed -n "s/^$name=//p" "$ENV_FILE")
                [ -z "$value" ] || eval "$name=\$value"
            done
        }
        save_env() {
            [ "${SAVE_ENV:-ok}" = ok ] && [ -f "$ENV_FILE" ] || return 1
            shift 2
            local body name
            body=$(grep -E "^[a-z_]+=" "$ENV_FILE")
            for name in "$@"; do
                body=$(grep -v "^$name=" <<<"$body")
                body+=$'"'"'\n'"'"'"$name=${!name}"
            done
            { echo "# GRUB Environment Block"; grep . <<<"$body"; } > "$ENV_FILE.tmp"
            while [ "$(stat -c %s "$ENV_FILE.tmp")" -lt 1024 ]; do printf "#" >> "$ENV_FILE.tmp"; done
            mv "$ENV_FILE.tmp" "$ENV_FILE"
        }
        lockdown=${LOCKDOWN:-}
        # The script of the menu, without its entries: GRUB `set a=b` is `a=b`.
        script=$(awk "/^menuentry /{skip=1} !skip{print} skip && /^}/{skip=0}" "$2" |
            sed -E "s/^( *)set /\1/; s/-f \/EFI\/wootc\/grubenv \]/-f \"\$ENV_FILE\" ]/")
        eval "$script"
        chosen=0
        [ "$default" != wootc-own-kernel ] || chosen=own
        [ "$SELECT" != own ] || chosen=own
        kernel=/EFI/wootc/deployer-vmlinuz
        if [ "$chosen" = own ]; then
            entry=$(sed -n "/^menuentry .*--id wootc-own-kernel {/,/^}/p" "$2" | sed "1d;\$d")
            kernel=$(sed -n "s/^ *linux \([^ ]*\) .*/\1/p" <<<"$entry")
            eval "$(grep -vE "^ *(linux|initrd) " <<<"$entry" | sed -E "s/^( *)set /\1/")"
        fi
        echo "BOOT_IMAGE=(hd0,gpt1)$kernel root=UUID=1234 loop=/wootc/disks/root.disk" > "$3"
        echo "$chosen"
    ' _ "$HOST_ESP" "$HOST_ESP/EFI/fedora/grub.cfg" "$T/cmdline")
    echo "GRUB started: $CHOSEN"
}

# The sync of the system that booted last, with its kernel command line.
booted_sync() { WOOTC_CMDLINE="$T/cmdline" cfs_sync "$@"; }
marker() { sed -n 's/^wootc_own_try=//p' "$HOST_ESP/EFI/wootc/grubenv"; }

own_install() {
    secure_boot "$SB_OFF"
    kernel_entry "$A" bootc_ubuntu-1-1.conf
    cfs_sync --install
}

@test "Secure Boot off: the own kernel is the default, and the try is recorded" {
    own_install
    [ "$(stat -c %s "$HOST_ESP/EFI/wootc/grubenv")" -eq 1024 ]
    grep -qx 'efi/wootc/grubenv' "$HOST_ESP/EFI/wootc/wootc-owned.txt"
    grub_boot
    [ "$CHOSEN" = own ]
    [ "$(marker)" = "$A-vmlinuz" ]
    # The record is written before the kernel is loaded.
    [ "$(own_entry | grep -n 'save_env' | cut -d: -f1)" -lt "$(own_entry | grep -n '^    linux ' | cut -d: -f1)" ]
    # A load that GRUB itself refuses goes on to the normal entry.
    cfg | grep -qx ' *set fallback=0'
}

@test "a try that did not end in a good boot: the default is entry 0, also after deployer boots" {
    own_install
    grub_boot                    # the own kernel panics: no sync runs
    local i
    for i in 1 2 3; do
        grub_boot
        [ "$CHOSEN" = 0 ]
        booted_sync              # the deployer kernel is up
        [ "$(marker)" = "$A-vmlinuz" ]
    done
}

@test "a good boot of the own kernel clears the try, and it stays the default" {
    own_install
    grub_boot
    booted_sync
    [ -z "$(marker)" ]
    [ "$(stat -c %s "$HOST_ESP/EFI/wootc/grubenv")" -eq 1024 ]
    grub_boot
    [ "$CHOSEN" = own ]
}

@test "an update and a rollback get one new try after a failed one" {
    own_install
    grub_boot                    # A fails
    mv "$BOOT/loader/entries/bootc_ubuntu-1-1.conf" "$BOOT/loader/entries/bootc_ubuntu-1-0.conf"
    kernel_entry "$B" bootc_ubuntu-2-1.conf
    booted_sync
    grub_boot
    [ "$CHOSEN" = own ]
    [ "$(marker)" = "$B-vmlinuz" ]
    grub_boot                    # B fails too
    [ "$CHOSEN" = 0 ]
    rm "$BOOT/loader/entries/"*.conf
    kernel_entry "$A" bootc_bootc-2-1.conf
    booted_sync                  # rollback to A
    grub_boot
    [ "$CHOSEN" = own ]
}

@test "a grubenv that GRUB cannot write, or that cannot be created, leaves entry 0" {
    own_install
    SAVE_ENV=fail grub_boot
    [ "$CHOSEN" = 0 ]
    rm "$HOST_ESP/EFI/wootc/grubenv"
    mkdir "$HOST_ESP/EFI/wootc/grubenv"
    run cfs_sync
    [ "$status" -eq 0 ]
    [[ "$output" == *WARNING* ]]
    ! cfg | grep -q 'set default=wootc-own-kernel' || false
    [ -n "$(own_entry)" ]
}

@test "Secure Boot turned on after the sync: the stale menu starts entry 0" {
    own_install
    LOCKDOWN=y grub_boot
    [ "$CHOSEN" = 0 ]
    [ -z "$(marker)" ]
}

@test "Secure Boot on or unknown, no space, or a stage default: entry 0 stays the default" {
    own_install
    local value
    for value in "$SB_ON" ''; do
        secure_boot "$value"
        cfs_sync
        ! cfg | grep -q 'wootc-own-kernel' || false
        cfg | grep -qx 'set default=0'
    done
    secure_boot "$SB_OFF"
    stub_df 1
    cfs_sync
    ! cfg | grep -q 'wootc-own-kernel' || false
    rm "$T/bin/df"
    printf 'title S\nlinux /boot/%s/vmlinuz\ninitrd /boot/%s/initrd\noptions root=UUID=1 wootc.stage1=1\n' \
        "$A" "$A" > "$BOOT/loader/entries/bootc_ubuntu-1-1.conf"
    echo image > "$HOST_ESP/EFI/wootc/stage1-initramfs.img"
    mkdir -p "$T/host/wootc"
    printf '#!/bin/bash\nexit 0\n' > "$T/bin/mountpoint"
    chmod +x "$T/bin/mountpoint"
    sed -i 's/wootc.stage1=1/wootc.stage1=1 wootc.host_uuid=0123456789ABCDEF/' "$BOOT/loader/entries/bootc_ubuntu-1-1.conf"
    printf 'x' | gzip > "$HOST_ESP/EFI/wootc/phase2-overlay.cpio"
    gzip -c <<<initrd > "$BOOT/$A/initrd"
    WOOTC_HOST_DIR="$T/host" cfs_sync
    cfg | grep -q "initrd /EFI/wootc/stage1-initramfs.img"
    ! cfg | grep -q 'wootc-own-kernel' || false
}

@test "a pending move and the native default are not changed by the own kernel" {
    own_install
    printf '# GRUB Environment Block\nwootc_graduate=x,y\n' > "$HOST_ESP/EFI/wootc/grubenv"
    grub_boot
    [ "$CHOSEN" = 0 ]
    graduated_entry "$A" bootc_ubuntu-1-1.conf "$PHASE2_ROOT"
    echo kernel > "$BOOT/$A/vmlinuz"
    cfs_sync --native-root "$PHASE2_ROOT:$NATIVE"
    [ -n "$(own_entry)" ]
    cfg | grep -qx 'set default=wootc-native'
    ! cfg | grep -q 'set default=wootc-own-kernel' || false
}

@test "wootc-esp-sync keeps the try when it clears the move request, and clears it after a good boot" {
    own_install
    local grubenv="$HOST_ESP/EFI/wootc/grubenv"
    printf '# GRUB Environment Block\nwootc_graduate=x,y\nwootc_own_try=%s-vmlinuz\n' "$A" > "$grubenv"
    esp_sync() {
        env WOOTC_ESP_DIR="$HOST_ESP" WOOTC_BOOT_DIR="$BOOT" PHASE2_BOOT=composefs-bls WOOTC_CFS_BOOT="$CFS" \
            WOOTC_HOST_DIR="$T/nohost" WOOTC_RW_DIR="$T/norw" WOOTC_CMDLINE="$T/cmdline" \
            bash "$REPO_ROOT/payload/migration/wootc-esp-sync"
    }
    echo "BOOT_IMAGE=(hd0,gpt1)/EFI/wootc/deployer-vmlinuz loop=/wootc/disks/root.disk" > "$T/cmdline"
    esp_sync
    ! grep -q '^wootc_graduate=.' "$grubenv" || false
    [ "$(marker)" = "$A-vmlinuz" ]
    echo "BOOT_IMAGE=(hd0,gpt1)/EFI/wootc/$A-vmlinuz loop=/wootc/disks/root.disk" > "$T/cmdline"
    esp_sync
    [ -z "$(marker)" ]
}

# A hung start that the user ends with the power button shuts down cleanly, and
# the shutdown unit can be active before the start has got anywhere.
@test "the shutdown sync keeps the try of a start that the boot-time sync never saw" {
    own_install
    grub_boot                    # hangs; a short press of the power button
    local unit="$REPO_ROOT/payload/migration/wootc-esp-sync-shutdown.service" vars
    mapfile -t vars < <(sed -n 's/^Environment=//p' "$unit")
    env "${vars[@]}" WOOTC_ESP_DIR="$HOST_ESP" WOOTC_BOOT_DIR="$BOOT" PHASE2_BOOT=composefs-bls \
        WOOTC_CFS_BOOT="$CFS" WOOTC_HOST_DIR="$T/nohost" WOOTC_RW_DIR="$T/norw" \
        WOOTC_CMDLINE="$T/cmdline" bash "$REPO_ROOT/payload/migration/wootc-esp-sync"
    [ "$(marker)" = "$A-vmlinuz" ]
    grub_boot
    [ "$CHOSEN" = 0 ]
}
