#!/usr/bin/env bats
# standard-user.bats — the UAC prompt probe of the standard-account E2E cell.
#
# Run 50201392457 aborted in the harness, not the product. The consent.exe
# probe was a pipeline under set -e and pipefail, and it failed while no
# prompt was on screen yet. The probe must say "no prompt" instead, so the
# wait loops can ask again.

setup() {
    LIB="$BATS_TEST_DIRNAME/../e2e/lib/standard-user.sh"
}

# Runs standard_user_answer_uac under the runner's own shell options and an
# ERR trap like run-e2e.sh's, with a stub QGA that answers $1 and exits $2.
answer() {
    bash -c '
set -Eeuo pipefail
trap '\''echo "ABORTED: $BASH_COMMAND"; exit 1'\'' ERR
source "$1"
qga_powershell() { printf "%b" "$QGA_OUT"; return "$QGA_EXIT"; }
info() { :; }; warn() { :; }; vm_screendump() { :; }; sleep() { :; }
demo_sendkeys() { echo "TYPED $#"; }
STANDARD_USER=true STANDARD_USER_ADMIN_PASSWORD=ab1 STANDARD_USER_PROMPTS=0
STANDARD_USER_LAST_CONSENT="" STANDARD_USER_LAST_TYPED=0
standard_user_answer_uac
echo "PROMPTS $STANDARD_USER_PROMPTS"
' _ "$LIB"
}

@test "a failed QGA probe before the prompt appears does not abort the run" {
    QGA_OUT="" QGA_EXIT=1 run answer
    [ "$status" -eq 0 ]
    [[ "$output" != *ABORTED* ]]
    [[ "$output" != *TYPED* ]]
    [[ "$output" == *"PROMPTS 0"* ]]
}

@test "no consent.exe yet is no prompt, and nothing is typed" {
    QGA_OUT="" QGA_EXIT=0 run answer
    [ "$status" -eq 0 ]
    [[ "$output" != *TYPED* ]]
    [[ "$output" == *"PROMPTS 0"* ]]
}

@test "a consent.exe on screen is answered once, with the password and Enter" {
    QGA_OUT='consent=4242\r\n' QGA_EXIT=0 run answer
    [ "$status" -eq 0 ]
    # a, b, 1, then ret.
    [[ "$output" == *"TYPED 4"* ]]
    [[ "$output" == *"PROMPTS 1"* ]]
}

@test "output that is not a consent PID is no prompt" {
    QGA_OUT='consent=12x\nconsent=\nnoise\n' QGA_EXIT=0 run answer
    [ "$status" -eq 0 ]
    [[ "$output" != *TYPED* ]]
}

@test "the consent PID is found among other output lines" {
    QGA_OUT='warning: slow\r\nconsent=7\r\n' QGA_EXIT=0 run answer
    [[ "$output" == *"TYPED 4"* ]]
}

# Run 50216849226: the scheduled task's shell had no right to the foreground,
# the UAC prompt waited on the taskbar and the password went to Windows
# Search. A standard-account run starts the app from the Run box instead.
@test "a standard-account run starts the app from the Run box with keys any layout types" {
    run bash -c '
set -Eeuo pipefail
source "$1"
info() { :; }; vm_screendump() { :; }; sleep() { :; }
demo_sendkeys() { echo "KEYS $*"; }
ARTIFACT_DIR=/nonexistent
STANDARD_USER=true; standard_user_launch_flag
standard_user_keyboard_launch
STANDARD_USER=false; standard_user_launch_flag
' _ "$LIB"
    [ "$status" -eq 0 ]
    [ "${lines[0]}" = "true" ]
    [ "${lines[1]}" = "KEYS shift" ]
    [ "${lines[2]}" = "KEYS meta_l-r" ]
    [ "${lines[3]}" = "KEYS w o o t c minus e 2 e minus l a u n c h ret" ]
    [ "${lines[4]}" = "false" ]
}

# Run 50229881887: UAC refused the right password with "The password for this
# account has expired". The prepare step resets the administrator's password
# and stops it expiring before the standard account signs in.
@test "the prepare step un-expires the administrator who answers UAC" {
    body=$(awk '/^standard_user_prepare\(\) \{/{on=1} on{print} on && /^}/{exit}' "$LIB")
    [[ "$body" == *'Set-LocalUser -Name $adminName -Password $adminPw -PasswordNeverExpires $true'* ]]
    [[ "$body" == *'the administrator password still expires'* ]]
    # The administrator is the autologon account before the switch, not a
    # fixed name (run 50235201709 had no local user wootc).
    [[ "$body" == *'$adminName = [string](Get-ItemProperty'*'DefaultUserName'* ]]
    [[ "$body" != *'STANDARD_USER_ADMIN_NAME'* ]]
}

