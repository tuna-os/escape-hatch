#!/usr/bin/env bats
# media-writer#223: harness gates that ended a cell without a product verdict
# because one guest-agent call was missed, or without naming what stopped.

setup() {
    ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    E2E="$ROOT/tests/e2e"
    CALLS="$BATS_TEST_TMPDIR/calls"
    : > "$CALLS"
    # shellcheck source=/dev/null
    source "$E2E/lib/result-runner.sh"
    # shellcheck source=/dev/null
    source "$E2E/lib/gui-session.sh"
    # shellcheck source=/dev/null
    source "$E2E/lib/native-proof.sh"
    fail() { printf '[FAIL] %s\n' "$*"; }
    product_fail() { printf '[PRODUCT] %s\n' "$*"; }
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
    mkdir -p "$ARTIFACT_DIR/native-summary"
    # Only the redaction filter runs for real.
    python3() {
        [ "$1" != "$WOOTC_SAFE_LOG" ] || { command python3 "$@"; return; }
        [ "$2" != summary ] || { printf '%s' "${SUMMARY_SAYS:-}" >&2; return "${SUMMARY_RC:-0}"; }
        [ "$2" != "${PYTHON_FAILS:-none}" ]
    }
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

@test "a wrong fact in the native summary is a product failure with its reason" {
    load_summary
    SUMMARY_RC=3 SUMMARY_SAYS="InstalledBootKernel expected '6.12', got '6.99' wootc-test-123!" run native_summary_capture
    [ "$status" -ne 0 ]
    [ "$(grep -c '^\[FAIL\]' <<<"$output")" -eq 0 ]
    [[ "$output" == *"[PRODUCT] Native installed summary differs from independently observed Linux"*"expected '6.12', got '6.99'"* ]]
    [[ "$output" != *wootc-test-123* ]]
    grep -q InstalledBootKernel "$ARTIFACT_DIR/native-summary/summary-check.stderr"
}

@test "native summary evidence that cannot be judged is no product failure" {
    load_summary
    local rc
    for rc in 1 2 137; do
        SUMMARY_RC=$rc SUMMARY_SAYS="processPath expected 'a', got 'b'" run native_summary_capture
        [ "$status" -ne 0 ]
        [[ "$output" != *"[PRODUCT]"* ]]
        [[ "$output" == *"[FAIL]"*"processPath expected 'a', got 'b'"* ]]
    done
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
    qga_wait_settled() { :; }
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

# The clock moves with sleep and with missed calls, so the whole wait runs.
load_return_clock() {
    load_observe
    echo 1000 > "$BATS_TEST_TMPDIR/now"
    date() { cat "$BATS_TEST_TMPDIR/now"; }
    pass_time() { echo $(( $(date) + $1 )) > "$BATS_TEST_TMPDIR/now"; }
    sleep() { pass_time "$1"; }
}

@test "a return timeout names what the observer waited on in the failure itself" {
    # Run 51102785756: the annotation said only "timed out"; the reason was in
    # another line, which the CI report did not carry.
    load_return_clock
    qga_powershell() {
        case "$1" in *return.state*) printf 'installed-boot-summary: InstalledBootSource controls: 0\r\nsecond line\r\n' ;; esac
    }
    run native_proof_observe_return installed-boot-summary
    [ "$status" -ne 0 ]
    line=$(grep -F '[FAIL]' <<<"$output")
    [ "$(wc -l <<<"$line")" -eq 1 ]
    [[ "$line" == *"InstalledBootSource controls: 0"* ]]
}

@test "the return observer is scheduled only after the settle wait" {
    load_observe
    MISS_RC=42
    qga_wait_settled() { echo "settle $*" >> "$CALLS"; }
    native_proof_schedule() { echo "schedule $*" >> "$CALLS"; }
    run native_proof_observe_return installed-boot-summary
    [ "$status" -eq 0 ]
    [ "$(head -2 "$CALLS")" = $'settle 600\nschedule return' ]
    [ "$(grep -c '^settle' "$CALLS")" -eq 1 ]
}

@test "a settle wait that gives up does not end the return proof" {
    load_return_clock
    # The real wait, on a guest that misses every identity question.
    # shellcheck source=/dev/null
    source "$E2E/lib/qga-transport.sh"
    qga_read() { :; }
    native_proof_schedule() { echo "schedule $*" >> "$CALLS"; }
    qga_powershell() {
        case "$1" in
            '$env:OS') pass_time 30; return 124 ;;
            *) echo observed ;;
        esac
    }
    run native_proof_observe_return installed-boot-summary
    [ "$status" -eq 0 ]
    [[ "$output" == *"::warning::Guest agent still slow after 600s"* ]]
    [[ "$output" == *"Native return observer finished"* ]]
    [ "$(cat "$CALLS")" = "schedule return" ]
}

