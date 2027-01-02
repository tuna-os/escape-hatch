#!/usr/bin/env bats
# own-kernel.bats — WOOTC_E2E_OWN_KERNEL=1 (#717): the E2E boot of the
# "(own kernel, experimental)" entry, the default with Secure Boot off.
#
# The guest is a stub around a directory that stands for the Windows ESP: the
# PowerShell writes really change it, so the tests read what GRUB would read.
# No VM, no QGA.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    WORKFLOWS="$REPO_ROOT/../.github/workflows"
    E2E_DIR="$REPO_ROOT/tests/e2e"
    E2E="$E2E_DIR/run-e2e.sh"
    CHECK="$E2E_DIR/own-kernel-check.py"
    CALLS="$BATS_TEST_TMPDIR/calls"
    ESP="$BATS_TEST_TMPDIR/esp"
    STORAGE_DIR="$BATS_TEST_TMPDIR/storage"
    ARTIFACT_DIR="$BATS_TEST_TMPDIR/artifacts"
    mkdir -p "$ESP/EFI/fedora" "$ESP/EFI/wootc" "$ESP/EFI/redhat" "$STORAGE_DIR" "$ARTIFACT_DIR"
    : > "$CALLS"
    menu > "$ESP/EFI/fedora/grub.cfg"
    menu > "$ESP/EFI/wootc/grub.cfg"
    # Another system's menu: never read as ours, never written.
    printf 'set default=3\n' > "$ESP/EFI/redhat/grub.cfg"
    export REPO_ROOT E2E_DIR E2E CALLS ESP STORAGE_DIR ARTIFACT_DIR
}

absent() {
    if grep "$@"; then echo "unexpected match: $*" >&2; return 1; fi
}

# The shape wootc-cfs-boot writes, with the hook's own indented default line.
menu() {
    cat <<'CFG'
# wootc Phase 2 (composefs): bootc's entries from /sysroot/boot/loader/entries
set default=0
set timeout=5
# The own kernel is the default until a try of it fails (#717).
if [ "${wootc_own_try}" != "bootc_composefs-abc-vmlinuz" ]; then
            set default=wootc-own-kernel
fi
if [ -n "${wootc_graduate}" ]; then
    set default=0
fi

menuentry 'Dakota & Co 1.0' {
    linux /EFI/wootc/deployer-vmlinuz root=UUID=1 loop=/wootc/disks/root.disk
}

menuentry 'Dakota & Co 1.0 (own kernel, experimental)' --id wootc-own-kernel {
    linux /EFI/wootc/bootc_composefs-abc-vmlinuz root=UUID=1 loop=/wootc/disks/root.disk
}
CFG
}

OWN_CMDLINE='BOOT_IMAGE=(hd0,gpt1)/EFI/wootc/bootc_composefs-abc-vmlinuz root=UUID=1 loop=/wootc/disks/root.disk'

# drive <linux|windows|none>, with the guest's answers from the environment.
drive() {
    SEEN="$1" CMDLINE="${CMDLINE-$OWN_CMDLINE}" run bash -c '
        set -uo pipefail
        SCRIPT_DIR="$E2E_DIR" PTY="$STORAGE_DIR/qemu.pty" BOOTED=windows
        source "$E2E_DIR/lib/engine-install.sh"
        source "$E2E_DIR/lib/linux-graduation.sh"
        source "$E2E_DIR/lib/own-kernel.sh"
        rec() { printf "%s\n" "$*" >> "$CALLS"; }
        step() { :; }; pass() { :; }; info() { :; }; warn() { rec "warn $*"; }
        product_pass() { rec "product_pass $1"; }
        product_fail() { rec "product_fail $*"; }
        infra_fail() { rec "infra_fail $*"; }
        deadline_in() { echo 3; }
        T=0; past_deadline() { T=$((T + 1)); [ "$T" -gt "$1" ]; }
        sleep() { :; }
        # The serial grows: an earlier boot, then this one once Windows restarted.
        # SERIAL is "stale", "empty", or the text that the serial holds.
        snapshot_serial() {
            case "${SERIAL-ok}" in
                stale) return 1 ;;
                ok|empty) ;;
                # Printed by this boot: nothing of it before the restart.
                *)  : > "$PTY"
                    ! grep -qx windows-reboot "$CALLS" || printf "%s\n" "$SERIAL" > "$PTY"
                    return 0 ;;
            esac
            {
                echo "earlier boot: Command line: OLD-BOOT"
                ! grep -qx windows-reboot "$CALLS" || [ "${SERIAL-ok}" = empty ] || {
                    echo "BdsDxe: starting Boot0001"
                    printf "\033[0mGRUB-SAYS error: no such file\r\n"
                    echo "[    0.000000] Command line: $CMDLINE"
                    for n in $(seq 1 200); do echo "later line $n"; done
                    echo "Kernel panic - not syncing"
                }
            } > "$PTY"
        }
        list_esp() {
            local rel
            for rel in EFI/fedora/grub.cfg EFI/redhat/grub.cfg EFI/wootc/grub.cfg; do
                [ ! -f "$ESP/$rel" ] || echo "CFG $rel $(base64 -w0 < "$ESP/$rel")"
            done
            [ "${FREE-1234567}" = "" ] || echo "FREE ${FREE-1234567}"
            echo "SIZE 42 deployer-vmlinuz"
            [ ! -f "$ESP/EFI/wootc/grubenv" ] || echo "ENV $(base64 -w0 < "$ESP/EFI/wootc/grubenv")"
            local size n=0
            for size in ${INITRDS:-}; do n=$((n + 1)); echo "SIZE $size bootc_composefs-d$n-initrd"; done
            echo END
        }
        qga_powershell() {
            local rel data
            case "$1" in
                *FileStream*"Flush(\$true)"*)
                    rel=$(grep -oE "EFI/[a-z]+/grub\.cfg" <<<"$1" | head -1)
                    data=$(sed -n "s/.*FromBase64String(\"\([^\"]*\)\").*/\1/p" <<<"$1")
                    rec "write $rel"
                    base64 -d <<<"$data" > "$ESP/$rel" ;;
                *ReadAllBytes*)
                    [ "$BOOTED" != none ] || return 1
                    list_esp | sed "s/\$/\r/" ;;
                *"/enum {fwbootmgr}"*) [ "${BCD:-yes}" = no ] || echo "bootsequence {guid-1}" ;;
                *shutdown.exe*)
                    rec "windows-reboot"
                    cp "$ESP/EFI/fedora/grub.cfg" "$ARTIFACT_DIR/booted.cfg"
                    # GRUB records the try of the own kernel before it loads it.
                    printf "# GRUB Environment Block\nwootc_own_try=bootc_composefs-abc-vmlinuz\n" > "$ESP/EFI/wootc/grubenv"
                    BOOTED="$SEEN" ;;
                *Length*) echo 1024 ;;
            esac
            return 0
        }
        qga_wait_down() { [ "${LEFT:-yes}" = yes ]; }
        qga_linux_probe() { [ "$BOOTED" = linux ]; }
        qga_windows_probe() { [ "$BOOTED" = windows ]; }
        qga_call() {
            case "$*" in
                *"systemctl reboot"*) rec "linux-reboot"; BOOTED=windows ;;
                *modprobe*)
                    [ "${FACTS:-ok}" = ok ] || return 1
                    echo "cmdline=$CMDLINE"
                    echo "release=7.9.1"
                    echo "modules_dir=${MODULES_DIR:-present}"
                    [ "${MODULE-dummy}" = "" ] || {
                        echo "module=${MODULE-dummy}"
                        echo "module_file=/lib/modules/7.9.1/kernel/${MODULE-dummy}.ko.zst"
                        echo "modprobe_exit=${MODPROBE:-0}"
                        echo "module_loaded=${LOADED:-yes}"
                    }
                    echo END ;;
                *ExecMainExitTimestampMonotonic*)
                    if [ "${SYNC:-ok}" = never ]; then
                        printf "ActiveState=inactive\nExecMainExitTimestampMonotonic=0\n"
                    else
                        [ "${SYNC:-ok}" != baddefault ] || sed -i "s/^set default=.*/set default=1/" "$ESP/EFI/fedora/grub.cfg" "$ESP/EFI/wootc/grub.cfg"
                        [ "${SYNC:-ok}" = broken ] || printf "# GRUB Environment Block\n" > "$ESP/EFI/wootc/grubenv"
                        printf "ActiveState=inactive\nExecMainExitTimestampMonotonic=99\n"
                    fi ;;
                *HOST_ESP_UUID*) list_esp ;;
                *journalctl*)
                    [ "${SYNC:-ok}" = silent ] || echo "[wootc-cfs-boot] own-kernel-try cleared: bootc_composefs-abc-vmlinuz" ;;
            esac
            return 0
        }
        p2_reboot_observe() { echo windows; }
        qga_wait_windows() { [ "$BOOTED" = windows ]; }
        own_kernel_boot_check "{guid-1}" "C:" true
        echo "rc=$?"
        echo "--- end of run ---"
        own_kernel_print_diagnosis
    '
    echo "$output"
    cat "$CALLS"
}