# Run 50240595630: the first prompt was answered, but after it nothing was in
# front, so the plan check's prompt waited on the taskbar. The shell is
# brought forward (Alt+Tab) before the directive drives it.
@test "the shell is brought to the front before the directive on standard-account runs" {
    run bash -c '
set -Eeuo pipefail
source "$1"
info() { :; }; warn() { :; }; sleep() { :; }
vm_screendump() { echo "SHOT $1" >&2; }
demo_sendkeys() { echo "KEYS $*"; }
standard_user_focus_shell 2>&1
' _ "$LIB"
    [ "$status" -eq 0 ]
    [ "${lines[0]}" = "KEYS alt-tab" ]
    # The picture goes to the artifacts; its own output is discarded.
    grep -Fq 'vm_screendump "standard-user-focus"' "$LIB"
    runner="$BATS_TEST_DIRNAME/../e2e/run-e2e.sh"
    focus=$(grep -n 'standard_user_focus_shell' "$runner" | head -1 | cut -d: -f1)
    drive=$(grep -n 'Driving the REAL install through the live form' "$runner" | head -1 | cut -d: -f1)
    [ -n "$focus" ] && [ "$focus" -lt "$drive" ]
}

# Run 50255226121 installed from a standard account, but the return check
# opened the app from a scheduled task: its elevation prompt waited on the
# taskbar and nothing answered it. The reopen goes through the Run box too.
@test "the return check reopens a standard account's app from the Run box and answers UAC" {
    run bash -c '
set -Eeuo pipefail
source "$1"
info() { :; }; vm_screendump() { :; }; sleep() { :; }
demo_sendkeys() { echo "KEYS $*"; }
standard_user_keyboard_launch wootc-e2e-return
' _ "$LIB"
    [ "$status" -eq 0 ]
    [ "${lines[0]}" = "KEYS shift" ]
    [ "${lines[1]}" = "KEYS meta_l-r" ]
    [ "${lines[2]}" = "KEYS w o o t c minus e 2 e minus r e t u r n ret" ]
    proof="$BATS_TEST_DIRNAME/../e2e/lib/native-proof.sh"
    body=$(awk '/^native_proof_observe_return\(\) \{/{on=1} on{print} on && /^}$/{exit}' "$proof")
    [[ "$body" == *'standard_user_keyboard_launch wootc-e2e-return'* ]]
    [[ "$body" == *'if [ "${STANDARD_USER:-false}" = true ]; then standard_user_answer_uac || true; fi'* ]]
    grep -Fq 'wootc-e2e-return.cmd' "$proof"
    # Run 50309841197: the observer runs as the standard account and could
    # write nothing to its Users-read-only directory. Modify for that SID.
    stage=$(awk '/^native_proof_stage_observer\(\) \{/{on=1} on{print} on && /^}$/{exit}' "$proof")
    [[ "$stage" == *'(A;OICI;0x1301bf;;;'* ]]
    [[ "$stage" == *'STANDARD_USER_SID'* ]]
}

