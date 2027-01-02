# shellcheck shell=bash
# Standard-account install: WOOTC_E2E_NATIVE_STANDARD_USER=1 or
# --standard-user. Needs the native GUI install with an unelevated shell.
#
# Many family PCs have a standard account for the person who uses the PC and
# an administrator account for whoever set it up. This cell installs from
# such a standard account:
#   1. A local standard account (Users only, never Administrators) is created
#      and Windows restarts into it by autologon.
#   2. The native shell starts in that account. Each engine request becomes
#      the Windows UAC credential prompt on the secure desktop.
#   3. The harness cannot click on the secure desktop from inside the guest
#      (the prompt runs as SYSTEM on its own desktop). It types the fixture
#      administrator's password through the hypervisor's keyboard (QEMU
#      sendkey), as a person at the keyboard does. PromptOnSecureDesktop stays
#      at its default (1): the prompt is observed exactly as shipped.
#   4. Each prompt is captured before and after the password, so the
#      artifact shows what Windows asked.
#
# What this does not prove: a person choosing No. The logon reopen after
# MokManager (#276) and Continue are measured only on an image with a catalog
# mokEnroll key (for example ghcr.io/ublue-os/bluefin:stable), where
# standard-account-continue is a required assertion; on any other image their
# counts are "not-measured". The counts are in standard-user-prompts.txt. They
# prove nothing until someone has opened the standard-user-uac-*.png captures
# (.ppm on a host without ffmpeg).
#
# Needs qga_powershell, qga_restart_windows, gui_prepare_account,
# gui_settle_pending_servicing, gui_wait_interactive_session,
# capture_vm_diagnostics, vm_screendump, demo_sendkeys,
# info/pass/warn/fail/infra_fail/product_pass, wootc_redact_fixture_password,
# wootc_annotation_field.

STANDARD_USER_NAME="wootcperson"
# gui_prepare_account (lib/gui-session.sh) accepts this autologon account.
# shellcheck disable=SC2034 # read by lib/gui-session.sh
GUI_STANDARD_ACCOUNT="$STANDARD_USER_NAME"
STANDARD_USER_SID=""
STANDARD_USER_PROMPTS=0
STANDARD_USER_LAST_CONSENT=""
STANDARD_USER_LAST_TYPED=0
# The prompt counts of #294, each a number or not-measured.
STANDARD_USER_COUNT_INSTALL=not-measured
STANDARD_USER_COUNT_REOPEN=not-measured
STANDARD_USER_COUNT_CONTINUE=not-measured
STANDARD_USER_LAST_NOTICE=""
# The fixture administrator's password: Dockur's PASSWORD (compose.yml).
STANDARD_USER_ADMIN_PASSWORD="${WOOTC_E2E_ADMIN_PASSWORD:-wootc-test-123!}"

# QEMU sendkey names for one password. Prints nothing and returns 1 for a
# character it cannot type.
standard_user_keys() {
    local text="$1" i c keys=()
    for ((i = 0; i < ${#text}; i++)); do
        c="${text:i:1}"
        case "$c" in
            [a-z0-9]) keys+=("$c") ;;
            [A-Z]) keys+=("shift-${c,,}") ;;
            -) keys+=(minus) ;;
            !) keys+=(shift-1) ;;
            .) keys+=(dot) ;;
            _) keys+=(shift-minus) ;;
            *) return 1 ;;
        esac
    done
    printf '%s\n' "${keys[@]}"
}

# "true" when this run starts the app from the Run box (a standard account).
standard_user_launch_flag() {
    if [ "${STANDARD_USER:-false}" = true ]; then echo true; else echo false; fi
}

