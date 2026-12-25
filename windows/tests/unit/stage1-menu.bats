#!/usr/bin/env bats
# The opt-in writer of the small startup stage's menu entries in
# `wootc-cfs-boot sync` (ADR 0007, slice (b2), first part). The Windows volume
# is a scratch directory and mountpoint(1) is a stub. Nothing here boots.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    CFS="$REPO_ROOT/payload/migration/wootc-cfs-boot"
    INIT="$REPO_ROOT/payload/deployer/stage1-init.sh"
    export WOOTC_ESP_OWN="$REPO_ROOT/payload/migration/wootc-esp-own"
    T="$BATS_TEST_TMPDIR"
    export WOOTC_SECURE_BOOT_VAR="$T/SecureBoot"
    BOOT="$T/sysroot/boot"
    HOST_ESP="$T/windows-esp"
    export WOOTC_HOST_DIR="$T/host"
    STAGE_DIR="$WOOTC_HOST_DIR/wootc/stage"
    mkdir -p "$BOOT/loader/entries" "$HOST_ESP/EFI/wootc" "$WOOTC_HOST_DIR/wootc/disks" "$T/bin"
    : > "$HOST_ESP/EFI/wootc/wootc-owned.txt"
    echo kernel > "$HOST_ESP/EFI/wootc/deployer-vmlinuz"
    echo stage > "$HOST_ESP/EFI/wootc/stage1-initramfs.img"
    cpio_file "$HOST_ESP/EFI/wootc/phase2-overlay.cpio" overlay
    A=bootc_composefs-$(printf 'a%.0s' {1..128})
    B=bootc_composefs-$(printf 'b%.0s' {1..128})
    stub mountpoint '[[ -z "${NOT_MOUNTED:-}" ]]'
    PATH="$T/bin:$PATH"
}

stub() {
    printf '#!/bin/bash\n%s\n' "$2" > "$T/bin/$1"
    chmod +x "$T/bin/$1"
}

# cpio_file <out> <content>: a newc archive of one file and its trailer.
cpio_file() {
    python3 -I - "$1" "$2" <<'PY'
import sys
def entry(name, data):
    head = b'070701' + b''.join(b'%08x' % v for v in
        (0, 0o100644, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(name) + 1, 0))
    out = head + name + b'\0'
    out += b'\0' * (-len(out) % 4) + data
    return out + b'\0' * (-len(data) % 4)
with open(sys.argv[1], 'wb') as f:
    f.write(entry(b'f', sys.argv[2].encode()) + entry(b'TRAILER!!!', b''))
PY
}

