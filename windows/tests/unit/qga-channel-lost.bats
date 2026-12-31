#!/usr/bin/env bats
# The QGA-channel-loss failure class (#220).
#
# The exemplar is el10-gnome-win11pro in run 32556250889: the drive-state file
# stopped changing, the harness waited out its full 30-minute deadline, and
# then reported "install stalled at Finding your files" — with the dead-ping
# caveat printed underneath the verdict it invalidated. A deaf virtio-serial
# channel and a stalled installer produce the SAME observable and opposite
# causes, so the channel has to be asked before anything is written down, and
# what gets written must name the class rather than the product.
#
# The recovery itself (drain, reopen, bounded give-up) is exercised against a
# real killed socket in tests/unit/test_qga_reconnect.py. Here the two harness
# helpers are sourced and RUN against a stubbed container, and the wiring that
# reaches them is pinned statically.

E2E=tests/e2e/run-e2e.sh
QGA=tests/e2e/qga.py
TRANSPORT=tests/e2e/lib/qga-transport.sh

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    ABS_E2E="$REPO_ROOT/$E2E"
    # Source just the helpers — running the script would start a VM.
    source "$REPO_ROOT/tests/e2e/lib/results.sh"
    source "$REPO_ROOT/tests/e2e/lib/result-runner.sh"
    eval "$(sed -n '/^note_flake()/,/^}/p' "$ABS_E2E")"
    source "$REPO_ROOT/$TRANSPORT"

    STORAGE_DIR="$BATS_TEST_TMPDIR/storage"; mkdir -p "$STORAGE_DIR"
    WOOTC_FAILURE_LEDGER="$BATS_TEST_TMPDIR/ledger"; : > "$WOOTC_FAILURE_LEDGER"
    WOOTC_RESULT_LEDGER="$BATS_TEST_TMPDIR/results.jsonl"
    RUN_ID=qga-test
    wootc_result_init "$WOOTC_RESULT_LEDGER" "$RUN_ID" full-cycle
    CONTAINER_NAME="stub-ctr"
    STUB_LOG="$BATS_TEST_TMPDIR/stub.log"; : > "$STUB_LOG"
    export STORAGE_DIR WOOTC_FAILURE_LEDGER WOOTC_RESULT_LEDGER RUN_ID STUB_LOG
    # A stand-in for podman/docker: records what it was asked to run and takes
    # the reconnect exit code from the environment.
    DOCKER="$BATS_TEST_TMPDIR/docker"
    cat > "$DOCKER" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$STUB_LOG"
case "$*" in
    *pkill*)              exit "${STUB_PKILL_RC:-1}" ;;
    *"qga.py reconnect"*) printf '%s' "${STUB_RECONNECT_OUT-}"
                          exit "${STUB_RECONNECT_RC:-0}" ;;
esac
exit 0
STUB
    chmod +x "$DOCKER"
    wootc_qga_configure "$DOCKER" "$CONTAINER_NAME" /tmp/qga.py
    export DOCKER CONTAINER_NAME
}

@test "the reconnect cycle reports a channel that came back" {
    STUB_RECONNECT_RC=0 STUB_RECONNECT_OUT="attempt 1/3: channel answered guest-ping"
    export STUB_RECONNECT_RC STUB_RECONNECT_OUT
    run qga_reconnect_cycle
    [ "$status" -eq 0 ]
    [[ "$output" == *"RECOVERED"* ]]
    [[ "$output" == *"reconnect: attempt 1/3"* ]]
    # Stale clients are reaped BEFORE the reopen, not after: while one holds
    # the single-client socket the reopen cannot succeed.
    run cat "$STUB_LOG"
    [[ "${lines[0]}" == *pkill* ]]
    [[ "${lines[1]}" == *"qga.py reconnect"* ]]
    [[ "${lines[1]}" == *"--attempts 3"* ]]
    [[ "${lines[1]}" == *"--settle 3"* ]]
}

@test "the reconnect cycle claims nothing when the channel stays deaf" {
    STUB_RECONNECT_RC=42
    STUB_RECONNECT_OUT="attempt 3/3: timed out"
    export STUB_RECONNECT_RC STUB_RECONNECT_OUT
    run qga_reconnect_cycle
    [ "$status" -eq 1 ]
    [[ "$output" != *"RECOVERED"* ]]
}

