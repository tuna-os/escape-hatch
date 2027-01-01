#!/usr/bin/env bats
# luks-passphrase.bats — the disk passphrase E2E cell (run-e2e.sh
# --luks-passphrase, tests/e2e/lib/luks-passphrase.sh, #604).
#
# The cell exists to see an install with a passphrase reach the unlock prompt
# and a root on LUKS. systemd prints "Welcome to" in the initramfs too, before
# the unlock, so the runner's ordinary success test would pass a boot that
# still waits at the prompt. These tests run the shipped loop against serial
# samples, with a fake clock and no VM.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    E2E="$REPO_ROOT/tests/e2e/run-e2e.sh"
    SCRIPT_DIR="$REPO_ROOT/tests/e2e"
    T="$BATS_TEST_TMPDIR"
    CLOCK="$T/clock" LOG="$T/log" PTY="$T/qemu.pty" ARTIFACT_DIR="$T"
    KERNEL='[    0.000000] Command line: BOOT_IMAGE=/EFI/wootc/phase2-vmlinuz root=UUID=x'
    PROMPT='Please enter passphrase for disk loop0p3 (root):'
    echo 1000 > "$CLOCK"
    : > "$LOG"
    # Old bytes, from before this boot: never evidence.
    printf 'Welcome to the deployer\n%s\nwootc login:\n' "$PROMPT" > "$PTY"
}

# The parts of the runner and the libs that these tests drive, with stubs.
load_runner() {
    # shellcheck source=tests/e2e/lib/mok.sh
    source "$SCRIPT_DIR/lib/mok.sh"
    # shellcheck source=tests/e2e/lib/phase2-agent.sh
    source "$SCRIPT_DIR/lib/phase2-agent.sh"
    # shellcheck source=tests/e2e/lib/luks-passphrase.sh
    [ "$LUKS_INSTALL" != true ] || source "$SCRIPT_DIR/lib/luks-passphrase.sh"

    now() { cat "$CLOCK"; }
    date() { if [ "$*" = +%s ]; then now; else command date "$@"; fi; }
    sleep() { echo $(( $(now) + $1 )) > "$CLOCK"; }
    deadline_in() { echo $(( $(now) + $1 )); }
    past_deadline() { [ "$(now)" -ge "$1" ]; }
    elapsed_min_since() { echo $(( ($(now) - $1) / 60 )); }
    mark_phase() { :; }
    step() { :; }
    info() { :; }
    pass() { echo "PASS $*" >> "$LOG"; }
    warn() { echo "WARN $*" >> "$LOG"; }
    fail() { echo "FAIL $*" >> "$LOG"; }
    infra_fail() { echo "INFRA_FAIL $*" >> "$LOG"; }
    product_fail() { echo "PRODUCT_FAIL $*" >> "$LOG"; }
    product_pass() { echo "PRODUCT_PASS $1" >> "$LOG"; }
    vm_screendump() { echo "SHOT $1" >> "$LOG"; }
    demo_sendkeys() { echo "KEYS $*" >> "$LOG"; on_keys; }
    on_keys() { :; }
    qga_windows_probe() { return 1; }
    wootc_phase_boundary() { :; }
    wootc_phase_read_serial_chunk() { NEW_OUTPUT=$(tail -c "+$(($2 + 1))" "$1" | tr -d '\0'); }
    # Each poll appends the next sample file: poll-1, poll-2, ...
    POLL=0
    snapshot_serial() {
        POLL=$((POLL + 1))
        [ ! -f "$T/poll-$POLL" ] || cat "$T/poll-$POLL" >> "$PTY"
    }
    LAST_BYTE=$(stat -c%s "$PTY")
    PHASE2_BYTE0=$LAST_BYTE
    MOK_PENDING=false MOK_EXTRA=0 MOK_MISS_BYTE="" MOK_REARM_WANTED=false MOK_SIGHTINGS=0
    MOK_DELIBERATE_MISS=false MOK_MISS_RESHOWN=false
    mok_miss_summary() { :; }
    set -Eeuo pipefail
}

