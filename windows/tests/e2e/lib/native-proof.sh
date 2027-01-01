# shellcheck shell=bash
# Strict native full-cycle evidence. Caller supplies the existing QGA wrappers,
# GUI session helpers, ARTIFACT_DIR/SCRIPT_DIR/REPO_ROOT, and fail().
native_proof_enabled() { [ "${WOOTC_E2E_NATIVE_PROOF:-0}" = 1 ]; }

native_proof_stage_file() {
    local source="$1" destination="$2"
    "$DOCKER" cp "$source" "$CONTAINER_NAME:/tmp/wootc-native-proof-transfer" &&
        qga_call write /tmp/wootc-native-proof-transfer "$destination"
}

native_proof_schedule() {
    local mode="$1"
    [[ "$mode" = install || "$mode" = return || "$mode" = continue ]] || return 1
    # IDs are numeric GitHub identities, never arbitrary PowerShell fragments.
    qga_powershell '$ErrorActionPreference = "Stop"
$d = "'"$NATIVE_PROOF_GUEST"'"
$c = Get-Content -LiteralPath (Join-Path $d "context.json") -Raw | ConvertFrom-Json
$lines = @("@echo off", "start `"`" /b powershell.exe -NoProfile -STA -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$d\observer.ps1`" -Mode '"$mode"' -Directory `"$d`"")
# #276: continue mode starts only the observer. The app must already be
# open, opened by the logon task.
if ("'"$mode"'" -eq "return") {
    $open = @("@echo off", "set WOOTC_E2E_DRIVE=0", "set WOOTC_PRELOAD=0", ("start `"`" `"" + $c.packagePath + "`""))
    # A standard account opens the app itself from the Run box
    # (standard_user_keyboard_launch): a scheduled task cannot bring the
    # elevation prompt of a standard account to the front.
    if ("'"${STANDARD_USER:-false}"'" -eq "true") {
        $open | Set-Content -LiteralPath (Join-Path $env:WINDIR "wootc-e2e-return.cmd") -Encoding ascii
    } else {
        $lines += $open[1..3]
    }
}
$launcher = Join-Path $d "'"$mode"'.cmd"
$lines | Set-Content -LiteralPath $launcher -Encoding ascii
$who = (Get-CimInstance Win32_ComputerSystem).UserName
if (-not $who) { throw "Native proof has no interactive session" }
$start = (Get-Date).AddMinutes(-1).ToString("HH:mm")
$task = "'"$NATIVE_PROOF_TASK"'"
$output = cmd.exe /d /c "schtasks /Create /TN $task /SC ONCE /ST $start /TR $launcher /RU $who /IT /RL HIGHEST /F 2>&1"
if ($LASTEXITCODE -ne 0) { throw ("Native observer scheduling failed: " + ($output -join " ")) }
$output = cmd.exe /d /c "schtasks /Run /TN $task 2>&1"
if ($LASTEXITCODE -ne 0) { throw "Native observer did not start" }
Write-Output "native-observer-scheduled"' > "$NATIVE_PROOF_DIR/$mode-launch.log"
}

native_proof_stage_observer() {
    qga_powershell '$ErrorActionPreference = "Stop"
'"$(gui_native_bundle_ps)"'
$d = "'"$NATIVE_PROOF_GUEST"'"
if (Test-Path -LiteralPath $d) { throw "Native observer directory already exists; refusing stale proof" }
New-Item -ItemType Directory -Path $d | Out-Null
$acl = New-Object Security.AccessControl.DirectorySecurity
# On a standard-account run the observer runs as that account, not as an
# administrator: it must write its journey files, state and verdict here
# (run 50309841197 wrote nothing and timed out). Modify for that one SID.
$sddl = "O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)"
$observerSid = "'"$([ "${STANDARD_USER:-false}" = true ] && printf '%s' "${STANDARD_USER_SID:-}")"'"
if ($observerSid) {
    if ($observerSid -notmatch "^S-1-5-21-[0-9-]+$") { throw "Native observer account SID is not a local account SID" }
    $sddl += "(A;OICI;0x1301bf;;;" + $observerSid + ")"
}
$acl.SetSecurityDescriptorSddlForm($sddl)
Set-Acl -LiteralPath $d -AclObject $acl
Join-Path $bundle "Wootc.Shell.exe"' > "$NATIVE_PROOF_DIR/package-path.txt" || return 1
    python3 -c 'import json,pathlib,sys; p=pathlib.Path(sys.argv[1]); c=json.loads(p.read_text()); c["packagePath"]=pathlib.Path(sys.argv[2]).read_text().strip(); p.write_text(json.dumps(c))' \
        "$NATIVE_PROOF_DIR/context.json" "$NATIVE_PROOF_DIR/package-path.txt" || return 1
    native_proof_stage_file "$NATIVE_PROOF_DIR/context.json" "$NATIVE_PROOF_GUEST\\context.json" || return 1
    native_proof_stage_file "$SCRIPT_DIR/native-proof-observer.ps1" "$NATIVE_PROOF_GUEST\\observer.ps1" || return 1
}

