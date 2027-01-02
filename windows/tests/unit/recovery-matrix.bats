#!/usr/bin/env bats
# recovery-matrix.bats — Unit tests for the Fault-Injection & Recovery matrix (#288).

ROOT="$BATS_TEST_DIRNAME/../.."
MATRIX_TSV="$ROOT/tests/e2e/matrix.tsv"
RUN_MATRIX="$ROOT/tests/e2e/run-matrix.sh"
RUN_E2E="$ROOT/tests/e2e/run-e2e.sh"
SETUP_WOOTC="$ROOT/tests/e2e/setup-wootc.ps1"
ASSERT_RECOVERY="$ROOT/tests/e2e/assert-recovery.ps1"
RUN_RECOVERY="$ROOT/tests/e2e/run-recovery-matrix.sh"
DEPLOY_SH="$ROOT/payload/deployer/deploy.sh"
HOSTED_WF="$ROOT/../.github/workflows/windows-e2e-hosted.yml"
MATRIX_WF="$ROOT/../.github/workflows/windows-e2e-matrix.yml"

@test "matrix.tsv covers all 6 fault injection boundaries" {
    for boundary in "image-pull" "root-disk" "efi-staging" "bcd-arming" "pre-reboot" "deploy-failure"; do
        grep -E "fault=${boundary}" "$MATRIX_TSV" || {
            echo "Missing fault boundary in matrix.tsv: $boundary" >&2
            return 1
        }
    done
}

@test "matrix.tsv smoke tier includes critical recovery cells" {
    run grep -E "^smoke.*fault=image-pull" "$MATRIX_TSV"
    [ "$status" -eq 0 ]
    run grep -E "^smoke.*fault=bcd-arming" "$MATRIX_TSV"
    [ "$status" -eq 0 ]
    run grep -E "^smoke.*fault=deploy-failure" "$MATRIX_TSV"
    [ "$status" -eq 0 ]
}

@test "run-matrix.sh threads fault= opts to --fault-inject and env var" {
    grep -q 'WOOTC_E2E_FAULT_INJECT' "$RUN_MATRIX"
    grep -q 'fault=\*) echo .--fault-inject=' "$RUN_MATRIX"
}

@test "run-e2e.sh accepts --fault-inject flag and handles recovery check" {
    grep -q '\--fault-inject=\*) FAULT_INJECT=' "$RUN_E2E"
    grep -q 'recovery_check' "$RUN_E2E"
    grep -q 'FaultInject=' "$RUN_E2E"
    grep -q 'assert-recovery.ps1' "$RUN_E2E"
}

@test "setup-wootc.ps1 supports -FaultInject parameter for all boundaries" {
    grep -q '\[string\]\$FaultInject' "$SETUP_WOOTC"
    grep -q 'root-disk' "$SETUP_WOOTC"
    grep -q 'image-pull' "$SETUP_WOOTC"
    grep -q 'efi-staging' "$SETUP_WOOTC"
    grep -q 'bcd-arming' "$SETUP_WOOTC"
    grep -q 'pre-reboot' "$SETUP_WOOTC"
}

@test "setup-wootc.ps1 sweeps stale BCD entries for retry idempotency" {
    grep -q 'identifier.*description.*wootc' "$SETUP_WOOTC"
    grep -q 'bcdedit /delete' "$SETUP_WOOTC"
}

@test "deploy.sh reads wootc.fault and records failed state" {
    grep -q 'read_cmdline wootc.fault' "$DEPLOY_SH"
    grep -q 'deploy-failure' "$DEPLOY_SH"
    grep -q 'write_ntfs_state "failed"' "$DEPLOY_SH"
}

@test "assert-recovery.ps1 validates interrupted, retried, and uninstalled stages" {
    [ -f "$ASSERT_RECOVERY" ]
    grep -q 'interrupted' "$ASSERT_RECOVERY"
    grep -q 'retried' "$ASSERT_RECOVERY"
    grep -q 'uninstalled' "$ASSERT_RECOVERY"
    grep -q 'winload' "$ASSERT_RECOVERY"
    grep -q 'bootsequence' "$ASSERT_RECOVERY"
}

@test "run-recovery-matrix.sh is executable and accepts parameters" {
    [ -x "$RUN_RECOVERY" ]
    run bash "$RUN_RECOVERY" --help
    [ "$status" -eq 0 ]
    [[ "$output" =~ "Usage:" ]]
}

@test "e2e-hosted.yml and e2e-matrix.yml support fault_inject" {
    grep -q 'fault_inject:' "$HOSTED_WF"
    grep -q '\--fault-inject=' "$HOSTED_WF"
    grep -q 'fault_inject' "$MATRIX_WF"
}