@test "the launch block skips schtasks /Run only through the standard-account flag" {
    runner="$BATS_TEST_DIRNAME/../e2e/run-e2e.sh"
    grep -Fq 'keyboardLaunch = \$$([ "${STANDARD_USER:-false}" = true ] && echo true || echo false)' "$runner"
    # lib/standard-user.sh is loaded only on standard-account runs: the
    # runner and native-proof.sh must not call its functions unguarded
    # (admin run 50264527454 rendered "$keyboardLaunch = $").
    ! grep -n 'standard_user_launch_flag' "$runner" "$BATS_TEST_DIRNAME/../e2e/lib/native-proof.sh"
    grep -Fq 'standard_user_keyboard_launch ||' "$runner"
    grep -Fq 'wootc-e2e-launch.cmd' "$runner"
    # The block is single-quoted bash around PowerShell: a stray single quote
    # hands $launcher to bash (run 50222912753: "launcher: unbound variable").
    block=$(awk '/keyboardLaunch = /{on=1} on{print} /Write-Output "task-scheduled"/{exit}' "$runner")
    [ "$(printf '%s\n' "$block" | grep -c "'")" -eq 2 ]
}

# #294: the check and the install cost one password, and the logon reopen
# plus Continue at most one.
@test "the install is proven with exactly one credential prompt" {
    for count in 0 1 2; do
        run bash -c 'source "$1"; STANDARD_USER_PROMPTS=$2; standard_user_install_prompts_ok' _ "$LIB" "$count"
        if [ "$count" -eq 1 ]; then [ "$status" -eq 0 ]; else [ "$status" -ne 0 ]; fi
    done
    grep -Fq 'if standard_user_install_prompts_ok &&' "$BATS_TEST_DIRNAME/../e2e/run-e2e.sh"
}

@test "the logon reopen and Continue are proven with at most one prompt after the install" {
    verdict() {
        run bash -c '
source "$1"
product_pass() { echo "PASS $1"; }; product_fail() { echo "FAIL $1"; }
STANDARD_USER_PROMPTS=$2; standard_user_continue_verdict 1 "$3"' _ "$LIB" "$1" "$2"
    }
    # Total prompts, then the total when the app had opened by itself.
    verdict 1 1; [ "$status" -eq 0 ]; [[ "$output" == PASS* ]]
    verdict 2 1; [ "$status" -eq 0 ]; [[ "$output" == PASS* ]]
    verdict 3 1; [ "$status" -ne 0 ]; [[ "$output" == FAIL* ]]
    # A prompt before Continue was pressed is the reopen's: 0 are allowed.
    verdict 2 2; [ "$status" -ne 0 ]; [[ "$output" == FAIL* ]]
}

@test "the Continue capture answers the prompt and checks the count on a standard account" {
    proof="$BATS_TEST_DIRNAME/../e2e/lib/native-proof.sh"
    body=$(awk '/^native_continue_capture\(\) \{/{on=1} on{print} on && /^}$/{exit}' "$proof")
    # Every wait loop: the reopen, the observation and the restart.
    [ "$(grep -c 'if \[ "${STANDARD_USER:-false}" = true \]; then standard_user_answer_uac || true; fi' <<< "$body")" -eq 3 ]
    [[ "$body" == *'standard_user_continue_verdict'* ]]
}

# Run 51631045648 ended with no restart and recorded only the install count.
@test "no restart after Continue fails, and still records the reopen and Continue counts" {
    COUNTS="$BATS_TEST_TMPDIR/standard-user-prompts.txt"
    mkdir -p "$BATS_TEST_TMPDIR/native-continue-1"
    for recorded in "a refusal" ""; do
        rm -f "$COUNTS" "$BATS_TEST_TMPDIR/pressed" "$BATS_TEST_TMPDIR/native-continue-1/continue-status.txt"
        RECORDED="$recorded" run bash -c '
set -Eeuo pipefail
source "$1/lib/native-proof.sh"; source "$1/lib/standard-user.sh"
info() { :; }; warn() { :; }; sleep() { :; }
fail() { echo "FAIL $*"; }; product_fail() { fail "$@"; }; product_pass() { echo "PASS $1"; }
wootc_annotation_field() { printf "%s" "$1"; }
looks=0; deadline_in() { looks=0; echo 0; }; past_deadline() { looks=$((looks + 1)); [ "$looks" -gt 3 ]; }
qga_probe() { :; }
qga_call() { case "$2" in *continue-status.txt) printf "%s" "$RECORDED" ;; esac; }
python3() { :; }; native_proof_stage_observer() { :; }; native_proof_schedule() { :; }
native_continue_opened_by_logon() { :; }
qga_read() { echo "{}"; }
qga_powershell() { case "$1" in *continue.go*) : > "$ARTIFACT_DIR/pressed" ;; *continue.done*) echo observed ;; esac; }
standard_user_answer_uac() { [ ! -e "$ARTIFACT_DIR/pressed" ] || STANDARD_USER_PROMPTS=2; }
vm_screendump() { :; }
ARTIFACT_DIR="$2" SCRIPT_DIR="$1" RUN_ID=run-1 NATIVE_PACKAGE_DIR=pkg NATIVE_BUILD=b STANDARD_USER=true STANDARD_USER_PROMPTS=1
native_continue_capture 1 C:
' _ "$BATS_TEST_DIRNAME/../e2e" "$BATS_TEST_TMPDIR"
        [ "$status" -ne 0 ]
        grep -q '^FAIL Windows did not restart after Continue' <<< "$output"
        ! grep -q '^PASS standard-account-continue' <<< "$output" || return 1
        [ "$(cat "$COUNTS")" = $'install=not-measured\nreopen=0\ncontinue=1' ]
        grep -q '^::notice title=Standard-account prompts::.*reopen=0 continue=1' <<< "$output"
        grep -Eq "the screen said: ${recorded:-nothing was recorded}" <<< "$output"
    done
}

# Run 50938588740 ended at the first sign-in of the new account, before the
# app started. Runs $1 with every guest call stubbed. $CALLS records the calls
# and the PowerShell; $WAIT_EXIT and $DIAG_EXIT end the wait and the
# diagnostic. The diagnostic stub leaks the account's password on purpose.
signin() {
    CALLS="$BATS_TEST_TMPDIR/calls"
    PW_FILE="$BATS_TEST_TMPDIR/pw"
    : > "$CALLS"
    export CALLS PW_FILE
    run bash -c '
set -Eeuo pipefail
trap '\''echo "ABORTED: $BASH_COMMAND"; exit 1'\'' ERR
source "$1"
step() { :; }; info() { :; }; warn() { :; }; pass() { echo "PASS $*"; }
infra_fail() { echo "INFRA $*"; }
capture_vm_diagnostics() { echo CAPTURE >> "$CALLS"; }
gui_prepare_account() { echo ACCOUNT >> "$CALLS"; return "${ACCOUNT_EXIT:-0}"; }
gui_settle_pending_servicing() { echo SERVICING >> "$CALLS"; return "${SERVICING_EXIT:-0}"; }
qga_restart_windows() { echo RESTART >> "$CALLS"; }
gui_wait_interactive_session() { echo "WAIT $*" >> "$CALLS"; return "${WAIT_EXIT:-0}"; }
vm_screendump() { echo "SHOT $1" >> "$CALLS"; return "${DIAG_EXIT:-0}"; }
qga_powershell() {
    case "$1" in
        *New-LocalUser*)
            printf "CREATE\n%s\n" "$1" >> "$CALLS"
            printf "%s\n" "$1" | sed -n "s/.*-Name DefaultPassword -Value \"\(.*\)\"$/\1/p" > "$PW_FILE"
            printf "admin: wootc password reset\r\nstandard-user-ready sid=S-1-5-21-1-2-3-1005\r\n" ;;
        *AutoLogonCount*)
            printf "DIAG timeout=%s\n%s\n" "${WOOTC_QGA_CALL_TIMEOUT:-none}" "$1" >> "$CALLS"
            printf "winlogon: AutoAdminLogon=1\r\nleak=%s %s\r\n" "$(cat "$PW_FILE")" "$STANDARD_USER_ADMIN_PASSWORD"
            return "${DIAG_EXIT:-0}" ;;
        *) printf "DESKTOP\\\\wootcperson\r\n" ;;
    esac
}
"$2"
echo SIGNED-IN
' _ "$LIB" "$1"
}