# Starts the app as a person does: Win+R, the launcher's name, Enter. Explorer
# owns the foreground, so the shell it starts may show the UAC prompt in
# front; a scheduled task's process may not (run 50216849226). The name has
# only letters and a dash, which the VM keyboard types the same on any layout.
STANDARD_USER_LAUNCH_NAME="wootc-e2e-launch"
standard_user_keyboard_launch() {
    local name="${1:-$STANDARD_USER_LAUNCH_NAME}" keys
    keys=$(standard_user_keys "$name") || return 1
    info "  standard-account: starting the app from the Run box (Win+R, ${name}, Enter)"
    # A display that went dark spends the first key on waking up (run
    # 50279784579 reopened the app 29 min after sign-in: black screen, no
    # Run box, no prompt). Shift types nothing.
    demo_sendkeys shift || true
    sleep 2
    demo_sendkeys meta_l-r || return 1
    sleep 3
    # shellcheck disable=SC2046 # one sendkey name per word
    demo_sendkeys $keys ret || return 1
    vm_screendump "standard-user-run-box" >/dev/null 2>&1 || true
    return 0
}

# Brings the shell to the front before the directive drives it. A person
# clicks Check this PC, so the shell owns the foreground when it asks for
# elevation again. The directive gives it no input: after the first prompt
# closed nothing was in front, the second prompt waited on the taskbar and
# the password went to Windows Search (run 50240595630). The shell is the
# only window, so Alt+Tab brings it forward.
standard_user_focus_shell() {
    info "  standard-account: bringing the app to the front (Alt+Tab), as a click on it would"
    demo_sendkeys alt-tab || warn "  standard-account: sendkey failed"
    sleep 2
    vm_screendump "standard-user-focus" >/dev/null 2>&1 || true
    return 0
}