@test "recovery cells capture a pre-install baseline before setup runs" {
    run_e2e_ps1="$ROOT/tests/e2e/oem/run-wootc-e2e.ps1"
    grep -q 'assert-recovery.ps1" -Stage baseline' "$run_e2e_ps1"
    # The baseline must be taken before setup-wootc.ps1 touches the machine.
    baseline_line=$(grep -n 'Stage baseline' "$run_e2e_ps1" | head -1 | cut -d: -f1)
    setup_line=$(grep -n '& "$oemDir\\setup-wootc.ps1"' "$run_e2e_ps1" | head -1 | cut -d: -f1)
    [ -n "$baseline_line" ] && [ -n "$setup_line" ]
    [ "$baseline_line" -lt "$setup_line" ]
}

@test "assert-recovery.ps1 grades every stage against the baseline, not a constant" {
    ! grep -q 'Assert-True (\$true)' "$ASSERT_RECOVERY"
    grep -q 'Test-BootMatchesBaseline' "$ASSERT_RECOVERY"
    grep -q 'Test-RetryBootEntries' "$ASSERT_RECOVERY"
    grep -q 'Test-EspAgainstBaseline' "$ASSERT_RECOVERY"
    grep -q 'Test-PowerMatchesBaseline' "$ASSERT_RECOVERY"
    grep -q 'Test-BlobResume' "$ASSERT_RECOVERY"
}

@test "image-pull fault seeds a verified blob and a partial one; retry sweeps by the app's rule" {
    grep -q 'Discarded incomplete blob' "$SETUP_WOOTC"
    grep -q 'Reusing verified blob' "$SETUP_WOOTC"
    grep -q 'WriteAllBytes("$blobDir' "$SETUP_WOOTC"
    grep -q 'func discardIncompleteBlobs' "$ROOT/app/ocipull.go"
}

@test "setup-wootc.ps1 records prior power state before disabling Fast Startup" {
    rec=$(grep -n 'prior-power.txt' "$SETUP_WOOTC" | head -1 | cut -d: -f1)
    off=$(grep -n '"HiberbootEnabled" -Value 0' "$SETUP_WOOTC" | head -1 | cut -d: -f1)
    [ -n "$rec" ] && [ -n "$off" ]
    [ "$rec" -lt "$off" ]
}

@test "setup-wootc.ps1 records hibernation the way the app does" {
    # HibernateEnabled alone wrote "hibernate=" on guests that have only the
    # default, and uninstall then refused the record as incomplete.
    grep -q 'HibernateEnabledDefault' "$SETUP_WOOTC"
    grep -q 'GetPwrCapabilities' "$SETUP_WOOTC"
    grep -q 'HibernateEnabledDefault' "$ROOT/app/power_state.go"
    grep -q 'func priorHibernateToRecord' "$ROOT/app/power_state.go"
}

@test "every matrix fault is accepted by setup-wootc.ps1" {
    # The deploy-failure cell was refused by FaultInject's ValidateSet before
    # any setup ran (run 48867596147).
    set_line=$(grep -n 'ValidateSet("root-disk"' "$SETUP_WOOTC")
    for fault in $(grep -oE 'fault=[a-z-]+' "$ROOT/tests/e2e/matrix.tsv" | cut -d= -f2 | sort -u); do
        [[ "$set_line" == *"\"$fault\""* ]] || { echo "missing $fault"; return 1; }
    done
    grep -q 'wootc.fault=deploy-failure' "$SETUP_WOOTC"
}

@test "a fault-injected deployer exit reaches the recovery checks, not the watchdog verdict" {
    # deploy-failure exits the deployer and the box resets, exactly like a
    # real failure; run 48875893578 took the watchdog verdict instead.
    fault=$(grep -n "grep -q 'Simulated fault injected'" "$RUN_E2E" | head -1 | cut -d: -f1)
    watchdog=$(grep -n 'Deployer did NOT complete: kernel reboot with no verification summary' "$RUN_E2E" | cut -d: -f1)
    [ -n "$fault" ] && [ -n "$watchdog" ] && [ "$fault" -lt "$watchdog" ]
    grep -q 'Simulated fault injected: deploy-failure' "$DEPLOY_SH"
    [ "$(grep -c '^ *finish_expected_deploy_fault$' "$RUN_E2E")" -eq 2 ]
}