@test "the account is repaired and servicing settled before the standard account is created" {
    signin standard_user_arm
    [ "$status" -eq 0 ]
    [[ "$output" == *SIGNED-IN* ]]
    order=$(grep -E '^(ACCOUNT|SERVICING|CREATE|RESTART|WAIT)' "$CALLS" | tr '\n' ' ')
    # The first sign-in also creates the profile: 600 s, not 300.
    [ "$order" = "ACCOUNT SERVICING CREATE RESTART WAIT 600 " ]
    ! grep -q '^DIAG' "$CALLS"
}

@test "a failed account repair or servicing step stops before the account is created" {
    ACCOUNT_EXIT=1 signin standard_user_arm
    [ "$status" -eq 1 ]
    [ "$(tr '\n' ' ' < "$CALLS")" = "ACCOUNT CAPTURE " ]
    SERVICING_EXIT=1 signin standard_user_arm
    [ "$status" -eq 1 ]
    [ "$(tr '\n' ' ' < "$CALLS")" = "ACCOUNT SERVICING CAPTURE " ]
}

@test "the first sign-in screens are off before the restart and the UAC policy is not changed" {
    signin standard_user_prepare
    [ "$status" -eq 0 ]
    created=$(sed '/^RESTART$/,$d' "$CALLS")
    grep -Eq '^Set-ItemProperty -LiteralPath \$sys -Name EnableFirstLogonAnimation -Value 0 -Type DWord$' <<< "$created"
    grep -Eq '^Set-ItemProperty -LiteralPath \$oobe -Name DisablePrivacyExperience -Value 1 -Type DWord$' <<< "$created"
    grep -Fq '$oobe = "HKLM:\SOFTWARE\Policies\Microsoft\Windows\OOBE"' <<< "$created"
    grep -Eq -- '-Name ConsentPromptBehaviorUser -Value 3 ' <<< "$created"
    [ "$(grep -Ec -- '-Name (PromptOnSecureDesktop|EnableLUA) ' <<< "$created")" -eq 0 ]
}

@test "a failed sign-in is explained in one warning line without a password" {
    WAIT_EXIT=1 signin standard_user_prepare
    [ "$status" -ne 0 ]
    [[ "$output" != *SIGNED-IN* ]]
    grep -qx 'SHOT standard-user-signin-failed' "$CALLS"
    grep -Eq '^DIAG timeout=[0-9]+$' "$CALLS"
    [ "$(grep -c '^::warning::.*AutoAdminLogon=1.*leak=' <<< "$output")" -eq 1 ]
    pw=$(cat "$PW_FILE")
    [ "${#pw}" -ge 16 ]
    [[ "$output" != *"$pw"* ]]
    [[ "$output" != *'wootc-test-123!'* ]]
    # The guest is asked only whether the password exists, and nothing is written.
    diag=$(sed -n '/^DIAG/,$p' "$CALLS")
    [ "$(grep -o 'DefaultPassword' <<< "$diag" | wc -l)" -eq "$(grep -oE 'GetValueNames\(\) -contains "DefaultPassword"|DefaultPasswordExists' <<< "$diag" | wc -l)" ]
    ! grep -Eq '(Set|New|Remove|Stop|Restart)-[A-Z]' <<< "$diag"
}

@test "a failed sign-in still fails when its diagnostic fails too" {
    WAIT_EXIT=1 DIAG_EXIT=1 signin standard_user_arm
    [ "$status" -eq 1 ]
    [[ "$output" != *SIGNED-IN* ]]
    [[ "$output" == *'::warning::'* ]]
    # The runner's own diagnostics still follow.
    [ "$(tail -1 "$CALLS")" = CAPTURE ]
}

