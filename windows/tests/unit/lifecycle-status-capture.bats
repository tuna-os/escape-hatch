#!/usr/bin/env bats

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    ARTIFACT_DIR="$BATS_TEST_TMPDIR/artifacts"
    mkdir -p "$ARTIFACT_DIR"
    # Load only the read-only capture helper, never the VM runner itself.
    eval "$(sed -n '/^capture_lifecycle_status() {/,/^}/p' "$REPO_ROOT/tests/e2e/run-e2e.sh")"
}

@test "lifecycle capture retains failing exit even when stdout claims healthy" {
    qga_powershell() {
        printf '{"state":"healthy"}\r\n'
        printf 'native guard error\n' >&2
        return 7
    }
    capture_lifecycle_status healthy
    [ "$_state_exit" -eq 7 ]
    [ "$_state_raw" = '{"state":"healthy"}' ]
    [ "$(cat "$ARTIFACT_DIR/status-healthy.stderr")" = 'native guard error' ]
    [ "$(cat "$ARTIFACT_DIR/status-healthy.exit")" = 7 ]
}

@test "lifecycle capture preserves successful output and separate empty stderr" {
    qga_powershell() { printf '{"state":"deployed"}\n'; }
    capture_lifecycle_status deployed
    [ "$_state_exit" -eq 0 ]
    [ "$_state_raw" = '{"state":"deployed"}' ]
    [ ! -s "$ARTIFACT_DIR/status-deployed.stderr" ]
}

@test "lifecycle capture waits past the 60 s default for a slow first boot" {
    qga_powershell() { printf '{"budget":"%s"}\n' "$WOOTC_QGA_CALL_TIMEOUT"; }
    capture_lifecycle_status deployed
    [ "$_state_exit" -eq 0 ]
    [ "$_state_raw" = '{"budget":"300"}' ]
}

@test "a status failure names the exit code and a bounded tail of stderr" {
    eval "$(sed -n '/^lifecycle_status_detail() {/,/^}/p' "$REPO_ROOT/tests/e2e/run-e2e.sh")"
    source "$REPO_ROOT/tests/e2e/lib/result-runner.sh"
    qga_powershell() {
        { echo oldest-line; printf 'x%.0s' {1..2000}; echo; echo last-line; } >&2
        return 124
    }
    capture_lifecycle_status healthy
    detail=$(lifecycle_status_detail healthy)
    [[ "$detail" == "exit 124; stderr: "*last-line ]]
    [[ "$detail" != *oldest-line* ]]
    [ "${#detail}" -le 330 ]
}

@test "a status failure with empty stderr says so" {
    eval "$(sed -n '/^lifecycle_status_detail() {/,/^}/p' "$REPO_ROOT/tests/e2e/run-e2e.sh")"
    source "$REPO_ROOT/tests/e2e/lib/result-runner.sh"
    qga_powershell() { return 0; }
    capture_lifecycle_status healthy
    [ "$(lifecycle_status_detail healthy)" = 'exit 0; stderr: (empty)' ]
}