defaults_are_zero() {
    [ "$(grep -c '^set default=0$' "$ESP/EFI/fedora/grub.cfg")" = 1 ]
    [ "$(grep -c '^set default=0$' "$ESP/EFI/wootc/grub.cfg")" = 1 ]
}

@test "a normal boot starts the own kernel and clears the try: own-kernel-boot is recorded" {
    cp "$ESP/EFI/fedora/grub.cfg" "$BATS_TEST_TMPDIR/before.cfg"
    drive linux
    [[ "$output" == *"rc=0"* ]]
    grep -qx 'product_pass own-kernel-boot' "$CALLS"
    absent -qE '^(product|infra)_fail' "$CALLS"
    grep -qx 'linux-reboot' "$CALLS"
    # The harness selected nothing: GRUB read the menu as it was, with only the
    # two lines that say on the console which file it read and which default it saw.
    { cat "$BATS_TEST_TMPDIR/before.cfg"
      echo 'echo "wootc-e2e-grub: config=${config_file}"'
      echo 'echo "wootc-e2e-grub: default=${default}"'
    } | cmp - "$ARTIFACT_DIR/booted.cfg"
    absent -q '^write EFI/redhat' "$CALLS"
    [ ! -e "$ARTIFACT_DIR/own-kernel-serial-boot.txt" ]
}

@test "the probe adds only two lines at the end, once" {
    menu > "$BATS_TEST_TMPDIR/in.cfg"
    python3 "$CHECK" probe "$BATS_TEST_TMPDIR/in.cfg" "$BATS_TEST_TMPDIR/out.cfg"
    head -n -2 "$BATS_TEST_TMPDIR/out.cfg" | cmp - "$BATS_TEST_TMPDIR/in.cfg"
    [ "$(grep -c 'wootc-e2e-grub:' "$BATS_TEST_TMPDIR/out.cfg")" = 2 ]
    python3 "$CHECK" probe "$BATS_TEST_TMPDIR/out.cfg" "$BATS_TEST_TMPDIR/again.cfg"
    cmp "$BATS_TEST_TMPDIR/out.cfg" "$BATS_TEST_TMPDIR/again.cfg"
}

@test "a boot of the wrong kernel saves what GRUB printed on that boot" {
    local saved="$ARTIFACT_DIR/own-kernel-serial-boot.txt"
    CMDLINE='BOOT_IMAGE=(hd0,gpt1)/EFI/wootc/deployer-vmlinuz root=UUID=1' drive linux
    grep -q 'GRUB-SAYS' "$saved"
    grep -q 'Command line: BOOT_IMAGE' "$saved"
    [[ "$output" == *"GRUB-SAYS"* ]]
    absent -qE 'OLD-BOOT|later line 200|Kernel panic' "$saved"
    [ "$(stat -c%s "$saved")" -le 65536 ]
}

@test "a stale or empty serial copy is said, and does not change the verdict" {
    for serial in stale empty; do
        : > "$CALLS"
        menu > "$ESP/EFI/fedora/grub.cfg"
        menu > "$ESP/EFI/wootc/grub.cfg"
        SERIAL="$serial" CMDLINE='BOOT_IMAGE=/EFI/wootc/deployer-vmlinuz' drive linux
        grep -qi "$serial" "$ARTIFACT_DIR/own-kernel-serial-boot.txt"
        [ "$(grep -c '^product_fail' "$CALLS")" = 1 ]
        absent -q '^infra_fail' "$CALLS"
    done
}

@test "the hosted run annotates a failed boot check once, and not a passed one" {
    local script="$BATS_TEST_TMPDIR/step.sh" evidence="$BATS_TEST_TMPDIR/evidence"
    python3 - "$WORKFLOWS/windows-e2e-hosted.yml" "$evidence" > "$script" <<'PY'
import sys, textwrap
step = open(sys.argv[1]).read().split('- name: Show why the own-kernel boot check failed\n', 1)[1]
body = step.split('run: |\n', 1)[1].split('\n\n', 1)[0]
print(textwrap.dedent(body).replace('/tmp/evidence', sys.argv[2]))
PY
    mkdir -p "$evidence/r1"
    echo run_id=r1 > "$evidence/run-e2e.current"
    annotate() {
        printf 'cmdline=%s\nrelease=7%%9\nmodules_dir=present\nEND\n' "$1" > "$evidence/r1/own-kernel-boot.txt"
        cd "$REPO_ROOT" && GITHUB_STEP_SUMMARY="$BATS_TEST_TMPDIR/summary" run bash -eo pipefail "$script"
    }
    annotate 'BOOT_IMAGE=/EFI/wootc/deployer-vmlinuz'
    [ "$status" -eq 0 ]
    [ "${#lines[@]}" = 1 ]
    [[ "$output" == '::error title='*'deployer-vmlinuz%0Arelease=7%259%0A'*'not the image'* ]]
    annotate "$OWN_CMDLINE"
    [ "$status" -eq 0 ]
    [ -z "$output" ]
    # With --replace-windows the native boot has a record of its own: a failed
    # Phase 2 one stays annotated beside it, and each annotation names its boot.
    native() {
        printf 'cmdline=%s\nrelease=7\nmodules_dir=present\nEND\n' "$1" > "$evidence/r1/own-kernel-native-boot.txt"
    }
    native "$OWN_CMDLINE"
    annotate 'BOOT_IMAGE=/EFI/wootc/deployer-vmlinuz'
    [ "$status" -eq 0 ]
    [ "${#lines[@]}" = 1 ]
    [[ "$output" == '::error title=Own-kernel boot check failed::'* ]]
    native 'BOOT_IMAGE=/EFI/wootc/deployer-vmlinuz'
    annotate "$OWN_CMDLINE"
    [ "${#lines[@]}" = 1 ]
    [[ "$output" == '::error title=Native own-kernel boot check failed::'* ]]
    annotate 'BOOT_IMAGE=/EFI/wootc/deployer-vmlinuz'
    [ "${#lines[@]}" = 2 ]
    [[ "${lines[0]}" == '::error title=Own-kernel boot check failed::'* ]]
    [[ "${lines[1]}" == '::error title=Native own-kernel boot check failed::'* ]]
    # No Phase 2 record: the native one is still read.
    rm "$evidence/r1/own-kernel-boot.txt"
    cd "$REPO_ROOT" && GITHUB_STEP_SUMMARY="$BATS_TEST_TMPDIR/summary" run bash -eo pipefail "$script"
    [ "${#lines[@]}" = 1 ]
}

@test "a missing or second entry, or a menu with the wrong default, fails before any boot" {
    for change in '/own kernel, experimental/,/^}/d' \
                  "s/^menuentry 'Dakota & Co 1.0' {/menuentry 'Two (own kernel, experimental)' {/" \
                  '/set default=wootc-own-kernel/d' \
                  's/^set default=0$/set default=1/' \
                  's/ --id wootc-own-kernel//'; do
        : > "$CALLS"
        menu | sed "$change" > "$ESP/EFI/fedora/grub.cfg"
        drive linux
        grep -q '^product_fail' "$CALLS"
        absent -qE '^(product_pass|write|windows-reboot)' "$CALLS"
    done
}

