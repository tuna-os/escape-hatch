#!/usr/bin/env bats
# qga_wait_settled waits out a just-booted guest whose agent keeps stalling
# (runs 48744462617, 48860901034, 48862698637), and never fails the run.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    RED=""; GREEN=""; YELLOW=""; NC=""
    # shellcheck source=/dev/null
    source "$REPO_ROOT/tests/e2e/lib/result-runner.sh"
    # shellcheck source=/dev/null
    source "$REPO_ROOT/tests/e2e/lib/qga-transport.sh"
    info() { printf 'INFO %s\n' "$*"; }
    warn() { printf 'WARN %s\n' "$*"; }
    export WOOTC_E2E_SETTLE_PAUSE_S=0
    CALLS="$BATS_TEST_TMPDIR/calls"
    : > "$CALLS"
}

@test "settles after the required run of prompt answers" {
    qga_powershell() { echo x >> "$CALLS"; printf 'Windows_NT\r\n'; }
    run qga_wait_settled 60
    [ "$status" -eq 0 ]
    [[ "$output" == *"Guest agent settled: 6 prompt answers"* ]]
    [ "$(wc -l < "$CALLS")" -eq 6 ]
}

@test "a missed answer restarts the run of prompt answers" {
    qga_powershell() {
        echo x >> "$CALLS"
        [ "$(wc -l < "$CALLS")" -ne 3 ] || return 124
        printf 'Windows_NT\n'
    }
    run qga_wait_settled 60
    [ "$status" -eq 0 ]
    [[ "$output" == *"(1 slow or missed)"* ]]
    [ "$(wc -l < "$CALLS")" -eq 9 ]
}

@test "a guest that never settles warns and returns success" {
    qga_powershell() { return 42; }
    run qga_wait_settled 1
    [ "$status" -eq 0 ]
    [[ "$output" == "::warning::Guest agent still slow after 1s"* ]]
    [[ "$output" == *"exit 42"* ]]
}

@test "the give-up annotation says why, on one line and without secrets" {
    export WOOTC_E2E_ADMIN_PASSWORD='fixture-secret!'
    qga_powershell() {
        printf 'QGA: 100%% deaf\nfixture-secret! 111111-222222-333333-444444-555555-666666-777777-888888\n' >&2
        return 124
    }
    run qga_wait_settled 1
    [ "$status" -eq 0 ]
    [ "${#lines[@]}" -eq 1 ]
    [[ "$output" == "::warning::"*"exit 124"*"QGA: 100%25 deaf"* ]]
    [[ "$output" != *fixture-secret* ]]
    [[ "$output" != *111111* ]]
}

@test "the give-up annotation tells a slow answer from a missed one" {
    export WOOTC_E2E_SETTLE_SLOW_S=0
    qga_powershell() { sleep 1.1; printf 'Windows_NT\n'; }
    run qga_wait_settled 1
    [ "$status" -eq 0 ]
    [[ "$output" == "::warning::"*"exit 0"*"slow answer"* ]]
}

@test "the runner settles the guest before its first layer check" {
    E2E="$REPO_ROOT/tests/e2e/run-e2e.sh"
    settle=$(grep -n '^qga_wait_settled$' "$E2E" | cut -d: -f1)
    layer=$(grep -n '^wootc_layer_qga ||' "$E2E" | cut -d: -f1)
    reset=$(grep -n '^reset_oem_attempt$' "$E2E" | cut -d: -f1)
    [ -n "$settle" ] && [ "$settle" -lt "$layer" ] && [ "$layer" -lt "$reset" ]
}