@test "the recovery path cannot itself kill the run under set -e" {
    # run-e2e.sh runs under `set -Eeuo pipefail`, so every non-zero step inside
    # the recovery has to be absorbed deliberately. Both of the ordinary ones
    # are: pkill exits 1 when there is nothing stale to reap (the common case),
    # and a reconnect that fails is the whole reason this function exists. An
    # unabsorbed either would abort the run from inside its own rescue, and
    # bats `run` cannot see it — set -e is suspended in a tested call — so this
    # invokes the function as a bare statement.
    local probe="$BATS_TEST_TMPDIR/probe.sh"
    {
        echo 'set -Eeuo pipefail'
        sed -n "/^RED='/,/^NC='/p" "$ABS_E2E"
        printf 'source %q\n' "$REPO_ROOT/tests/e2e/lib/results.sh"
        printf 'source %q\n' "$REPO_ROOT/tests/e2e/lib/result-runner.sh"
        printf 'source %q\n' "$REPO_ROOT/$TRANSPORT"
        echo 'wootc_qga_configure "$DOCKER" "$CONTAINER_NAME" /tmp/qga.py'
        # Bare, NOT `|| true`: set -e is suspended inside a tested call, which
        # is exactly the leniency this test exists to deny itself.
        echo 'qga_reconnect_cycle'
        echo 'echo "SURVIVED"'
    } > "$probe"
    # Nothing stale to reap, channel comes back: runs to completion.
    STUB_PKILL_RC=1 STUB_RECONNECT_RC=0 STUB_RECONNECT_OUT="attempt 1/3: ok" run bash "$probe"
    [ "$status" -eq 0 ]
    [[ "$output" == *"SURVIVED"* ]]
    # Channel stays deaf: the only non-zero the caller may see is the
    # function's own verdict, reached AFTER the reconnect actually ran. An
    # unabsorbed pkill or capture aborts before that line is ever printed.
    STUB_PKILL_RC=1 STUB_RECONNECT_RC=42 STUB_RECONNECT_OUT="attempt 3/3: timed out" run bash "$probe"
    [ "$status" -eq 1 ]
    [[ "$output" == *"reconnect: attempt 3/3: timed out"* ]]
    [[ "$output" != *"RECOVERED"* ]]
}

@test "the verdict lands in BOTH the ledger and the machine-readable file" {
    run qga_channel_lost "the GUI-driven install"
    [ "$status" -eq 0 ]
    # The retry gate reads this file; nothing else re-dispatches a run.
    [ "$(cat "$STORAGE_DIR/flake-verdict.txt")" = "qga-channel-lost" ]
    # And the ledger NAMES the class, so the decision needs no log-reading.
    grep -q 'CLASSIFICATION: qga-channel-lost' "$WOOTC_FAILURE_LEDGER"
    grep -q 'NO verdict on the product' "$WOOTC_FAILURE_LEDGER"
    # The product-failure wording must not ride along with it.
    ! grep -qi 'did not reach the done screen' "$WOOTC_FAILURE_LEDGER"
}

@test "channel loss is classified, not waited out" {
    # The drive loop's dead-ping branch must reach a verdict. Before #220 it
    # only warn()ed and fell back into the poll, buying ~28 more minutes that
    # cannot make a deaf channel talk.
    run bash -c "grep -A20 'drive state unreadable AND QGA does not answer ping' $E2E"
    [ "$status" -eq 0 ]
    [[ "$output" == *"qga_reconnect_cycle"* ]]
    [[ "$output" == *"qga_channel_lost"* ]]
    [[ "$output" == *"exit 1"* ]]
}

@test "the reconnect cycle runs ONCE, and only before the verdict" {
    # One cycle per run, not one per stall: a second deaf spell is answered
    # with a classification, not another round of dialling.
    grep -q 'local reconnect_tried=false' "$E2E"
    # The in-loop call is fired behind the latch, and the latch is set BEFORE
    # the attempt, so a cycle that dies mid-way cannot be retried either.
    run bash -c "grep -B2 'if qga_reconnect_cycle; then' $E2E"
    [ "$status" -eq 0 ]
    [[ "$output" == *'if [ "$reconnect_tried" = false ]; then'* ]]
    [[ "$output" == *"reconnect_tried=true"* ]]
}