# The observer writes return.done DONE_AT seconds after the wait began.
load_late_observer() {
    load_return_clock
    qga_powershell() {
        if [ "$(date)" -ge $((1000 + DONE_AT)) ]; then echo observed; return; fi
        case "$1" in *return.state*) printf 'installed-boot-summary: ConnectEngine controls: 1, enabled: False' ;; esac
    }
}

@test "an observer that finishes late, but inside the 900 s wait, passes" {
    load_late_observer
    for DONE_AT in 500 880; do
        echo 1000 > "$BATS_TEST_TMPDIR/now"
        run native_proof_observe_return installed-boot-summary
        [ "$status" -eq 0 ]
    done
}

@test "an observer that never finishes fails with the reason and the seconds waited" {
    load_late_observer
    DONE_AT=99999 run native_proof_observe_return installed-boot-summary
    [ "$status" -ne 0 ]
    [ "${#lines[@]}" -eq 1 ]
    [[ "$output" == "[FAIL]"*"timed out after 900s"*"ConnectEngine controls: 1, enabled: False"*"0 of 450 polls missed"*"engine status now:"* ]]
}

# The observer waits on ${WAITS_ON}; `status` ends with STATUS_RC.
load_status() {
    load_return_clock
    qga_powershell() {
        case "$1" in
            *return.state*) printf '%s: InstalledBootSource controls: 0' "${WAITS_ON:-installed-boot-summary}" ;;
            *'wootc.exe status'*)
                echo "status ${WOOTC_QGA_CALL_TIMEOUT:-60}" >> "$CALLS"
                printf '%s' "${STATUS_OUT:-}"
                printf '%s' "${STATUS_ERR:-}" >&2
                return "${STATUS_RC:-0}" ;;
        esac
    }
}

@test "a summary timeout adds what the engine says about the first boot" {
    load_status
    STATUS_OUT='{"state":"healthy","bootEvidence":{"verdict":"verified"}}' run native_proof_observe_return installed-boot-summary
    [ "$status" -ne 0 ]
    [ "${#lines[@]}" -eq 1 ]
    [[ "$output" == "[FAIL]"*"timed out"*"InstalledBootSource controls: 0"*"polls missed"*"engine status now: verified"* ]]
    [ "$(cat "$CALLS")" = "status 120" ]
    grep -q healthy "$NATIVE_PROOF_DIR/status-at-timeout.txt"

    STATUS_RC=1 STATUS_ERR=$'status: boot is unverified:\r\nwootc-test-123!' run native_proof_observe_return installed-boot-summary
    [ "$status" -ne 0 ]
    [ "${#lines[@]}" -eq 1 ]
    [[ "$output" == "[FAIL]"*"InstalledBootSource controls: 0"*"exit 1"*"boot is unverified"* ]]
    [[ "$output" != *wootc-test-123* ]]
    grep -q 'exit code: 1' "$NATIVE_PROOF_DIR/status-at-timeout.txt"
    grep -q 'boot is unverified' "$NATIVE_PROOF_DIR/status-at-timeout.txt"
    run grep -r wootc-test-123 "$NATIVE_PROOF_DIR"
    [ "$status" -ne 0 ]
}