@test "a missing entry reports the free space and the file sizes of the ESP" {
    menu | sed '/own kernel, experimental/,/^}/d' > "$ESP/EFI/fedora/grub.cfg"
    drive linux
    [[ "$output" == *1234567* ]]
    [[ "$output" == *deployer-vmlinuz* ]]
}

@test "an own-kernel entry without its fixed id fails before any boot" {
    for change in 's/ --id wootc-own-kernel//' 's/--id wootc-own-kernel/--id wootc-own-kernel-old/'; do
        : > "$CALLS"
        menu | sed "$change" > "$ESP/EFI/fedora/grub.cfg"
        run python3 "$CHECK" entry "$ESP/EFI/fedora/grub.cfg"
        [ "$status" -eq 3 ]
        drive linux
        grep -q '^product_fail' "$CALLS"
        absent -qE '^(product_pass|write|windows-reboot)' "$CALLS"
        absent -q 'too small' "$CALLS"
    done
}

# missing_entry: the run without the entry must fail and write nothing.
missing_entry() {
    : > "$CALLS"
    menu | sed '/own kernel, experimental/,/^}/d' > "$ESP/EFI/fedora/grub.cfg"
    drive linux
    [ "$(grep -c '^product_fail' "$CALLS")" = 1 ]
    absent -qE '^(product_pass|write|windows-reboot)' "$CALLS"
}

@test "a missing entry on an ESP without the reserve fails and names the shortage" {
    FREE=16777215 INITRDS=224395264 missing_entry
    grep '^product_fail' "$CALLS" | grep 'too small' | grep -w 16777215 | grep -qw 16777216
}

@test "a missing entry on an ESP with the reserve does not blame a later initrd" {
    # The free space of run 51558714042, less than one more initrd.
    for free in 16777216 187781120; do
        FREE=$free INITRDS=224395264 missing_entry
        absent -q 'too small' "$CALLS"
        grep '^product_fail' "$CALLS" | grep -q SecureBoot
    done
}

@test "a missing entry without a recorded free space fails and guesses no cause" {
    FREE='' missing_entry
    absent -qE 'too small|SecureBoot' "$CALLS"
    grep '^product_fail' "$CALLS" | grep -q unknown
}

@test "a second or an already-default entry is not blamed on the space" {
    menu | sed 's/^set default=0$/set default=1/' > "$ESP/EFI/fedora/grub.cfg"
    FREE=1 INITRDS=224395264 drive linux
    grep -q '^product_fail' "$CALLS"
    absent -q 'too small' "$CALLS"
}

@test "a boot of the deployer kernel fails" {
    CMDLINE='BOOT_IMAGE=(hd0,gpt1)/EFI/wootc/deployer-vmlinuz root=UUID=1' drive linux
    grep -q '^product_fail' "$CALLS"
    absent -q '^product_pass' "$CALLS"
    grep -qx 'linux-reboot' "$CALLS"
}

@test "a missing module tree or a module that does not load fails" {
    MODULES_DIR=absent drive linux
    grep -q '^product_fail' "$CALLS"
    absent -q '^product_pass' "$CALLS"
    : > "$CALLS"
    MODPROBE=1 LOADED=no drive linux
    grep -q '^product_fail' "$CALLS"
    absent -q '^product_pass' "$CALLS"
}

@test "without a module to load the run has no pass and no product verdict" {
    MODULE='' drive linux
    grep -q '^infra_fail' "$CALLS"
    absent -q '^product_' "$CALLS"
}

@test "Windows instead of Linux fails with the serial tail" {
    drive windows
    [[ "$output" == *"rc=0"* ]]
    [[ "$output" == *"Kernel panic"* ]]
    grep -q '^product_fail' "$CALLS"
    absent -q '^product_pass' "$CALLS"
    defaults_are_zero
}

# The diagnosis, as the end of the run prints it again.
diagnosis() { sed -n '/^--- end of run ---$/,$p' <<<"$output" | grep '^own-kernel-diag: '; }

@test "the diagnosis keeps what GRUB said it read, even before many later lines" {
    local later
    later=$(printf 'Booting line %s\n' {1..30})
    SERIAL=$'\e[0mwootc-e2e-grub: config=(hd0,gpt1)/EFI/fedora/grub.cfg\r\nwootc-e2e-grub: default=0\r\n'"$later" drive windows
    run diagnosis
    echo "$output"
    grep -qF 'grub-saw: wootc-e2e-grub: config=(hd0,gpt1)/EFI/fedora/grub.cfg' <<<"$output"
    grep -qF 'grub-saw: wootc-e2e-grub: default=0' <<<"$output"
}

@test "the diagnosis says when GRUB printed no probe line" {
    SERIAL='GRUB version 2.12' drive windows
    run diagnosis
    grep -qF 'grub-saw: <no probe line on the serial console>' <<<"$output"
}

@test "Windows instead of Linux: the end of the log has the written menu, the menu after that boot and GRUB's lines" {
    SERIAL=$'\e[0mGRUB version 2.12\r\nerror: no such entry\r\nunrelated noise\n::error::from the guest' drive windows
    run diagnosis
    echo "$output"
    local title="Dakota & Co 1.0 (own kernel, experimental)"
    grep -qF "before EFI/fedora/grub.cfg: set default=0" <<<"$output"
    grep -qF "before EFI/fedora/grub.cfg: menuentry 'Dakota & Co 1.0' {" <<<"$output"
    grep -qF "before EFI/wootc/grub.cfg: menuentry '$title' --id wootc-own-kernel {" <<<"$output"
    grep -qF "after-boot EFI/fedora/grub.cfg: set default=0" <<<"$output"
    grep -qF "after-boot grubenv: wootc_own_try=bootc_composefs-abc-vmlinuz" <<<"$output"
    grep -qF 'serial: GRUB version 2.12' <<<"$output"
    grep -qF 'serial: error: no such entry' <<<"$output"
    absent -qE 'unrelated noise|\[0m|redhat' <<<"$output"
    # The hook's indented default line is not the menu's default.
    absent -qF 'set default=wootc-own-kernel' <<<"$output"
}

@test "a boot of the deployer kernel: the end of the log has the booted command line and the menus" {
    CMDLINE='BOOT_IMAGE=(hd0,gpt1)/EFI/wootc/deployer-vmlinuz root=UUID=1' drive linux
    run diagnosis
    echo "$output"
    grep -qF 'cmdline: BOOT_IMAGE=(hd0,gpt1)/EFI/wootc/deployer-vmlinuz root=UUID=1' <<<"$output"
    grep -qF "before EFI/fedora/grub.cfg: set default=0" <<<"$output"
    grep -qF 'after-boot EFI/fedora/grub.cfg: set default=0' <<<"$output"
}

@test "no agent at all: the end of the log has the menu and the last serial lines" {
    SERIAL=$'GRUB version 2.12\r\n\e[0m[drm] Kernel panic - not syncing\r\nwaiting for root device' drive none
    run diagnosis
    echo "$output"
    grep -qF 'booted: no agent identified itself' <<<"$output"
    grep -qF "before EFI/fedora/grub.cfg: set default=0" <<<"$output"
    grep -qF 'serial: GRUB version 2.12' <<<"$output"
    grep -qF 'last-serial: [drm] Kernel panic - not syncing' <<<"$output"
    grep -qF 'last-serial: waiting for root device' <<<"$output"
}

@test "a Windows that never leaves: the end of the log has the menu" {
    LEFT=no drive windows
    run diagnosis
    echo "$output"
    grep -qF 'booted: Windows did not leave' <<<"$output"
    grep -qF "before EFI/fedora/grub.cfg: set default=0" <<<"$output"
}

@test "a Linux whose kernel cannot be read: the end of the log has the menus" {
    FACTS=none drive linux
    grep -q '^infra_fail .*kernel facts' "$CALLS"
    absent -q '^product_' "$CALLS"
    run diagnosis
    echo "$output"
    grep -qF 'booted: Linux, its kernel could not be read' <<<"$output"
    grep -qF "before EFI/fedora/grub.cfg: set default=0" <<<"$output"
}

@test "a passing boot prints no diagnosis" {
    drive linux
    absent -q 'own-kernel-diag' <<<"$output"
}