# Says what the guest showed when the sign-in to the standard account failed.
# Read-only and best effort: one bounded guest call, and it always returns 0,
# so the caller's own failure stands. It asks only whether the autologon
# password exists; $1, the account's password, is removed from the output in
# case a guest error repeats it.
standard_user_signin_diagnostic() {
    local pw="$1" out
    vm_screendump "standard-user-signin-failed" >/dev/null 2>&1 || true
    # shellcheck disable=SC2016 # PowerShell variables are literal.
    out=$(WOOTC_QGA_CALL_TIMEOUT=30 qga_powershell '$ErrorActionPreference = "SilentlyContinue"
$name = "'"$STANDARD_USER_NAME"'"
$key = Get-Item -LiteralPath "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
foreach ($v in "AutoAdminLogon","DefaultUserName","DefaultDomainName","AutoLogonCount") {
  $value = $key.GetValue($v)
  if ($null -eq $value) { $value = "(absent)" }
  Write-Output "$v=$value"
}
$hasPassword = $key.GetValueNames() -contains "DefaultPassword"
Write-Output "DefaultPasswordExists=$hasPassword"
$u = Get-LocalUser -Name $name
if ($u) {
  $expires = $u.PasswordExpires
  if ($null -eq $expires) { $expires = "never" }
  Write-Output "account=$name Enabled=$($u.Enabled) PasswordExpires=$expires"
} else { Write-Output "account=$name not found" }
foreach ($p in "LogonUI","explorer","WWAHost") {
  $running = [bool](Get-Process -Name $p)
  Write-Output "$p=$running"
}
$cbs = Test-Path "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending"
$wu = Test-Path "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired"
Write-Output "RebootPending=$cbs"
Write-Output "RebootRequired=$wu"' 2>&1) || out="${out:+$out$'\n'}the diagnostic guest call failed"
    out="${out//$'\r'/}"
    [ -z "$pw" ] || out="${out//"$pw"/(removed)}"
    [ -z "$STANDARD_USER_ADMIN_PASSWORD" ] || out="${out//"$STANDARD_USER_ADMIN_PASSWORD"/(removed)}"
    printf '%s\n' "$out" | sed 's/^/    /' || true
    printf '::warning::standard-account sign-in failed; the guest showed: %s\n' "${out//$'\n'/; }" || true
    return 0
}

# Creates the standard account, makes it the autologon account and restarts
# Windows into it.
standard_user_prepare() {
    local pw out
    pw="$(head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 16)Aa1"
    step "Standard account: create ${STANDARD_USER_NAME} (Users only) and sign in to it"
    # shellcheck disable=SC2016 # PowerShell variables are literal.
    out=$(qga_powershell '$ErrorActionPreference = "Stop"
$name = "'"$STANDARD_USER_NAME"'"
$pw = ConvertTo-SecureString "'"$pw"'" -AsPlainText -Force
if (Get-LocalUser -Name $name -ErrorAction SilentlyContinue) { Remove-LocalUser -Name $name }
$u = New-LocalUser -Name $name -Password $pw -FullName "Wootc Person" -PasswordNeverExpires -AccountNeverExpires
# New-LocalUser may already have added it to Users; adding twice throws.
try { Add-LocalGroupMember -SID "S-1-5-32-545" -Member $u -ErrorAction Stop } catch { if ($_.FullyQualifiedErrorId -notlike "MemberExists*") { throw } }
# The administrator who answers the UAC prompt. Its fixture password can be
# expired or marked change-at-next-logon, and UAC then refuses the right
# password with "The password for this account has expired" (run
# 50229881887). Set the same password again and stop it expiring.
# The fixture administrator is the autologon account before this step (wootc
# or Docker, by runner; run 50235201709 had no wootc). On a re-run the
# autologon account may already be the standard one: then take the one
# enabled local administrator that is neither it nor the built-in -500.
$adminName = [string](Get-ItemProperty -LiteralPath "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon").DefaultUserName
if (-not $adminName -or $adminName -eq $name) { $adminName = (Get-LocalUser | Where-Object { $_.Enabled -and $_.Name -ne $name -and $_.SID.Value -notlike "*-500" -and ((net.exe localgroup Administrators) -contains $_.Name) } | Select-Object -First 1).Name }
if (-not $adminName) { throw "no fixture administrator found" }
$adminPw = ConvertTo-SecureString "'"$STANDARD_USER_ADMIN_PASSWORD"'" -AsPlainText -Force
Set-LocalUser -Name $adminName -Password $adminPw -PasswordNeverExpires $true
$admin = Get-LocalUser -Name $adminName
if ($null -ne $admin.PasswordExpires) { throw "the administrator password still expires" }
Write-Output ("admin: " + $adminName + " password reset, never expires; last set " + $admin.PasswordLastSet)
# Get-LocalGroupMember throws on an unresolvable member; net.exe does not.
$adminText = (net.exe localgroup Administrators) -join "`n"
if ($adminText -match ("(?m)^(.*\\)?" + [regex]::Escape($name) + "\s*$")) { throw "the standard account is an administrator" }
$sys = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System"
# 3 is the Windows default: a standard account is asked for credentials.
Set-ItemProperty -LiteralPath $sys -Name ConsentPromptBehaviorUser -Value 3 -Type DWord
# The run drives the keyboard up to an hour after sign-in; a dark or sleeping
# display swallows the first keys (run 50279784579).
powercfg.exe /change monitor-timeout-ac 0 | Out-Null
powercfg.exe /change standby-timeout-ac 0 | Out-Null
# The first sign-in of a new account opens the Edge welcome page in front. The
# UAC prompt of a window that is not in front waits as a flashing taskbar
# button, and the typed password goes to Edge (run 50205712303).
$edge = "HKLM:\SOFTWARE\Policies\Microsoft\Edge"
New-Item -Path $edge -Force | Out-Null
Set-ItemProperty -LiteralPath $edge -Name HideFirstRunExperience -Value 1 -Type DWord
Set-ItemProperty -LiteralPath $edge -Name StartupBoostEnabled -Value 0 -Type DWord
# Run 50938588740 saw no session within 300 s of the restart into the new
# account. Its cause is not known: turning off the first-sign-in animation and
# the privacy screens is a precaution, not a proven fix.
Set-ItemProperty -LiteralPath $sys -Name EnableFirstLogonAnimation -Value 0 -Type DWord
$oobe = "HKLM:\SOFTWARE\Policies\Microsoft\Windows\OOBE"
if (-not (Test-Path -LiteralPath $oobe)) { New-Item -Path $oobe -Force | Out-Null }
Set-ItemProperty -LiteralPath $oobe -Name DisablePrivacyExperience -Value 1 -Type DWord
$wl = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
Set-ItemProperty -LiteralPath $wl -Name AutoAdminLogon -Value "1"
Set-ItemProperty -LiteralPath $wl -Name DefaultUserName -Value $name
Set-ItemProperty -LiteralPath $wl -Name DefaultPassword -Value "'"$pw"'"
Set-ItemProperty -LiteralPath $wl -Name DefaultDomainName -Value "."
$p = Get-ItemProperty -LiteralPath $sys
$admins = ((net.exe localgroup Administrators) | Where-Object { $_ -and $_ -notmatch "^(Alias|Comment|Members|---|The command)" }) -join ","
Write-Output ("uac: ConsentPromptBehaviorUser=" + $p.ConsentPromptBehaviorUser + " PromptOnSecureDesktop=" + $p.PromptOnSecureDesktop + " EnableLUA=" + $p.EnableLUA)
Write-Output ("administrators: " + $admins)
Write-Output ("standard-user-ready sid=" + $u.SID.Value)' 2>&1 | tr -d '\r') || {
        printf '%s\n' "$out" | sed 's/^/    /'
        infra_fail "standard-account: could not create the standard account"
        return 1
    }
    printf '%s\n' "$out" | grep -v '^standard-user-ready' | sed 's/^/    /'
    STANDARD_USER_SID=$(printf '%s\n' "$out" | sed -n 's/^standard-user-ready sid=\(S-1-5-21-[0-9-]*\)$/\1/p')
    [ -n "$STANDARD_USER_SID" ] || { infra_fail "standard-account: the guest did not report the account"; return 1; }
    qga_restart_windows "Windows into the standard account" 600 || return 1
    # The first sign-in also creates the profile, so it gets more time.
    gui_wait_interactive_session 600 || { standard_user_signin_diagnostic "$pw"; return 1; }
    out=$(qga_powershell '(Get-CimInstance Win32_ComputerSystem).UserName' 2>/dev/null | tr -d '\r')
    case "$out" in
        *"\\$STANDARD_USER_NAME") pass "Windows signed in to the standard account $out ($STANDARD_USER_SID)" ;;
        *) infra_fail "standard-account: the interactive account is '$out', not $STANDARD_USER_NAME"; return 1 ;;
    esac
}