# The shipped Phase-2 wait, from its budget to the end of its failure report.
boot_wait() {
    sed -n '/^TIMEOUT=\$((300 + MOK_EXTRA))/,/^# ── Step 8a: /p' "$E2E" > "$T/wait.sh"
    grep -q '^while ! past_deadline "\$BOOT_DEADLINE"; do' "$T/wait.sh"
    # shellcheck disable=SC1091
    source "$T/wait.sh"
}

in_mode() { ( LUKS_INSTALL=true; load_runner; "$@" ); }
typed() { grep -c '^KEYS ' "$LOG" || true; }
# `! cmd` does not fail a bats test; a function does.
not() { ! "$@"; }

@test "the prompt is found across a kernel line, escape codes and a poll edge" {
    printf '%s\r\nWelcome to Yellowfin (Initramfs)!\r\n\033[0;1;39mPlease enter pass' "$KERNEL" > "$T/poll-1"
    printf '[    5.120000] usb 1-1: new high-speed USB device\r\nphrase\033[0m for ' > "$T/poll-2"
    printf 'disk loop0p3 (root): ' > "$T/poll-3"
    printf '\r\nWelcome to Yellowfin!\r\n' > "$T/after"
    unlocks() { on_keys() { cat "$T/after" >> "$PTY"; }; boot_wait; }
    run in_mode unlocks
    [ "$status" -eq 0 ]
    [ "$(typed)" -eq 1 ]
    # In this order: the prompt is recorded and pictured, then answered.
    [ "$(grep -E '^(PRODUCT_PASS|SHOT|KEYS)' "$LOG" | cut -d' ' -f1-2 | paste -sd' ')" = \
        "PRODUCT_PASS luks-unlock-prompt SHOT luks-unlock-prompt KEYS $(python3 "$SCRIPT_DIR/gui-drive-directive.py" --luks-passphrase | cut -c1) PRODUCT_PASS linux-root" ]
}

@test "the keys are the directive's passphrase and Enter, and no log line has it" {
    printf '%s\n%s' "$KERNEL" "$PROMPT" > "$T/poll-1"
    run in_mode boot_wait
    passphrase=$(python3 "$SCRIPT_DIR/gui-drive-directive.py" --luks-passphrase)
    grep -qx "KEYS $(sed 's/./& /g' <<<"$passphrase")ret" "$LOG"
    not grep -q "$passphrase" "$LOG"
    [[ "$output" != *"$passphrase"* ]]
}

@test "a Welcome to before the unlock is not a booted root" {
    printf '%s\nWelcome to Yellowfin (Initramfs)!\n%s' "$KERNEL" "$PROMPT" > "$T/poll-1"
    run in_mode boot_wait
    [ "$status" -eq 1 ]
    not grep -q 'PRODUCT_PASS linux-root' "$LOG"
    grep -q 'PRODUCT_PASS luks-unlock-prompt' "$LOG"
    grep -q 'PRODUCT_FAIL .*did not start' "$LOG"
}

@test "a boot that shows no prompt fails and says so" {
    printf '%s\nWelcome to Yellowfin (Initramfs)!\n' "$KERNEL" > "$T/poll-1"
    run in_mode boot_wait
    [ "$status" -eq 1 ]
    [ "$(typed)" -eq 0 ]
    grep -q 'PRODUCT_FAIL .*no .*prompt' "$LOG"
    not grep -q 'PRODUCT_PASS' "$LOG"
}

@test "a root that is reached without a prompt is a product failure" {
    printf '%s\nWelcome to Yellowfin!\n[  OK  ] Reached target multi-user.target\nwootc-test login:' "$KERNEL" > "$T/poll-1"
    run in_mode boot_wait
    [ "$status" -eq 1 ]
    grep -q 'PRODUCT_FAIL .*without' "$LOG"
    not grep -q 'PRODUCT_PASS' "$LOG"
    # Reported at once, not after the deadline.
    [ "$(cat "$CLOCK")" -lt 1060 ]
}