native_proof_prepare() {
    native_proof_enabled || return 0
    [ "${GUI_FRONTEND:-}" = native ] && [ "${RUN_PHASE3:-false}" != true ] || {
        fail "Native semantic proof requires the full-cycle native GUI lane (not Phase 3)"; return 1;
    }
    [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ && "${GITHUB_RUN_ATTEMPT:-}" =~ ^[0-9]+$ && "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || {
        fail "Native semantic proof requires explicit GitHub source/run/attempt identity"; return 1;
    }
    NATIVE_PROOF_DIR="$ARTIFACT_DIR/native-proof"
    NATIVE_PROOF_GUEST="C:\\ProgramData\\wootc-native-proof-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
    NATIVE_PROOF_TASK="wootc-native-proof-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
    python3 "$SCRIPT_DIR/native-proof.py" init "$NATIVE_PROOF_DIR" "$NATIVE_PACKAGE_DIR" || return 1
    native_proof_stage_observer || return 1
    native_proof_schedule install
}

native_proof_capture_linux() {
    native_proof_enabled || return 0
    # This command must succeed while the installed Phase-2 Linux is current.
    local script
    script=$(cat "$SCRIPT_DIR/native-proof-linux.py") || return 1
    qga_call exec /usr/bin/python3 -c "$script" "$GITHUB_RUN_ID" "$GITHUB_RUN_ATTEMPT" "$GITHUB_SHA" \
        > "$NATIVE_PROOF_DIR/installed-boot-observation.json" \
        2> "$NATIVE_PROOF_DIR/linux-observer.stderr"
}

# True when a read-only poll ended with <rc> because the call never reached the
# guest or ran out of time. That is not the observer's error: ask again (#223).
native_proof_poll_missed() {
    [ "$1" -eq "${WOOTC_QGA_TRANSPORT_EXIT:-42}" ] || [ "$1" -eq 124 ]
}

native_proof_capture_return() {
    native_proof_enabled || return 0
    [ -s "$NATIVE_PROOF_DIR/installed-boot-observation.json" ] || { fail "Native proof lacks prior Linux observation"; return 1; }
    gui_wait_interactive_session || return 1
    native_proof_observe_return install-confirmation installed-boot-summary windows-return
}

# What the engine says about the first boot now, in a few words. `status` makes
# the same check of the first-boot evidence as the app and gives its reason on
# stderr. Read-only, asked once, and only for a failure that is already certain:
# it always returns 0.
native_proof_engine_status() {
    local rc=0 out errors="" stderr_text="" saved="$NATIVE_PROOF_DIR/status-at-timeout.txt"
    errors=$(mktemp) || { printf 'status was not asked: no temporary file'; return 0; }
    # shellcheck disable=SC2016
    out=$(WOOTC_QGA_CALL_TIMEOUT=120 qga_powershell '& cmd.exe /d /c "C:\wootc\wootc.exe status"; exit $LASTEXITCODE' 2> "$errors") || rc=$?
    stderr_text=$(tr -d '\0' < "$errors") || true
    rm -f "$errors" || true
    {
        local text
        text=$(printf 'exit code: %s\n--- stdout\n%s\n--- stderr\n%s\n' "$rc" "$out" "$stderr_text" | python3 "$WOOTC_SAFE_LOG") ||
            text="exit code: $rc (text withheld: redaction failed)"
        printf '%s\n' "$(wootc_redact_fixture_password "$text")" > "$saved"
    } 2>/dev/null || true
    if native_proof_poll_missed "$rc"; then
        printf 'status did not answer'
    elif [ "$rc" -ne 0 ]; then
        printf 'exit %s: %s' "$rc" "$(wootc_safe_reason <<<"${stderr_text:-$out}")"
    elif grep -q '"state"[[:space:]]*:[[:space:]]*"healthy"' <<<"$out" &&
        grep -q '"verdict"[[:space:]]*:[[:space:]]*"verified"' <<<"$out"; then
        printf 'verified'
    else
        printf 'exit 0, but no verified first boot: %s' "$(wootc_safe_reason <<<"$out")"
    fi
}