# Every exit of a run goes through cleanup, which prints much on its own.
@test "a failed run prints the diagnosis last, after the cleanup output" {
    run bash -c '
        wootc_result_abort() { :; }; wootc_report_failure() { :; }; run_state() { :; }
        cache_downloaded_iso() { :; }; container() { :; }
        capture_vm_diagnostics() { echo "vm diagnostics"; }
        host_stop_vm() { echo "stopping the VM"; }
        own_kernel_print_diagnosis() { echo DIAGNOSIS; }; qga_print_failures() { :; }
        DOCKER=container VIDEO_STARTED=false KEEP_CONTAINER=false
        eval "$(sed -n "/^cleanup() {/,/^}/p" "$E2E")"
        false
        cleanup'
    echo "$output"
    [ "$status" -eq 1 ]
    [ "${lines[-1]}" = DIAGNOSIS ]
}

@test "no agent at all fails, and says that Windows did not come back" {
    drive none
    [[ "$output" == *"rc=1"* ]]
    [[ "$output" == *"Kernel panic"* ]]
    grep -q '^product_fail' "$CALLS"
}

@test "an unverified bootsequence does not restart" {
    BCD=no drive linux
    absent -qx 'windows-reboot' "$CALLS"
    grep -q '^infra_fail' "$CALLS"
    defaults_are_zero
}

@test "a try left on record, a wrong default, no cleared line or no sync fails" {
    for sync in broken baddefault silent never; do
        : > "$CALLS"
        menu > "$ESP/EFI/fedora/grub.cfg"
        menu > "$ESP/EFI/wootc/grub.cfg"
        rm -f "$ESP/EFI/wootc/grubenv"
        SYNC="$sync" drive linux
        grep -q '^product_fail' "$CALLS"
        absent -q '^product_pass' "$CALLS"
    done
}

@test "the menu that wootc-cfs-boot really writes passes this check" {
    local boot="$BATS_TEST_TMPDIR/boot" dir=bootc_composefs-abc
    mkdir -p "$boot/loader/entries" "$boot/$dir"
    printf 'title Bluefin\nlinux /boot/%s/vmlinuz\ninitrd /boot/%s/initrd\noptions root=UUID=1 loop=/wootc/disks/root.disk\n' \
        "$dir" "$dir" > "$boot/loader/entries/a.conf"
    echo kernel > "$boot/$dir/vmlinuz"
    echo initrd > "$boot/$dir/initrd"
    : > "$ESP/EFI/wootc/wootc-owned.txt"
    echo deployer > "$ESP/EFI/wootc/deployer-vmlinuz"
    echo overlay > "$ESP/EFI/wootc/phase2-overlay.cpio"
    printf '\006\000\000\000\000' > "$BATS_TEST_TMPDIR/sb"
    WOOTC_SECURE_BOOT_VAR="$BATS_TEST_TMPDIR/sb" \
        bash "$REPO_ROOT/payload/migration/wootc-cfs-boot" sync --boot "$boot" --esp "$ESP"
    python3 "$CHECK" entry "$ESP/EFI/fedora/grub.cfg"
    # The harness's stub kernel name is that of the menu.
    drive linux
    grep -qx 'product_pass own-kernel-boot' "$CALLS"
    [ "$(grub_default "$ARTIFACT_DIR/booted.cfg")" = 'Bluefin (own kernel, experimental)' ]
}

# grub_default <grub.cfg> — the title of the entry that Fedora's GRUB starts
# for the menu's default (get_entry_number_helper in
# grub-core/normal/menu.c of rhboot/grub2): the hook's own-kernel default when
# the menu has it (no try on record), else the `set default=` line. First the
# ids, up to the first space of the value, then the titles, then a number. A
# menuentry without --id has its title as its id.
grub_default() {
    python3 - "$1" <<'PY'
import re, sys
data = open(sys.argv[1]).read()
hook = re.search(r"^[ \t]+set default=(wootc-own-kernel)$", data, re.M)
value = (hook or re.search(r"^set default=(.*)$", data, re.M))[1].strip("'")
entries = re.findall(r"^menuentry '([^']*)'(?: --id (\S+))?", data, re.M)
word = value.split()[0]
for match in ([i for i, (t, d) in enumerate(entries) if (d or t) == word],
              [i for i, (t, d) in enumerate(entries) if t == value]):
    if match:
        print(entries[match[0]][0])
        break
else:
    print(entries[int(value) if value.isdigit() else 0][0])
PY
}

# Run 51680274463: a title that starts with the whole title of another entry
# and a space selects that other entry on Fedora's GRUB.
@test "GRUB starts the own-kernel entry when the normal title is one word" {
    menu | sed 's/Dakota & Co 1\.0/Bluefin/' > "$ESP/EFI/fedora/grub.cfg"
    cp "$ESP/EFI/fedora/grub.cfg" "$ESP/EFI/wootc/grub.cfg"
    drive linux
    run grub_default "$ARTIFACT_DIR/booted.cfg"
    echo "GRUB starts: $output"
    [ "$output" = 'Bluefin (own kernel, experimental)' ]
}

# ── The knob ─────────────────────────────────────────────────────────────────

@test "the knob refuses every combination that would change what it proves" {
    knob() { env WOOTC_E2E_OWN_KERNEL=1 "$@" 2>&1; }
    for args in 'WOOTC_E2E_FIRMWARE_DB=2023 bash RUN' 'WOOTC_E2E_BITLOCKER=on bash RUN' \
                'bash RUN --offline' 'bash RUN --gui-install --replace-windows --remove-windows' \
                'bash RUN --gui-install --msix-package' 'bash RUN --gui-install --engine-install' \
                'WOOTC_E2E_GUI_FRONTEND=native bash RUN --gui-install --small-esp-refusal ghcr.io/projectbluefin/dakota:stable' \
                'bash RUN --phase3' 'bash RUN --recovery-check' 'bash RUN --mok-miss-first' \
                'WOOTC_E2E_SNAPSHOT_OUT=/nowhere bash RUN'; do
        # shellcheck disable=SC2086
        run knob ${args/RUN/$E2E}
        echo "$args -> $status $output"
        [ "$status" -eq 2 ]
        [[ "$output" == *WOOTC_E2E_OWN_KERNEL* ]]
    done
    run env WOOTC_E2E_OWN_KERNEL=yes bash "$E2E"
    [ "$status" -eq 2 ]
}

@test "the knob gives the EFI partition 1024 MiB before the VM starts" {
    line() { grep -nE "$1" "$E2E" | tail -1 | cut -d: -f1; }
    cp "$E2E_DIR/autounattend.xml" "$BATS_TEST_TMPDIR/answer.xml"
    bash -c 'source "$E2E_DIR/lib/engine-install.sh"; source "$E2E_DIR/lib/own-kernel.sh"
        answer_esp_render "$1" "$OWN_KERNEL_ESP_MIB"' _ "$BATS_TEST_TMPDIR/answer.xml"
    run diff "$E2E_DIR/autounattend.xml" "$BATS_TEST_TMPDIR/answer.xml"
    [ "$(grep -c '^[<>]' <<<"$output")" = 2 ]
    grep -qE '^> +<Size>1024</Size>' <<<"$output"
    [ "$(line 'answer_esp_render .*OWN_KERNEL_ESP_MIB')" -lt "$(line '^if ! compose_up_windows; then')" ]
}

@test "own-kernel-boot is required only with the knob" {
    local block
    block=$(sed -n '/^# The own-kernel boot (#717)/,/^fi$/p' "$E2E")
    [ -n "$block" ]
    required() { OWN_KERNEL="$1" RESULT_REQUIRED="$2" bash -c "$block"$'\nprintf %s "$RESULT_REQUIRED"'; }
    [ "$(required false '')" = '' ]
    [ "$(required false gui-install)" = gui-install ]
    [ "$(required true '')" = own-kernel-boot ]
    [ "$(required true gui-install)" = gui-install,own-kernel-boot ]
    python3 "$E2E_DIR/lib/results.py" init "$BATS_TEST_TMPDIR/ledger" run --scenario full-cycle --required own-kernel-boot
}

# ── The firmware ─────────────────────────────────────────────────────────────