# Run 51002955863 ended at the 30-minute limit without saying how many
# prompts it had answered.
@test "the drive-timeout warning carries the prompt count and hides the administrator's password" {
    run env WOOTC_E2E_ADMIN_PASSWORD='S3cret*pw' bash -c '
set -Eeuo pipefail
source "$1/result-runner.sh"
source "$1/standard-user.sh"
STANDARD_USER=true STANDARD_USER_PROMPTS=1 GUI_NATIVE_SHELL_UNELEVATED_PROVEN=true
wootc_report_drive_timeout launchpad false "{\"hint\":\"S3cret*pw\"}" "a S3cret*pw b" 0 0 ""
' _ "$(dirname "$LIB")"
    [ "$status" -eq 0 ]
    [ "$(grep -c '^::warning::' <<< "$output")" -eq 1 ]
    [[ "$output" == *'UAC prompts=1;'*'shell-medium=true;'*'engine-elevated=false'* ]]
    [[ "$output" == *'hint before the click=a (removed) b;'* ]]
    [[ "$output" != *'S3cret'* ]]
}

# #294: the three prompt counts leave the run as one small file and one
# annotation. Runs $2 with the real annotation code and an ARTIFACT_DIR;
# $1 is STANDARD_USER.
counts() {
    COUNTS="$BATS_TEST_TMPDIR/standard-user-prompts.txt"
    rm -f "$COUNTS"
    run env WOOTC_E2E_ADMIN_PASSWORD='S3cret-pw' bash -c '
set -Eeuo pipefail
trap '\''echo "ABORTED: $BASH_COMMAND"'\'' ERR
source "$1/result-runner.sh"
source "$1/standard-user.sh"
product_pass() { echo "PASS $1"; }; product_fail() { echo "FAIL $1"; }
warn() { echo "WARN $*"; }
ARTIFACT_DIR="$2" STANDARD_USER="$3" IMAGE_REF="ghcr.io/x/y:S3cret-pw%"
eval "$4"
' _ "$(dirname "$LIB")" "$BATS_TEST_TMPDIR" "$1" "$2"
    [[ "$output" != *ABORTED* && "$output" != *S3cret* ]]
    notices=$(grep '^::notice title=Standard-account prompts::' <<< "$output" || true)
}

@test "a full standard-account run reports its three prompt counts once" {
    counts true 'standard_user_prompts_record install 1
STANDARD_USER_PROMPTS=2; standard_user_continue_verdict 1 1
standard_user_prompts_notice; standard_user_prompts_notice'
    [ "$status" -eq 0 ]
    [ "$(cat "$COUNTS")" = $'install=1\nreopen=0\ncontinue=1' ]
    [ "$notices" = '::notice title=Standard-account prompts::install=1 reopen=0 continue=1 image=ghcr.io/x/y:(removed)%25' ]
}

@test "a run that never reached Continue reports it as not measured" {
    counts true 'standard_user_prompts_record install 1; standard_user_prompts_notice'
    [ "$(cat "$COUNTS")" = $'install=1\nreopen=not-measured\ncontinue=not-measured' ]
    [[ "$notices" == *'::install=1 reopen=not-measured continue=not-measured image='* ]]
    # Nor the done screen; and only digits count as a measurement.
    counts true 'standard_user_prompts_notice'
    [ "$(cat "$COUNTS")" = $'install=not-measured\nreopen=not-measured\ncontinue=not-measured' ]
    counts true 'standard_user_prompts_record install "" reopen -1 continue "1 x"; standard_user_prompts_notice'
    [ "$(cut -d= -f2 "$COUNTS" | sort -u)" = not-measured ]
}

@test "a failing Continue verdict still reports its counts" {
    counts true 'standard_user_prompts_record install 1
STANDARD_USER_PROMPTS=4; standard_user_continue_verdict 1 2 || echo "REFUSED"
standard_user_prompts_notice'
    [[ "$output" == *FAIL*REFUSED* ]]
    [ "$(cat "$COUNTS")" = $'install=1\nreopen=1\ncontinue=2' ]
    [ "$(wc -l <<< "$notices")" -eq 1 ]
    [[ "$notices" == *'::install=1 reopen=1 continue=2 image='* ]]
}

@test "an administrator run reports no standard-account prompt counts" {
    counts false 'standard_user_prompts_notice; echo END'
    [ "$output" = END ]
    [ ! -e "$COUNTS" ]
    # The exit trap runs without lib/standard-user.sh on such a run.
    grep -Fq 'if declare -F standard_user_prompts_notice >/dev/null; then' \
        <(awk '/^cleanup\(\) \{/{on=1} on{print} on && /^}$/{exit}' "$BATS_TEST_DIRNAME/../e2e/run-e2e.sh")
}

@test "unwritable counts do not fail the run" {
    counts true 'ARTIFACT_DIR=/nonexistent/dir; standard_user_prompts_record install 1; standard_user_prompts_notice; echo END'
    [ "$status" -eq 0 ]
    [[ "$output" == *END ]]
    [[ "$notices" == *'::install=1 '* ]]
}

