# shellcheck shell=bash
# Configure(runtime executable, container name, guest client path) before use.
# Callbacks: info/warn/pass/step/infra_fail/note_flake, deadline_in/past_deadline,
# and wootc_phase_boundary. Existing timeout/reconnect environment knobs apply.
# Sourcing defines functions; it makes no guest request.
wootc_qga_configure() {
    [ "$#" -eq 3 ] && [ -n "$1" ] && [ -n "$2" ] && [ -n "$3" ] || return 2
    WOOTC_QGA_RUNTIME="$1"
    WOOTC_QGA_CONTAINER="$2"
    WOOTC_QGA_CLIENT="$3"
}
wootc_qga_valid_timeout() {
    case "$1" in ''|*[!0-9]*) return 2 ;; esac
    [ "$1" -gt 0 ] || return 2
}
WOOTC_QGA_TRANSPORT_EXIT=42
WOOTC_QGA_RECONNECT_ATTEMPTS="${WOOTC_QGA_RECONNECT_ATTEMPTS:-3}"
WOOTC_QGA_RECONNECT_SETTLE_S="${WOOTC_QGA_RECONNECT_SETTLE_S:-3}"

# `timeout` ends only the host side of `podman exec`. --deadline ends the client
# in the container too, so it cannot keep the single-client socket (#223).
qga_call() {
    local timeout_s="${WOOTC_QGA_CALL_TIMEOUT-60}"
    wootc_qga_valid_timeout "$timeout_s" || return 2
    local rc=0
    # `else rc=$?` is load-bearing (#39). Assigning rc AFTER the `fi`
    # captures the exit status of the IF STATEMENT, not of the command —
    # and an `if` whose condition failed with no else branch is itself
    # status 0. So the old form returned SUCCESS once every retry had
    # failed:
    #     f(){ for i in 1 2; do if false; then return 0; fi; rc=$?; done; return $rc; }
    #     f; echo $?   # -> 0
    # That made qga_probe/qga_wait able to print "[PASS] QGA available"
    # with no agent answering, and let failed PowerShell/file-write/exec
    # requests look successful — the project's dominant failure class,
    # status taken from a proxy instead of the real observable.
    # A budget above qga.py's own 60 s exec wait must reach qga.py too, or
    # the guest process is abandoned at 60 s while the budget runs on.
    local exec_args=()
    if [ "$timeout_s" -gt 60 ]; then exec_args=(--exec-timeout "$((timeout_s - 5))"); fi
    if timeout "$timeout_s" "${WOOTC_QGA_RUNTIME:?Configure QGA first}" exec "${WOOTC_QGA_CONTAINER:?Configure QGA first}" python3 "${WOOTC_QGA_CLIENT:?Configure QGA first}" --deadline "$timeout_s" "${exec_args[@]}" "$@"; then
        return 0
    else
        rc=$?
    fi
    return $rc
}


qga_call_retry() {
    local timeout_s="${WOOTC_QGA_CALL_TIMEOUT-60}"
    wootc_qga_valid_timeout "$timeout_s" || return 2
    local tries=3 rc=0 try
    if [ "$timeout_s" -le 5 ]; then tries=1; fi
    # shellcheck disable=SC2034
    for try in $(seq 1 $tries); do
        if timeout "$timeout_s" "${WOOTC_QGA_RUNTIME:?Configure QGA first}" exec "${WOOTC_QGA_CONTAINER:?Configure QGA first}" python3 "${WOOTC_QGA_CLIENT:?Configure QGA first}" --deadline "$timeout_s" "$@"; then
            return 0
        else
            rc=$?
        fi
        # Only retry transport errors (QGA never received the request) and
        # timeouts (ambiguous). Never retry a guest exit code — doing so
        # would replay side-effecting commands like shutdown, reboot, or
        # BCD mutation (#40).
        if [ "$rc" -ne "$WOOTC_QGA_TRANSPORT_EXIT" ] && [ "$rc" -ne 124 ]; then
            return $rc
        fi
        sleep 1
    done
    return $rc
}


qga_probe() {
    WOOTC_QGA_CALL_TIMEOUT=5 qga_call_retry ping >/dev/null 2>&1 || return 1
}


