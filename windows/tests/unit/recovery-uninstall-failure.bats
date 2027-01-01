#!/usr/bin/env bats
# A failed recovery Stage 4 names the assertions that failed, so that the CI
# annotation says what the uninstall left behind.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    T="$BATS_TEST_TMPDIR"
    STORAGE_DIR="$T/storage" RUN_ID=run FAULT_INJECT=deploy-failure
    VERDICTS="$T/verdicts"
    : > "$VERDICTS"
    eval "$(sed -n '/^recovery_check() {$/,/^}$/p' "$REPO_ROOT/tests/e2e/run-e2e.sh")"

    qga_powershell() {
        case "$1" in
            *'-Stage uninstalled'*)
                printf '[PASS] kept-assertion\r\n[FAIL] first-assertion\r\n[FAIL] second-assertion\r\nRECOVERY-RESULT: FAIL\r\n' ;;
            *) echo 'RECOVERY-RESULT: PASS' ;;
        esac
    }
    step() { :; }
    info() { :; }
    warn() { :; }
    pass() { :; }
    fail() { :; }
    product_pass() { :; }
    product_fail() { echo "$*" >> "$VERDICTS"; }
    infra_fail() { :; }
    recovery_evidence() { :; }
    qga_restart_windows() { :; }
    qga_wait_windows() { :; }
    qga_call() { :; }
    qga_read() { :; }
    sleep() { :; }
}

@test "a failed Stage 4 names the failed assertions" {
    recovery_check || true
    line=$(grep 'Stage 4' "$VERDICTS")
    [[ "$line" == *first-assertion* ]]
    [[ "$line" == *second-assertion* ]]
    [[ "$line" != *kept-assertion* ]]
}