@test "the done screen records the install count before it is judged" {
    block=$(awk '/product_pass gui-install "GUI-driven install completed/{on=1} on && /^            fi$/{print; exit} on{print}' "$BATS_TEST_DIRNAME/../e2e/run-e2e.sh")
    for prompts in 1 2; do
        counts true "GUI_NATIVE_SHELL_UNELEVATED_PROVEN=true GUI_NATIVE_ENGINE_ELEVATED_PROVEN=true
STANDARD_USER_PROMPTS=$prompts
$block"
        [ "$(head -1 "$COUNTS")" = "install=$prompts" ]
        if [ "$prompts" -eq 1 ]; then
            [[ "$output" == *'PASS standard-account-install'* && -z "$notices" ]]
        else
            [[ "$output" == *FAIL* && "$notices" == *'::install=2 reopen=not-measured continue=not-measured '* ]]
        fi
    done
}

# Runs the runner's own block that builds the required assertions, with the
# real catalog, and has results.py accept the list.
required() {  # required <image> <standard-user> <mok-miss-first> [native-proof]
    local e2e="$BATS_TEST_DIRNAME/../e2e" block source_line block_line
    # What the block calls must be loaded before it.
    source_line=$(grep -n '^source "$SCRIPT_DIR/lib/mok.sh"' "$e2e/run-e2e.sh" | cut -d: -f1)
    block_line=$(grep -n '^RESULT_REQUIRED=""$' "$e2e/run-e2e.sh" | cut -d: -f1)
    [ "$source_line" -lt "$block_line" ]
    block=$(awk '/^RESULT_REQUIRED=""$/{on=1} /^wootc_result_init /{exit} on{print}' "$e2e/run-e2e.sh")
    rm -f "$BATS_TEST_TMPDIR/ledger"
    WOOTC_E2E_NATIVE_PROOF="${4:-0}" run bash -c '
set -Eeuo pipefail
source "$1/lib/mok.sh"; source "$1/lib/native-proof.sh"
REPO_ROOT="$1/../.." IMAGE_REF="$2" STANDARD_USER="$3" MOK_MISS_FIRST="$4"
GUI_INSTALL=true RECOVERY_CHECK=false RESULT_SCENARIO=full-cycle GUI_FRONTEND=native NATIVE_UNELEVATED=1
MSIX_PACKAGE=false WINDOWS_STYLE=on REPLACE_WINDOWS=false ENGINE_INSTALL=false LUKS_INSTALL=false
eval "$5"
python3 "$1/lib/results.py" init "$6" run-1 --scenario full-cycle --required "$RESULT_REQUIRED" >/dev/null
echo ",$RESULT_REQUIRED,"
' _ "$e2e" "$1" "$2" "$3" "$block" "$BATS_TEST_TMPDIR/ledger"
    [ "$status" -eq 0 ]
}

@test "Continue is a required proof exactly where a standard-account run reaches it" {
    # With the native proof off (every nightly run) as well as on: the next
    # test shows that both runs record it.
    for proof in 0 1; do
        required ghcr.io/ublue-os/bluefin:stable true false "$proof"
        [[ "$output" == *,standard-account-install,* && "$output" == *,standard-account-continue,* ]]
    done
    # No key to enrol: the run never meets MokManager.
    required ghcr.io/tuna-os/yellowfin:gnome true false
    [[ "$output" == *,standard-account-install,* && "$output" != *standard-account-continue* ]]
    # The missed countdown returns by another way, from Linux on bluefin.
    required ghcr.io/ublue-os/bluefin:stable true true
    [[ "$output" == *,standard-account-install,* && "$output" != *standard-account-continue* ]]
    required ghcr.io/ublue-os/bluefin:stable false false
    [[ "$output" != *standard-account* ]]
}

# The proof that the run above requires must be one it can record. Runs the
# runner's own return from MokManager (mok_continue_phase2) with the real
# Continue capture and verdict; only the guest and the clock are stubbed.
# $1 is WOOTC_E2E_NATIVE_PROOF. The app asks for one password at Continue.
mok_return() {
    local e2e="$BATS_TEST_DIRNAME/../e2e" body
    body=$(sed -n '/^mok_continue_phase2() {/,/^}/p' "$e2e/run-e2e.sh")
    [ -n "$body" ]
    COUNTS="$BATS_TEST_TMPDIR/standard-user-prompts.txt"
    rm -f "$COUNTS" "$BATS_TEST_TMPDIR/pressed"
    mkdir -p "$BATS_TEST_TMPDIR/native-continue-1"
    WOOTC_E2E_NATIVE_PROOF="$1" run bash -c '
set -Eeuo pipefail
source "$1/lib/mok.sh"; source "$1/lib/native-proof.sh"; source "$1/lib/standard-user.sh"
info() { :; }; warn() { :; }; sleep() { :; }; snapshot_serial() { :; }
fail() { echo "FAIL $*"; }; infra_fail() { fail "$@"; }; product_fail() { fail "$@"; }
product_pass() { echo "PASS $1"; }
deadline_in() { echo 0; }; past_deadline() { return 1; }
qga_windows_probe() { :; }; gui_wait_interactive_session() { :; }
qga_probe() { return 1; }; qga_call() { :; }
python3() { :; }; native_proof_stage_observer() { :; }; native_proof_schedule() { :; }
native_continue_opened_by_logon() { :; }
qga_read() { case "$1" in *recovery-verdict.json) echo "{\"canContinue\": true}" ;; *) echo "{}" ;; esac; }
qga_powershell() { case "$1" in *continue.go*) : > "$ARTIFACT_DIR/pressed" ;; *continue.done*) echo observed ;; esac; }
standard_user_answer_uac() { [ ! -e "$ARTIFACT_DIR/pressed" ] || STANDARD_USER_PROMPTS=2; }
vm_screendump() { :; }
ARTIFACT_DIR="$2" SCRIPT_DIR="$1" PTY="$2/serial" RUN_ID=run-1 TIMEOUT=1 MOK_CONTINUES=0 _phase2_root=C:
NATIVE_PACKAGE_DIR=pkg NATIVE_BUILD=b GUI_FRONTEND=native STANDARD_USER=true STANDARD_USER_PROMPTS=1
eval "$3"
mok_continue_phase2
' _ "$e2e" "$BATS_TEST_TMPDIR" "$body"
    [ "$status" -eq 0 ]
}

