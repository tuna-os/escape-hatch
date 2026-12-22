#!/usr/bin/env bats
# A silent guest agent in Phase 2 (#112): the first-boot settle wait repairs
# the channel where it can, and a wait that ends unsettled leaves a record of
# what the host could see. A fake clock drives the waits.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    E2E="$REPO_ROOT/tests/e2e/run-e2e.sh"
    T="$BATS_TEST_TMPDIR"
    CLOCK="$T/clock" CYCLES="$T/cycles" FAILURES="$T/failures"
    ARTIFACT_DIR="$T/artifacts" PTY="$T/qemu.pty"
    SILENT="$ARTIFACT_DIR/phase2-agent-silent.txt"
    EAC="$ARTIFACT_DIR/anticheat.txt"
    IMAGE_REF=ghcr.io/ublue-os/bazzite:stable
    PHASE2_BYTE0=0
    mkdir -p "$ARTIFACT_DIR"
    echo 1000 > "$CLOCK"
    : > "$CYCLES"; : > "$FAILURES"; : > "$PTY"
    # shellcheck source=tests/e2e/lib/anticheat.sh
    source "$REPO_ROOT/tests/e2e/lib/anticheat.sh"
    # shellcheck source=tests/e2e/lib/phase2-agent.sh
    source "$REPO_ROOT/tests/e2e/lib/phase2-agent.sh"

    now() { cat "$CLOCK"; }
    advance() { echo $(( $(now) + $1 )) > "$CLOCK"; }
    date() { if [ "$*" = +%s ]; then now; else command date "$@"; fi; }
    sleep() { advance "$1"; }
    deadline_in() { echo $(( $(now) + $1 )); }
    past_deadline() { [ "$(now)" -ge "$1" ]; }
    snapshot_serial() { :; }
    step() { :; }
    info() { :; }
    pass() { :; }
    warn() { :; }
    product_fail() { echo "$*" >> "$FAILURES"; }

    # The guest: silent, linux (running, not settled), settled or windows.
    GUEST=silent
    guest() { echo "$GUEST"; }
    qga_call() {
        case "$(guest)" in
            linux) echo starting ;;
            settled) echo '{"released": true}' ;;
            *) advance 20; return 124 ;;
        esac
    }
    qga_probe() { [ "$(guest)" != silent ]; }
    qga_linux_probe() { case "$(guest)" in linux|settled) ;; *) return 1 ;; esac; }
    qga_windows_probe() { [ "$(guest)" = windows ]; }
    qga_reconnect_cycle() { now >> "$CYCLES"; advance 30; return 1; }
    set -Eeuo pipefail
}

cycles() { wc -l < "$CYCLES"; }

# The shipped section of the runner, from the settle wait to the next step.
settle_section() {
    sed -n "/^# ── Step 8a: /,/^# ── Step 8a': /p" "$E2E" > "$T/section.sh"
    [ "$(wc -l < "$T/section.sh")" -gt 10 ]
    # shellcheck disable=SC1091
    source "$T/section.sh"
}

@test "an unbroken silence reconnects at most twice, spaced apart, inside the deadline" {
    phase2_settle_wait "$(deadline_in 1200)"
    [ "$FIRSTBOOT_SETTLED" = false ]
    [ "$(cycles)" -eq 2 ]
    first=$(sed -n 1p "$CYCLES") second=$(sed -n 2p "$CYCLES")
    [ "$first" -ge 1180 ]
    [ "$first" -lt 1240 ]
    [ $((second - first)) -ge 180 ]
    # One poll may end after the deadline, as before; nothing longer may.
    [ "$(now)" -le 2230 ]
}

@test "no reconnect starts when it could outlast the deadline" {
    phase2_settle_wait "$(deadline_in 200)"
    [ "$(cycles)" -eq 0 ]
}

@test "an agent that answers triggers no reconnect" {
    GUEST=linux
    phase2_settle_wait "$(deadline_in 1200)"
    [ "$FIRSTBOOT_SETTLED" = false ]
    [ "$(cycles)" -eq 0 ]
}

@test "an exec that succeeds without output is an answer" {
    qga_call() { :; }
    phase2_settle_wait "$(deadline_in 1200)"
    [ "$(cycles)" -eq 0 ]
}

@test "an answer restarts the silence count" {
    # 120 s of silence at a time, with one answer between.
    qga_call() {
        if [ $(( ($(now) - 1000) / 10 % 15 )) -lt 3 ]; then echo starting; else advance 20; return 124; fi
    }
    phase2_settle_wait "$(deadline_in 1200)"
    [ "$(cycles)" -eq 0 ]
}