@test "a prompt that comes back is answered once more, never a third time" {
    printf '%s\n%s' "$KERNEL" "$PROMPT" > "$T/poll-1"
    # The console redraws the prompt for each key; the refusal comes later.
    printf '\r%s *\r%s **\r\n' "$PROMPT" "$PROMPT" > "$T/redraw"
    refuses() {
        on_keys() { cat "$T/redraw" >> "$PTY"; printf '%s' "$PROMPT" > "$T/poll-$((POLL + 3))"; }
        boot_wait
    }
    run in_mode refuses
    [ "$status" -eq 1 ]
    [ "$(typed)" -eq 2 ]
}

@test "redrawn prompts alone are not a second prompt" {
    printf '%s\n%s' "$KERNEL" "$PROMPT" > "$T/poll-1"
    printf '\r%s *\r%s **\r\n' "$PROMPT" "$PROMPT" > "$T/redraw"
    redraws() { on_keys() { cat "$T/redraw" >> "$PTY"; }; boot_wait; }
    run in_mode redraws
    [ "$(typed)" -eq 1 ]
}

@test "the boot gets a fresh deadline once the passphrase is typed" {
    printf '%s\n' "$KERNEL" > "$T/poll-1"
    printf '%s' "$PROMPT" > "$T/poll-50"           # about 245 s in
    late() {
        on_keys() { printf '\nwootc-test login:' > "$T/poll-$((POLL + 40))"; }
        boot_wait
    }
    run in_mode late
    [ "$status" -eq 0 ]
    grep -q 'PRODUCT_PASS linux-root' "$LOG"
    [ "$(cat "$CLOCK")" -gt 1300 ]
}

@test "a restart before the root forgets the old answer: the new initramfs is not a root" {
    printf '%s\n%s' "$KERNEL" "$PROMPT" > "$T/poll-1"
    printf '\n%s\nWelcome to Yellowfin (Initramfs)!\n' "$KERNEL" > "$T/restart"
    restarts() { on_keys() { cat "$T/restart" >> "$PTY"; }; boot_wait; }
    run in_mode restarts
    [ "$status" -eq 1 ]
    not grep -q 'PRODUCT_PASS linux-root' "$LOG"
}

@test "an image that restarts during the settle wait is unlocked again" {
    printf '%s\n%s' "$KERNEL" "$PROMPT" > "$T/poll-1"
    settles() {
        on_keys() { printf '\nWelcome to Yellowfin!\n' >> "$PTY"; }
        boot_wait
        UNLOCKED=false
        qga_call() { [ "$UNLOCKED" = true ] && echo '{"released": true}'; }
        qga_reconnect_cycle() { return 1; }
        on_keys() { UNLOCKED=true; }
        printf '\n%s\nWelcome to Yellowfin (Initramfs)!\n%s' "$KERNEL" "$PROMPT" > "$T/poll-$((POLL + 2))"
        phase2_settle_wait "$(deadline_in 600)"
        [ "$FIRSTBOOT_SETTLED" = true ]
    }
    run in_mode settles
    [ "$status" -eq 0 ]
    [ "$(typed)" -eq 2 ]
    # The assertion is about the install; one record is enough.
    [ "$(grep -c 'PRODUCT_PASS luks-unlock-prompt' "$LOG")" -eq 1 ]
}

@test "an ordinary run is unchanged: Welcome to is success and nothing is typed" {
    printf '%s\nWelcome to Yellowfin!\n%s' "$KERNEL" "$PROMPT" > "$T/poll-1"
    ordinary() { ( LUKS_INSTALL=false; load_runner; boot_wait ); }
    run ordinary
    [ "$status" -eq 0 ]
    [ "$(typed)" -eq 0 ]
    [ "$(grep PRODUCT "$LOG")" = 'PRODUCT_PASS linux-root' ]
}

# ── the diagnostic block of a failed boot ────────────────────────────────────

# The value of one "name: value" line of the block, and the block itself.
diag() { sed -n "s/^luks-diagnostics: $1: //p" <<<"$output"; }
diag_block() { sed -n '/^luks-diagnostics: prompt seen/,$p' <<<"$output"; }