@test "a standard-account run records Continue with the native proof off and on" {
    for proof in 0 1; do
        mok_return "$proof"
        grep -qx 'PASS standard-account-continue' <<< "$output"
        ! grep '^FAIL' <<< "$output" || return 1
        [ "$(cat "$COUNTS")" = $'install=not-measured\nreopen=0\ncontinue=1' ]
    done
}

# The workflow step that turns the counts file into the artifact's name.
prompt_outputs() {  # prompt_outputs <run id> <counts file content>
    local workflow="$BATS_TEST_DIRNAME/../../../.github/workflows/windows-e2e-hosted.yml" evidence="$BATS_TEST_TMPDIR/evidence" script
    script=$(awk '/^        id: standard_prompts$/{step=1} step && /^      - /{exit} on{print} step && /^        run: \|$/{on=1}' "$workflow")
    [ -n "$script" ]
    # Values reach the script through files, never by expression.
    [[ "$script" != *'${{'* ]]
    rm -rf "$evidence"; mkdir -p "$evidence/run-1"
    printf 'pid=1\nrun_id=%s\n' "$1" > "$evidence/run-e2e.current"
    [ -z "$2" ] || printf '%b' "$2" > "$evidence/run-1/standard-user-prompts.txt"
    : > "$BATS_TEST_TMPDIR/out"
    GITHUB_OUTPUT="$BATS_TEST_TMPDIR/out" run bash -e -c "${script//\/tmp\/evidence/$evidence}"
    [ "$status" -eq 0 ]
    outputs=$(tr '\n' ' ' < "$BATS_TEST_TMPDIR/out")
}

@test "the counts artifact is named from digits or not-measured only" {
    prompt_outputs run-1 'install=1\nreopen=0\ncontinue=not-measured\n'
    [ "$outputs" = 'run_id=run-1 install=1 reopen=0 continue=not-measured ' ]
    prompt_outputs run-1 'install=1/../x\nreopen=$(id)\ncontinue=\nevil=1\n'
    [ "$outputs" = 'run_id=run-1 install=not-measured reopen=not-measured continue=not-measured ' ]
    prompt_outputs run-1 ''
    [ "$outputs" = 'run_id=run-1 install=not-measured reopen=not-measured continue=not-measured ' ]
    # A run id that is not one names no path.
    prompt_outputs '../run-1' 'install=1\n'
    [ -z "$outputs" ]
}

# Run 53010904837: WOOTC_E2E_DRIVE=1 stayed in the machine environment, so the
# app that the logon task opened ran in drive mode and connected at once.
clear_drive() {
    run env QGA_OUT="$1" QGA_EXIT="${2:-0}" bash -c '
set -Eeuo pipefail
source "$1"
info() { :; }; infra_fail() { echo "INFRA $*"; }
qga_powershell() { printf "%s" "$1" > "$SENT"; printf "%b" "$QGA_OUT"; return "$QGA_EXIT"; }
SENT="$2"
standard_user_clear_drive_env
' _ "$LIB" "$BATS_TEST_TMPDIR/sent.ps1"
}

@test "the drive variable is removed from the machine environment and read back" {
    clear_drive 'standard-user-drive-env=absent\r\n'
    [ "$status" -eq 0 ]
    sent=$(cat "$BATS_TEST_TMPDIR/sent.ps1")
    [[ "$sent" == *'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment'* ]]
    [[ "$sent" == *'Remove-ItemProperty'*'WOOTC_E2E_DRIVE'*'GetValueNames'* ]]
    [[ "$sent" != *WOOTC_PRELOAD* ]]
}

@test "a drive variable still there, or no answer, stops the run" {
    for answer in 'standard-user-drive-env=present\r\n' '' 'error\n'; do
        clear_drive "$answer"
        [ "$status" -ne 0 ]
        [[ "$output" == INFRA* ]]
    done
    clear_drive 'standard-user-drive-env=absent\n' 1
    [ "$status" -ne 0 ]
}