@test "the reconnect cycle reaps stale clients before reopening" {
    # The QGA socket takes ONE client at a time, so a client killed by the
    # `timeout` wrapper can still own it with its reply queued behind — the
    # poisoning caveat from agent-lessons §20. Reaping is part of the reopen.
    run bash -c "source $TRANSPORT; declare -f qga_reconnect_cycle"
    [ "$status" -eq 0 ]
    [[ "$output" == *"pkill"* ]]
    [[ "$output" == *WOOTC_QGA_CLIENT*reconnect* ]]
    # Bounded: an attempt budget and a settle delay, both overridable.
    [[ "$output" == *'--attempts'* ]]
    [[ "$output" == *'--settle'* ]]
    grep -q 'WOOTC_QGA_RECONNECT_ATTEMPTS' "$TRANSPORT"
    grep -q 'WOOTC_QGA_RECONNECT_SETTLE_S' "$TRANSPORT"
}

@test "the verdict names the class and claims nothing about the product" {
    run bash -c "source $TRANSPORT; declare -f qga_channel_lost"
    [ "$status" -eq 0 ]
    # The ledger line NAMES the class, so re-dispatch needs no human to read
    # the log — fail() is what appends to WOOTC_FAILURE_LEDGER.
    [[ "$output" == *"CLASSIFICATION: qga-channel-lost"* ]]
    [[ "$output" == *'note_flake "qga-channel-lost"'* ]]
    # ...and it explicitly withholds a product verdict it cannot support.
    [[ "$output" == *"NO verdict on the product"* ]]
}

@test "the GUI timeout never treats live ping as a product verdict" {
    # Execute the actual terminal consumer, with channel replies controlled.
    # No VM is started and no guest write or recovery is attempted.
    run python3 - "$E2E" <<'PYTIMEOUT'
from pathlib import Path
import subprocess, sys
source = Path(sys.argv[1]).read_text()
start = source.index('    [ "${screen:-}" = "done" ] &&')
body = source[start:source.index('    # The arm must be observable', start)]
prefix = """
. tests/e2e/lib/result-runner.sh
gui_native_drive_timeout_guest() { echo GUEST; }
vm_screendump() { echo "SHOT $1"; }
STANDARD_USER=false GUI_FRONTEND=native
qga_probe() { return "$PING_RC"; }
qga_reconnect_cycle() { return "$RECONNECT_RC"; }
qga_channel_lost() { echo 'INFRA channel-lost'; }
infra_fail() { echo "INFRA $*"; }
fail() { echo "PRODUCT $*"; }
info() { echo "INFO $*"; }
capture_vm_diagnostics() { echo DIAGNOSTICS; }
drive_state= screen= driven=false last_screen= last_good= last_hint= total_empty=0 drive_raw_len=0 drive_reject=
"""
def execute(ping, reconnect, code=body):
    return subprocess.run(['bash', '-c', prefix+code], env={'PATH':'/usr/bin:/bin', 'PING_RC':str(ping), 'RECONNECT_RC':str(reconnect)}, capture_output=True, text=True)
for ping, reconnect in [(0,0), (1,0), (1,1)]:
    result=execute(ping,reconnect)
    assert result.returncode==1, result.stderr
    assert 'INFRA' in result.stdout and 'PRODUCT' not in result.stdout, result.stdout
    assert 'DIAGNOSTICS' in result.stdout
    assert ('channel-lost' in result.stdout)==(ping==1 and reconnect==1)
# A product classification restored at the actual callsite goes red.
mutant=body.replace('infra_fail "GUI-driven completion', 'fail "GUI-driven completion', 1)
assert mutant!=body
assert 'PRODUCT' in execute(0,0,mutant).stdout
print('actual timeout consumer refuses a product verdict from ping alone')
PYTIMEOUT
    [ "$status" -eq 0 ]
}