# The native GUI install sets WOOTC_E2E_DRIVE=1 for the whole machine. Left
# there, the app that the logon task opens after MokManager runs in drive mode:
# it connects an engine at once and asks for a password that a person's PC does
# not ask for. The app and engine that are running keep their own environment,
# so the reboot directive still works.
standard_user_clear_drive_env() {
    local out
    # shellcheck disable=SC2016 # PowerShell variables are literal.
    out=$(qga_powershell '$ErrorActionPreference = "Stop"
$key = "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
Remove-ItemProperty -LiteralPath $key -Name WOOTC_E2E_DRIVE -ErrorAction SilentlyContinue
$state = "absent"
if ((Get-Item -LiteralPath $key).GetValueNames() -contains "WOOTC_E2E_DRIVE") { $state = "present" }
Write-Output "standard-user-drive-env=$state"' 2>&1) || out="${out:-}"$'\nthe guest call failed'
    out="${out//$'\r'/}"
    if [[ "$out" != *"the guest call failed"* ]] && grep -qx 'standard-user-drive-env=absent' <<< "$out"; then
        info "  standard-account: WOOTC_E2E_DRIVE removed from the machine environment"
        return 0
    fi
    infra_fail "standard-account: WOOTC_E2E_DRIVE is not proven removed, so the prompt counts would be wrong (guest said: ${out:0:300})"
    return 1
}

# Prints the PID of consent.exe, the UAC prompt, or nothing. Never fails:
# no prompt yet, or a QGA call that fails, is "nothing", and the wait loops
# that call standard_user_answer_uac ask again on their next pass. Under
# set -e and pipefail, a failed probe inside the pipeline aborted the whole
# run (run 50201392457).
standard_user_consent_pid() {
    local out
    # shellcheck disable=SC2016
    out=$(qga_powershell '$p = Get-Process consent -ErrorAction SilentlyContinue | Select-Object -First 1; if ($p) { Write-Output ("consent=" + $p.Id) }' 2>/dev/null) || out=""
    local line
    while IFS= read -r line; do
        line=${line%$'\r'}
        if [[ "$line" =~ ^consent=([0-9]+)$ ]]; then
            printf '%s\n' "${BASH_REMATCH[1]}"
            break
        fi
    done <<< "$out"
    return 0
}

# Answers a UAC credential prompt that is on screen: captures it, types the
# fixture administrator's password with the hypervisor's keyboard, captures
# again. Call it from every wait loop while the shell runs. Returns 0 always;
# a prompt it cannot answer leaves the run to its own deadlines.
standard_user_answer_uac() {
    [ "${STANDARD_USER:-false}" = true ] || return 0
    local pid now keys
    pid=$(standard_user_consent_pid)
    [ -n "$pid" ] || return 0
    now=$(date +%s)
    # One answer per prompt; the same prompt is typed again only when it is
    # still there 30 s later (the first keys landed before it had focus).
    if [ "$pid" = "$STANDARD_USER_LAST_CONSENT" ] && [ $((now - STANDARD_USER_LAST_TYPED)) -lt 30 ]; then
        return 0
    fi
    if [ "$pid" != "$STANDARD_USER_LAST_CONSENT" ]; then
        STANDARD_USER_PROMPTS=$((STANDARD_USER_PROMPTS + 1))
        STANDARD_USER_LAST_CONSENT="$pid"
    fi
    keys=$(standard_user_keys "$STANDARD_USER_ADMIN_PASSWORD") || { warn "  standard-account: the administrator password has a character sendkey cannot type"; return 0; }
    # The prompt draws after consent.exe starts.
    sleep 3
    info "  standard-account: UAC prompt $STANDARD_USER_PROMPTS (consent.exe $pid) on screen; typing the administrator's password through the VM keyboard"
    vm_screendump "standard-user-uac-$STANDARD_USER_PROMPTS" || warn "  standard-account: screendump failed"
    # shellcheck disable=SC2046 # one sendkey name per word
    demo_sendkeys $keys ret || warn "  standard-account: sendkey failed"
    STANDARD_USER_LAST_TYPED=$(date +%s)
    sleep 4
    vm_screendump "standard-user-uac-$STANDARD_USER_PROMPTS-after" || warn "  standard-account: screendump failed"
    return 0
}

# #294: one password for the check and the install together. One engine
# process serves both sessions (ADR 0006, decision 2).
standard_user_install_prompts_ok() {
    [ "${STANDARD_USER_PROMPTS:-0}" -eq 1 ]
}

# Keeps prompt counts and writes all three to standard-user-prompts.txt.
# Arguments are pairs: install|reopen|continue, then the count. Evidence only:
# it always returns 0.
standard_user_prompts_record() {
    local count
    while [ $# -ge 2 ]; do
        count="$2"
        [[ "$count" =~ ^[0-9]+$ ]] || count=not-measured
        case "$1" in
            install) STANDARD_USER_COUNT_INSTALL="$count" ;;
            reopen) STANDARD_USER_COUNT_REOPEN="$count" ;;
            continue) STANDARD_USER_COUNT_CONTINUE="$count" ;;
        esac
        shift 2
    done
    [ -n "${ARTIFACT_DIR:-}" ] || return 0
    { printf 'install=%s\nreopen=%s\ncontinue=%s\n' "$STANDARD_USER_COUNT_INSTALL" \
        "$STANDARD_USER_COUNT_REOPEN" "$STANDARD_USER_COUNT_CONTINUE" \
        > "$ARTIFACT_DIR/standard-user-prompts.txt"; } 2>/dev/null \
        || warn "  standard-account: could not write standard-user-prompts.txt"
    return 0
}