@test "an engine status that is not a verified first boot is not called verified" {
    load_status
    STATUS_OUT='{"state":"absent"}' run native_proof_observe_return installed-boot-summary
    [ "$status" -ne 0 ]
    [[ "$output" == *"exit 0"*absent* ]]
    [[ "$output" != *"now: verified"* ]]
}

@test "an engine status that does not answer keeps the timeout message" {
    load_status
    local rc
    for rc in 42 124; do
        STATUS_RC=$rc run native_proof_observe_return installed-boot-summary
        [ "$status" -ne 0 ]
        [ "${#lines[@]}" -eq 1 ]
        [[ "$output" == "[FAIL]"*"timed out"*"InstalledBootSource controls: 0"*"status did not answer"* ]]
    done
    # Nor can a directory that takes no file change the failure.
    NATIVE_PROOF_DIR=/nonexistent/dir STATUS_RC=1 run native_proof_observe_return installed-boot-summary
    [ "$status" -ne 0 ]
    [[ "$output" == *"[FAIL]"*"InstalledBootSource controls: 0"* ]]
}

@test "a timeout on another journey does not ask the engine" {
    load_status
    WAITS_ON=windows-return run native_proof_observe_return installed-boot-summary windows-return
    [ "$status" -ne 0 ]
    [[ "$output" == "[FAIL]"*"windows-return"* ]]
    [ ! -s "$CALLS" ]
}

@test "a return timeout with a silent guest agent says so" {
    load_return_clock
    qga_powershell() { echo "${WOOTC_QGA_CALL_TIMEOUT:-60}" >> "$CALLS"; pass_time "${WOOTC_QGA_CALL_TIMEOUT:-60}"; return 124; }
    run native_proof_observe_return installed-boot-summary
    [ "$status" -ne 0 ]
    [[ "$output" == *"[FAIL]"*"guest agent"* ]]
    # One stalled call must not use up a large part of the wait.
    [ "$(head -1 "$CALLS")" -le 30 ]
}

@test "an observer that finished during the last missed poll still counts" {
    load_return_clock
    qga_powershell() {
        case "$1" in
            *return.state*) echo observed ;;
            *) pass_time 60; return 124 ;;
        esac
    }
    run native_proof_observe_return installed-boot-summary
    [ "$status" -eq 0 ]
    grep -q '^read .*installed-boot-summary.png$' "$CALLS"
}

@test "an observer error found by the last read is reported as that error" {
    load_return_clock
    qga_powershell() {
        case "$1" in
            *return.state*) echo 'Observed shell is outside the installed package'; return 1 ;;
            *) pass_time 60; return 124 ;;
        esac
    }
    run native_proof_observe_return installed-boot-summary
    [ "$status" -ne 0 ]
    [[ "$output" == *"[FAIL] Native return observer failed"*"outside the installed package"* ]]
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

# The logon task's own app writes the open record: an administrator's in the
# state directory, a standard account's in that account's profile (#294).
@test "the open record is read where the account that opened the app writes it" {
    load_continue
    MISS_AT=0
    PROFILE='D:\Users\some person'
    qga_read() {
        echo "read $1" >> "$CALLS"
        case "$1" in *opened.json) echo '{}' ;; esac
    }
    qga_powershell() {
        case "$1" in
            *ProfileList*) echo "profile $1" >> "$CALLS"; printf '%s\r\n' "$PROFILE" ;;
            *continue.done*) echo observed ;;
        esac
    }
    run native_continue_capture 1 C:
    [ "$status" -eq 0 ]
    grep -Fxq 'read C:\wootc\install\logon-open.json' "$CALLS"
    run grep '^profile' "$CALLS"
    [ "$status" -eq 1 ]

    : > "$CALLS"
    standard_user_answer_uac() { :; }
    standard_user_continue_verdict() { :; }
    STANDARD_USER=true STANDARD_USER_SID=S-1-5-21-1-2-3-1002
    run native_continue_capture 1 C:
    [ "$status" -eq 0 ]
    grep -q '^profile .*ProfileList\\S-1-5-21-1-2-3-1002"' "$CALLS"
    grep -Fxq 'read D:\Users\some person\AppData\Local\wootc\logon-open.json' "$CALLS"
    run grep -F 'install\logon-open.json' "$CALLS"
    [ "$status" -eq 1 ]

    # No account or no profile: no path, and never the administrator's.
    for STANDARD_USER_SID in '' 'S-1-5-32-545' 'S-1-5-21-1"; evil'; do
        run native_continue_record_path C:
        [ "$status" -ne 0 ]
        [ -z "$output" ]
    done
    STANDARD_USER_SID=S-1-5-21-1-2-3-1002 PROFILE=''
    run native_continue_record_path C:
    [ "$status" -ne 0 ]
    [ -z "$output" ]
}

