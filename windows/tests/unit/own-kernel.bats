#!/usr/bin/env bats
# own-kernel.bats — WOOTC_E2E_OWN_KERNEL=1 (#717): the E2E boot of the
# "(own kernel, experimental)" entry with Secure Boot off.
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
                *) printf "%s\n" "$SERIAL" > "$PTY"; return 0 ;;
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
                        [ "${SYNC:-ok}" = broken ] || sed -i "s/^set default=.*/set default=0/" "$ESP/EFI/fedora/grub.cfg" "$ESP/EFI/wootc/grub.cfg"
                        printf "ActiveState=inactive\nExecMainExitTimestampMonotonic=99\n"
                    fi ;;
                *HOST_ESP_UUID*) list_esp ;;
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

@test "the own-kernel entry boots, the menu is reset, Windows returns: own-kernel-boot is recorded" {
    drive linux
    [[ "$output" == *"rc=0"* ]]
    grep -qx 'product_pass own-kernel-boot' "$CALLS"
    absent -qE '^(product|infra)_fail' "$CALLS"
    grep -qx 'linux-reboot' "$CALLS"
    # What GRUB read on that boot selected the entry by its fixed id, and says on
    # the console which file it read and which default it saw.
    grep -qxF 'set default=wootc-own-kernel' "$ARTIFACT_DIR/booted.cfg"
    tail -n 2 "$ARTIFACT_DIR/booted.cfg" | grep -qxF 'echo "wootc-e2e-grub: config=${config_file}"'
    tail -n 2 "$ARTIFACT_DIR/booted.cfg" | grep -qxF 'echo "wootc-e2e-grub: default=${default}"'
    [ "$(grep -c 'wootc\.e2e_menu=own' "$ARTIFACT_DIR/booted.cfg")" = 1 ]
    [ ! -e "$ARTIFACT_DIR/own-kernel-serial-boot.txt" ]
    defaults_are_zero
    absent -q '^write EFI/redhat' "$CALLS"
}

@test "selecting changes only the default line and adds the probe at the end, with LF ends and no BOM" {
    menu > "$BATS_TEST_TMPDIR/in.cfg"
    python3 "$CHECK" select "$BATS_TEST_TMPDIR/in.cfg" "$BATS_TEST_TMPDIR/out.cfg" own
    run diff "$BATS_TEST_TMPDIR/in.cfg" "$BATS_TEST_TMPDIR/out.cfg"
    # Two changed lines (the default, and the marker on the normal entry) and
    # the two probe lines at the end.
    [ "$(grep -c '^<' <<<"$output")" = 2 ]
    [ "$(grep -c '^>' <<<"$output")" = 4 ]
    [[ "$output" == *"> set default=wootc-own-kernel"* ]]
    absent -q $'\r' "$BATS_TEST_TMPDIR/out.cfg"
    [ "$(head -c 7 "$BATS_TEST_TMPDIR/out.cfg")" = '# wootc' ]
    # And back again, byte for byte.
    python3 "$CHECK" select "$BATS_TEST_TMPDIR/out.cfg" "$BATS_TEST_TMPDIR/back.cfg" 0
    cmp "$BATS_TEST_TMPDIR/in.cfg" "$BATS_TEST_TMPDIR/back.cfg"
}

@test "the marker goes only on the linux line of the first menu entry" {
    menu > "$BATS_TEST_TMPDIR/in.cfg"
    python3 "$CHECK" select "$BATS_TEST_TMPDIR/in.cfg" "$BATS_TEST_TMPDIR/out.cfg" own
    [ "$(grep -c 'wootc\.e2e_menu=own' "$BATS_TEST_TMPDIR/out.cfg")" = 1 ]
    grep -q '^    linux /EFI/wootc/deployer-vmlinuz .* wootc\.e2e_menu=own$' "$BATS_TEST_TMPDIR/out.cfg"
    # A second select does not add a second marker.
    python3 "$CHECK" select "$BATS_TEST_TMPDIR/out.cfg" "$BATS_TEST_TMPDIR/again.cfg" own
    cmp "$BATS_TEST_TMPDIR/out.cfg" "$BATS_TEST_TMPDIR/again.cfg"
}