LUKS_KERNEL='[    0.000000] Command line: BOOT_IMAGE=/EFI/wootc/phase2-vmlinuz root=UUID=x rd.luks.name=c0c0-1=root'
HOOK_LINE='[    3.100000] wootc: attached raw root.disk /x as /dev/loop0'

@test "an emergency shell with no prompt says so, and shows the lines that matter" {
    printf '%s\n%s\n[ TIME ] Timed out waiting for device dev-disk.device\n[    4.0] device-mapper: dm-crypt: x\nEntering emergency mode\n' \
        "$LUKS_KERNEL" "$HOOK_LINE" > "$T/poll-1"
    run in_mode boot_wait
    [ "$status" -eq 1 ]
    [ "$(diag 'prompt seen')" = no ]
    [ "$(diag 'answer typed')" = no ]
    [ "$(diag 'rd.luks on the kernel command line')" = yes ]
    block=$(diag_block)
    grep -q 'attached raw root.disk' <<<"$block"
    grep -q 'Timed out waiting for device' <<<"$block"
    grep -q 'dm-crypt: x' <<<"$block"
    # The required assertion stays missing, so the run stays red.
    not grep -q 'PRODUCT_PASS' "$LOG"
}

@test "an emergency shell after the answer says that, without the passphrase" {
    passphrase=$(python3 "$SCRIPT_DIR/gui-drive-directive.py" --luks-passphrase)
    printf '%s\n%s\n%s' "$LUKS_KERNEL" "$HOOK_LINE" "$PROMPT" > "$T/poll-1"
    # Text that must not reach the log, on a line that the block prints.
    printf '\nsystemd-cryptsetup[1]: %s\n' "$passphrase" > "$T/after"
    answered() {
        on_keys() { cat "$T/after" >> "$PTY"; printf 'Entering emergency mode\n' > "$T/poll-$((POLL + 2))"; }
        boot_wait
    }
    run in_mode answered
    [ "$status" -eq 1 ]
    [ "$(diag 'prompt seen')" = yes ]
    [ "$(diag 'answer typed')" = yes ]
    block=$(diag_block)
    grep -q 'systemd-cryptsetup' <<<"$block"
    not grep -qF "$passphrase" <<<"$block"
}

@test "a deadline, and a serial with nothing to match, still print the block" {
    # Neither a hook line, nor rd.luks, nor a cryptsetup line.
    for text in 'nothing here' 'Entering emergency mode'; do
        echo 1000 > "$CLOCK"
        printf 'old\n' > "$PTY"
        printf '%s\n%s\n' "$KERNEL" "$text" > "$T/poll-1"
        run in_mode boot_wait
        [ "$status" -eq 1 ]
        [ "$(diag 'prompt seen')" = no ]
        [ "$(diag 'rd.luks on the kernel command line')" = no ]
        [ "$(tail -n 1 <<<"$output")" = 'luks-diagnostics: end' ]
    done
}

@test "a Phase 2 kernel that never started is not reported as a missing argument" {
    run in_mode boot_wait
    [ "$status" -eq 1 ]
    [[ "$(diag 'rd.luks on the kernel command line')" == unknown* ]]
}

@test "an ordinary failed run prints no disk passphrase block" {
    printf '%s\nEntering emergency mode: sysroot\n' "$KERNEL" > "$T/poll-1"
    ordinary() { ( LUKS_INSTALL=false; load_runner; boot_wait ); }
    run ordinary
    [ "$status" -eq 1 ]
    [[ "$output" != *luks-diagnostics* ]]
}

# ── the root on LUKS ─────────────────────────────────────────────────────────

root_check() {  # what the guest prints
    GUEST_OUT="$1"
    checks() {
        qga_call() { printf '%b' "$GUEST_OUT"; }
        luks_root_check
    }
    : > "$LOG"
    run in_mode checks
    [ "$status" -eq 0 ]
}