native_proof_observe_return() {
    # Windows has just booted, and its guest agent can stall for minutes. In run
    # 51390983648 9 of 40 polls were missed while the app was still connecting to
    # its engine. A slow guest is the likely cause, not a proven one. So open the
    # app only when the guest answers promptly. Read-only; it returns 0 with a
    # warning when its budget ends.
    qga_wait_settled 600
    native_proof_schedule return || { fail "Native return observer could not be scheduled"; return 1; }
    # lib/standard-user.sh is loaded only on standard-account runs.
    if [ "${STANDARD_USER:-false}" = true ]; then
        standard_user_keyboard_launch wootc-e2e-return || { fail "Standard account: could not reopen the app from the Run box"; return 1; }
    fi
    local started waited deadline state journey suffix rc engine="" polls=0 missed=0
    started=$(date +%s)
    # The observer itself keeps trying for 20 minutes. It compiles its helper,
    # waits for the app and for two engine sessions, on a Windows that has just
    # booted. Each missed poll can cost 30 s of this wait. Keep it below the
    # observer's 20 minutes: the observer must still be looking when it ends.
    deadline=$(deadline_in 900)
    state=""
    while ! past_deadline "$deadline"; do
        # A standard account's reopened app asks for the administrator again.
        if [ "${STANDARD_USER:-false}" = true ]; then standard_user_answer_uac || true; fi
        polls=$((polls + 1))
        # 30 s: one stalled call must not use up a large part of the wait.
        state=$(WOOTC_QGA_CALL_TIMEOUT=30 qga_powershell '$d="'"$NATIVE_PROOF_GUEST"'"; if (Test-Path "$d\return.error") { Get-Content "$d\return.error" -Raw; exit 1 }; if (Test-Path "$d\return.done") { "observed" }' 2>/dev/null) || {
            native_proof_poll_missed "$?" || { fail "Native return observer failed: $state"; return 1; }
            missed=$((missed + 1))
            state=""
        }
        [ "${state//$'\r'/}" = observed ] && break
        sleep 2
    done
    waited=$(( $(date +%s) - started ))
    if [ "${state//$'\r'/}" != observed ]; then
        # One last read: the observer can finish during a missed poll. If it
        # did not, return.state says what it still waits on. That goes into the
        # failure itself, because the CI annotation shows only that line.
        rc=0
        state=$(qga_powershell '$d="'"$NATIVE_PROOF_GUEST"'"; if (Test-Path "$d\return.error") { Get-Content "$d\return.error" -Raw; exit 1 }; if (Test-Path "$d\return.done") { "observed" } elseif (Test-Path "$d\return.state") { Get-Content "$d\return.state" -Raw } else { "no state written: the observer did not start its first look" }' 2>/dev/null) || rc=$?
        if [ "$rc" -ne 0 ]; then
            if native_proof_poll_missed "$rc"; then
                state="unknown, the guest agent did not answer"
            else
                fail "Native return observer failed: $state"; return 1
            fi
        fi
    fi
    state="${state//$'\r'/}"
    if [ "$state" != observed ]; then
        state="${state//$'\n'/ }"
        case "$state" in
            installed-boot-summary:*) engine="; engine status now: $(native_proof_engine_status)" || engine="" ;;
        esac
        fail "Native return UIA/framebuffer observation timed out after ${waited}s; the observer was waiting on: ${state:0:300} ($missed of $polls polls missed)$engine"; return 1
    fi
    info "Native return observer finished after $(( $(date +%s) - started ))s ($missed of $polls polls missed)"
    for journey in "$@"; do
        for suffix in uia.json observation.json png; do
            qga_read "$NATIVE_PROOF_GUEST\\$journey.$suffix" > "$NATIVE_PROOF_DIR/$journey.$suffix" || {
                fail "Native return evidence could not be read: $journey.$suffix"; return 1;
            }
        done
    done
    qga_read "$NATIVE_PROOF_GUEST\\windows-current-observation.json" > "$NATIVE_PROOF_DIR/windows-current-observation.json" || {
        fail "Native return evidence could not be read: windows-current-observation.json"; return 1;
    }
}

