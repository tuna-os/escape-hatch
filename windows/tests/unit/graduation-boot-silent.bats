#!/usr/bin/env bats
# A Graduation boot that never answers (#949, run 52908160158) leaves screen
# captures and a small record of what the host could see. A fake clock drives
# the wait.

bats_require_minimum_version 1.5.0

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    T="$BATS_TEST_TMPDIR"
    CLOCK="$T/clock" SHOTS="$T/shots" VERDICTS="$T/verdicts"
    ARTIFACT_DIR="$T/artifacts" PTY="$T/qemu.pty"
    SILENT="$ARTIFACT_DIR/graduation-boot-silent.txt"
    mkdir -p "$ARTIFACT_DIR"
    echo 1000 > "$CLOCK"
    : > "$SHOTS"; : > "$VERDICTS"
    printf 'early\n\033[0;32mlast serial line\033[0m\r\n' > "$PTY"
    # shellcheck source=tests/e2e/lib/linux-graduation.sh
    source "$REPO_ROOT/tests/e2e/lib/linux-graduation.sh"

    now() { cat "$CLOCK"; }
    sleep() { echo $(( $(now) + $1 )) > "$CLOCK"; }
    deadline_in() { echo $(( $(now) + $1 )); }
    past_deadline() { [ "$(now)" -ge "$1" ]; }
    qga_wait_down() { :; }
    qga_linux_probe() { return 1; }
    qga_windows_probe() { return 1; }
    snapshot_serial() { :; }
    demo_sendkeys() { :; }
    host_status_report() { echo 'VM status: running'; }
    SCREEN=same
    vm_screendump() {
        echo "$1 $(now)" >> "$SHOTS"
        if [ "$SCREEN" = same ]; then echo frame; else echo "$1"; fi > "$ARTIFACT_DIR/$1.png"
    }
    pass() { :; }
    info() { :; }
    warn() { :; }
    infra_fail() { echo "$*" >> "$VERDICTS"; }
    product_fail() { echo "$*" >> "$VERDICTS"; }
    set -Eeuo pipefail
}

# The status of the wait, without losing errexit inside it.
wait_status() {
    local rc=0
    graduation_wait_linux "$@" || rc=$?
    echo "$rc"
}

@test "a silent Graduation boot keeps spaced captures and a record" {
    [ "$(wait_status 'Graduation boot' 2700)" = 1 ]
    [ "$(wc -l < "$VERDICTS")" -eq 1 ]
    # Distinct names, 5 to 10 minutes apart, and one at the timeout.
    [ "$(wc -l < "$SHOTS")" -ge 5 ]
    [ "$(cut -d' ' -f1 "$SHOTS" | sort -u | wc -l)" -eq "$(wc -l < "$SHOTS")" ]
    awk 'NR==1{p=1000} {d=$2-p; if (d>600 || (d<300 && !/-(timeout|shell) /)) exit 1; p=$2}' "$SHOTS"
    grep -q '^graduation-boot-timeout ' "$SHOTS"
    grep -qx 'screen_changed=no' "$SILENT"
    grep -qx 'serial_snapshot=ok' "$SILENT"
    grep -qx 'last serial line' "$SILENT"
    grep -qx 'VM status: running' "$SILENT"
}

@test "the record says that the screen changed" {
    SCREEN=moving
    [ "$(wait_status 'Graduation boot' 2700)" = 1 ]
    grep -qx 'screen_changed=yes' "$SILENT"
}

@test "failed collection keeps the verdict and the original failure" {
    vm_screendump() { return 1; }
    snapshot_serial() { return 1; }
    host_status_report() { return 1; }
    rm "$PTY"
    [ "$(wait_status 'Graduation boot' 2700)" = 1 ]
    [ "$(wc -l < "$VERDICTS")" -eq 1 ]
    grep -qx 'screen_changed=unknown' "$SILENT"
    grep -qx 'serial_snapshot=failed' "$SILENT"
}

@test "a record that cannot be written keeps the verdict" {
    ARTIFACT_DIR="$T/absent"
    vm_screendump() { :; }
    [ "$(wait_status 'Graduation boot' 2700)" = 1 ]
    [ "$(wc -l < "$VERDICTS")" -eq 1 ]
}

@test "other boots and an answering boot write no record" {
    [ "$(wait_status 'Native boot' 900)" = 1 ]
    [ ! -s "$SHOTS" ]
    qga_linux_probe() { :; }
    [ "$(wait_status 'Graduation boot' 2700)" = 0 ]
    [ ! -e "$SILENT" ]
}