@test "recovery_check keeps evidence and records a failure on every early exit" {
    body=$(awk '/^recovery_check\(\) \{/,/^\}/' "$RUN_E2E")
    [ "$(printf '%s\n' "$body" | grep -c 'recovery_evidence')" -ge 3 ]
    ! printf '%s\n' "$body" | grep -q 'qga_restart_windows .* || return 1'
    printf '%s\n' "$body" | grep -q 'tee "$evidence/stage3-retried.txt"'
}

# recover: the real recovery_check on a guest that is only answers. GUEST_BUSY
# is what the wait for the recovery tasks prints, SETUP_EXIT what the retry of
# the setup returns, RETRIED what the retried stage prints.
recover() {
    CALLS="$BATS_TEST_TMPDIR/calls" STORAGE_DIR="$BATS_TEST_TMPDIR" E2E="$RUN_E2E" run bash -c '
        set -uo pipefail
        RUN_ID=run FAULT_INJECT=deploy-failure
        step() { :; }; pass() { :; }; info() { echo "info $*"; }
        product_pass() { echo "product_pass $1"; }
        product_fail() { echo "product_fail $*"; }
        recovery_evidence() { :; }
        qga_restart_windows() {
            echo restart >> "$CALLS"
            [ "$(grep -c "^restart" "$CALLS")" != "${RESTART_FAILS:-0}" ]
        }
        qga_classify_reboot_failure() { echo classify >> "$CALLS"; WOOTC_QGA_REBOOT_VERDICT=same-boot; }
        vm_screendump() { echo "screendump $1" >> "$CALLS"; }
        qga_powershell() {
            case "$1" in
                *setup-wootc.ps1*)
                    echo "setup budget=${WOOTC_QGA_CALL_TIMEOUT:-60}" >> "$CALLS"
                    return "${SETUP_EXIT:-0}" ;;
                *Win32_Process*)
                    echo wait-recovery-tasks >> "$CALLS"
                    printf "%s\r\n" "${GUEST_BUSY:-RECOVERY-TASKS: idle}" ;;
                *"-Stage retried"*) printf "%b" "${RETRIED:-RECOVERY-RESULT: PASS\r\n}" ;;
                *assert-recovery.ps1*) echo "RECOVERY-RESULT: PASS" ;;
            esac
        }
        eval "$(sed -n "/^recovery_check() {/,/^}/p" "$E2E")"
        recovery_check
    '
}

@test "the retry starts only after the recovery tasks of the restart released the staged engine" {
    recover
    [ "$status" -eq 0 ]
    [ "$(sed -n 1,3p "$BATS_TEST_TMPDIR/calls" | cut -d' ' -f1 | paste -sd,)" = restart,wait-recovery-tasks,setup ]
    [[ "$output" == *"product_pass recovery-retry"* ]]
    [[ "$output" != *product_fail* ]]
}

@test "a failed restart after uninstall carries what the harness could see" {
    RESTART_FAILS=2 recover
    [ "$status" -eq 1 ]
    printf '%s\n' "$output" | grep '^product_fail' | grep -q 'same-boot'
}

@test "a failed restart takes the screen before the classification, and still fails" {
    for stage in 1:2 2:5; do
        rm -f "$BATS_TEST_TMPDIR/calls"
        RESTART_FAILS=${stage%:*} recover
        [ "$status" -eq 1 ]
        [ "$(grep -E '^(screendump|classify)' "$BATS_TEST_TMPDIR/calls" | paste -sd,)" = "screendump recovery-stage${stage#*:}-no-boot,classify" ]
        [[ "$output" == *product_fail* ]]
    done
}

@test "the retry of the setup gets more than the 60 s default of one guest call" {
    recover
    budget=$(sed -n 's/^setup budget=//p' "$BATS_TEST_TMPDIR/calls")
    [ "$budget" -ge 300 ]
}

@test "a failed retry names its failed checks and the exit code of the setup" {
    SETUP_EXIT=7 RETRIED='[PASS] root disk exists\r\n[FAIL] state.json reports armed on retry\r\nRECOVERY-RESULT: FAIL (1 failures)\r\n' recover
    line=$(printf '%s\n' "$output" | grep '^product_fail')
    [ "$(printf '%s\n' "$line" | wc -l)" -eq 1 ]
    [[ "$line" == *"7"* ]]
    [[ "$line" == *"state.json reports armed on retry"* ]]
    [[ "$line" != *"root disk exists"* ]]
    [[ "$line" != *$'\r'* ]]
}

@test "a guest that keeps the staged engine in use is named in the failure" {
    GUEST_BUSY='RECOVERY-TASKS: busy pid=42' RETRIED='RECOVERY-RESULT: FAIL (1 failures)\r\n' recover
    printf '%s\n' "$output" | grep '^product_fail' | grep -q 'busy pid=42'
}