# #270/#276: Windows started after MokManager, before the first Linux boot.
# The logon task opens the app by itself; nothing here starts it. Wait for
# the app, check that it is the process the logon task opened ($2 is the
# storage root that holds the install state), then observe the Continue screen
# (UIA + framebuffer) and press Continue. The engine arms the one-shot and
# restarts Windows itself; nothing here touches BCD. $1 tells repeated
# attempts apart, so each has its own guest directory.
native_continue_capture() {
    local attempt="$1" root="$2" state opened engine record
    [[ "$RUN_ID" =~ ^[A-Za-z0-9_-]+$ && "$attempt" =~ ^[0-9]+$ && "$root" =~ ^[A-Za-z]:$ ]] || { fail "Unsafe harness run identity"; return 1; }
    # Local: a soak run's NATIVE_PROOF_* still belong to its own proof.
    local NATIVE_PROOF_DIR="$ARTIFACT_DIR/native-continue-$attempt"
    local NATIVE_PROOF_GUEST="C:\\ProgramData\\wootc-native-continue-$RUN_ID-$attempt"
    local NATIVE_PROOF_TASK="wootc-native-continue-$RUN_ID-$attempt"
    python3 "$SCRIPT_DIR/native-proof.py" summary-init "$NATIVE_PROOF_DIR" "$NATIVE_PACKAGE_DIR" "$RUN_ID" "$NATIVE_BUILD" || return 1
    native_proof_stage_observer || return 1
    native_proof_schedule continue || return 1
    local deadline prompts_before="${STANDARD_USER_PROMPTS:-0}" prompts_opened
    deadline=$(deadline_in 660)
    opened=""
    while ! past_deadline "$deadline"; do
        if [ "${STANDARD_USER:-false}" = true ]; then standard_user_answer_uac || true; fi
        state=$(qga_powershell '$d="'"$NATIVE_PROOF_GUEST"'"; if (Test-Path "$d\continue.error") { Get-Content "$d\continue.error" -Raw; exit 1 }' 2>/dev/null) || {
            native_proof_poll_missed "$?" || { fail "Native Continue observer failed: $state; $(native_continue_diagnose "$root")"; return 1; }
            state=""
        }
        opened=$(qga_read "$NATIVE_PROOF_GUEST\\opened.json" 2>/dev/null | tr -d '\r' || true)
        [ -n "$opened" ] && break
        sleep 5
    done
    printf '%s\n' "$opened" > "$NATIVE_PROOF_DIR/opened.json"
    if record=$(native_continue_record_path "$root"); then
        engine=$(qga_read "$record" 2>/dev/null | tr -d '\r' || true)
    else
        engine="no profile found for the standard account"
    fi
    printf '%s\n' "$engine" > "$NATIVE_PROOF_DIR/logon-open.json"
    if native_continue_opened_by_logon "$opened" "$engine"; then
        product_pass mok-app-opened-itself "After MokManager the logon task opened the app by itself; the harness started nothing (#276)"
    else
        product_fail "After MokManager the app did not open by itself (observer: '$(head -c 300 <<<"$opened")'; logon record: '$(head -c 300 <<<"$engine")'; $(native_continue_diagnose "$root"))"
        return 1
    fi
    # A standard account: the app is open and Continue is not pressed yet.
    prompts_opened="${STANDARD_USER_PROMPTS:-0}"
    qga_powershell 'New-Item -ItemType File -Path "'"$NATIVE_PROOF_GUEST"'\continue.go" -Force | Out-Null' >/dev/null || return 1
    deadline=$(deadline_in 300)
    state=""
    while ! past_deadline "$deadline"; do
        if [ "${STANDARD_USER:-false}" = true ]; then standard_user_answer_uac || true; fi
        state=$(qga_powershell '$d="'"$NATIVE_PROOF_GUEST"'"; if (Test-Path "$d\continue.error") { Get-Content "$d\continue.error" -Raw; exit 1 }; if (Test-Path "$d\continue.done") { "observed" }' 2>/dev/null) || {
            native_proof_poll_missed "$?" || { fail "Native Continue observer failed: $state"; return 1; }
            state=""
        }
        [ "${state//$'\r'/}" = observed ] && break
        sleep 2
    done
    [ "${state//$'\r'/}" = observed ] || { fail "Native Continue screen was not observed"; return 1; }
    # The observer saves the screen before it presses Continue, but the
    # restart can still win this copy; the boot verdict owns the run.
    local suffix
    for suffix in uia.json observation.json png; do
        qga_call read "$NATIVE_PROOF_GUEST\\first-boot-continue.$suffix" > "$NATIVE_PROOF_DIR/first-boot-continue.$suffix" \
            || warn "Could not copy first-boot-continue.$suffix before the restart"
    done
    # The engine restarts Windows a few seconds after Continue. Keep what the
    # screen said until then; a refusal is read here, not guessed later.
    deadline=$(deadline_in 240)
    while ! past_deadline "$deadline"; do
        if [ "${STANDARD_USER:-false}" = true ]; then standard_user_answer_uac || true; fi
        if ! qga_probe; then
            [ "${STANDARD_USER:-false}" = true ] || return 0
            standard_user_continue_verdict "$prompts_before" "$prompts_opened"
            return
        fi
        # A failed or empty read keeps what an earlier one saved.
        local status_file="$NATIVE_PROOF_DIR/continue-status.txt"
        if qga_call read "$NATIVE_PROOF_GUEST\\continue-status.txt" > "$status_file.new" 2>/dev/null \
            && [ -s "$status_file.new" ]; then
            mv -f "$status_file.new" "$status_file"
        fi
        rm -f "$status_file.new"
        sleep 5
    done
    # The counts up to here are measured, so record them. No verdict passes.
    if [ "${STANDARD_USER:-false}" = true ]; then
        standard_user_prompts_record reopen "$((prompts_opened - prompts_before))" \
            continue "$((${STANDARD_USER_PROMPTS:-0} - prompts_opened))"
        standard_user_prompts_notice
    fi
    local said observer_error
    said=$(tr -d '\r' 2>/dev/null < "$NATIVE_PROOF_DIR/continue-status.txt" | tail -3) || said=""
    observer_error=$(qga_read "$NATIVE_PROOF_GUEST\\continue.error" 2>/dev/null | tr -d '\r' | tr '\n' ' ') || observer_error=""
    if [ "${STANDARD_USER:-false}" = true ]; then vm_screendump standard-user-continue-no-restart || true; fi
    fail "Windows did not restart after Continue; the screen said: ${said:-nothing was recorded}${observer_error:+; observer error: ${observer_error:0:500}}"
    return 1
}