# entry <dir> <file> [options]: a bootc entry whose initrd is a plain cpio
# (as microcode is) followed by a gzip stream.
entry() {
    local dir="$1" file="$2" extra="${3-wootc.stage1=1}"
    mkdir -p "$BOOT/$dir"
    cpio_file "$T/ucode" "ucode"
    cpio_file "$T/main" "$dir $(printf 'x%.0s' {1..4000})"
    { cat "$T/ucode"; gzip -nc "$T/main"; } > "$BOOT/$dir/initrd"
    cat > "$BOOT/loader/entries/$file" <<EOF2
title Bluefin
linux /boot/$dir/vmlinuz
initrd /boot/$dir/initrd
options root=UUID=1234 rw composefs=${dir#bootc_composefs-} wootc.host_uuid=0123456789ABCDEF loop=/wootc/disks/root.disk $extra
EOF2
}

cfs_sync() { bash "$CFS" sync --boot "$BOOT" --esp "$HOST_ESP" "$@"; }
cfg() { cat "$HOST_ESP/EFI/fedora/grub.cfg"; }
linux_line() { cfg | grep -m"${1:-1}" '^    linux ' | tail -1; }
word() { linux_line "${2:-1}" | tr ' ' '\n' | sed -n "s/^$1=//p"; }
sha() { local s; s=$(sha256sum < "$1"); echo "${s%% *}"; }
esp_snapshot() { (cd "$HOST_ESP" && find . -type f -exec sha256sum {} + | sort -k2); }

# A current menu that a failed sync must leave as it is.
old_menu() {
    mkdir -p "$HOST_ESP/EFI/fedora"
    echo '# wootc previous menu' > "$HOST_ESP/EFI/fedora/grub.cfg"
}
unchanged() {
    [ "$status" -ne 0 ] || { echo "$output"; return 1; }
    [ "$(cfg)" = '# wootc previous menu' ]
}

# parsed: stage1-init.sh's own parser accepts the words of the first entry.
parsed() {
    linux_line | sed 's/^    linux [^ ]* //; s/ \${wootc_graduate_args}$//' > "$T/cmdline"
    bash -c 'source "$1"; CMDLINE="$2"; fail() { echo "$*"; exit 1; }; read_cmdline; printf "%s\n" "${FILES[@]}"' \
        _ "$INIT" "$T/cmdline"
}

@test "without the switch the stage image changes nothing" {
    entry "$A" bootc_bluefin-1-1.conf ""
    cfs_sync --install
    esp_snapshot > "$T/with-image"
    rm -rf "$HOST_ESP/EFI/fedora" "$HOST_ESP/EFI/redhat" "$HOST_ESP/EFI/wootc"/{grub.cfg,"$A-initrd",stage1-initramfs.img}
    : > "$HOST_ESP/EFI/wootc/wootc-owned.txt"
    cfs_sync --install
    diff <(grep -v stage1-initramfs "$T/with-image") <(esp_snapshot)
    cfg | grep -qx "    initrd /EFI/wootc/phase2-overlay.cpio /EFI/wootc/$A-initrd"
    [ ! -e "$STAGE_DIR" ]
}

@test "the switch without the stage image warns and keeps today's entry" {
    entry "$A" bootc_bluefin-1-1.conf "wootc.stage1=1 wootc.stage.mem=1 wootc.stage.initrd=/old,1,bb"
    rm "$HOST_ESP/EFI/wootc/stage1-initramfs.img"
    run cfs_sync --install
    [ "$status" -eq 0 ]
    [[ "$output" == *WARNING* ]]
    linux_line | grep -q ' wootc\.stage1=1 '
    cfg | grep -qx "    initrd /EFI/wootc/phase2-overlay.cpio /EFI/wootc/$A-initrd"
    ! cfg | grep -q 'wootc\.stage\.' || false
    [ ! -e "$STAGE_DIR" ]
}

@test "with the switch the files go to the Windows volume and the parser accepts the words" {
    entry "$A" bootc_bluefin-1-1.conf
    run cfs_sync --install
    [ "$status" -eq 0 ] || { echo "$output"; false; }
    cfg | grep -qx '    initrd /EFI/wootc/stage1-initramfs.img'
    linux_line | grep -q '^    linux /EFI/wootc/deployer-vmlinuz root=UUID=1234 .*\${wootc_graduate_args}$'
    [ ! -e "$HOST_ESP/EFI/wootc/$A-initrd" ]
    run parsed
    [ "$status" -eq 0 ] || { echo "$output"; false; }
    [ "${#lines[@]}" -eq 2 ]
    local i=0 path size sum src
    for src in "$HOST_ESP/EFI/wootc/phase2-overlay.cpio" "$BOOT/$A/initrd"; do
        IFS=, read -r path size sum <<< "${lines[i]}"
        cmp "$WOOTC_HOST_DIR$path" "$src"
        [ "$size" = "$(stat -c %s "$src")" ]
        [ "$sum" = "$(sha "$src")" ]
        i=$((i + 1))
    done
    cfg | grep -q "^menuentry 'Windows'"
}

@test "wootc.stage.mem is the stored sizes plus twice the decompressed sizes" {
    entry "$A" bootc_bluefin-1-1.conf
    cfs_sync --install
    local overlay initrd plain
    overlay=$(stat -c %s "$HOST_ESP/EFI/wootc/phase2-overlay.cpio")
    initrd=$(stat -c %s "$BOOT/$A/initrd")
    plain=$(($(stat -c %s "$T/ucode") + $(stat -c %s "$T/main")))
    [ "$(word wootc.stage.mem)" -eq $((overlay + initrd + 2 * (overlay + plain))) ]
}

@test "inherited stage words are dropped" {
    entry "$A" bootc_bluefin-1-1.conf \
        "wootc.stage1=1 wootc.stage.mem=1 wootc.stage.overlay=/old,1,aa wootc.stage.initrd=/old,1,bb wootc.stage.other=1"
    cfs_sync --install
    ! linux_line | grep -q '/old\|stage\.other\|stage\.mem=1 ' || false
    [ "$(linux_line | grep -o 'wootc\.stage\.' | wc -l)" -eq 3 ]
}

# What bootc copies from a booted stage entry into the next one.
INHERITED="wootc.stage.mem=1 wootc.stage.overlay=/old,1,aa wootc.stage.initrd=/old,1,bb"

@test "inherited stage words are dropped without the switch too" {
    entry "$A" bootc_bluefin-1-1.conf "$INHERITED"
    cfs_sync --install
    [ "$(cfg | grep -c '^    linux ')" -eq 1 ]
    ! cfg | grep -q 'wootc\.stage\.' || false
}

@test "inherited stage words are dropped from native entries" {
    local root=0f0f0f0f-2222-4222-8222-222222222222 native=0a0a0a0a-1111-4111-8111-111111111111
    entry "$A" bootc_bluefin-1-1.conf "$INHERITED"
    sed -i "s/root=UUID=1234/root=UUID=$root/" "$BOOT/loader/entries/bootc_bluefin-1-1.conf"
    cfs_sync --install --native-root "$root:$native"
    cfg | grep -q -- '--id wootc-native'
    ! cfg | grep -q 'wootc\.stage\.' || false
}

@test "an update and a rollback keep the files that the menu names, then drop the rest" {
    entry "$A" bootc_bluefin-1-1.conf
    cfs_sync --install
    local first
    first=$(word wootc.stage.initrd)
    mv "$BOOT/loader/entries/bootc_bluefin-1-1.conf" "$BOOT/loader/entries/bootc_bluefin-1-0.conf"
    entry "$B" bootc_bluefin-2-1.conf
    cfs_sync
    [ "$(word wootc.stage.initrd 2)" = "$first" ]
    [ "$(word wootc.stage.initrd)" != "$first" ]
    cfg | grep -q "^menuentry 'Bluefin (rollback)'"
    [ "$(find "$STAGE_DIR" -type f | wc -l)" -eq 3 ]
    rm "$BOOT/loader/entries/bootc_bluefin-2-1.conf"
    cfs_sync
    [ "$(word wootc.stage.initrd)" = "$first" ]
    [ -f "$WOOTC_HOST_DIR${first%%,*}" ]
    [ "$(find "$STAGE_DIR" -type f | wc -l)" -eq 2 ]
}

@test "a read-back mismatch leaves the menu unchanged" {
    entry "$A" bootc_bluefin-1-1.conf
    old_menu
    stub cp 'command -p cp "$@" || exit; [[ "${!#}" != */wootc/stage/* ]] || echo damage >> "${!#}"'
    run cfs_sync
    unchanged
    [ -z "$(find "$STAGE_DIR" -type f)" ]
}

@test "an unmounted Windows volume leaves the menu unchanged" {
    entry "$A" bootc_bluefin-1-1.conf
    old_menu
    NOT_MOUNTED=1 run cfs_sync
    unchanged
    [ ! -e "$STAGE_DIR" ]
}

@test "a full Windows volume leaves the menu and the named files unchanged" {
    entry "$A" bootc_bluefin-1-1.conf
    cfs_sync --install
    cfg > "$T/before"
    find "$STAGE_DIR" -type f | sort > "$T/files"
    mv "$BOOT/loader/entries/bootc_bluefin-1-1.conf" "$BOOT/loader/entries/bootc_bluefin-1-0.conf"
    entry "$B" bootc_bluefin-2-1.conf
    stub cp '[[ "${!#}" != */wootc/stage/* ]] || exit 1; command -p cp "$@"'
    run cfs_sync
    [ "$status" -ne 0 ]
    cfg | cmp - "$T/before"
    find "$STAGE_DIR" -type f | sort | diff - "$T/files"
}

@test "a command line that is too long leaves the menu unchanged" {
    entry "$A" bootc_bluefin-1-1.conf "wootc.stage1=1 pad=$(printf 'p%.0s' {1..1500})"
    old_menu
    run cfs_sync
    unchanged
    [ -z "$(find "$STAGE_DIR" -type f 2>/dev/null)" ]
}

@test "an entry without the Windows volume UUID leaves the menu unchanged" {
    entry "$A" bootc_bluefin-1-1.conf
    sed -i 's/ wootc\.host_uuid=[^ ]*//' "$BOOT/loader/entries/bootc_bluefin-1-1.conf"
    old_menu
    run cfs_sync
    unchanged
}

@test "an initrd that the stage cannot unpack leaves the menu unchanged" {
    entry "$A" bootc_bluefin-1-1.conf
    echo garbage > "$BOOT/$A/initrd"
    old_menu
    run cfs_sync
    unchanged
}

@test "no own-kernel entry when the default entry uses the stage" {
    entry "$A" bootc_bluefin-1-1.conf
    echo vmlinuz > "$BOOT/$A/vmlinuz"
    printf '\x06\x00\x00\x00\x00' > "$WOOTC_SECURE_BOOT_VAR"
    cfs_sync --install
    ! cfg | grep -q 'own kernel' || false
}

@test "a native boot keeps the files that the Phase 2 entries name" {
    local root=0f0f0f0f-2222-4222-8222-222222222222 native=0a0a0a0a-1111-4111-8111-111111111111
    entry "$A" bootc_bluefin-1-1.conf
    sed -i "s/root=UUID=1234/root=UUID=$root/" "$BOOT/loader/entries/bootc_bluefin-1-1.conf"
    cfs_sync --install --native-root "$root:$native"
    find "$STAGE_DIR" -type f | sort > "$T/files"
    [ -s "$T/files" ]
    sed -i "s/root=UUID=$root/root=UUID=$native/; s| loop=[^ ]*||" "$BOOT/loader/entries/bootc_bluefin-1-1.conf"
    cfs_sync --native-root "$root:$native" --booted native
    find "$STAGE_DIR" -type f | sort | diff - "$T/files"
}

# ── Early CPU microcode (ADR 0007, section 7) ──

# cpio_members <out> <name>...: a newc archive of these members and its
# trailer, padded to 512 bytes as cpio writes it.
cpio_members() {
    python3 -I - "$@" <<'PY'
import sys
def entry(name, data):
    head = b'070701' + b''.join(b'%08x' % v for v in
        (0, 0o100644, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(name) + 1, 0))
    out = head + name + b'\0'
    out += b'\0' * (-len(out) % 4) + data
    return out + b'\0' * (-len(data) % 4)
blob = b''.join(entry(n.encode(), b'\x01\0blob' if n.endswith('.bin') else b'')
                for n in sys.argv[2:]) + entry(b'TRAILER!!!', b'')
with open(sys.argv[1], 'wb') as f:
    f.write(blob + b'\0' * (-len(blob) % 512))
PY
}

UCODE_MEMBERS=(. early_cpio kernel kernel/x86 kernel/x86/microcode
    kernel/x86/microcode/GenuineIntel.bin)

# ucode_initrd <dir> <part>...: replace the initrd of the entry.
ucode_initrd() {
    local dir="$1"
    shift
    cat "$@" > "$BOOT/$dir/initrd"
}

# The two archives a microcode initrd starts with, and a compressed main one.
ucode_parts() {
    cpio_members "$T/intel" "${UCODE_MEMBERS[@]}"
    cpio_members "$T/amd" . kernel kernel/x86 kernel/x86/microcode kernel/x86/microcode/AuthenticAMD.bin
    cpio_members "$T/plain" . init usr/bin/sh
    gzip -nc "$T/plain" > "$T/main.gz"
}

ucode_files() { find "$HOST_ESP/EFI/wootc" -name 'bootc_composefs-ucode-*' | sort; }

@test "the stage entry loads the microcode archives, byte for byte, before the stage image" {
    entry "$A" bootc_bluefin-1-1.conf
    ucode_parts
    ucode_initrd "$A" "$T/intel" "$T/amd" "$T/main.gz"
    run cfs_sync --install
    [ "$status" -eq 0 ] || { echo "$output"; false; }
    cat "$T/intel" "$T/amd" > "$T/want"
    local name="bootc_composefs-ucode-$(sha "$T/want").img"
    cmp "$T/want" "$HOST_ESP/EFI/wootc/$name"
    cfg | grep -qx "    initrd /EFI/wootc/$name /EFI/wootc/stage1-initramfs.img"
    grep -qix "efi/wootc/$name" "$HOST_ESP/EFI/wootc/wootc-owned.txt"
    [[ "$output" == *"$(stat -c %s "$T/want") bytes"* ]]
    # The full initrd stays on the Windows volume, with its hash.
    [[ "$(word wootc.stage.initrd)" == *",$(sha "$BOOT/$A/initrd") "* ||
        "$(word wootc.stage.initrd)" == *",$(sha "$BOOT/$A/initrd")" ]]
}

@test "the walk takes nothing after the first archive that is not microcode" {
    entry "$A" bootc_bluefin-1-1.conf
    ucode_parts
    ucode_initrd "$A" "$T/intel" "$T/plain" "$T/main.gz"
    cfs_sync --install
    cmp "$T/intel" "$(ucode_files)"
}

# The kernel finds this microcode today, so it must not be left behind.
@test "microcode after an archive without microcode leaves the menu unchanged" {
    entry "$A" bootc_bluefin-1-1.conf
    ucode_parts
    ucode_initrd "$A" "$T/intel" "$T/plain" "$T/amd" "$T/main.gz"
    old_menu
    run cfs_sync
    unchanged
    [[ "$output" != *"no early CPU microcode"* ]]
    [ -z "$(ucode_files)" ]
}

@test "microcode behind an ACPI table archive leaves the menu unchanged" {
    entry "$A" bootc_bluefin-1-1.conf
    ucode_parts
    cpio_members "$T/acpi" kernel kernel/firmware kernel/firmware/acpi kernel/firmware/acpi/ssdt.aml
    ucode_initrd "$A" "$T/acpi" "$T/intel" "$T/main.gz"
    old_menu
    run cfs_sync
    unchanged
    [[ "$output" != *"no early CPU microcode"* ]]
    [ -z "$(ucode_files)" ]
}

# GRUB starts each initrd file on 4 bytes, and the kernel looks for the next
# archive only there. The joined file must do the same.
@test "the microcode of several initrds starts each part on 4 bytes" {
    entry "$A" bootc_bluefin-1-1.conf
    ucode_parts
    # An initrd that ends right after its trailer, one byte past alignment.
    python3 -I - "$T/intel" "$BOOT/$A/ucode.img" <<'PY'
import sys
blob = open(sys.argv[1], 'rb').read().rstrip(b'\0')
blob += b'\0' * (-len(blob) % 4) + b'\0'
open(sys.argv[2], 'wb').write(blob)
PY
    ucode_initrd "$A" "$T/amd" "$T/main.gz"
    sed -i "s|^initrd |initrd /boot/$A/ucode.img\ninitrd |" "$BOOT/loader/entries/bootc_bluefin-1-1.conf"
    cfs_sync --install
    local first
    first=$(stat -c %s "$BOOT/$A/ucode.img")
    [ $((first % 4)) -eq 1 ]
    { cat "$BOOT/$A/ucode.img"; printf '\0\0\0'; cat "$T/amd"; } > "$T/want"
    cmp "$T/want" "$(ucode_files)"
}

# A process for each name made a large uncompressed initrd slow to walk.
@test "the walk reads each cpio member with one dd" {
    entry "$A" bootc_bluefin-1-1.conf
    local names=() i
    for i in {1..200}; do names+=("usr/f$i"); done
    cpio_members "$T/many" "${names[@]}"
    ucode_initrd "$A" "$T/many"
    stub dd 'echo "$*" >> "'"$T"'/dd.log"; command -p dd "$@"'
    cfs_sync --install
    # 200 members and the trailer, once, and a few reads around them.
    [ "$(grep -c "if=$BOOT/$A/initrd " "$T/dd.log")" -lt 215 ]
}

@test "an image without microcode gets the stage image alone, and says so" {
    entry "$A" bootc_bluefin-1-1.conf
    run cfs_sync --install
    [ "$status" -eq 0 ]
    [[ "$output" == *"no early CPU microcode"* ]]
    cfg | grep -qx '    initrd /EFI/wootc/stage1-initramfs.img'
    [ -z "$(ucode_files)" ]
}

@test "a fully uncompressed initrd is not copied to the ESP" {
    entry "$A" bootc_bluefin-1-1.conf
    ucode_parts
    ucode_initrd "$A" "$T/plain"
    cfs_sync --install
    cfg | grep -qx '    initrd /EFI/wootc/stage1-initramfs.img'
    [ -z "$(ucode_files)" ]
    [ ! -e "$HOST_ESP/EFI/wootc/$A-initrd" ]
}

@test "microcode in one archive with other files leaves the menu unchanged" {
    entry "$A" bootc_bluefin-1-1.conf
    ucode_parts
    cpio_members "$T/mixed" "${UCODE_MEMBERS[@]}" init
    ucode_initrd "$A" "$T/mixed"
    old_menu
    run cfs_sync
    unchanged
    [ -z "$(ucode_files)" ]
}

@test "an ESP with no room for the microcode leaves the menu unchanged" {
    entry "$A" bootc_bluefin-1-1.conf
    ucode_parts
    ucode_initrd "$A" "$T/intel" "$T/main.gz"
    old_menu
    stub cp '[[ "${!#}" != */EFI/wootc/*ucode-* ]] || exit 1; command -p cp "$@"'
    run cfs_sync
    unchanged
    [ -z "$(ucode_files)" ]
}

@test "a rollback entry whose microcode does not fit is left out" {
    ucode_parts
    entry "$A" bootc_bluefin-1-0.conf
    ucode_initrd "$A" "$T/amd" "$T/main.gz"
    entry "$B" bootc_bluefin-2-1.conf
    ucode_initrd "$B" "$T/intel" "$T/main.gz"
    stub cp "[[ \"\${!#}\" != *ucode-$(sha "$T/amd")* ]] || exit 1; command -p cp \"\$@\""
    run cfs_sync --install
    [ "$status" -eq 0 ] || { echo "$output"; false; }
    [ "$(cfg | grep -c 'composefs=')" -eq 1 ]
    ! cfg | grep -q "(rollback)" || false
}

@test "a microcode file that no entry names is removed" {
    entry "$A" bootc_bluefin-1-1.conf
    ucode_parts
    ucode_initrd "$A" "$T/intel" "$T/main.gz"
    cfs_sync --install
    local old
    old=$(ucode_files)
    [ -n "$old" ]
    ucode_initrd "$A" "$T/amd" "$T/main.gz"
    cfs_sync
    [ ! -e "$old" ]
    cmp "$T/amd" "$(ucode_files)"
}