# Run 52968101581: the initramfs refused to mount the Windows drive and threw
# away ntfs-3g's error, so the record must ask the stuck guest for it.
@test "a silent Graduation boot retries the mount in the debug shell and records it" {
    demo_sendkeys() {
        printf '%s\n' "$@" >> "$T/keys"
        printf '$ echo wootc-probe-begin\nwootc-probe-begin\nntfs-3g says why\n' > "$PTY"
    }
    [ "$(wait_status 'Graduation boot' 2700)" = 1 ]
    grep -qx 'ctrl-alt-f9' "$T/keys"
    grep -qx 'ntfs-3g says why' "$SILENT"
    grep -qx 'ntfs-3g says why' "$ARTIFACT_DIR/graduation-boot-probe.txt"
    grep -q '^graduation-boot-shell ' "$SHOTS"
    grep -qx 'screen_changed=no' "$SILENT"
}

# The text that the QEMU keys of each demo_sendkeys call type, a line each.
typed_text() {
    awk 'BEGIN {
        n["spc"]=" "; n["minus"]="-"; n["equal"]="="; n["slash"]="/"; n["dot"]="."
        n["comma"]=","; n["semicolon"]=";"; n["apostrophe"]="\047"
        n["shift-semicolon"]=":"; n["shift-slash"]="?"; n["shift-dot"]=">"
        n["shift-7"]="&"; n["shift-8"]="*"; n["shift-4"]="$"; n["shift-9"]="("; n["shift-0"]=")"
        n["shift-backslash"]="|"; n["shift-minus"]="_"
    }
    { out=""
      for (i=1; i<=NF; i++) {
          if ($i=="ret") out=out "<ret>"
          else if ($i in n) out=out n[$i]
          else if ($i ~ /^shift-[a-z]$/) out=out toupper(substr($i,7))
          else if ($i ~ /^[a-z0-9]$/) out=out $i
          else out=out "<" $i ">"
      }
      print out }' "$1"
}