@test "only a standard-account run clears the drive variable, before the reboot directive" {
    runner="$BATS_TEST_DIRNAME/../e2e/run-e2e.sh"
    [ "$(grep -c 'standard_user_clear_drive_env' "$runner")" -eq 1 ]
    grep -Eq 'if \[ "\$STANDARD_USER" = true \]; then standard_user_clear_drive_env \|\|' "$runner"
    done_at=$(grep -n 'product_pass gui-install "GUI-driven install completed' "$runner" | cut -d: -f1)
    clear=$(grep -n 'standard_user_clear_drive_env' "$runner" | cut -d: -f1)
    reboot=$(grep -n 'gui_write_reboot_directive "\$reboot_payload"' "$runner" | cut -d: -f1)
    [ "$done_at" -lt "$clear" ] && [ "$clear" -lt "$reboot" ]
}

# Continue did not restart Windows. $1 is STANDARD_USER. The status reads
# answer once, then fail, then are empty; continue.error holds $OBSERVER_ERROR.
no_restart() {
    mkdir -p "$BATS_TEST_TMPDIR/native-continue-1"
    rm -f "$BATS_TEST_TMPDIR/reads" "$BATS_TEST_TMPDIR/native-continue-1/continue-status.txt"
    run bash -c '
set -Eeuo pipefail
source "$1/lib/native-proof.sh"; source "$1/lib/standard-user.sh"
info() { :; }; warn() { :; }; sleep() { :; }
fail() { echo "FAIL $*"; }; product_fail() { fail "$@"; }; product_pass() { :; }
wootc_annotation_field() { printf "%s" "$1"; }
vm_screendump() { echo "SHOT $1"; }
looks=0; deadline_in() { echo 0; }; past_deadline() { looks=$((looks + 1)); [ "$looks" -gt 6 ]; }
qga_probe() { :; }
qga_call() {
    case "$2" in *continue-status.txt) ;; *) return 0 ;; esac
    echo x >> "$ARTIFACT_DIR/reads"
    case $(wc -l < "$ARTIFACT_DIR/reads") in
        1) echo "the saved words" ;;
        2) echo partial; return 1 ;;
        *) : ;;
    esac
}
qga_read() { case "$1" in *continue.error) [ -n "$OBSERVER_ERROR" ] && printf "%s" "$OBSERVER_ERROR" ;; *) echo "{}" ;; esac; }
python3() { :; }; native_proof_stage_observer() { :; }; native_proof_schedule() { :; }
native_continue_opened_by_logon() { :; }
qga_powershell() { case "$1" in *continue.done*) echo observed ;; esac; }
standard_user_answer_uac() { :; }
ARTIFACT_DIR="$2" SCRIPT_DIR="$1" RUN_ID=run-1 NATIVE_PACKAGE_DIR=pkg NATIVE_BUILD=b STANDARD_USER="$3" STANDARD_USER_PROMPTS=1
native_continue_capture 1 C:
' _ "$BATS_TEST_DIRNAME/../e2e" "$BATS_TEST_TMPDIR" "$1"
    [ "$status" -ne 0 ]
}

@test "a later failed or empty status read keeps what an earlier read saved" {
    OBSERVER_ERROR="" no_restart true
    [ "$(cat "$BATS_TEST_TMPDIR/native-continue-1/continue-status.txt")" = "the saved words" ]
    grep -q '^FAIL Windows did not restart after Continue; the screen said: the saved words$' <<< "$output"
    [ -z "$(find "$BATS_TEST_TMPDIR/native-continue-1" -name '*.new')" ]
}

@test "the no-restart failure carries a bounded continue.error and a capture" {
    OBSERVER_ERROR="System.Boom: $(printf 'a%.0s' {1..2000})"$'\r\nat line 2' no_restart true
    line=$(grep '^FAIL Windows did not restart' <<< "$output")
    [[ "$line" == *'observer error: System.Boom: aaa'* ]]
    [ "${#line}" -lt 800 ]
    grep -qx 'SHOT standard-user-continue-no-restart' <<< "$output"
    # An administrator run takes no standard-account capture.
    OBSERVER_ERROR="" no_restart false
    ! grep -q '^SHOT' <<< "$output" || return 1
    ! grep -q 'observer error' <<< "$output"
}

@test "the prompt artifact holds the PPM captures and the Continue records" {
    step=$(awk '/name: Upload the standard-account prompt captures/{on=1} on && /retention-days:/{print; exit} on{print}' \
        "$BATS_TEST_DIRNAME/../../../.github/workflows/windows-e2e-hosted.yml")
    run_dir='/tmp/evidence/${{ steps.standard_prompts.outputs.run_id }}'
    for file in 'standard-user-uac-*.png' 'standard-user-uac-*.ppm' \
        standard-user-continue-no-restart.png standard-user-continue-no-restart.ppm \
        'native-continue-*/continue-status.txt' 'native-continue-*/opened.json' \
        'native-continue-*/logon-open.json' 'native-continue-*/first-boot-continue.png' \
        'native-continue-*/first-boot-continue.uia.json' \
        'native-continue-*/first-boot-continue.observation.json'; do
        grep -qF -- "$run_dir/$file" <<< "$step"
    done
}