# Where the logon-open.json of this run is; $1 is the storage root. For an
# administrator the engine writes it in the state directory. A standard account
# cannot write there: its app writes the record in its own local app data, so
# the path comes from that account's profile and never falls back to the other.
native_continue_record_path() {
    local root="$1" profile
    if [ "${STANDARD_USER:-false}" != true ]; then
        printf '%s\n' "$root\\wootc\\install\\logon-open.json"
        return 0
    fi
    [[ "${STANDARD_USER_SID:-}" =~ ^S-1-5-21-[0-9-]+$ ]] || return 1
    profile=$(qga_powershell '(Get-ItemProperty -LiteralPath "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\'"$STANDARD_USER_SID"'" -ErrorAction Stop).ProfileImagePath' 2>/dev/null | tr -d '\r\n') || return 1
    [[ "$profile" =~ ^[A-Za-z]:\\. ]] || return 1
    printf '%s\n' "$profile\\AppData\\Local\\wootc\\logon-open.json"
}

# Why the app did not open at logon, in one line for the failure itself: how
# the two logon tasks ended and what the startup task told the account. It only
# reads, keeps the full answer in the artifacts, and never fails: the caller
# reports the failure. $1 is the storage root.
native_continue_diagnose() {
    local root="$1" out
    out=$(WOOTC_QGA_CALL_TIMEOUT=60 qga_powershell '$ErrorActionPreference = "Stop"
foreach ($name in "wootc-recovery-prompt","wootc-logon-open") {
    try {
        $info = Get-ScheduledTask -TaskName $name -TaskPath "\" | Get-ScheduledTaskInfo
        $ran = "never"
        if ($info.LastRunTime) { $ran = $info.LastRunTime.ToUniversalTime().ToString("o") }
        Write-Output "task ${name}: LastTaskResult=$($info.LastTaskResult) LastRunTime=$ran"
    } catch { Write-Output "task ${name}: absent or unreadable" }
}
$path = "'"$root"'\wootc\install\logon-status.json"
if (-not (Test-Path -LiteralPath $path)) { Write-Output "logon-status.json: absent" } else {
    try {
        $status = Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
        Write-Output "logon-status.json: verdict=$($status.verdict) canContinue=$($status.canContinue) writtenAt=$($status.writtenAt)"
    } catch { Write-Output "logon-status.json: unreadable" }
}' 2>&1) || out+=$'\n(the guest did not finish this diagnostic)'
    out="${out//$'\r'/}"
    { printf '%s\n' "$out" > "$NATIVE_PROOF_DIR/logon-diagnostic.txt"; } 2>/dev/null || true
    out="${out//$'\n'/; }"
    printf '%s' "${out:0:500}"
}

# True when the app the observer saw is the process the logon task opened:
# both records name one process ID, and the observer saw the app. $1 is the
# observer's opened.json, $2 the logon-open.json (native_continue_record_path).
native_continue_opened_by_logon() {
    python3 -c 'import json,sys
try:
    seen, engine = json.loads(sys.argv[1]), json.loads(sys.argv[2])
except ValueError:
    sys.exit(1)
pid = seen.get("processId")
sys.exit(0 if isinstance(pid, int) and pid > 0 and engine.get("processId") == pid
         and str(engine.get("path", "")).lower() == str(seen.get("processPath", "")).lower() else 1)' "$1" "$2"
}

native_proof_cleanup() {
    [ -n "${NATIVE_PROOF_GUEST:-}" ] || return 0
    # Only this run's exact observer command line/task, no broad process kill.
    qga_powershell '$d="'"$NATIVE_PROOF_GUEST"'"; foreach ($mode in "install","return") { $errorFile=Join-Path $d ($mode+".error"); if (Test-Path -LiteralPath $errorFile) { Write-Output ($mode+" observer error:"); Get-Content -LiteralPath $errorFile -Raw } }; Get-CimInstance Win32_Process -Filter "Name = '\''powershell.exe'\''" | Where-Object { $_.CommandLine -like ("*" + $d + "\observer.ps1*") } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }; cmd.exe /d /c "schtasks /Delete /TN '"$NATIVE_PROOF_TASK"' /F 2>&1" | Out-Null' >> "$NATIVE_PROOF_DIR/observer-cleanup.log" 2>&1 || true
}

native_proof_finalize() {
    native_proof_enabled || return 0
    python3 "$SCRIPT_DIR/native-proof.py" assemble "$NATIVE_PROOF_DIR" || { fail "Native semantic proof failed strict ledger validation"; return 1; }
    if [ -n "${GITHUB_ENV:-}" ]; then
        printf 'NATIVE_PROOF_DIR=%s\n' "$NATIVE_PROOF_DIR" >> "$GITHUB_ENV"
    fi
    native_proof_cleanup
}

# Native non-soak runs still observe the real summary. Their harness run ID is
# kept as-is; no invented GitHub run/attempt and no soak artifact is emitted.
native_summary_capture() {
    [[ "$RUN_ID" =~ ^[A-Za-z0-9_-]+$ ]] || { fail "Unsafe harness run identity"; return 1; }
    NATIVE_PROOF_DIR="$ARTIFACT_DIR/native-summary"
    NATIVE_PROOF_GUEST="C:\\ProgramData\\wootc-native-summary-$RUN_ID"
    NATIVE_PROOF_TASK="wootc-native-summary-$RUN_ID"
    python3 "$SCRIPT_DIR/native-proof.py" summary-init "$NATIVE_PROOF_DIR" "$NATIVE_PACKAGE_DIR" "$RUN_ID" "$NATIVE_BUILD" || {
        fail "Native installed summary: the proof record could not be created"; return 1;
    }
    native_proof_stage_observer || { fail "Native installed summary: the observer could not be staged in Windows"; return 1; }
    # No identity probe of its own here: the session gate asks until its
    # deadline and names its refusal. A single 5 s probe in front of it
    # would end the run without a word when it was missed, before the
    # BitLocker cell's second boot (#223).
    gui_wait_interactive_session || return 1
    native_proof_observe_return installed-boot-summary windows-return || return 1
    local rc=0 reason
    python3 "$SCRIPT_DIR/native-proof.py" summary "$NATIVE_PROOF_DIR" "$FIRSTBOOT_RECORD_FILE" \
        2> "$NATIVE_PROOF_DIR/summary-check.stderr" || rc=$?
    if [ "$rc" -ne 0 ]; then
        reason=$(wootc_safe_reason < "$NATIVE_PROOF_DIR/summary-check.stderr") || reason="no reason could be read"
        # 3: valid evidence shows a wrong fact in the app, a product verdict.
        # Any other code: the evidence cannot judge the app.
        if [ "$rc" -eq 3 ]; then
            product_fail "Native installed summary differs from independently observed Linux: $reason"
        else
            fail "Native installed summary could not be judged (exit $rc): $reason"
        fi
        return 1
    fi
    native_proof_cleanup
}