# cat, head and tail are not in every initramfs; sed, ls and dmesg are in
# dracut's base module.
@test "each command of the mount retry is typed whole and entered" {
    demo_sendkeys() { echo "$*" >> "$T/keys"; }
    graduation_probe_mount
    cat > "$T/expected" <<'EOT'
<ctrl-alt-f9>
exec >/dev/ttyS0 2>&1<ret>
echo wootc-probe-begin; mkdir -p /run/p<ret>
for d in $(blkid -t TYPE=ntfs -o device); do echo $d; ntfs-3g -o rw,umask=000,nosuid,nodev $d /run/p; echo rc=$?; umount /run/p; done<ret>
p=$(command -v ntfs-3g); echo $p; ls -l $p /usr/lib*/libntfs-3g* /usr/lib/*/libntfs-3g*<ret>
ls -l /dev/fuse; sed -n p /proc/cmdline; dmesg | sed -e :a -e '$q;N;16,$D;ba'<ret>
journalctl -b --no-pager -o short-monotonic -u wootc-attach<ret>
EOT
    diff "$T/expected" <(typed_text "$T/keys")
}

@test "the serial tail is of the stuck boot, not of the probe" {
    demo_sendkeys() { echo 'wootc-probe-begin' > "$PTY"; }
    [ "$(wait_status 'Graduation boot' 2700)" = 1 ]
    sed -n '/^--- serial: last 15 lines/,/^--- host/p' "$SILENT" > "$T/tail"
    grep -qx 'last serial line' "$T/tail"
    run ! grep -q 'wootc-probe-begin' "$T/tail"
}

@test "a long line of the probe is wrapped, not cut" {
    demo_sendkeys() { { echo wootc-probe-begin; printf '%0250d-end\n' 0; } > "$PTY"; }
    graduation_probe_mount
    grep -q -- '-end$' "$ARTIFACT_DIR/graduation-boot-probe.txt"
}

# Only a silent boot has used up the one-time boot: a reset at any other
# failure could start the armed move.
graduation_check_calls() {
    qga_powershell() { echo 'graduation armed'; }
    graduation_arm_debug_shell() { :; }
    graduation_restart_into_linux() { :; }
    graduation_windows_record() { echo windows-record >> "$T/calls"; }
    : > "$T/calls"
    step() { :; }
    local rc=0
    linux_graduation_check guid C: reset_vm > /dev/null || rc=$?
    [ "$rc" -eq 1 ]
}

@test "Windows is asked only after a silent Graduation boot" {
    graduation_check_calls
    grep -qx windows-record "$T/calls"
}

@test "a Windows that never went down is not reset" {
    qga_wait_down() { return 1; }
    graduation_check_calls
    [ ! -s "$T/calls" ]
}

@test "a debug shell that does not answer is named in the record" {
    demo_sendkeys() { :; }
    [ "$(wait_status 'Graduation boot' 2700)" = 1 ]
    grep -q 'no output from the debug shell' "$SILENT"
}

@test "shell text becomes QEMU key names" {
    [ "$(graduation_keys 'aB1 >/&;-.$()=|,_' | tr '\n' ' ')" = \
        'a shift-b 1 spc shift-dot slash shift-7 semicolon minus dot shift-4 shift-9 shift-0 equal shift-backslash comma shift-minus ret ' ]
    [ "$(graduation_keys "?:'" | tr '\n' ' ')" = 'shift-slash shift-semicolon apostrophe ret ' ]
    # No part of a line that cannot be typed is sent.
    run graduation_keys 'a~'
    [ "$status" -ne 0 ]
    [ -z "$output" ]
}

@test "after a silent Graduation boot Windows is asked what it saw" {
    reset_vm() { echo reset >> "$T/calls"; }
    qga_wait_windows() { echo "wait $1 ${WOOTC_WINDOWS_WAIT_REPORT:-}" >> "$T/calls"; }
    qga_powershell() { printf '%s' "$1" > "$T/script"; printf 'Volume - C: is Dirty\r\n'; }
    echo 'screen_changed=no' > "$SILENT"
    graduation_windows_record reset_vm C:
    [ "$(tr '\n' ' ' < "$T/calls")" = 'reset wait 600 info ' ]
    grep -qF 'C:\wootc\install\linux-graduation.' "$T/script"
    grep -qx 'Volume - C: is Dirty' "$ARTIFACT_DIR/graduation-boot-windows.txt"
    grep -qx 'Volume - C: is Dirty' "$SILENT"
}

# A fixture ESP as `wootc.exe graduate` leaves it, and a qga_powershell that
# runs the real script against it. CI's Ubuntu runners have pwsh.
esp_fixture() {
    command -v pwsh >/dev/null || skip "pwsh is not installed"
    ESP="$T/esp"
    local f
    mkdir -p "$ESP"/EFI/{fedora,redhat,wootc}
    for f in fedora redhat wootc; do
        printf '# wootc\n    linux /EFI/wootc/phase2-vmlinuz loop=/wootc/disks/root.disk wootc.host_uuid=AB ${wootc_graduate_args}\n' \
            > "$ESP/EFI/$f/grub.cfg"
    done
    for f in fedora/shimx64.efi fedora/grubx64.efi fedora/mmx64.efi wootc/phase2-vmlinuz wootc/phase2-initramfs.img; do
        echo "$f" > "$ESP/EFI/$f"
    done
    grubenv_block 'wootc_graduate=1111-aaaa,2222-bbbb' > "$ESP/EFI/wootc/grubenv"
    cp -a "$ESP" "$T/esp-before"
    engine_install_esp_ps() { printf '$espRoot = "%s/"\n' "$ESP"; }
    engine_install_esp_release_ps() { :; }
    qga_powershell() { pwsh -NoProfile -NonInteractive -Command "$1"; }
}

# grubenv_block <line> — a 1024-byte GRUB environment block with one variable.
grubenv_block() {
    local block
    block="# GRUB Environment Block"$'\n'"$1"$'\n'
    while ((${#block} < 1024)); do block+='#'; done
    printf '%s' "$block"
}

# wootc-esp-control refuses the graduation boot, and writes no native entry,
# if a file of its receipt (the menus, the signed chain, the Phase 2 pair)
# changed outside its transaction. The environment block is not one of them.
@test "arming the debug shell changes only the GRUB environment block" {
    esp_fixture
    [ "$(graduation_arm_debug_shell)" = DEBUGSHELL=grubenv ]
    run diff -rq "$T/esp-before" "$ESP"
    [ "$output" = "Files $T/esp-before/EFI/wootc/grubenv and $ESP/EFI/wootc/grubenv differ" ]
    # GRUB's save_env needs the size kept. The move's own value stays first;
    # an initrd honors only the rd. form of the shell argument.
    [ "$(wc -c < "$ESP/EFI/wootc/grubenv")" -eq 1024 ]
    grubenv_block 'wootc_graduate=1111-aaaa,2222-bbbb rd.systemd.debug_shell vconsole.keymap=us' \
        | cmp - "$ESP/EFI/wootc/grubenv"
}

@test "an environment block without an armed move is left alone" {
    esp_fixture
    local block
    for block in "$(grubenv_block 'wootc_graduate=')" 'wootc_graduate=1,2'; do
        printf '%s' "$block" > "$ESP/EFI/wootc/grubenv"
        run graduation_arm_debug_shell
        [[ "$output" != *DEBUGSHELL=* ]]
        printf '%s' "$block" | cmp - "$ESP/EFI/wootc/grubenv"
    done
}

@test "the record says why Windows could not be asked" {
    echo 'screen_changed=no' > "$SILENT"
    reset_vm() { return 1; }
    graduation_windows_record reset_vm C:
    grep -q 'Windows not asked: the reset failed' "$SILENT"
    reset_vm() { :; }
    qga_wait_windows() { return 1; }
    graduation_windows_record reset_vm C:
    grep -q 'Windows not asked: it did not answer' "$SILENT"
}