@test "an app that did not open by itself is explained, and the failure stays the failure" {
    load_continue
    MISS_AT=1 MISS_RC=1
    eval "original_$(declare -f qga_powershell)"
    qga_powershell() {
        case "$1" in *LastTaskResult*) ;; *) original_qga_powershell "$1"; return ;; esac
        printf 'task wootc-logon-open: result=2147942405 ran=x\r\nlogon-status.json: absent\r\n'
        return "${DIAG_RC:-0}"
    }
    for DIAG_RC in 0 1 124; do
        : > "$CALLS"
        run native_continue_capture 1 C:
        [ "$status" -ne 0 ]
        [[ "$output" == *"[FAIL] Native Continue observer failed"*"result=2147942405"*"logon-status.json: absent"* ]]
        grep -q 'result=2147942405' "$ARTIFACT_DIR/native-continue-1/logon-diagnostic.txt"
    done
    # The app is open, but the logon task did not open it.
    MISS_AT=0 DIAG_RC=0
    native_continue_opened_by_logon() { return 1; }
    product_fail() { echo "[PRODUCT] $*"; }
    : > "$CALLS"
    run native_continue_capture 1 C:
    [ "$status" -ne 0 ]
    [[ "$output" == *"[PRODUCT]"*"result=2147942405"* ]]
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

# The verdict after MokManager. The probe answers unless ANSWER_FROM is high.
load_verdict() {
    ARTIFACT_DIR="$BATS_TEST_TMPDIR"
    # shellcheck source=/dev/null
    source "$E2E/lib/mok.sh"
    infra_fail() { printf '[INFRA] %s\n' "$*"; }
    product_fail() { printf '[PRODUCT] %s\n' "$*"; }
    product_pass() { printf '[PASS] %s\n' "$*"; }
    qga_powershell() {
        printf '%s\n' "$1" >> "$BATS_TEST_TMPDIR/asked"
        printf 'recovery-verdict.json=absent\r\narmed.json=present\r\narmed.json-bom=True\r\nLastTaskResult=1\r\n'
        return "${FACTS_RC:-0}"
    }
}

@test "an empty startup verdict on a Windows that answers is a product failure with the facts" {
    load_verdict
    run mok_judge_verdict "" E: 1
    [ "$status" -eq 0 ]
    [ "${#lines[@]}" -eq 1 ]
    [[ "$output" == "[PRODUCT]"*"recovery-verdict.json=absent"*"armed.json-bom=True"*"LastTaskResult=1"* ]]
    grep -q 'armed.json-bom=True' "$ARTIFACT_DIR/mok-continue-verdict-diagnosis-1.txt"
    grep -qF 'E:\wootc\install' "$BATS_TEST_TMPDIR/asked"
    # Read-only: nothing that changes the guest.
    run grep -Ei 'Set-|Remove-|Start-|Out-File|WriteAll|Register-' "$BATS_TEST_TMPDIR/asked"
    [ "$status" -ne 0 ]
}