@test "a root on a LUKS mapping of a loop device passes" {
    root_check 'source=/dev/mapper/root\nnode=dm-0 type=crypt uuid=CRYPT-LUKS2-0a-root\nnode=loop0p3 type=part\nnode=loop0 type=loop file=/wootc/disks/root.disk\nluks-root-done\n'
    grep -q 'PRODUCT_PASS luks-root' "$LOG"
}

@test "a plain root, a BitLocker mapping and a mapping of another disk fail" {
    for out in \
        'source=/dev/loop0p3\nnode=loop0p3 type=part\nnode=loop0 type=loop file=/wootc/disks/root.disk\nluks-root-done\n' \
        'source=/dev/mapper/c\nnode=dm-0 type=crypt uuid=CRYPT-BITLK-x\nnode=loop0 type=loop file=/wootc/disks/root.disk\nluks-root-done\n' \
        'source=/dev/mapper/root\nnode=dm-0 type=crypt uuid=CRYPT-LUKS2-0a-root\nnode=sda3 type=part\nnode=sda type=disk\nluks-root-done\n' \
        'source=\nluks-root-done\n'; do
        root_check "$out"
        grep -q 'PRODUCT_FAIL' "$LOG"
        not grep -q 'PRODUCT_PASS' "$LOG"
    done
}

@test "a guest that never answers is not a verdict on the root" {
    root_check ''
    grep -q 'INFRA_FAIL' "$LOG"
    not grep -q 'PRODUCT_' "$LOG"
}

@test "the guest probe reads /sysroot before an overlay / and walks to the loop device" {
    mkdir "$T/bin"
    cat > "$T/bin/findmnt" <<'S'
#!/bin/sh
for last; do :; done
case "$last" in /sysroot) echo '/dev/mapper/root[/ostree]' ;; /) echo composefs ;; esac
S
    cat > "$T/bin/lsblk" <<'S'
#!/bin/sh
for last; do :; done
[ "$last" = /dev/mapper/root ] && printf 'dm-0 crypt\nloop0p3 part\nloop0 loop\n'
S
    chmod +x "$T/bin/"*
    mkdir -p "$T/sys/dm-0/dm" "$T/sys/loop0/loop"
    echo CRYPT-LUKS2-0a-root > "$T/sys/dm-0/dm/uuid"
    echo /wootc/disks/root.disk > "$T/sys/loop0/loop/backing_file"
    probe() { PATH="$T/bin:$PATH" WOOTC_SYS_BLOCK="$T/sys" sh -c "$LUKS_ROOT_PROBE"; }
    run in_mode probe
    [ "$status" -eq 0 ]
    [ "${lines[0]}" = 'source=/dev/mapper/root' ]
    [ "${lines[1]}" = 'node=dm-0 type=crypt uuid=CRYPT-LUKS2-0a-root' ]
    [ "${lines[2]}" = 'node=loop0p3 type=part' ]
    [ "${lines[3]}" = 'node=loop0 type=loop file=/wootc/disks/root.disk' ]
    [ "${lines[4]}" = 'luks-root-done' ]
}

# ── the command line ─────────────────────────────────────────────────────────

runner() {  # [VAR=value ...] -- flags
    local vars=()
    while [ "$1" != -- ]; do vars+=("$1"); shift; done
    shift
    run env -u WOOTC_E2E_GUI_FRONTEND "${vars[@]}" timeout 60 bash "$E2E" "$@"
}

@test "a combination that would change what the cell proves exits 2 and says why" {
    for flag in --phase3 --replace-windows --remove-windows --mok-miss-first --standard-user --offline \
        --msix-package --msix-update --msix-usb-write --engine-install --recovery-check --fault-inject=image-pull; do
        runner -- --luks-passphrase --gui-install "$flag"
        [ "$status" -eq 2 ] || { echo "$flag: $status $output"; return 1; }
        [[ "$output" == *"--luks-passphrase cannot combine with "*"${flag%%=*}"* ]] || { echo "$flag: $output"; return 1; }
    done
    for var in WOOTC_E2E_BITLOCKER=on WOOTC_E2E_NATIVE_INSTALLER=msix WOOTC_E2E_FAULT_INJECT=image-pull \
        WOOTC_E2E_FIRMWARE_DB=none WOOTC_E2E_SNAPSHOT_OUT=/x; do
        runner "$var" -- --luks-passphrase --gui-install
        [ "$status" -eq 2 ] || { echo "$var: $status $output"; return 1; }
        [[ "$output" == *"[FAIL] --luks-passphrase "* ]]
    done
}

