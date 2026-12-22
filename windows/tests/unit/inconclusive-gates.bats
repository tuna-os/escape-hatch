#!/usr/bin/env bats
# media-writer#223: harness gates that ended a cell without a product verdict
# because one guest-agent call was missed, or without naming what stopped.

setup() {
    ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    E2E="$ROOT/tests/e2e"
    CALLS="$BATS_TEST_TMPDIR/calls"
    : > "$CALLS"
    # shellcheck source=/dev/null
    source "$E2E/lib/gui-session.sh"
    # shellcheck source=/dev/null
    source "$E2E/lib/native-proof.sh"
    fail() { printf '[FAIL] %s\n' "$*"; }
    infra_fail() { fail "$@"; }
    pass() { printf '[PASS] %s\n' "$*"; }
    info() { printf '[INFO] %s\n' "$*"; }
    step() { printf '[STEP] %s\n' "$*"; }
    sleep() { :; }
    deadline_in() { echo "$(( $(date +%s) + $1 ))"; }
    past_deadline() { [ "$(date +%s)" -ge "$1" ]; }
    qga_restart_windows() { return 0; }
    # The first identity probe is missed, every later one answers.
    qga_windows_probe() { echo probe >> "$CALLS"; [ "$(grep -c '^probe$' "$CALLS")" -ge "${ANSWER_FROM:-2}" ]; }
    qga_powershell() {
        case "$1" in
            *interactive-user=*) echo 'interactive-user=PC\wootc' ;;
            *'query user'*) echo '>wootc console 1 Active' ;;
            *autologon-account-ready*) echo 'autologon-account-ready restart=0' ;;
        esac
    }
    wootc_gui_configure "$E2E" qga_powershell qga_windows_probe qga_restart_windows
}

load_summary() {
    RUN_ID=run-1
    ARTIFACT_DIR="$BATS_TEST_TMPDIR"
    SCRIPT_DIR="$E2E"
    NATIVE_PACKAGE_DIR=pkg NATIVE_BUILD=b FIRSTBOOT_RECORD_FILE=facts
    python3() { [ "$2" != "${PYTHON_FAILS:-none}" ]; }
    native_proof_stage_observer() { return "${STAGE_RC:-0}"; }
    native_proof_observe_return() { echo observed >> "$CALLS"; }
    native_proof_cleanup() { :; }
}

@test "the native summary survives one missed identity probe" {
    load_summary
    run native_summary_capture
    [ "$status" -eq 0 ]
    grep -qx observed "$CALLS"
}

@test "the native summary names a setup step that failed" {
    load_summary
    PYTHON_FAILS=summary-init run native_summary_capture
    [ "$status" -ne 0 ]
    [[ "$output" == *"[FAIL]"* ]]
    STAGE_RC=1 run native_summary_capture
    [ "$status" -ne 0 ]
    [[ "$output" == *"[FAIL]"* ]]
}

@test "the return proof survives one missed identity probe" {
    load_summary
    native_proof_enabled() { return 0; }
    NATIVE_PROOF_DIR="$BATS_TEST_TMPDIR"
    echo '{}' > "$NATIVE_PROOF_DIR/installed-boot-observation.json"
    run native_proof_capture_return
    [ "$status" -eq 0 ]
    grep -qx observed "$CALLS"
}

@test "account preparation asks for identity again, and still refuses without it" {
    run gui_prepare_account
    [ "$status" -eq 0 ]
    # A guest that never identifies itself is refused before any change.
    past_deadline() { [ "$(grep -c '^probe$' "$CALLS")" -ge 4 ]; }
    qga_powershell() { echo changed >> "$CALLS"; }
    ANSWER_FROM=999 run gui_prepare_account
    [ "$status" -ne 0 ]
    [[ "$output" == *"positive Windows identity"* ]]
    ! grep -qx changed "$CALLS"
}

load_observe() {
    NATIVE_PROOF_DIR="$BATS_TEST_TMPDIR" NATIVE_PROOF_GUEST='C:\proof'
    WOOTC_QGA_TRANSPORT_EXIT=42
    native_proof_schedule() { :; }
    qga_read() { echo "read $1" >> "$CALLS"; return "${READ_RC:-0}"; }
    qga_call() { return 124; }
    # The first poll ends with MISS_RC, the second one sees the marker.
    qga_powershell() {
        echo poll >> "$CALLS"
        if [ "$(grep -c '^poll$' "$CALLS")" -eq 1 ]; then return "$MISS_RC"; fi
        echo observed
    }
}