# seed <true|false>: the calls run-e2e.sh makes before the VM starts. As on a
# fresh runner, the image can be read only after ensure_ssh_image built it.
seed() {
    # Compose, as far as this test needs it: its arguments, and what the
    # override would mount over the image's vars template.
    COMPOSE_STUB="$BATS_TEST_TMPDIR/compose"
    cat > "$COMPOSE_STUB" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" > "$BATS_TEST_TMPDIR/compose-args"
printf '%s\n' "${WOOTC_E2E_OVMF_VARS:-}" > "$BATS_TEST_TMPDIR/compose-template"
STUB
    chmod +x "$COMPOSE_STUB"
    export COMPOSE_STUB BATS_TEST_TMPDIR
    OWN_KERNEL="$1" run bash -c '
        set -uo pipefail
        SCRIPT_DIR="$E2E_DIR" FIRMWARE_DB="${FIRMWARE_DB:-}" DOCKER=template
        info() { :; }; infra_fail() { echo "infra_fail $*"; }
        source "$E2E_DIR/lib/vm-start.sh"
        ensure_ssh_image() {
            echo ensure-image >> "$CALLS"
            [ "${BUILD:-ok}" = ok ] || return 1
            IMAGE_BUILT=true
        }
        template() {
            echo "container $*" >> "$CALLS"
            [ "${IMAGE_BUILT:-false}" = true ] || return 125
            echo template-vars
        }
        virt-fw-vars() {
            echo "virt-fw-vars $*" >> "$CALLS"
            local file="" off=false
            while [ $# -gt 0 ]; do
                case "$1" in
                    --inplace) file="$2"; shift ;;
                    --set-false) [ "$2" != SecureBootEnable ] || off=true; shift ;;
                esac
                shift
            done
            [ "$off" != true ] || echo secure-boot-off >> "$file"
        }
        source "$E2E_DIR/lib/own-kernel.sh"
        wootc_vm_call() { :; }
        wootc_vm_configure template ctr "$E2E_DIR" "$E2E_DIR/compose.yml" "$COMPOSE_STUB"
        eval "$(sed -n "/^firmware_vars_from_template() {/,/^}/p;/^seed_firmware_db() {/,/^}/p" "$E2E")"
        eval "$(sed -n "/^own_kernel_discard_vars/p;/^seed_firmware_db ||/p;/^own_kernel_seed_vars ||/p" "$E2E")"
        wootc_vm_compose_up
    '
    echo "$output"
}

@test "the knob turns Secure Boot off in the vars file and marks the file" {
    local vars="$STORAGE_DIR/windows_secure.vars"
    seed true
    [ "$status" -eq 0 ]
    [ "$(head -n 1 "$vars")" = template-vars ]
    grep -q -- "--inplace $vars .*--set-false SecureBootEnable" "$CALLS"
    # Vars that Windows already booted from are kept, not replaced.
    echo booted > "$vars"
    seed true
    [ "$(head -n 1 "$vars")" = booted ]
    # The next run without the knob gets Dockur's stock vars.
    seed false
    [ "$status" -eq 0 ]
    [ ! -e "$vars" ]
    [ -z "$(ls "$STORAGE_DIR")" ]
}

@test "the seeding builds the missing VM image before it reads the template" {
    seed true
    [ "$status" -eq 0 ]
    [ "$(head -n 1 "$STORAGE_DIR/windows_secure.vars")" = template-vars ]
    [ "$(sed -n 1p "$CALLS")" = ensure-image ]
    [[ "$(sed -n 2p "$CALLS")" == "container run "* ]]
}

@test "a failed image build stops the seeding and leaves no vars file" {
    BUILD=failed seed true
    [ "$status" -ne 0 ]
    grep -qx ensure-image "$CALLS"
    absent -qE '^(container|virt-fw-vars)' "$CALLS"
    [ -z "$(ls "$STORAGE_DIR")" ]
}

@test "an existing vars file is kept and only its Secure Boot setting is edited" {
    echo booted > "$STORAGE_DIR/windows_secure.vars"
    seed true
    [ "$status" -eq 0 ]
    [ "$(head -n 1 "$STORAGE_DIR/windows_secure.vars")" = booted ]
    grep -q -- "--inplace $STORAGE_DIR/windows_secure.vars .*--set-false SecureBootEnable" "$CALLS"
}