# Run 51002955863 ended at the 30-minute limit and its one annotation did not
# say on which screen. Runs the actual terminal block under the runner's own
# shell options. Variables come from the caller; the guest call answers
# $GUEST_OUT and exits $GUEST_EXIT.
timeout_block() {
    export BLOCK="$BATS_TEST_TMPDIR/block.sh" CALLS="$BATS_TEST_TMPDIR/calls"
    : > "$CALLS"
    python3 - "$ABS_E2E" > "$BLOCK" <<'PYBLOCK'
from pathlib import Path
import sys
source = Path(sys.argv[1]).read_text()
start = source.index('    [ "${screen:-}" = "done" ] &&')
print(source[start:source.index('    # The arm must be observable', start)])
PYBLOCK
    run env REPO_ROOT="$REPO_ROOT" "$@" bash -c '
set -Eeuo pipefail
trap '\''echo "ABORTED: $BASH_COMMAND"'\'' ERR
source "$REPO_ROOT/tests/e2e/lib/result-runner.sh"
source "$REPO_ROOT/tests/e2e/lib/gui-native.sh"
if [ "${STANDARD_USER:=false}" = true ]; then source "$REPO_ROOT/tests/e2e/lib/standard-user.sh"; fi
STANDARD_USER_PROMPTS="${PROMPTS:-0}"
: "${GUI_FRONTEND:=native}"
qga_probe() { return 0; }
infra_fail() { echo "INFRA $*"; }
fail() { echo "PRODUCT $*"; }
info() { echo "INFO $*"; }
vm_screendump() { echo "SHOT $1" >> "$CALLS"; }
capture_vm_diagnostics() { echo CAPTURE >> "$CALLS"; }
qga_powershell() {
    printf "GUEST timeout=%s\n%s\n" "${WOOTC_QGA_CALL_TIMEOUT:-none}" "$1" >> "$CALLS"
    printf "%b" "${GUEST_OUT:-}"; return "${GUEST_EXIT:-0}"
}
arm() {
    local screen="" drive_state="" driven="${DRIVEN:-false}" total_empty="${EMPTY:-0}"
    local last_screen="${LAST_SCREEN:-}" last_good="${LAST_GOOD:-}" last_hint="${LAST_HINT:-}"
    [ -z "${REJECT:-}" ] || { drive_raw_len=77; drive_reject="$REJECT"; }
    source "$BLOCK"
}
drive_raw_len=0
arm
echo CONTINUED
'
}

@test "the GUI timeout says where it stopped in one escaped warning line without a password" {
    good='{"screen":"progress","installBtnDisabled":null,"progressStep":"50% done\r\nwriting","hint":"typed wootc-test-123! here","error":null}'
    timeout_block STANDARD_USER=true PROMPTS=2 DRIVEN=true LAST_SCREEN=progress EMPTY=4 \
        LAST_GOOD="$good" LAST_HINT="$(printf 'x%.0s' {1..900})" REJECT='stale report' \
        GUEST_OUT='guest wootc-test-123!\r\nWootc.Shell pid=7\r\n'
    [ "$status" -eq 1 ]
    [[ "$output" != *ABORTED* && "$output" != *CONTINUED* && "$output" != *PRODUCT* ]]
    [[ "$output" == *'INFRA GUI-driven completion was not observed within 30m'* ]]
    [[ "$output" != *'wootc-test-123!'* ]]
    line=$(grep '^::warning::GUI drive timeout:' <<< "$output")
    [ "$(wc -l <<< "$line")" -eq 1 ]
    [[ "$line" == *'screen=progress;'*'clicked=true;'*'progressStep=50%25 done%0D%0Awriting;'* ]]
    [[ "$line" == *'hint=typed (removed) here;'*'installBtnDisabled=null;'*'error=null;'* ]]
    [[ "$line" == *'unreadable reads=4;'*'rejected=77 bytes, stale report;'* ]]
    [[ "$line" == *'UAC prompts=2;'*'shell-medium=false;'*'engine-elevated=false'* ]]
    # Every free-text field is capped.
    [ "$(tr -cd x <<< "$line" | wc -c)" -le 310 ]
    # The guest's answer is the only other annotation.
    [ "$(grep -c '^::warning::' <<< "$output")" -eq 2 ]
    grep -qx '::warning::GUI drive timeout, guest: guest (removed); Wootc.Shell pid=7' <<< "$output"
    [ "$(grep -E '^(SHOT|CAPTURE)' "$CALLS" | tr '\n' ' ')" = 'SHOT standard-user-drive-timeout CAPTURE ' ]
}

@test "the GUI timeout explains a run that never read a report" {
    timeout_block GUEST_OUT='consent not running\n'
    [ "$status" -eq 1 ]
    [[ "$output" != *ABORTED* ]]
    line=$(grep '^::warning::GUI drive timeout:' <<< "$output")
    [[ "$line" == *'screen=<none>;'*'clicked=false;'*'progressStep=<no report>;'*'hint=<no report>;'* ]]
    # Not a standard-account run: no prompt count and no extra picture.
    [[ "$line" != *'UAC prompts'* && "$line" != *rejected=* ]]
    [ "$(grep -cE '^SHOT' "$CALLS")" -eq 0 ]
}

@test "a failed guest diagnostic leaves the GUI timeout as it was" {
    timeout_block STANDARD_USER=true GUEST_EXIT=42
    [ "$status" -eq 1 ]
    [[ "$output" != *ABORTED* ]]
    [[ "$output" == *'INFRA GUI-driven completion was not observed within 30m'* ]]
    [[ "$output" == *'::warning::'*'guest call failed'* ]]
    [ "$(tail -1 "$CALLS")" = CAPTURE ]
}