@test "a missed poll of the return observer is asked again; an observer error is not" {
    load_observe
    for MISS_RC in 42 124; do
        : > "$CALLS"
        run native_proof_observe_return installed-boot-summary
        [ "$status" -eq 0 ]
        [ "$(grep -c '^poll$' "$CALLS")" -eq 2 ]
    done
    : > "$CALLS"
    MISS_RC=1 run native_proof_observe_return installed-boot-summary
    [ "$status" -ne 0 ]
    [[ "$output" == *"[FAIL] Native return observer failed"* ]]
    [ "$(grep -c '^poll$' "$CALLS")" -eq 1 ]
}

# The Continue observer of the MokManager lanes has two polls: one until the
# app is open, one until Continue is pressed. MISS_AT picks the missed poll.
load_continue() {
    load_summary
    WOOTC_QGA_TRANSPORT_EXIT=42 RUN_ID=run-1
    mkdir -p "$ARTIFACT_DIR/native-continue-1"
    native_proof_schedule() { :; }
    native_continue_opened_by_logon() { return 0; }
    product_pass() { :; }
    qga_probe() { return 1; }
    qga_call() { :; }
    qga_read() {
        # The app is open from the second poll on.
        case "$1" in *opened.json) [ "$(grep -c '^poll$' "$CALLS")" -lt 2 ] || echo '{}' ;; esac
    }
    qga_powershell() {
        case "$1" in *continue.error*) ;; *) return 0 ;; esac
        echo poll >> "$CALLS"
        if [ "$(grep -c '^poll$' "$CALLS")" -eq "$MISS_AT" ]; then return "$MISS_RC"; fi
        case "$1" in *continue.done*) echo observed ;; esac
    }
}

@test "a missed poll of the Continue observer is asked again; an observer error is not" {
    load_continue
    for MISS_AT in 1 3; do
        for MISS_RC in 42 124; do
            : > "$CALLS"
            run native_continue_capture 1 C:
            [ "$status" -eq 0 ]
        done
        : > "$CALLS"
        MISS_RC=1
        run native_continue_capture 1 C:
        [ "$status" -ne 0 ]
        [[ "$output" == *"[FAIL] Native Continue observer failed"* ]]
        [ "$(grep -c '^poll$' "$CALLS")" -eq "$MISS_AT" ]
    done
}

@test "return evidence that cannot be read is a named failure" {
    load_observe
    MISS_RC=42 READ_RC=42 run native_proof_observe_return installed-boot-summary
    [ "$status" -ne 0 ]
    [[ "$output" == *"[FAIL]"*"installed-boot-summary"* ]]
}

# Runs the runner's own function under its shell options and ERR trap.
oem_start() {
    sed -n '/^oem_setup_start() {/,/^}/p' "$E2E/run-e2e.sh" > "$BATS_TEST_TMPDIR/start.sh"
    [ -s "$BATS_TEST_TMPDIR/start.sh" ]
    run bash -c '
set -Eeuo pipefail
trap "echo ABORTED" ERR
CALLS=$1 FAIL_ON=$3
step() { :; }; info() { :; }; warn() { :; }; sleep() { :; }
pass() { echo "[PASS] $*"; }; infra_fail() { echo "[FAIL] $*"; }
qga_powershell() {
    local kind=clear
    case "$1" in Start-Process*) kind=start ;; esac
    echo "$kind ${WOOTC_QGA_CALL_TIMEOUT:-60}" >> "$CALLS"
    [ "$kind" != "$FAIL_ON" ] || return 124
}
source "$2"
oem_setup_start || exit 1
' _ "$CALLS" "$BATS_TEST_TMPDIR/start.sh" "$1"
}

@test "the OEM start calls get more than the default 60 s, and a timeout names its step" {
    oem_start none
    [ "$status" -eq 0 ]
    [ "$(awk '$2 <= 60' "$CALLS" | wc -l)" -eq 0 ]
    [ "$(grep -c '^start' "$CALLS")" -eq 1 ]

    : > "$CALLS"
    oem_start clear
    [ "$status" -ne 0 ]
    [[ "$output" == *"[FAIL]"*"124"* ]]
    [[ "$output" != *ABORTED* ]]
    ! grep -q '^start' "$CALLS"

    # Starting setup twice would run two writers: never replay it.
    : > "$CALLS"
    oem_start start
    [ "$status" -ne 0 ]
    [[ "$output" == *"[FAIL]"*"124"* ]]
    [ "$(grep -c '^start' "$CALLS")" -eq 1 ]
}

@test "an unhandled abort names the step it happened in" {
    source "$E2E/lib/result-runner.sh"
    # result-runner.sh expects the step variable of run-e2e.sh.
    WOOTC_LAST_STEP="Refreshing OEM payload" run wootc_report_abort 124 'return $?'
    [ "$status" -eq 0 ]
    [[ "$output" == *"[FAIL]"*'return $?'*"124"*"Refreshing OEM payload"* ]]
}
