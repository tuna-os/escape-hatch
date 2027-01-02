#!/usr/bin/env bats
# #1241: a restart that was not observed, and a Windows that gave no identity,
# left one [FAIL] line and no way to find the cause. Both now keep what the
# harness saw in $ARTIFACT_DIR/qga-failures.log.

setup() {
    ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    source "$ROOT/tests/e2e/lib/qga-transport.sh"
    wootc_qga_boot_configure "$ROOT/tests/e2e/windows-boot-receipt.py"
    ARTIFACT_DIR="$BATS_TEST_TMPDIR"
    EVIDENCE="$ARTIFACT_DIR/qga-failures.log"
    wootc_phase_boundary() { :; }
    step() { :; }; info() { :; }; warn() { :; }; pass() { :; }
    infra_fail() { echo "INFRA $*"; }
    sleep() { command sleep 1; }
    BOOT='{"schemaVersion":1,"os":"Windows_NT","bootId":"134000000000000000"}'
    REPLY_TEXT=windows-restart-requested
    REQUEST_RC=0
    IDENTITY_ERR=""
    # The guest: the first boot read answers, later ones repeat it or fail.
    qga_powershell() {
        case "$1" in
            *shutdown.exe*) printf '%s' "$REPLY_TEXT"; return "$REQUEST_RC" ;;
        esac
        if [ -n "$IDENTITY_ERR" ] && [ -e "$BATS_TEST_TMPDIR/asked" ]; then
            echo "$IDENTITY_ERR" >&2; return 42
        fi
        touch "$BATS_TEST_TMPDIR/asked"
        case "$1" in *LastBootUpTime*) printf '%s' "$BOOT" ;; *) echo Windows_NT ;; esac
    }
}

@test "an unknown restart acknowledgment keeps its raw text and the baseline" {
    REPLY_TEXT=$'A warning first\r\nwindows-restart-requested'
    run qga_restart_windows "account repair" 30
    [ "$status" -ne 0 ]
    [[ "$output" == *"acknowledgment is unknown"* ]]
    grep -q 'account repair: restart request acknowledgment is unknown' "$EVIDENCE"
    grep -qF 'A warning first\r\nwindows-restart-requested' "$EVIDENCE"
    grep -q 'baseline: 134000000000000000' "$EVIDENCE"
    grep -q 'last Windows identity: bootId 134000000000000000' "$EVIDENCE"
}

@test "a failed restart request keeps its exit status" {
    REPLY_TEXT="" REQUEST_RC=124
    run qga_restart_windows "account repair" 30
    [ "$status" -ne 0 ]
    grep -q 'request exit: 124' "$EVIDENCE"
}

@test "an unobserved restart keeps the acknowledgment and the last identity result" {
    run qga_restart_windows "account repair" 2
    [ "$status" -ne 0 ]
    grep -q 'account repair: new boot not observed' "$EVIDENCE"
    grep -q 'acknowledgment: windows-restart-requested' "$EVIDENCE"
    grep -q 'baseline: 134000000000000000' "$EVIDENCE"
    grep -q 'last Windows identity: bootId 134000000000000000' "$EVIDENCE"
}

@test "an identity read that fails says why" {
    IDENTITY_ERR="qga: no answer from the agent"
    run qga_restart_windows "account repair" 2
    [ "$status" -ne 0 ]
    grep -q 'last Windows identity: observation exit 42: qga: no answer from the agent' "$EVIDENCE"
}

@test "a Windows identity wait that times out keeps the last result" {
    eval "$(sed -n '/^qga_wait_windows() {$/,/^}$/p' "$ROOT/tests/e2e/run-e2e.sh")"
    qga_wait_screen() { :; }
    touch "$BATS_TEST_TMPDIR/asked"
    IDENTITY_ERR="guest-exec: no such file"
    run qga_wait_windows 2
    [ "$status" -ne 0 ]
    grep -q 'Windows identity wait (2 s): Windows identity unavailable within the deadline' "$EVIDENCE"
    grep -q 'last Windows identity: qga exit 42.*guest-exec: no such file' "$EVIDENCE"
}

@test "an observed restart writes no failure evidence" {
    qga_powershell() {
        case "$1" in
            *shutdown.exe*) printf windows-restart-requested ;;
            *) if [ -e "$BATS_TEST_TMPDIR/asked" ]; then printf '%s' "${BOOT/000000\"/000001\"}"
               else touch "$BATS_TEST_TMPDIR/asked"; printf '%s' "$BOOT"; fi ;;
        esac
    }
    run qga_restart_windows "account repair" 30
    [ "$status" -eq 0 ]
    [ ! -e "$EVIDENCE" ]
}

@test "a failed run prints the failure evidence, a passed one and a missing or empty file do not" {
    eval "$(sed -n '/^qga_print_failures() {$/,/^}$/p' "$ROOT/tests/e2e/run-e2e.sh")"
    run qga_print_failures 1
    [ -z "$output" ]
    : > "$EVIDENCE"
    run qga_print_failures 1
    [ -z "$output" ]
    echo "raw acknowledgment text" > "$EVIDENCE"
    run qga_print_failures 0
    [ -z "$output" ]
    run qga_print_failures 1
    [[ "$output" == *"raw acknowledgment text"* ]]
}

@test "cleanup prints the failure evidence on a failed exit and stays silent on success" {
    echo "raw acknowledgment text" > "$EVIDENCE"
    for rc in 1 0; do
        run bash -c '
            wootc_result_abort() { :; }; wootc_report_failure() { :; }; run_state() { :; }
            cache_downloaded_iso() { :; }; container() { :; }
            capture_vm_diagnostics() { :; }; host_stop_vm() { :; }
            own_kernel_print_diagnosis() { :; }
            DOCKER=container VIDEO_STARTED=false KEEP_CONTAINER=false STAGE1=false
            ARTIFACT_DIR="$1"
            eval "$(sed -n "/^qga_print_failures() {/,/^}/p;/^cleanup() {/,/^}/p" "$2")"
            (exit "$3")
            cleanup' _ "$ARTIFACT_DIR" "$ROOT/tests/e2e/run-e2e.sh" "$rc"
        if [ "$rc" -ne 0 ]; then
            [ "$status" -eq 1 ]
            [[ "$output" == *"raw acknowledgment text"* ]]
        else
            [ "$status" -eq 0 ]
            [ -z "$output" ]
        fi
    done
}