@test "the guest diagnostic is one bounded read-only call, for the native shell only" {
    timeout_block
    [ "$(grep -c '^GUEST timeout=30$' "$CALLS")" -eq 1 ]
    grep -q 'LastBootUpTime' "$CALLS"
    [ "$(grep -Ec '(Set|New|Remove|Stop|Restart|Start|Clear)-[A-Z]' "$CALLS")" -eq 0 ]
    # An engine's command line decides its role and is never printed.
    [ "$(grep 'Write-Output' "$CALLS" | grep -c CommandLine)" -eq 0 ]
    timeout_block GUI_FRONTEND=other
    [ "$status" -eq 1 ]
    [ "$(grep -c '^GUEST' "$CALLS")" -eq 0 ]
}

# Runs the actual drive loop and its terminal block. $STATE is the drive
# report, $RECORD the engine exit record ("-" is absent, "!" a channel that
# does not answer). The deadline passes after $PASSES passes.
drive_loop() {
    export LOOP="$BATS_TEST_TMPDIR/loop.sh" CALLS="$BATS_TEST_TMPDIR/calls"
    : > "$CALLS"
    python3 - "$ABS_E2E" > "$LOOP" <<'PYBLOCK'
from pathlib import Path
import sys
source = Path(sys.argv[1]).read_text()
# The baseline is taken before the install directive is written.
base = source.index('    gui_guest_boot_baseline')
assert base < source.index("WriteAllText('C:")
print(source[base:source.index('\n', base)])
start = source.index('    local drive_deadline drive_state=""')
print(source[start:source.index('    # The arm must be observable', start)])
PYBLOCK
    run env REPO_ROOT="$REPO_ROOT" "$@" bash -c '
set -Eeuo pipefail
trap '\''echo "ABORTED: $BASH_COMMAND"'\'' ERR
source "$REPO_ROOT/tests/e2e/lib/result-runner.sh"
source "$REPO_ROOT/tests/e2e/lib/qga-transport.sh"
source "$REPO_ROOT/tests/e2e/lib/gui-native.sh"
wootc_qga_boot_configure "$REPO_ROOT/tests/e2e/windows-boot-receipt.py"
if [ "${STANDARD_USER:=true}" = true ]; then source "$REPO_ROOT/tests/e2e/lib/standard-user.sh"; fi
SCRIPT_DIR="$REPO_ROOT/tests/e2e" RUN_ID=run-1 IMAGE_REF=img
drive_directive_id=0123456789abcdef0123456789abcdef
GUI_FRONTEND=native NATIVE_UNELEVATED=0 FIRMWARE_DB="${FIRMWARE_DB:-}" GUI_PROCESS=Wootc.Shell NATIVE_INSTALLER=inno single_out=""
GUI_NATIVE_SHELL_UNELEVATED_PROVEN=true GUI_NATIVE_ENGINE_ELEVATED_PROVEN=true
STANDARD_USER_PROMPTS=1 STANDARD_USER_SID=S
passes=0
deadline_in() { echo "DEADLINE $1" >> "$CALLS"; }
past_deadline() { [ "$passes" -lt "${PASSES:-2}" ] || return 0; passes=$((passes + 1)); echo PASS >> "$CALLS"; return 1; }
# Time passes on the host as the loop sleeps.
sleep() { SECONDS=$((SECONDS + ${1:-0})); }
qga_probe() { return 0; }
qga_read() {
    case "$1" in
        *e2e-drive-state.json)
            [ -n "${STATE:-}" ] || return 1
            # LIVE: the engine still writes a new report on every pass.
            [ -z "${LIVE:-}" ] || { printf "%s" "${STATE/checking/checking $passes}"; return 0; }
            printf "%s" "$STATE" ;;
        *e2e-engine-exit.json)
            echo RECORD >> "$CALLS"
            case "${RECORD:--}" in -) return 1 ;; "!") return 42 ;; esac
            printf "%s" "$RECORD" ;;
        *) return 1 ;;
    esac
}
qga_powershell() {
    local id
    case "$1" in
        *LastBootUpTime*)
            echo BOOT >> "$CALLS"
            id="${BOOT-134000000000000000}"
            [ "$passes" -eq 0 ] || id="${BOOT_NOW-$id}"
            [ -n "$id" ] || return 42
            printf "{\"schemaVersion\":1,\"os\":\"Windows_NT\",\"bootId\":\"%s\"}" "$id" ;;
        *Stopwatch*) [ -n "${UPTIME-0}" ] || return 42; printf "%s\r\n" "${UPTIME-0}" ;;
        *) return 1 ;;
    esac
}
standard_user_answer_uac() { :; }
infra_fail() { echo "INFRA $*"; }
fail() { echo "PRODUCT $*"; }
product_pass() { echo "PROVEN $1"; }
product_fail() { echo "PRODUCT $*"; }
secure_boot_refusal_verdict() { echo "REFUSAL $1"; exit 0; }
freeze_frame() { :; }; gui_mok_guide_check() { :; }; gui_native_drive_timeout_guest() { :; }
info() { echo "INFO $*"; }; warn() { echo "WARN $*"; }; pass() { echo "OK $*"; }
vm_screendump() { echo "SHOT $1" >> "$CALLS"; }
capture_vm_diagnostics() { echo CAPTURE >> "$CALLS"; }
arm() { source "$LOOP"; }
arm
echo CONTINUED
'
}