# Dockur's full Windows install may replace the vars file in the storage
# directory (run 51607343303), so the template it copies from is replaced too.
@test "the knob mounts a template with Secure Boot off over the image's template" {
    local override="$E2E_DIR/compose.own-kernel.yml" template
    seed true
    [ "$status" -eq 0 ]
    [ "$(cat "$BATS_TEST_TMPDIR/compose-args")" = "-f $E2E_DIR/compose.yml -f $override up -d windows" ]
    # shellcheck disable=SC2016 # compose expands it
    grep -qF -- '- ${WOOTC_E2E_OVMF_VARS}:/usr/share/OVMF/OVMF_VARS_4M.ms.fd:ro' "$override"
    template=$(cat "$BATS_TEST_TMPDIR/compose-template")
    [[ "$template" == /* && "$template" != "$STORAGE_DIR"/* ]]
    [ "$(cat "$template")" = $'template-vars\nsecure-boot-off' ]
    # A template that an earlier run left is read from the image again.
    echo stale > "$template"
    seed true
    [ "$(cat "$template")" = $'template-vars\nsecure-boot-off' ]
}

@test "without the knob compose gets no override and no template is made" {
    WOOTC_VM_COMPOSE_OVERRIDE=/inherited seed false
    [ "$status" -eq 0 ]
    [ "$(cat "$BATS_TEST_TMPDIR/compose-args")" = "-f $E2E_DIR/compose.yml up -d windows" ]
    [ -z "$(cat "$BATS_TEST_TMPDIR/compose-template")" ]
    absent -qE '^(ensure-image|container|virt-fw-vars)' "$CALLS"
    absent -q 'OVMF_VARS' "$E2E_DIR/compose.yml"
}

@test "without the knob a vars file that is not ours stays as it is" {
    echo dockur > "$STORAGE_DIR/windows_secure.vars"
    seed false
    [ "$(cat "$STORAGE_DIR/windows_secure.vars")" = dockur ]
    [ ! -s "$CALLS" ]
    [ "$(ls "$STORAGE_DIR")" = windows_secure.vars ]
}

@test "the knob never edits the db cell that an earlier run left" {
    echo stripped > "$STORAGE_DIR/windows_secure.vars"
    echo none > "$STORAGE_DIR/windows_secure.vars.firmware-db"
    seed true
    [ "$(head -n 1 "$STORAGE_DIR/windows_secure.vars")" = template-vars ]
}

@test "only False from Windows counts as Secure Boot off" {
    observed() {
        run env ANSWER="$2" OWN_KERNEL="$1" bash -c '
            source "$E2E_DIR/lib/own-kernel.sh"
            infra_pass() { echo pass; }; infra_fail() { echo "infra_fail"; }
            qga_powershell() { printf "%s\r\n" "$ANSWER"; }
            own_kernel_assert_secure_boot_off'
    }
    observed true False
    [ "$status" -eq 0 ]
    for answer in True error ''; do
        observed true "$answer"
        [ "$status" -ne 0 ]
        [[ "$output" == infra_fail ]]
    done
    observed false True
    [ "$status" -eq 0 ]
    [ -z "$output" ]
}

@test "run-e2e seeds before the VM, asserts in Windows, and boots the entry before uninstall" {
    line() { grep -nE "$1" "$E2E" | tail -1 | cut -d: -f1; }
    [ "$(line '^own_kernel_seed_vars \|\|')" -lt "$(line '^if ! compose_up_windows; then')" ]
    [ "$(line '^own_kernel_assert_secure_boot_off \|\|')" -gt "$(line '^assert_firmware_db \|\|')" ]
    [ "$(line '^own_kernel_turn_secure_boot_off \|\|')" -gt "$(line '^qga_wait_settled$')" ]
    [ "$(line '^own_kernel_turn_secure_boot_off \|\|')" -lt "$(line '^own_kernel_assert_secure_boot_off \|\|')" ]
    [ "$(line 'own_kernel_boot_check "\$PHASE2_GUID"')" -gt "$(line '^    first_boot_summary_check$')" ]
    [ "$(line 'own_kernel_boot_check "\$PHASE2_GUID"')" -lt "$(line '^    uninstall_check$')" ]
}

# ── Secure Boot after the Windows install ────────────────────────────────────
# Dockur deletes the vars file when it starts a fresh install (run 51584202281).

# correct <true|false>: own_kernel_turn_secure_boot_off and the assertion, with
# a guest whose Secure Boot answer follows the vars file. FAIL names one step
# that fails.
correct() {
    OWN_KERNEL="$1" run bash -c '
        set -uo pipefail
        SCRIPT_DIR="$E2E_DIR" CONTAINER_NAME=vm
        source "$E2E_DIR/lib/own-kernel.sh"
        rec() { printf "%s\n" "$*" >> "$CALLS"; }
        ok() { [ "${FAIL:-}" != "$1" ]; }
        step() { :; }; pass() { :; }; warn() { :; }; info() { echo "info $*"; }
        infra_pass() { rec "infra_pass $1"; }; infra_fail() { rec "infra_fail $*"; }
        deadline_in() { echo 3; }
        T=0; past_deadline() { T=$((T + 1)); [ "$T" -gt "$1" ]; }
        sleep() { :; }
        qga_powershell() {
            case "$1" in
                *Confirm-SecureBootUEFI*)
                    rec check
                    if grep -qx off "$STORAGE_DIR/windows_secure.vars"; then printf "False\r\n"
                    else printf "%s\r\n" "${ANSWER-True}"; fi ;;
                *"shutdown.exe /s"*) rec shutdown ;;
            esac
        }
        wootc_vm_call() {
            case "$1 ${3:-}" in
                "exec pkill") rec hold; ok hold ;;
                "exec ps") echo "UID PID CMD"; ok poweroff || echo "root 9 qemu-system-x86_64" ;;
                stop\ *) rec stop; ok stop ;;
                cp\ *) rec copy-qga; ok copy ;;
                *) rec "unexpected $*" ;;
            esac
        }
        virt-fw-vars() {
            rec "edit $*"
            ok edit || return 1
            [ "${FAIL:-}" = no-effect ] || echo off >> "$STORAGE_DIR/windows_secure.vars"
        }
        compose_up_windows() { rec start; ok start; }
        wootc_vm_wait_argv() { ok qemu; }
        qga_wait_windows() { rec identify; ok identify; }
        qga_call() { rec "$*"; }
        qga_wait_settled() { rec settled; }
        own_kernel_turn_secure_boot_off && own_kernel_assert_secure_boot_off
    '
    echo "$output"
    cat "$CALLS"
}

installed_vm() {
    echo booted-entries > "$STORAGE_DIR/windows_secure.vars"
    echo secure-boot-off > "$STORAGE_DIR/windows_secure.vars.own-kernel"
    touch "$STORAGE_DIR/windows.boot"
    : > "$CALLS"
}

@test "Secure Boot on after the install: stop, edit the same vars, start, check" {
    installed_vm
    correct true
    [ "$status" -eq 0 ]
    [ "$(grep -vE '^(settime|infra_pass)' "$CALLS" | sed 's/^edit .*/edit/' | tr '\n' ' ')" = \
        'check hold shutdown stop edit start copy-qga identify settled check check ' ]
    grep -qx settime "$CALLS"
    grep -q -- "--inplace $STORAGE_DIR/windows_secure.vars --set-false SecureBootEnable" "$CALLS"
    # The boot entries and the marker stay.
    grep -qx booted-entries "$STORAGE_DIR/windows_secure.vars"
    [ -e "$STORAGE_DIR/windows_secure.vars.own-kernel" ]
    [[ "$output" == *"before the edit: 'True'"* ]]
    [[ "$output" == *"after the restart: 'False'"* ]]
    absent -q '^infra_fail' "$CALLS"
}

@test "Secure Boot already off, or the knob off: no restart" {
    installed_vm
    echo off >> "$STORAGE_DIR/windows_secure.vars"
    correct true
    [ "$status" -eq 0 ]
    [[ "$output" == *"before the edit: 'False'"* ]]
    absent -qE '^(hold|shutdown|stop|edit|start)' "$CALLS"
    installed_vm
    correct false
    [ "$status" -eq 0 ]
    [ ! -s "$CALLS" ]
}

@test "a failed stop, edit or start is an infra_fail and ends there" {
    for case in hold:shutdown poweroff:stop stop:edit edit:start start:copy-qga qemu:copy-qga copy:identify; do
        installed_vm
        FAIL="${case%:*}" correct true
        echo "$case"
        [ "$status" -ne 0 ]
        grep -q '^infra_fail' "$CALLS"
        absent -q "^${case#*:}" "$CALLS"
    done
    installed_vm
    FAIL=identify correct true
    [ "$status" -ne 0 ]
    absent -q '^settled' "$CALLS"
}

@test "Secure Boot that stays on after the restart still stops the run" {
    installed_vm
    FAIL=no-effect correct true
    [ "$status" -ne 0 ]
    grep -qx start "$CALLS"
    grep -q '^infra_fail .*Secure Boot is not off' "$CALLS"
}

@test "without Dockur's installed marker the VM is not restarted: it would reinstall" {
    installed_vm
    rm "$STORAGE_DIR/windows.boot"
    correct true
    [ "$status" -ne 0 ]
    grep '^infra_fail' "$CALLS" | grep -q windows.boot
    absent -qE '^(stop|edit|start)' "$CALLS"
}

# ── The workflows ────────────────────────────────────────────────────────────

@test "the weekly and manual workflow turns the knob on; every other caller leaves it off" {
    grep -q 'own_kernel: { type: boolean, default: false }' "$WORKFLOWS/windows-e2e-hosted.yml"
    grep -q "WOOTC_E2E_OWN_KERNEL: \${{ inputs.own_kernel && '1' || '0' }}" "$WORKFLOWS/windows-e2e-hosted.yml"
    grep -A1 'Install virt-fw-vars' "$WORKFLOWS/windows-e2e-hosted.yml" | grep -q 'inputs.own_kernel'
    # Its ESP is 512 MiB: a base image would only be downloaded and dropped.
    grep -A1 'name: Pull pre-installed Windows base image' "$WORKFLOWS/windows-e2e-hosted.yml" | grep -qF '&& !inputs.own_kernel '
    run grep -lE '^ +own_kernel: true' "$WORKFLOWS"/*.yml
    [ "$output" = "$WORKFLOWS/windows-e2e-own-kernel.yml" ]
    # One cron line, on one weekday: once a week, and by hand.
    grep -q '^  schedule:$' "$WORKFLOWS/windows-e2e-own-kernel.yml"
    grep -q '^  workflow_dispatch:$' "$WORKFLOWS/windows-e2e-own-kernel.yml"
    [ "$(grep -c -- '- cron:' "$WORKFLOWS/windows-e2e-own-kernel.yml")" = 1 ]
    grep -qE "^    - cron: '[0-9]+ [0-9]+ \* \* [0-6]'$" "$WORKFLOWS/windows-e2e-own-kernel.yml"
    absent -qE '^  (push|pull_request|pull_request_target|workflow_run|workflow_call):|: write|secrets' "$WORKFLOWS/windows-e2e-own-kernel.yml"
    absent -q 'own.kernel' "$E2E_DIR/matrix.tsv"
}

@test "an own-kernel run also uploads its text logs as a small artifact" {
    local step path
    step=$(sed -n '/- name: Upload the own-kernel boot logs/,/if-no-files-found/p' "$WORKFLOWS/windows-e2e-hosted.yml")
    grep -qF "if: always() && inputs.own_kernel && steps.safe_logs.outcome == 'success'" <<<"$step"
    grep -qF "name: own-kernel-logs-\${{ inputs.case_name || 'run' }}-\${{ github.run_id }}-\${{ github.run_attempt }}" <<<"$step"
    for path in '/tmp/evidence/*/own-kernel-*' '/tmp/evidence/*/results.jsonl' /tmp/evidence/qemu-serial.log \
                /tmp/evidence/run-e2e-console.log /tmp/evidence/failure-ledger.txt; do
        grep -qxE " +$(sed 's/[*.]/\\&/g' <<<"$path")" <<<"$step"
    done
    # One upload of these records: a second one would store the same logs twice.
    [ "$(grep -cF '/tmp/evidence/*/own-kernel-*' "$WORKFLOWS/windows-e2e-hosted.yml")" = 1 ]
    grep -qF 'retention-days: 14' <<<"$step"
}

# ── After "Replace Windows": the native entry ────────────────────────────────

# The shape a native sync writes with the tester marker: the own-kernel entry
# is there, and the native entry stays the default.
native_menu() {
    cat <<'CFG'
# wootc (composefs): bootc's entries from /sysroot/boot/loader/entries
set default=wootc-native
set timeout=5

menuentry 'Dakota 1.0' --id wootc-native {
    linux /EFI/wootc/deployer-vmlinuz root=UUID=2
}

menuentry 'Dakota 1.0 (own kernel, experimental)' --id wootc-own-kernel {
    linux /EFI/wootc/bootc_composefs-abc-vmlinuz root=UUID=2
}
CFG
}

# native_drive <what boots> — own_kernel_native_check from Windows, on a menu
# that a native sync left on the ESP.
native_drive() {
    echo marker > "$ESP/EFI/wootc/native-own-kernel"
    echo kernel > "$ESP/EFI/wootc/bootc_composefs-abc-vmlinuz"
    local cmdline="${CMDLINE-BOOT_IMAGE=(hd0,gpt1)/EFI/wootc/bootc_composefs-abc-vmlinuz root=UUID=2}"
    SEEN="$1" CMDLINE="$cmdline" run bash -c '
        set -uo pipefail
        SCRIPT_DIR="$E2E_DIR" PTY="$STORAGE_DIR/qemu.pty" BOOTED=windows
        source "$E2E_DIR/lib/engine-install.sh"
        source "$E2E_DIR/lib/linux-graduation.sh"
        source "$E2E_DIR/lib/own-kernel.sh"
        rec() { printf "%s\n" "$*" >> "$CALLS"; }
        step() { :; }; pass() { :; }; info() { :; }; warn() { :; }
        product_pass() { rec "product_pass $1"; }
        product_fail() { rec "product_fail $*"; }
        infra_fail() { rec "infra_fail $*"; }
        deadline_in() { echo 3; }
        T=0; past_deadline() { T=$((T + 1)); [ "$T" -gt "$1" ]; }
        sleep() { :; }
        # The serial grows: the Phase 2 boot, then the native one after the restart.
        snapshot_serial() {
            {
                echo "wootc-e2e-grub: default=PHASE2-STALE"
                echo "error: PHASE2-STALE"
                ! grep -qx windows-reboot "$CALLS" || echo "GRUB version NATIVE"
            } > "$PTY"
        }
        reset_vm() { BOOTED=windows; }
        # The root check has its own tests (test_linux_graduation_check.py).
        python3() {
            case "$1" in
                *linux-graduation-check.py) [ "${ROOT:-ok}" = ok ] ;;
                *) command python3 "$@" ;;
            esac
        }
        qga_powershell() {
            local rel data f
            case "$1" in
                *FileStream*"Flush(\$true)"*)
                    rel=$(grep -oE "EFI/[a-z]+/grub\.cfg" <<<"$1" | head -1)
                    data=$(sed -n "s/.*FromBase64String(\"\([^\"]*\)\").*/\1/p" <<<"$1")
                    base64 -d <<<"$data" > "$ESP/$rel" ;;
                *ReadAllBytes*)
                    [ "$BOOTED" != none ] || return 1
                    for rel in EFI/fedora/grub.cfg EFI/wootc/grub.cfg; do
                        echo "CFG $rel $(base64 -w0 < "$ESP/$rel")"
                    done
                    echo END ;;
                *native-own-kernel*Delete*)
                    rm -f "$ESP/EFI/wootc/native-own-kernel" "$ESP"/EFI/wootc/bootc_composefs-*-vmlinuz ;;
                *"/enum {fwbootmgr}"*) echo "bootsequence {guid-1}" ;;
                *shutdown.exe*)
                    cp "$ESP/EFI/fedora/grub.cfg" "$ARTIFACT_DIR/booted.cfg"
                    rec windows-reboot; BOOTED="$SEEN" ;;
                *Length*) echo 1024 ;;
            esac
            return 0
        }
        qga_wait_down() { [ "${LEFT:-yes}" = yes ]; }
        qga_linux_probe() { [ "$BOOTED" = linux ]; }
        qga_windows_probe() { [ "$BOOTED" = windows ]; }
        qga_call() {
            case "$*" in
                *"systemctl reboot"*) BOOTED=windows ;;
                *modprobe*)
                    printf "%s\n" "cmdline=$CMDLINE" release=7.9.1 modules_dir=present module=dummy \
                        module_file=/lib/modules/7.9.1/kernel/dummy.ko.zst modprobe_exit=0 module_loaded=yes END ;;
            esac
            return 0
        }
        p2_reboot_observe() { echo windows; }
        qga_wait_windows() { [ "${BACK:-yes}" = yes ] && [ "$BOOTED" = windows ]; }
        own_kernel_native_check "{guid-1}" "C:" reset_vm record.json room.json
        echo "rc=$?"
    '
    echo "$output"
    cat "$CALLS"
}