qga_reconnect_cycle() {
    local out rc=0
    warn "  QGA channel is not answering — ONE bounded reconnect cycle before any verdict"
    # Clients that outlived their `timeout` may still hold the single-client
    # socket. Reaping them is a prerequisite for the reopen, not an extra.
    timeout 5 "${WOOTC_QGA_RUNTIME:?Configure QGA first}" exec "${WOOTC_QGA_CONTAINER:?Configure QGA first}" pkill -f "$WOOTC_QGA_CLIENT" >/dev/null 2>&1 || true
    sleep 1
    out=$(timeout 60 "${WOOTC_QGA_RUNTIME:?Configure QGA first}" exec "${WOOTC_QGA_CONTAINER:?Configure QGA first}" python3 "${WOOTC_QGA_CLIENT:?Configure QGA first}" reconnect \
        --attempts "$WOOTC_QGA_RECONNECT_ATTEMPTS" \
        --settle "$WOOTC_QGA_RECONNECT_SETTLE_S" 2>&1) || rc=$?
    # An `x && y` tail would be the last status of this block under `set -e`,
    # and an empty $out would abort the whole run from inside the recovery path.
    if [ -n "$out" ]; then
        printf '%s\n' "$out" | sed 's/^/    reconnect: /'
    fi
    if [ "$rc" -eq 0 ]; then
        pass "  QGA channel RECOVERED — the stall was the channel, and it is back"
        return 0
    fi
    return 1
}


qga_channel_lost() {
    local where="$1"
    infra_fail "CLASSIFICATION: qga-channel-lost — the QGA channel died during $where"
    infra_fail "  QGA does NOT answer ping, and one bounded reconnect cycle did not bring the channel back."
    infra_fail "  This run has NO verdict on the product: the install may have finished, stalled or failed,"
    infra_fail "  and with the channel deaf the harness cannot tell — so it does not guess."
    note_flake "qga-channel-lost"
}


qga_wait() {
    local label="$1" budget="$2" deadline remaining pause
    wootc_qga_valid_timeout "$budget" || { infra_fail "Invalid QGA liveness deadline"; return 2; }
    step "Waiting for QGA liveness: $label..."
    deadline=$(( $(date +%s) + budget ))
    while [ "$(date +%s)" -lt "$deadline" ]; do
        remaining=$((deadline - $(date +%s)))
        [ "$remaining" -le 5 ] || remaining=5
        if WOOTC_QGA_CALL_TIMEOUT="$remaining" qga_call ping >/dev/null 2>&1; then
            pass "QGA available (identity unverified): $label"
            return 0
        fi
        remaining=$((deadline - $(date +%s)))
        [ "$remaining" -gt 0 ] || break
        pause=10
        [ "$remaining" -ge "$pause" ] || pause="$remaining"
        sleep "$pause"
    done
    infra_fail "QGA liveness unavailable for $label within the deadline"
    return 1
}
qga_wait_down() {
    local label="$1" budget="${2-120}" deadline remaining pause
    wootc_qga_valid_timeout "$budget" || { infra_fail "Invalid QGA departure deadline"; return 2; }
    deadline=$(( $(date +%s) + budget ))
    WOOTC_QGA_DEPARTURE=unknown
    wootc_phase_boundary
    while [ "$(date +%s)" -lt "$deadline" ]; do
        remaining=$((deadline - $(date +%s)))
        if qga_windows_probe "$remaining"; then
            WOOTC_QGA_DEPARTURE=windows
        else
            remaining=$((deadline - $(date +%s)))
            [ "$remaining" -gt 0 ] || break
            if qga_linux_probe "$remaining"; then
                WOOTC_QGA_DEPARTURE=linux
                info "Positive Linux identity observed before $label"
                return 0
            fi
            remaining=$((deadline - $(date +%s)))
            [ "$remaining" -gt 0 ] || break
            [ "$remaining" -le 5 ] || remaining=5
            if ! WOOTC_QGA_CALL_TIMEOUT="$remaining" qga_call ping >/dev/null 2>&1; then
                [ "$(date +%s)" -lt "$deadline" ] || break
                WOOTC_QGA_DEPARTURE=transport-unavailable
                info "QGA transport unavailable before $label; actual boot still requires observation"
                return 0
            fi
            WOOTC_QGA_DEPARTURE=unknown
        fi
        remaining=$((deadline - $(date +%s)))
        [ "$remaining" -gt 0 ] || break
        pause=5
        [ "$remaining" -ge "$pause" ] || pause="$remaining"
        sleep "$pause"
    done
    infra_fail "Windows departure could not be observed before $label (last: $WOOTC_QGA_DEPARTURE)"
    return 1
}