drive_report() {
    printf '{"schemaVersion":1,"runId":"run-1","directiveId":"0123456789abcdef0123456789abcdef","action":"install","screen":"%s","installDriven":%s,"installBtnDisabled":null,"hint":"checking","progressStep":"","error":null,"selectedRef":"img","imageMismatch":false}' "$1" "$2"
}

exit_record() {
    printf '{"schemaVersion":1,"session":"0123456789abcdef0123456789abcdef","stage":"%s","error":"%s","at":"2026-12-22T17:46:40Z"}' "$1" "$2"
}

# Run 51102368044 waited 30 minutes on a report from the start of the plan
# check: the engine that refused had taken the drive channel with it.
# A new report is read first, so a report that stays the same costs one pass.
@test "a recorded engine refusal ends the drive loop at once with its text" {
    # An administrator's engine is shared too (#627).
    for run in "true $(drive_report launchpad false)" "true " "false $(drive_report launchpad false)" "false "; do
        drive_loop STANDARD_USER="${run%% *}" STATE="${run#* }" RECORD="$(exit_record plan-refused 'no room 5%\n::error::x wootc-test-123!')" PASSES=9
        [ "$status" -eq 1 ]
        [[ "$output" != *ABORTED* && "$output" != *CONTINUED* && "$output" != *INFRA* ]]
        [[ "$output" != *'wootc-test-123!'* ]]
        passes=2; [ -n "${run#* }" ] || passes=1
        [ "$(grep -c '^PASS$' "$CALLS")" -eq "$passes" ]
        [ "$(grep -c '^RECORD$' "$CALLS")" -eq 1 ]
        [[ "$(grep '^PRODUCT' <<< "$output")" == *plan-refused*'no room 5%'*'(removed)'* ]]
        [ "$(grep -c '^::' <<< "$output")" -eq 1 ]
        [[ "$(grep '^::warning::' <<< "$output")" == *plan-refused*'no room 5%25'*'(removed)'* ]]
        [ "$(grep -cE '^SHOT native-engine-exit$' "$CALLS")" -eq 1 ]
        [ "$(tail -1 "$CALLS")" = CAPTURE ]
    done
}

@test "a recorded connection failure ends the drive loop with its stage" {
    drive_loop STATE="$(drive_report launchpad false)" RECORD="$(exit_record handshake 'pipe broke')" PASSES=9
    [ "$status" -eq 1 ]
    [ "$(grep -c '^PASS$' "$CALLS")" -eq 2 ]
    [[ "$(grep '^PRODUCT' <<< "$output")" == *handshake*'pipe broke'* ]]
}

@test "an absent, unreadable or malformed exit record keeps the deadline and says so" {
    good=$(exit_record plan-refused x)
    for case in "-|absent" "!|unreadable" "not json|unreadable" "[]|unreadable" \
        "${good/plan-refused/invented}|unreadable" "${good/:1,/:2,}|unreadable" "${good/\"x\"/7}|unreadable"; do
        drive_loop STATE="$(drive_report launchpad false)" RECORD="${case%|*}" PASSES=3
        [ "$status" -eq 1 ]
        [[ "$output" != *ABORTED* && "$output" != *CONTINUED* && "$output" != *PRODUCT* && "$output" != *PROVEN* ]]
        [ "$(grep -c '^PASS$' "$CALLS")" -eq 3 ]
        grep -qx 'DEADLINE 1800' "$CALLS"
        [[ "$(grep '^::warning::GUI drive timeout:' <<< "$output")" == *"engine exit record ${case#*|}"* ]]
    done
}