@test "the cell needs the GUI install and the native frontend" {
    runner -- --luks-passphrase
    [ "$status" -eq 2 ]
    [[ "$output" == *"--luks-passphrase needs --gui-install"* ]]
    runner WOOTC_E2E_GUI_FRONTEND=wails -- --luks-passphrase --gui-install
    [ "$status" -eq 2 ]
    # The variable alone turns the cell on: the directive reads it.
    runner WOOTC_E2E_LUKS_PASSPHRASE_INSTALL=1 --
    [ "$status" -eq 2 ]
}

@test "the script path takes the passphrase only with the bootc backend" {
    check() {
        # shellcheck source=tests/e2e/lib/luks-passphrase.sh
        source "$SCRIPT_DIR/lib/luks-passphrase.sh"
        GUI_INSTALL=false GUI_FRONTEND=none REPLACE_WINDOWS=false REMOVE_WINDOWS=false
        MOK_MISS_FIRST=false STANDARD_USER=false OFFLINE="${1:-false}" ENGINE_INSTALL=false
        MSIX_UPDATE=false MSIX_USB_WRITE=false MSIX_PACKAGE=false FAULT_INJECT=""
        RECOVERY_CHECK=false FIRMWARE_DB=2023
        luks_options_valid
    }
    WOOTC_E2E_BACKEND=bootc run check
    [ "$status" -eq 0 ] || { echo "$output"; return 1; }
    WOOTC_E2E_BACKEND=auto run check
    [[ "$status" -ne 0 && "$output" == *"needs --gui-install"* ]]
    WOOTC_E2E_BACKEND=bootc run check true
    [[ "$status" -ne 0 && "$output" == *"--offline"* ]]
}

@test "the script path requires both assertions too" {
    sed -n '/^RESULT_REQUIRED=""/,/^wootc_result_init /p' "$E2E" | sed '$d' > "$T/contract.sh"
    required=$(GUI_INSTALL=false RECOVERY_CHECK=false RESULT_SCENARIO=full-cycle LUKS_INSTALL=true \
        bash -c 'set -eu; source "$1"; echo "$RESULT_REQUIRED"' _ "$T/contract.sh")
    [ "$required" = luks-unlock-prompt,luks-root ]
}

@test "both assertions are required in this mode, and only in it" {
    contract() {
        sed -n '/^RESULT_REQUIRED=""/,/^wootc_result_init /p' "$E2E" | sed '$d' > "$T/contract.sh"
        GUI_INSTALL=true RECOVERY_CHECK=false RESULT_SCENARIO=full-cycle GUI_FRONTEND=native
        NATIVE_UNELEVATED=1 MSIX_PACKAGE=false WINDOWS_STYLE=on STANDARD_USER=false
        REPLACE_WINDOWS=false ENGINE_INSTALL=false LUKS_INSTALL="$1"
        # shellcheck disable=SC1091
        source "$T/contract.sh"
        echo "$RESULT_REQUIRED"
    }
    run contract true
    [[ ",$output," == *,luks-unlock-prompt,* && ",$output," == *,luks-root,* ]]
    # The result authority accepts the names, and a run without them is red.
    python3 "$SCRIPT_DIR/lib/results.py" init "$T/results" r --required "$output"
    : > "$T/legacy"
    run python3 "$SCRIPT_DIR/lib/results.py" finish "$T/results" r --legacy "$T/legacy"
    [ "$status" -ne 0 ]
    [[ "$output" == *'"luks-root", "luks-unlock-prompt"'* ]]
    run contract false
    [[ "$output" != *luks* ]]
}