native_setup() {
    native_menu > "$ESP/EFI/fedora/grub.cfg"
    native_menu > "$ESP/EFI/wootc/grub.cfg"
}

# The menu and the marker are as they were before the test turned the entry on.
native_put_back() {
    [ ! -e "$ESP/EFI/wootc/native-own-kernel" ]
    [ ! -e "$ESP/EFI/wootc/bootc_composefs-abc-vmlinuz" ]
    native_menu | sed '/^menuentry .*(own kernel/,$d' | sed '$d' | cmp - "$ESP/EFI/fedora/grub.cfg"
    cmp "$ESP/EFI/fedora/grub.cfg" "$ESP/EFI/wootc/grub.cfg"
}

@test "the knob combines with --replace-windows, not with --remove-windows" {
    valid() {
        run env REMOVE="$1" bash -c '
            source "$E2E_DIR/lib/own-kernel.sh"
            OWN_KERNEL=true REPLACE_WINDOWS=true REMOVE_WINDOWS=$REMOVE FIRMWARE_DB="" OFFLINE=false
            MOK_MISS_FIRST=false MSIX_PACKAGE=false ENGINE_INSTALL=false FAULT_INJECT="" RECOVERY_CHECK=false
            own_kernel_options_valid'
    }
    valid false
    [ "$status" -eq 0 ]
    valid true
    [ "$status" -ne 0 ]
}

@test "the native entry is selected for one boot, then the menu and marker are put back" {
    native_setup
    native_drive linux
    [[ "$output" == *"rc=0"* ]]
    grep -qx 'product_pass native-own-kernel-boot' "$CALLS"
    absent -qE '^(product|infra)_fail' "$CALLS"
    grep -qx 'set default=wootc-own-kernel' "$ARTIFACT_DIR/booted.cfg"
    native_put_back
}

@test "a native boot of the deployer kernel, or from another root, is not a pass" {
    native_setup
    CMDLINE='BOOT_IMAGE=(hd0,gpt1)/EFI/wootc/deployer-vmlinuz root=UUID=2' native_drive linux
    grep -q '^product_fail' "$CALLS"
    absent -q '^product_pass' "$CALLS"
    native_put_back
    : > "$CALLS"
    native_setup
    ROOT=wrong native_drive linux
    grep -q '^product_fail' "$CALLS"
    absent -q '^product_pass' "$CALLS"
}

@test "a native menu without the entry, or with it as the default, fails before any boot" {
    for change in '/own kernel, experimental/,/^}/d' 's/^set default=wootc-native$/set default=wootc-own-kernel/'; do
        : > "$CALLS"
        native_menu | sed "$change" > "$ESP/EFI/fedora/grub.cfg"
        native_menu > "$ESP/EFI/wootc/grub.cfg"
        native_drive linux
        grep -q '^product_fail' "$CALLS"
        absent -qE '^(product_pass|windows-reboot)' "$CALLS"
        [ ! -e "$ESP/EFI/wootc/native-own-kernel" ]
    done
}