@test "a record without a failure keeps the loop running and the timeout names its stage" {
    drive_loop STATE="$(drive_report launchpad false)" RECORD="$(exit_record ready '')" PASSES=3
    [ "$status" -eq 1 ]
    [ "$(grep -c '^PASS$' "$CALLS")" -eq 3 ]
    [[ "$output" != *PRODUCT* ]]
    [[ "$(grep '^::warning::GUI drive timeout:' <<< "$output")" == *'engine exit record'*ready* ]]
}

# A new report came over the drive channel, so the engine that would write the
# record still runs. Reading the record then is one guest call per pass for nothing.
@test "a report that still changes costs no read of the exit record" {
    for user in true false; do
        drive_loop STANDARD_USER="$user" LIVE=1 STATE="$(drive_report launchpad false)" RECORD="$(exit_record ready '')" PASSES=4
        [ "$status" -eq 1 ]
        [ "$(grep -c '^PASS$' "$CALLS")" -eq 4 ]
        [ "$(grep -c '^RECORD$' "$CALLS")" -eq 0 ]
        [[ "$(grep '^::warning::GUI drive timeout:' <<< "$output")" == *'engine exit record not read'* ]]
    done
}

@test "the done screen wins over an exit record" {
    drive_loop STATE="$(drive_report done true)" RECORD="$(exit_record confirmed 'closed at restart')"
    [ "$status" -eq 0 ]
    [[ "$output" == *CONTINUED* && "$output" != *PRODUCT* ]]
    [ "$(grep -c '^RECORD$' "$CALLS")" -eq 0 ]
}

# The Secure Boot refusal cell passes on the refusal itself, and the shared
# engine takes the drive channel with it: the record carries the sentence.
@test "a recorded plan refusal is the Secure Boot refusal cell's verdict, a failure is not" {
    long="$(printf 'x%.0s' {1..450}) end"
    drive_loop STANDARD_USER=false FIRMWARE_DB=none STATE="$(drive_report launchpad false)" \
        RECORD="$(exit_record plan-refused "$long")" PASSES=9
    [ "$status" -eq 0 ]
    grep -qx "REFUSAL $long" <<< "$output"
    [[ "$output" != *PRODUCT* && "$output" != *ABORTED* ]]
    drive_loop STANDARD_USER=false FIRMWARE_DB=none STATE="$(drive_report launchpad false)" \
        RECORD="$(exit_record handshake 'pipe broke')" PASSES=9
    [ "$status" -eq 1 ]
    [[ "$output" == *PRODUCT*handshake* && "$output" != *REFUSAL* ]]
}

@test "the timeout calls a report rejected only when the last read was rejected" {
    drive_loop STATE="$(drive_report launchpad false)"
    [ "$status" -eq 1 ]
    [[ "$output" != *'rejected'* ]]
    drive_loop STATE='{"schemaVersion":1}'
    [ "$status" -eq 1 ]
    [[ "$(grep '^::warning::GUI drive timeout:' <<< "$output")" == *'rejected=19 bytes'* ]]
}

# Run 52997036289 waited 30 minutes on a report from before the app and engine
# were gone. A restart of the guest ends the loop instead.
@test "a guest restart before the done screen ends the drive loop and names it" {
    report=$(drive_report progress true)
    report=${report/'"progressStep":""'/'"progressStep":"Downloading 5%"'}
    for state in "$report" ""; do
        drive_loop STATE="$state" BOOT_NOW=134000006000000000 PASSES=30
        [ "$status" -eq 1 ]
        [[ "$output" != *ABORTED* && "$output" != *CONTINUED* && "$output" != *PRODUCT* ]]
        [ "$(grep -c '^PASS$' "$CALLS")" -le 4 ]
        line=$(grep '^::warning::' <<< "$output")
        [ "$(wc -l <<< "$line")" -eq 1 ]
        [[ "$line" == *restart*'2025-08-18T14:13:20Z'*'2025-08-18T14:23:20Z'* ]]
        [[ "$(grep '^INFRA' <<< "$output")" == *restart*'2025-08-18T14:13:20Z'*'2025-08-18T14:23:20Z'* ]]
        [ -z "$state" ] || [[ "$line" == *'Downloading 5%25'* ]]
        [ "$(tail -1 "$CALLS")" = CAPTURE ]
        [ ! -e "$BATS_TEST_TMPDIR/storage/flake-verdict.txt" ]
    done
}