@test "an empty startup verdict on a Windows that does not answer is an infrastructure failure" {
    load_verdict
    ANSWER_FROM=999 run mok_judge_verdict "" C: 2
    [ "$status" -eq 0 ]
    [[ "$output" == "[INFRA]"* ]]
    [ ! -e "$BATS_TEST_TMPDIR/asked" ]
    [ "$(grep -c '^probe$' "$CALLS")" -le 5 ]
    [ -s "$ARTIFACT_DIR/mok-continue-verdict-diagnosis-2.txt" ]
}

@test "a startup verdict that was read is judged without a diagnosis" {
    load_verdict
    run mok_judge_verdict '{"canContinue": true}' C: 1
    [[ "$output" == "[PASS] mok-continue-offered"* ]]
    run mok_judge_verdict '{"canContinue": false}' C: 1
    [[ "$output" == "[PRODUCT]"*'"canContinue": false'* ]]
    [ ! -s "$CALLS" ]
    [ ! -e "$ARTIFACT_DIR/mok-continue-verdict-diagnosis-1.txt" ]
}

@test "the verdict diagnosis cannot abort the run" {
    run bash -c '
set -Eeuo pipefail
trap "echo ABORTED" ERR
source "$1"
ARTIFACT_DIR=/nonexistent/dir
sleep() { :; }
infra_fail() { echo "[INFRA] $*"; }; product_fail() { echo "[PRODUCT] $*"; }
qga_windows_probe() { [ "$ANSWERS" = yes ]; }
qga_powershell() { return 124; }
for ANSWERS in yes no; do mok_judge_verdict "" C: 1; done
echo survived
' _ "$E2E/lib/mok.sh"
    [ "$status" -eq 0 ]
    [[ "$output" == *"[PRODUCT]"*"[INFRA]"*survived* ]]
    [[ "$output" != *ABORTED* ]]
}

# The runner's own lines for the return to Windows after Phase 2, under its
# shell options. $1: which identity wait succeeds (0: none); $2: reconnect rc.
windows_return() {
    sed -n '/^qga_wait_windows() {$/,/^}$/p' "$E2E/run-e2e.sh" > "$BATS_TEST_TMPDIR/wait.sh"
    sed -n '/^    # Assert WINDOWS answered, not merely/,/^    product_pass windows-return/p' \
        "$E2E/run-e2e.sh" > "$BATS_TEST_TMPDIR/return.sh"
    [ -s "$BATS_TEST_TMPDIR/wait.sh" ]
    [ -s "$BATS_TEST_TMPDIR/return.sh" ]
    echo 1000 > "$BATS_TEST_TMPDIR/now"
    run bash -c '
set -Eeuo pipefail
CALLS=$1 E2E=$2 TMP=$3 GOOD=$4 RECONNECT_RC=$5
source "$E2E/lib/qga-transport.sh"
source "$E2E/lib/phase2-agent.sh"
source "$TMP/wait.sh"
date() { cat "$TMP/now"; }
sleep() { echo $(( $(date) + $1 )) > "$TMP/now"; }
step() { echo wait >> "$CALLS"; }
info() { :; }; warn() { echo "[WARN] $*"; }; pass() { echo "[PASS] $*"; }
wootc_phase_boundary() { :; }
infra_fail() { echo "[FAIL] $*"; }
product_pass() { echo "[PRODUCT-PASS] $1"; }
qga_windows_probe() { [ "$(grep -c "^wait$" "$CALLS")" -eq "$GOOD" ]; }
qga_wait_screen() { echo screen >> "$CALLS"; }
qga_reconnect_cycle() { echo reconnect >> "$CALLS"; return "$RECONNECT_RC"; }
capture_vm_diagnostics() { echo diagnostics >> "$CALLS"; }
source "$TMP/return.sh"
' _ "$CALLS" "$E2E" "$BATS_TEST_TMPDIR" "$1" "$2"
}

@test "Windows that returns after Phase 2 needs no recovery" {
    windows_return 1 0
    [ "$status" -eq 0 ]
    [[ "$output" == *"[PRODUCT-PASS] windows-return"* ]]
    [ "$(cat "$CALLS")" = wait ]
}