@test "Windows instead of the native own kernel fails and the menu is put back" {
    native_setup
    native_drive windows
    [[ "$output" == *"rc=0"* ]]
    grep -q '^product_fail' "$CALLS"
    absent -q '^product_pass' "$CALLS"
    native_put_back
}

# select and drop, on what wootc-cfs-boot really writes for a native system.
@test "the menu that a native sync writes can be selected and put back exactly" {
    local boot="$BATS_TEST_TMPDIR/boot" dir=bootc_composefs-abc
    local from=11111111-1111-1111-1111-111111111111 to=22222222-2222-2222-2222-222222222222
    mkdir -p "$boot/loader/entries" "$boot/$dir"
    printf 'title Bluefin\nlinux /boot/%s/vmlinuz\ninitrd /boot/%s/initrd\noptions root=UUID=%s\n' \
        "$dir" "$dir" "$from" > "$boot/loader/entries/a.conf"
    echo kernel > "$boot/$dir/vmlinuz"
    echo initrd > "$boot/$dir/initrd"
    : > "$ESP/EFI/wootc/wootc-owned.txt"
    echo deployer > "$ESP/EFI/wootc/deployer-vmlinuz"
    echo overlay > "$ESP/EFI/wootc/phase2-overlay.cpio"
    printf '\006\000\000\000\000' > "$BATS_TEST_TMPDIR/sb"
    sync_native() {
        WOOTC_SECURE_BOOT_VAR="$BATS_TEST_TMPDIR/sb" bash "$REPO_ROOT/payload/migration/wootc-cfs-boot" \
            sync --boot "$boot" --esp "$ESP" --native-root "$from:$to" --booted native --gone
    }
    sync_native
    cp "$ESP/EFI/fedora/grub.cfg" "$BATS_TEST_TMPDIR/without.cfg"
    : > "$ESP/EFI/wootc/native-own-kernel"
    sync_native
    python3 "$CHECK" spare "$ESP/EFI/fedora/grub.cfg"
    python3 "$CHECK" select "$ESP/EFI/fedora/grub.cfg" "$BATS_TEST_TMPDIR/selected.cfg"
    [ "$(grub_default "$BATS_TEST_TMPDIR/selected.cfg")" = 'Bluefin (own kernel, experimental)' ]
    python3 "$CHECK" drop "$BATS_TEST_TMPDIR/selected.cfg" "$BATS_TEST_TMPDIR/dropped.cfg"
    cmp "$BATS_TEST_TMPDIR/dropped.cfg" "$BATS_TEST_TMPDIR/without.cfg"
}

@test "native-own-kernel-boot is required only with both knobs" {
    local block
    block=$(sed -n '/^# The own-kernel boot (#717)/,/^fi$/p' "$E2E")
    required() { OWN_KERNEL="$1" REPLACE_WINDOWS="$2" RESULT_REQUIRED="" bash -c "$block"$'\nprintf %s "$RESULT_REQUIRED"'; }
    [ "$(required true false)" = own-kernel-boot ]
    [ "$(required true true)" = own-kernel-boot,native-own-kernel-boot ]
    [ "$(required false true)" = '' ]
    python3 "$E2E_DIR/lib/results.py" init "$BATS_TEST_TMPDIR/ledger" run --scenario full-cycle \
        --required own-kernel-boot,native-own-kernel-boot
}

# The native stage of Replace Windows: the marker goes on while the native
# system runs, and the boot of the entry comes after Windows is back.
@test "the native stage tests the native entry only with the own-kernel knob" {
    stage() {
        : > "$CALLS"
        OWN_KERNEL="$1" run bash -c '
            set -uo pipefail
            SCRIPT_DIR="$E2E_DIR"
            source "$E2E_DIR/lib/linux-graduation.sh"
            rec() { printf "%s\n" "$*" >> "$CALLS"; }
            step() { :; }; pass() { :; }; info() { :; }; warn() { :; }
            product_pass() { rec "$1"; }; product_fail() { :; }; infra_fail() { :; }
            deadline_in() { echo 1; }; past_deadline() { true; }
            qga_powershell() { echo "graduation armed"; }
            qga_call() { :; }
            python3() { :; }
            graduation_arm_debug_shell() { :; }
            graduation_restart_into_linux() { :; }
            graduation_wait_linux() { :; }
            graduation_back_to_windows() { rec "windows after $1"; }
            graduation_record_is_composefs() { false; }
            linux_room_observe() { false; }
            own_kernel_native_arm() { rec arm; }
            own_kernel_native_check() { rec check; }
            linux_graduation_check guid C: true'
        grep -xE 'linux-native-boot|arm|windows after Native boot|check' "$CALLS" | tr '\n' ' '
    }
    [ "$(stage true)" = 'linux-native-boot arm windows after Native boot check ' ]
    [ "$(stage false)" = 'linux-native-boot windows after Native boot ' ]
}

# phase2_records — what the earlier Phase 2 stage of a combined run left.
phase2_records() {
    local name
    for name in boot serial-boot serial-tail lsmod; do
        echo PHASE2-STALE > "$ARTIFACT_DIR/own-kernel-$name.txt"
    done
    for name in synced after; do
        printf 'set default=0\nmenuentry %s {\n' "'PHASE2-STALE'" > "$ARTIFACT_DIR/own-kernel-$name-EFI-fedora-grub.cfg"
        printf 'ENV %s\nEND\n' "$(echo wootc_own_try=PHASE2-STALE | base64 -w0)" > "$ARTIFACT_DIR/own-kernel-esp-$name.txt"
    done
}

phase2_records_kept() {
    local name
    for name in boot serial-boot serial-tail lsmod; do
        [ "$(cat "$ARTIFACT_DIR/own-kernel-$name.txt")" = PHASE2-STALE ]
    done
}

@test "a silent native boot is diagnosed without anything of the Phase 2 boot" {
    native_setup
    phase2_records
    native_drive none
    [[ "$output" == *"rc=0"* ]]
    grep -q '^product_fail Native own-kernel boot' "$CALLS"
    local diagnosis="$ARTIFACT_DIR/own-kernel-diagnosis.txt"
    grep -q 'serial: GRUB version NATIVE' "$diagnosis"
    grep -q 'native-selected EFI/fedora/grub.cfg: set default=wootc-own-kernel' "$diagnosis"
    absent -qE 'PHASE2|synced-in-linux' "$diagnosis"
    absent -q PHASE2 "$ARTIFACT_DIR/own-kernel-native-serial-tail.txt"
    phase2_records_kept
    native_put_back
}

@test "a failed native kernel check keeps its records apart from those of Phase 2" {
    native_setup
    phase2_records
    CMDLINE='BOOT_IMAGE=(hd0,gpt1)/EFI/wootc/deployer-vmlinuz root=UUID=2' native_drive linux
    grep -q '^product_fail Native own-kernel boot' "$CALLS"
    absent -q '^product_fail Own-kernel boot' "$CALLS"
    grep -q deployer-vmlinuz "$ARTIFACT_DIR/own-kernel-native-boot.txt"
    [ -s "$ARTIFACT_DIR/own-kernel-native-serial-boot.txt" ]
    absent -q PHASE2 "$ARTIFACT_DIR/own-kernel-diagnosis.txt"
    phase2_records_kept
}

@test "a Windows that never leaves is not a native entry that did not reach Linux" {
    native_setup
    LEFT=no native_drive windows
    [[ "$output" == *"rc=0"* ]]
    absent -q '^product_' "$CALLS"
    grep -q 'booted: Windows did not leave' "$ARTIFACT_DIR/own-kernel-diagnosis.txt"
    native_put_back
}

@test "a failed native kernel check is diagnosed also when Windows does not return" {
    native_setup
    BACK=no CMDLINE='BOOT_IMAGE=(hd0,gpt1)/EFI/wootc/deployer-vmlinuz root=UUID=2' native_drive linux
    [[ "$output" == *"rc=1"* ]]
    absent -q '^product_pass' "$CALLS"
    grep -q 'booted: the native system, kernel check 3' "$ARTIFACT_DIR/own-kernel-diagnosis.txt"
}