# No baseline, no answer, the same boot, or a boot time that only moved with
# the guest clock (uptime longer than the wait): the deadline stands.
@test "an unproven restart keeps the drive loop running to its deadline" {
    moved=134000006000000000
    for case in "BOOT=134000000000000000" "BOOT=" "BOOT_NOW=" "BOOT_NOW=$moved UPTIME=" \
        "BOOT_NOW=$moved UPTIME=86400" "BOOT_NOW=not-a-time"; do
        # shellcheck disable=SC2086
        drive_loop STATE="$(drive_report progress true)" PASSES=7 $case
        [ "$status" -eq 1 ]
        [[ "$output" != *ABORTED* && "$output" != *'nexpected guest restart'* ]]
        [ "$(grep -c '^PASS$' "$CALLS")" -eq 7 ]
        grep -q '^::warning::GUI drive timeout:' <<< "$output"
    done
}

@test "a report that still changes costs no boot query after the baseline" {
    drive_loop LIVE=1 STATE="$(drive_report progress true)" BOOT_NOW=134000006000000000 PASSES=7
    [ "$status" -eq 1 ]
    [ "$(grep -c '^BOOT$' "$CALLS")" -eq 1 ]
}

@test "the drive loop logs progressStep only when it changes" {
    python3 - "$ABS_E2E" > "$BATS_TEST_TMPDIR/narrate.sh" <<'PYBLOCK'
from pathlib import Path
import sys
source = Path(sys.argv[1]).read_text()
start = source.index('        # Narrate progress:')
print(source[start:source.index("        # The first plan check uses", start)])
PYBLOCK
    run env NARRATE="$BATS_TEST_TMPDIR/narrate.sh" bash -c '
set -Eeuo pipefail
info() { echo "INFO $*"; }
loop() {
    local driven=true last_screen="" last_hint="" last_step="" drive_state step
    for step in "" Copying Copying Verifying; do
        drive_state="{\"screen\":\"progress\",\"hint\":\"\",\"progressStep\":\"$step\"}"
        source "$NARRATE"
    done
}
loop'
    [ "$status" -eq 0 ]
    [ "$(grep -c 'GUI step' <<< "$output")" -eq 2 ]
    [[ "$output" == *'-> Copying'*'Copying -> Verifying'* ]]
}

@test "a channel that comes back is not a failure" {
    # The recovery path must resume the poll, not fall through to a verdict:
    # a transient stall the reconnect fixes is a run that continues.
    run bash -c "grep -A6 'if qga_reconnect_cycle; then' $E2E | head -8"
    [ "$status" -eq 0 ]
    [[ "$output" == *"continue"* ]]
}

@test "qga.py: a socket that will not open is TRANSPORT, not a guest exit code" {
    # Exit 1 from a dead channel is indistinguishable from a guest command that
    # ran and returned 1, so qga_call_retry refused to retry it (#40 forbids
    # replaying guest exit codes) and callers read the dead channel as a real
    # product failure — the masquerade this issue is about.
    run bash -c "grep -A5 'agent = GuestAgent(args.socket' $QGA"
    [ "$status" -eq 0 ]
    [[ "$output" == *"cannot open"* ]]
    [[ "$output" == *"TRANSPORT_EXIT"* ]]
}

@test "qga.py: the reconnect cycle drains before it syncs" {
    # guest-sync-delimited re-anchors the response stream, but only once the
    # backlog ahead of it is gone — and the leftovers are raw socket bytes, so
    # the drain must happen before makefile() joins them onto a real reply.
    run bash -c "sed -n '/def __init__(self, path=SOCKET/,/self._sync()/p' $QGA"
    [ "$status" -eq 0 ]
    [[ "$output" == *"self._drain("* ]]
    run bash -c "grep -n 'self._drain(drain_grace)' $QGA"
    [ "$status" -eq 0 ]
    drain_line=$(grep -n 'self.drained = self._drain' "$QGA" | cut -d: -f1)
    makefile_line=$(grep -n 'self.file = self.sock.makefile' "$QGA" | cut -d: -f1)
    [ "$drain_line" -lt "$makefile_line" ]
}

@test "the synthetic channel-kill test exists and runs in the fast tier" {
    [ -f tests/unit/test_qga_reconnect.py ]
    # tests/run.sh globs tests/unit/test_*.py, so the name is the wiring.
    grep -q 'tests/unit/test_\*\.py' tests/run.sh
    run python3 tests/unit/test_qga_reconnect.py
    [ "$status" -eq 0 ]
    [[ "$output" == *"PASS"* ]]
}