# first_problem <cmdline>: the first line "boot" prints; the check must fail.
first_problem() {
    printf 'cmdline=%s\nrelease=7.9.1\nmodules_dir=present\nEND\n' "$1" > "$BATS_TEST_TMPDIR/facts"
    run python3 "$CHECK" boot "$BATS_TEST_TMPDIR/facts"
    [ "$status" -eq 3 ]
    printf '%s\n' "${lines[0]}"
}

@test "a wrong kernel says whether GRUB read the edited menu" {
    local normal='BOOT_IMAGE=(hd0,gpt1)/EFI/wootc/deployer-vmlinuz root=UUID=1' read unread
    read=$(first_problem "$normal wootc.e2e_menu=own")
    unread=$(first_problem "$normal")
    [[ "$read" == *"GRUB read the edited menu"*deployer-vmlinuz* ]]
    [[ "$unread" == *"GRUB did not read the edited menu"*deployer-vmlinuz* ]]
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
    [[ "$output" == '::error title='*'deployer-vmlinuz%0Arelease=7%259%0A'*'GRUB did not read'* ]]
    annotate "$OWN_CMDLINE"
    [ "$status" -eq 0 ]
    [ -z "$output" ]
}

@test "a missing, a second, or an already-default entry fails before anything is written" {
    for change in '/own kernel, experimental/,/^}/d' \
                  "s/^menuentry 'Dakota & Co 1.0' {/menuentry 'Two (own kernel, experimental)' {/" \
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

@test "an own-kernel entry without its fixed id fails before anything is written" {
    for change in 's/ --id wootc-own-kernel//' 's/--id wootc-own-kernel/--id wootc-own-kernel-old/'; do
        : > "$CALLS"
        menu | sed "$change" > "$ESP/EFI/fedora/grub.cfg"
        run python3 "$CHECK" entry "$ESP/EFI/fedora/grub.cfg"
        [ "$status" -eq 3 ]
        run python3 "$CHECK" select "$ESP/EFI/fedora/grub.cfg" "$BATS_TEST_TMPDIR/out.cfg" own
        [ "$status" -eq 3 ]
        [ ! -e "$BATS_TEST_TMPDIR/out.cfg" ]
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

@test "Windows instead of Linux fails with the serial tail, and the default is put back" {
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
    grep -qF "written EFI/fedora/grub.cfg: set default=wootc-own-kernel" <<<"$output"
    grep -qF "written EFI/fedora/grub.cfg: menuentry 'Dakota & Co 1.0' {" <<<"$output"
    grep -qF "written EFI/wootc/grub.cfg: menuentry '$title' --id wootc-own-kernel {" <<<"$output"
    # Read before the restore: the default is still the selected entry.
    grep -qF "after-boot EFI/fedora/grub.cfg: set default=wootc-own-kernel" <<<"$output"
    grep -qF 'serial: GRUB version 2.12' <<<"$output"
    grep -qF 'serial: error: no such entry' <<<"$output"
    absent -qE 'unrelated noise|\[0m|redhat' <<<"$output"
    # The hook's indented default line is not the menu's default.
    absent -qF 'set default=0' <<<"$output"
    defaults_are_zero
}

@test "a boot of the deployer kernel: the end of the log has the booted command line and the menus" {
    CMDLINE='BOOT_IMAGE=(hd0,gpt1)/EFI/wootc/deployer-vmlinuz root=UUID=1' drive linux
    run diagnosis
    echo "$output"
    grep -qF 'cmdline: BOOT_IMAGE=(hd0,gpt1)/EFI/wootc/deployer-vmlinuz root=UUID=1' <<<"$output"
    grep -qF "written EFI/fedora/grub.cfg: set default=wootc-own-kernel" <<<"$output"
    grep -qF 'after-boot EFI/fedora/grub.cfg: set default=0' <<<"$output"
}

@test "no agent at all: the end of the log has the written menu and the last serial lines" {
    SERIAL=$'GRUB version 2.12\r\n\e[0m[drm] Kernel panic - not syncing\r\nwaiting for root device' drive none
    run diagnosis
    echo "$output"
    grep -qF 'booted: no agent identified itself' <<<"$output"
    grep -qF "written EFI/fedora/grub.cfg: set default=wootc-own-kernel" <<<"$output"
    grep -qF 'serial: GRUB version 2.12' <<<"$output"
    grep -qF 'last-serial: [drm] Kernel panic - not syncing' <<<"$output"
    grep -qF 'last-serial: waiting for root device' <<<"$output"
}

@test "a Windows that never leaves: the end of the log has the written menu" {
    LEFT=no drive windows
    run diagnosis
    echo "$output"
    grep -qF 'booted: Windows did not leave' <<<"$output"
    grep -qF "written EFI/fedora/grub.cfg: set default=wootc-own-kernel" <<<"$output"
    defaults_are_zero
}

@test "a Linux whose kernel cannot be read: the end of the log has the menus" {
    FACTS=none drive linux
    grep -q '^infra_fail .*kernel facts' "$CALLS"
    absent -q '^product_' "$CALLS"
    run diagnosis
    echo "$output"
    grep -qF 'booted: Linux, its kernel could not be read' <<<"$output"
    grep -qF "written EFI/fedora/grub.cfg: set default=wootc-own-kernel" <<<"$output"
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
        own_kernel_print_diagnosis() { echo DIAGNOSIS; }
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

@test "an unverified bootsequence does not restart, and the default is put back" {
    BCD=no drive linux
    absent -qx 'windows-reboot' "$CALLS"
    grep -q '^infra_fail' "$CALLS"
    defaults_are_zero
}

@test "a menu that the sync did not reset, or a sync that never ran, fails" {
    for sync in broken never; do
        : > "$CALLS"
        menu > "$ESP/EFI/fedora/grub.cfg"
        menu > "$ESP/EFI/wootc/grub.cfg"
        SYNC="$sync" drive linux
        grep -q '^product_fail' "$CALLS"
        absent -q '^product_pass' "$CALLS"
        defaults_are_zero
    done
}

@test "the entry that wootc-cfs-boot really writes is the one this test selects" {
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
    drive linux
    grep -qx 'product_pass own-kernel-boot' "$CALLS"
    [ "$(grub_default "$ARTIFACT_DIR/booted.cfg")" = 'Bluefin (own kernel, experimental)' ]
}

# grub_default <grub.cfg> — the title of the entry that Fedora's GRUB starts
# for the menu's `set default=` (get_entry_number_helper in
# grub-core/normal/menu.c of rhboot/grub2): first the ids, up to the first
# space of the value, then the titles, then a number. A menuentry without --id
# has its title as its id.
grub_default() {
    python3 - "$1" <<'PY'
import re, sys
data = open(sys.argv[1]).read()
value = re.search(r"^set default=(.*)$", data, re.M)[1].strip("'")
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
                'bash RUN --offline' 'bash RUN --gui-install --replace-windows' \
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

@test "the manual workflow turns the knob on; every other caller leaves it off" {
    grep -q 'own_kernel: { type: boolean, default: false }' "$WORKFLOWS/windows-e2e-hosted.yml"
    grep -q "WOOTC_E2E_OWN_KERNEL: \${{ inputs.own_kernel && '1' || '0' }}" "$WORKFLOWS/windows-e2e-hosted.yml"
    grep -A1 'Install virt-fw-vars' "$WORKFLOWS/windows-e2e-hosted.yml" | grep -q 'inputs.own_kernel'
    # Its ESP is 512 MiB: a base image would only be downloaded and dropped.
    grep -A1 'name: Pull pre-installed Windows base image' "$WORKFLOWS/windows-e2e-hosted.yml" | grep -qF '&& !inputs.own_kernel '
    run grep -lE '^ +own_kernel: true' "$WORKFLOWS"/*.yml
    [ "$output" = "$WORKFLOWS/windows-e2e-own-kernel.yml" ]
    absent -qE '^  (schedule|push|pull_request|workflow_run|workflow_call):|: write|secrets' "$WORKFLOWS/windows-e2e-own-kernel.yml"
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