# One annotation with the three counts: at a failed verdict and at the end of
# the run (the exit trap). The same counts are not said twice.
standard_user_prompts_notice() {
    [ "${STANDARD_USER:-false}" = true ] || return 0
    # Also writes the file for a run that ended before the done screen.
    standard_user_prompts_record
    local line="install=$STANDARD_USER_COUNT_INSTALL reopen=$STANDARD_USER_COUNT_REOPEN continue=$STANDARD_USER_COUNT_CONTINUE"
    [ "$line" != "$STANDARD_USER_LAST_NOTICE" ] || return 0
    STANDARD_USER_LAST_NOTICE="$line"
    printf '::notice title=Standard-account prompts::%s image=%s\n' "$line" "$(wootc_annotation_field "${IMAGE_REF:-unknown}")"
}

# #294: no prompt for the logon reopen, at most one for Continue. $1 is the
# prompt count when Windows came back, $2 the count when the app had opened
# by itself and Continue was not pressed yet.
standard_user_continue_verdict() {
    local reopen=$(($2 - $1)) continue_prompts=$((STANDARD_USER_PROMPTS - $2))
    standard_user_prompts_record reopen "$reopen" continue "$continue_prompts"
    if [ "$reopen" -eq 0 ] && [ "$continue_prompts" -le 1 ]; then
        product_pass standard-account-continue "The logon reopen asked for no password and Continue asked $continue_prompts time(s) (captures standard-user-uac-*.png)"
        return 0
    fi
    product_fail "standard-account Continue asked too often: logon reopen $reopen (want 0), Continue $continue_prompts (want at most 1)"
    standard_user_prompts_notice
    return 1
}