@test "a lost channel on the return to Windows gets a screen, one reconnect and one more wait" {
    windows_return 2 0
    [ "$status" -eq 0 ]
    [[ "$output" == *"[PRODUCT-PASS] windows-return"* ]]
    # A recorded failure would fail a run that recovered.
    [[ "$output" != *"[FAIL]"* ]]
    [ "$(tr '\n' ' ' < "$CALLS")" = "wait screen reconnect wait " ]
    # At most 600 s and then 300 s.
    [ "$(cat "$BATS_TEST_TMPDIR/now")" -le 1900 ]
}

@test "a return to Windows that never comes is a named failure with diagnostics, and no pass" {
    local rc
    for rc in 0 1; do
        : > "$CALLS"
        windows_return 0 "$rc"
        [ "$status" -eq 1 ]
        [ "$(grep -c '^\[FAIL\]' <<<"$output")" -eq 1 ]
        [[ "$output" == *"[FAIL]"*"return to Windows after Phase 2"* ]]
        [[ "$output" != *PRODUCT-PASS* ]]
        [ "$(grep -cx screen "$CALLS")" -eq 1 ]
        [ "$(grep -cx reconnect "$CALLS")" -eq 1 ]
        [ "$(grep -cx diagnostics "$CALLS")" -eq 1 ]
        [ "$(grep -cx wait "$CALLS")" -eq "$((2 - rc))" ]
        [ "$(cat "$BATS_TEST_TMPDIR/now")" -le 1900 ]
    done
}

load_report() {
    # shellcheck source=/dev/null
    source "$E2E/lib/result-runner.sh"
    RED="" NC="" RUN_ID=run-1 WOOTC_RESULT_LEDGER=/dev/null
    wootc_result_record() { :; }
    WOOTC_FAILURE_LEDGER="$BATS_TEST_TMPDIR/ledger"
    : > "$WOOTC_FAILURE_LEDGER"
}

@test "the failure report gives the number of failures and the last one" {
    load_report
    fail "first cause" 2>/dev/null
    fail "$(printf 'second\ncause')" 2>/dev/null
    fail "last 100% $(printf 'x%.0s' {1..900})" 2>/dev/null
    run wootc_report_failure 1
    [ "$status" -eq 0 ]
    [ "${#lines[@]}" -eq 3 ]
    [[ "${lines[0]}" == "::error::"*"first failure: first cause"*3* ]]
    [[ "${lines[1]}" == "::error::"*"2 of 3"*"second cause" ]]
    [[ "$output" == *"::error::"*"last 100%25 xxx"* ]]
    [ "${#output}" -lt 700 ]
}

@test "the failure report names at most five failures between the first and the last" {
    local n
    load_report
    for n in 1 2 3 4 5 6 7 8 9; do fail "cause-$n 50%" 2>/dev/null; done
    run wootc_report_failure 1
    [ "$status" -eq 0 ]
    [ "${#lines[@]}" -eq 7 ]
    [[ "${lines[1]}" == "::error::"*"2 of 9"*"cause-2 50%25" ]]
    [[ "${lines[5]}" == "::error::"*"6 of 9"*"cause-6 50%25" ]]
    [[ "${lines[6]}" == "::error::"*"9 of 9"*"cause-9 50%25" ]]
}

@test "the failure report names a repeated or single failure once" {
    load_report
    fail "only cause" 2>/dev/null
    run wootc_report_failure 1
    [ "${#lines[@]}" -eq 1 ]
    fail "only cause" 2>/dev/null
    run wootc_report_failure 1
    [ "${#lines[@]}" -eq 1 ]
    [[ "$output" == *"first failure: only cause"*2* ]]
    : > "$WOOTC_FAILURE_LEDGER"
    run wootc_report_failure 1
    [ "$status" -eq 0 ]
    [ "${#lines[@]}" -eq 1 ]
}