# Explicit host parser path; sourcing still performs no runtime/guest operation.
wootc_qga_boot_configure() {
    [ "$#" -eq 1 ] && [[ "$1" = /* ]] && [ -f "$1" ] || return 2
    WOOTC_QGA_BOOT_PARSER="$1"
}
# What the harness saw when it could not observe the guest (#1241). Appended,
# so each failure of a run stays. Without an artifact directory, no file.
qga_record_failure() {
    [ -n "${ARTIFACT_DIR:-}" ] || return 0
    local file="$ARTIFACT_DIR/qga-failures.log"
    { printf '=== %s (%s)\n' "$1" "$(date -u +%FT%TZ)"; shift; printf '%s\n' "$@"; } >> "$file" 2>/dev/null || return 0
    info "Guest observation evidence: $file"
}
# One bounded line from a file of guest or agent error text.
qga_error_line() {
    head -c 1000 "$1" 2>/dev/null | tr '\r\n' '  '
}
# Errors go to $WOOTC_QGA_OBSERVE_ERR when the caller sets it.
qga_windows_boot_observe() {
    local budget="$1" result receipt errors="${WOOTC_QGA_OBSERVE_ERR:-/dev/null}"
    wootc_qga_valid_timeout "$budget" || return 2
    [ "$budget" -le 5 ] || budget=5
    # shellcheck disable=SC2016
    result=$(WOOTC_QGA_CALL_TIMEOUT="$budget" qga_powershell '
$ErrorActionPreference = "Stop"
if ($env:OS -ne "Windows_NT") { throw "Expected Windows identity" }
$system = Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop
if ($null -eq $system.LastBootUpTime) { throw "Missing Windows boot observation" }
$bootTime = $system.LastBootUpTime.ToFileTimeUtc()
$record = @{ schemaVersion = 1; os = $env:OS; bootId = "$bootTime" }
$record | ConvertTo-Json -Compress -Depth 3
' 2>"$errors") || return $?
    receipt=$(printf '%s' "$result" | python3 "${WOOTC_QGA_BOOT_PARSER:?Configure Windows boot parser first}" 2>>"$errors") || {
        printf 'boot record refused: %q\n' "${result:0:500}" >> "$errors"; return 1;
    }
    printf '%s\n' "$receipt"
}
# Why a restart showed no new boot. The wait's timeout is the same for a Windows
# that did not boot and for a harness that cannot read it (#1198). Call it only
# after a failed qga_restart_windows: it diagnoses, and proves nothing.
# qga-silent does not say which of the two it is: read the screen and serial log.
qga_classify_reboot_failure() {
    local before="${WOOTC_QGA_REBOOT_BEFORE-}" observed
    if [ -z "$before" ]; then
        WOOTC_QGA_REBOOT_VERDICT=not-waited
    elif ! WOOTC_QGA_CALL_TIMEOUT=5 qga_call ping >/dev/null 2>&1 && ! qga_reconnect_cycle; then
        WOOTC_QGA_REBOOT_VERDICT=qga-silent
    elif observed=$(qga_windows_boot_observe 5); then
        if [ "$observed" = "$before" ]; then
            WOOTC_QGA_REBOOT_VERDICT=same-boot
        else
            WOOTC_QGA_REBOOT_VERDICT=new-boot-after-deadline
        fi
    elif qga_linux_probe 5; then
        WOOTC_QGA_REBOOT_VERDICT=linux
    else
        WOOTC_QGA_REBOOT_VERDICT=observation-failed
    fi
    info "Windows restart verdict: $WOOTC_QGA_REBOOT_VERDICT"
}
qga_wait_reboot() {
    local label="$1" before="${2-}" budget="${3-600}" deadline remaining observed pause errors
    [[ "$before" =~ ^[1-9][0-9]{8,18}$ ]] && wootc_qga_valid_timeout "$budget" || {
        infra_fail "Windows restart requires a successful pre-request boot observation"; return 2;
    }
    WOOTC_QGA_REBOOT_BEFORE="$before"
    WOOTC_QGA_LAST_IDENTITY="none"
    errors=$(mktemp "${TMPDIR:-/tmp}/wootc-qga-boot.XXXXXX") || errors=/dev/null
    deadline=$(( $(date +%s) + budget ))
    while [ "$(date +%s)" -lt "$deadline" ]; do
        remaining=$((deadline - $(date +%s)))
        : > "$errors"
        if observed=$(WOOTC_QGA_OBSERVE_ERR="$errors" qga_windows_boot_observe "$remaining"); then
            WOOTC_QGA_LAST_IDENTITY="bootId $observed"
            wootc_phase_boundary
            if [ "$observed" != "$before" ]; then
                pass "Windows new boot observed: $label"
                [ "$errors" = /dev/null ] || rm -f "$errors"
                return 0
            fi
        else
            WOOTC_QGA_LAST_IDENTITY="observation exit $?: $(qga_error_line "$errors")"
        fi
        remaining=$((deadline - $(date +%s)))
        [ "$remaining" -gt 0 ] || break
        pause=5
        [ "$remaining" -ge "$pause" ] || pause="$remaining"
        sleep "$pause"
    done
    [ "$errors" = /dev/null ] || rm -f "$errors"
    infra_fail "Windows new boot could not be observed for $label within the deadline"
    return 1
}
qga_restart_windows() {
    local label="$1" budget="${2-600}" deadline baseline_deadline remaining before requested pause
    local errors rc=0 reply
    WOOTC_QGA_REBOOT_BEFORE=""
    wootc_qga_valid_timeout "$budget" || { infra_fail "Invalid Windows restart deadline"; return 2; }
    deadline=$(( $(date +%s) + budget ))
    # One observation is capped at 5 s, and a busy guest (servicing just
    # stopped, a fixture account just repaired) can miss that once: runs
    # 44673333510 and 44699838765 refused their restart on a single miss.
    # Retry the read, as qga_wait_reboot does, for up to 60 s of the budget.
    # The restart itself is still requested at most once.
    baseline_deadline=$(( $(date +%s) + (budget < 60 ? budget : 60) ))
    wootc_phase_boundary
    until before=$(qga_windows_boot_observe "$((baseline_deadline - $(date +%s)))"); do
        remaining=$((baseline_deadline - $(date +%s)))
        pause=5
        [ "$remaining" -ge "$pause" ] || pause="$remaining"
        [ "$pause" -gt 0 ] || {
            infra_fail "Windows restart baseline is unknown; request refused: $label"; return 1;
        }
        sleep "$pause"
    done
    wootc_phase_boundary
    remaining=$((deadline - $(date +%s)))
    [ "$remaining" -gt 0 ] || { infra_fail "Windows restart deadline expired before request"; return 1; }
    [ "$remaining" -le 60 ] || remaining=60
    # One request only. Failure/timeout is ambiguous and must not be replayed.
    errors=$(mktemp "${TMPDIR:-/tmp}/wootc-qga-request.XXXXXX") || errors=/dev/null
    # shellcheck disable=SC2016
    requested=$(WOOTC_QGA_CALL_TIMEOUT="$remaining" qga_powershell '
$ErrorActionPreference = "Stop"
cmd.exe /d /c "shutdown.exe /a >NUL 2>&1"
shutdown.exe /r /t 1 /f
if ($LASTEXITCODE -ne 0) { throw "Windows restart request refused" }
Write-Output "windows-restart-requested"
' 2>"$errors") || rc=$?
    # %q keeps line ends and stray bytes of the reply readable.
    reply=$(printf '%q' "${requested:0:1000}")
    local request_evidence=("acknowledgment: $reply" "request exit: $rc" "request errors: $(qga_error_line "$errors")" "baseline: $before")
    [ "$errors" = /dev/null ] || rm -f "$errors"
    requested=$(printf '%s' "$requested" | tr -d '\r\n')
    if [ "$rc" -ne 0 ] || [ "$requested" != windows-restart-requested ]; then
        local what="restart request acknowledgment is unknown"
        [ "$rc" -eq 0 ] || what="restart request failed"
        qga_record_failure "$label: $what" "${request_evidence[@]}" "last Windows identity: bootId $before (the baseline; nothing is read after this)"
        infra_fail "Windows $what: $label"; return 1
    fi
    remaining=$((deadline - $(date +%s)))
    [ "$remaining" -gt 0 ] || {
        qga_record_failure "$label: deadline expired after request" "${request_evidence[@]}"
        infra_fail "Windows restart deadline expired after request"; return 1;
    }
    qga_wait_reboot "$label" "$before" "$remaining" || {
        rc=$?
        qga_record_failure "$label: new boot not observed" "${request_evidence[@]}" "last Windows identity: $WOOTC_QGA_LAST_IDENTITY"
        return "$rc"
    }
}


# GUI session callers invoke this callback by its configured name and pass the
# remaining deadline; direct callers use the default five-second budget.
# shellcheck disable=SC2120
qga_windows_probe() {
    local os probe_timeout="${1-5}" errors rc=0
    wootc_qga_valid_timeout "$probe_timeout" || return 2
    [ "$probe_timeout" -le 5 ] || probe_timeout=5
    errors=$(mktemp "${TMPDIR:-/tmp}/wootc-qga-probe.XXXXXX") || errors=/dev/null
    # shellcheck disable=SC2016 # PowerShell variable, not shell.
    os=$(WOOTC_QGA_CALL_TIMEOUT="$probe_timeout" qga_powershell '$env:OS' 2>"$errors") || rc=$?
    os=$(printf '%s' "$os" | tr -d '\r\n')
    # Kept for the failure evidence of a wait that ends without an identity.
    WOOTC_QGA_LAST_IDENTITY="qga exit $rc, answer $(printf '%q' "${os:0:100}"), errors: $(qga_error_line "$errors")"
    [ "$errors" = /dev/null ] || rm -f "$errors"
    [ "$rc" -eq 0 ] || return 1
    if [[ "$os" == Windows_NT ]]; then
        # A phase observed in the Linux guest cannot describe a Windows action.
        wootc_phase_boundary
        return 0
    fi
    return 1
}


qga_linux_probe() {
    local os budget="${1-5}"
    wootc_qga_valid_timeout "$budget" || return 2
    [ "$budget" -le 5 ] || budget=5
    os=$(WOOTC_QGA_CALL_TIMEOUT="$budget" qga_call exec /bin/sh -c 'uname -s' 2>/dev/null) || return 1
    os=$(printf '%s' "$os" | tr -d '\r\n')
    [[ "$os" == Linux ]]
}


p2_reboot_observe() {
    local budget="${WOOTC_E2E_P2_REBOOT_TRIES:-9}" poll="${WOOTC_E2E_P2_REBOOT_POLL_S:-5}" i
    # shellcheck disable=SC2034
    for i in $(seq 1 "$budget"); do
        if [ "$poll" -gt 0 ]; then sleep "$poll"; fi
        qga_probe || { echo down; return 0; }
        if qga_windows_probe; then echo windows; return 0; fi
    done
    if qga_linux_probe; then echo linux; else echo unknown; fi
}


qga_powershell() {
    qga_call powershell "$1" || return $?
}


qga_read() {
    qga_call_retry read "$1" || return $?
}



# Wait until the guest agent answers promptly several times in a row.
# A Windows 10 guest restored from the cached base answered the identity
# probe and then stopped answering QGA for a minute or more, again and again,
# for the first few minutes after boot (runs 48744462617, 48860901034,
# 48862698637). Every guest call in that window raced a 60 s budget. This
# gate waits that window out before the run's first side effects. It is
# read-only (`$env:OS` through guest-exec, the same probe as identity) and
# never fails the run: when the budget runs out it says why in an annotation
# and the calls' own budgets decide.
qga_wait_settled() {
    local budget="${1:-${WOOTC_E2E_SETTLE_TIMEOUT:-900}}"
    local need="${WOOTC_E2E_SETTLE_PROMPT:-6}" slow="${WOOTC_E2E_SETTLE_SLOW_S:-5}"
    local pause="${WOOTC_E2E_SETTLE_PAUSE_S:-10}"
    local started deadline streak=0 stalls=0 t0 elapsed os rc last="none" errors
    wootc_qga_valid_timeout "$budget" || return 2
    errors=$(mktemp "${TMPDIR:-/tmp}/wootc-qga-settle.XXXXXX") || errors=/dev/null
    started=$(date +%s)
    deadline=$((started + budget))
    while [ "$(date +%s)" -lt "$deadline" ]; do
        t0=$(date +%s)
        rc=0
        # shellcheck disable=SC2016 # PowerShell variable, not shell.
        os=$(WOOTC_QGA_CALL_TIMEOUT=30 qga_powershell '$env:OS' 2>"$errors") || { rc=$?; os=""; }
        elapsed=$(( $(date +%s) - t0 ))
        if [ "$(printf '%s' "$os" | tr -d '\r\n')" = Windows_NT ] && [ "$elapsed" -le "$slow" ]; then
            streak=$((streak + 1))
            if [ "$streak" -ge "$need" ]; then
                info "Guest agent settled: $need prompt answers in a row after $(( $(date +%s) - started ))s ($stalls slow or missed)"
                [ "$errors" = /dev/null ] || rm -f "$errors"
                return 0
            fi
        else
            streak=0
            stalls=$((stalls + 1))
            if [ "$rc" -ne 0 ]; then
                last="exit $rc after ${elapsed}s: $(wootc_safe_reason < "$errors")"
            elif [ "$elapsed" -gt "$slow" ]; then
                last="exit 0, slow answer after ${elapsed}s"
            else
                last="exit 0, the answer was not Windows_NT"
            fi
        fi
        if [ "$pause" -gt 0 ]; then sleep "$pause"; fi
    done
    [ "$errors" = /dev/null ] || rm -f "$errors"
    printf '::warning::Guest agent still slow after %ss (%s slow or missed answers; last: %s); continuing on the budgets of the calls\n' \
        "$budget" "$stalls" "$(wootc_annotation_field "$last" 400)"
    return 0
}