# Positive evidence only: an engine that serves the install session, from the installed
# package, at high integrity (0x3000), elevated, as another account than the
# standard account's shell (the administrator who typed the password).
gui_native_engine_elevated_for_standard_user() {
    local out="${1//$'\r'/}" sid
    printf '%s\n' "$out" | grep -qx 'native-integrity-done' || return 1
    sid=$(gui_native_integrity_shell_sid "$out") || return 1
    [ -n "$STANDARD_USER_SID" ] && [ "$sid" = "$STANDARD_USER_SID" ] || return 1
    printf '%s\n' "$out" | grep -E '^native-integrity: role=engine-(install|handoff) ' \
        | grep -iE "^native-integrity: role=engine-(install|handoff) pid=[0-9]+ rid=0x3000 elevated=1 sid=S-1-5-21-[0-9-]+ path=$(gui_native_integrity_path_re 'wootc-engine\.exe')$" \
        | grep -vq "sid=${sid} "
}

# gui_install_arm's first step on a standard-account run: settle Windows, then
# sign in to the standard account; the seed then goes to that account, not the
# fixture's.
standard_user_arm() {
    # Settle pending servicing first, or the restart into the new account
    # applies it and uses up the sign-in time. An expired administrator
    # password would block a servicing restart, so repair that before it.
    # GUI_ACCOUNT_RESTART needs no restart here: standard_user_prepare does one.
    gui_prepare_account || { capture_vm_diagnostics; exit 1; }
    gui_settle_pending_servicing || { capture_vm_diagnostics; exit 1; }
    standard_user_prepare || { capture_vm_diagnostics; exit 1; }
    # Nothing else may hold the foreground when the shell asks for elevation:
    # close an Edge window the first sign-in opened before the policy applied.
    qga_powershell 'Get-Process msedge -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue' >/dev/null 2>&1 || true
    # shellcheck disable=SC2034 # read by run-e2e.sh seeding
    WOOTC_GUEST_USER=""
}