@test "a repaired channel lets the wait settle" {
    guest() { if [ -s "$CYCLES" ]; then echo settled; else echo silent; fi; }
    qga_reconnect_cycle() { now >> "$CYCLES"; }
    phase2_settle_wait "$(deadline_in 1200)"
    [ "$FIRSTBOOT_SETTLED" = true ]
    [ "$(cycles)" -eq 1 ]
    phase2_agent_silent_record
    grep -qx 'reconnect_cycles=1' "$SILENT"
    grep -qx 'reconnect_results=recovered' "$SILENT"
}

@test "the record holds the serial evidence of this boot only, cleaned and cut" {
    printf 'Failed to start before Phase 2\n' > "$PTY"
    PHASE2_BYTE0=$(stat -c%s "$PTY")
    {
        for i in 1 2; do echo "[ $i.0] Command line: BOOT_IMAGE=/EFI/wootc/phase2-vmlinuz x"; done
        for i in $(seq 1 15); do printf 'qemu-guest-agent line %s\r\n' "$i"; done
        printf '[\033[0;1;31mFAILED\033[0m] Failed to start \033[0;1;39mfoo.service\033[0m\a\r\n'
        printf 'reboot: Restarting system\n'
        printf 'x%.0s' $(seq 1 400); printf '\n\r\n\n'
    } >> "$PTY"
    phase2_agent_silent_record
    cat "$SILENT"
    [ "$(head -n 1 "$SILENT")" = agent_state=silent ]
    grep -qx 'qga_ping=no' "$SILENT"
    grep -qx 'linux_identity=no' "$SILENT"
    grep -qx 'windows_identity=no' "$SILENT"
    grep -qx 'reconnect_cycles=0' "$SILENT"
    grep -qx 'phase2_kernel_boots=2' "$SILENT"
    [ "$(grep -c 'before Phase 2' "$SILENT" || true)" -eq 0 ]
    [ "$(sed -n '/^--- .*agent/,/^--- .*fail/p' "$SILENT" | grep -c 'qemu-guest-agent line')" -eq 12 ]
    grep -q 'Failed to start foo.service$' "$SILENT"
    grep -q 'reboot: Restarting system' "$SILENT"
    grep -q '^ *x\{100,\}$' "$SILENT"
    [ "$(wc -L < "$SILENT")" -le 220 ]
    [ "$(LC_ALL=C tr -d '\n\40-\176' < "$SILENT" | wc -c)" -eq 0 ]
}

@test "an empty, missing or shorter serial does not abort the record" {
    phase2_agent_silent_record
    grep -qx 'phase2_kernel_boots=0' "$SILENT"
    rm "$PTY" "$SILENT"
    snapshot_serial() { return 1; }
    phase2_agent_silent_record
    grep -qx 'phase2_kernel_boots=0' "$SILENT"
    grep -qx 'serial_snapshot=failed' "$SILENT"
}

@test "a record that cannot be written does not abort the run" {
    ARTIFACT_DIR="$T/absent"
    phase2_agent_silent_record
    anticheat_not_observed image phase2-agent-silent
}

@test "runner: a silent agent leaves both records and the run goes on" {
    WOOTC_E2E_ANTICHEAT=1
    settle_section
    [ -s "$SILENT" ]
    grep -qx 'reconnect_results=no-answer,no-answer' "$SILENT"
    grep -qx 'reason=phase2-agent-silent' "$EAC"
    [ "$(tail -n 1 "$EAC")" = anticheat_verdict=not_observed ]
    [ ! -s "$FAILURES" ]
}

@test "runner: Linux that answers without settling still gets the check" {
    WOOTC_E2E_ANTICHEAT=1
    GUEST=linux
    settle_section
    [ "$(head -n 1 "$SILENT")" = agent_state=linux ]
    grep -qx 'firstboot_settled=no' "$EAC"
    [ "$(grep -c '^reason=' "$EAC" || true)" -eq 0 ]
}

@test "runner: Windows answering is still the product failure (#265)" {
    GUEST=windows
    WOOTC_E2E_ANTICHEAT=1
    run settle_section
    [ "$status" -eq 1 ]
    [ "$(wc -l < "$FAILURES")" -eq 1 ]
    [ "$(cycles)" -eq 0 ]
    [ "$(head -n 1 "$SILENT")" = agent_state=windows ]
    [ "$(grep -c 'reason=phase2-agent-silent' "$EAC" || true)" -eq 0 ]
    [ "$(tail -n 1 "$EAC")" = anticheat_verdict=not_observed ]
}

@test "runner: a settled boot writes no silent record" {
    GUEST=settled
    WOOTC_E2E_ANTICHEAT=0
    settle_section
    [ "$FIRSTBOOT_SETTLED" = true ]
    [ ! -e "$SILENT" ]
    [ ! -e "$EAC" ]
}
