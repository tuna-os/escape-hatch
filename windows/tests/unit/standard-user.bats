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
