# shellcheck shell=bash
# Source-only: opt-in fixture "the saved BitLocker key no longer opens the
# drive" (#1129), run-e2e.sh --bitlocker-stale-key with WOOTC_E2E_BITLOCKER=on.
#
# After the normal second Phase-2 boot has read the Windows file through the
# unlocked drive, the run returns to Windows and, in the throwaway VM only,
# replaces C:'s recovery password protector. The key the installed system
# saved is now stale. Linux must still start, must not mount C:, must log the
# failed unlock and must leave the saved key file alone, and Windows must
# start again. No recovery password, old or new, is read, printed or kept:
# only protector IDs, which are not secrets, leave the guest.
#
# Callers provide the run's QGA helpers, the result API, RUN_ID, ARTIFACT_DIR,
# deadline_in, past_deadline and step/info.

BITLOCKER_STALE_KEY_TOKEN='bitlkOpen failed'
# Stable fragments of the next steps wootc-mount-user-dirs logs with it.
BITLOCKER_STALE_KEY_INTACT_TOKEN='still on the Windows drive'
BITLOCKER_STALE_KEY_NEXT_TOKEN='current 48-digit BitLocker recovery key'
BITLOCKER_STALE_KEY_SAVE_TOKEN='save it as'
BITLOCKER_STALE_KEY_RESTART_TOKEN='and restart'
# Seconds to wait for Windows to leave before a Linux start is judged unobserved.
BITLOCKER_STALE_KEY_DEPARTURE_S="${BITLOCKER_STALE_KEY_DEPARTURE_S:-300}"

# bitlocker_stale_key_options_valid — the fixture needs the BitLocker axis.
bitlocker_stale_key_options_valid() {
    [ "${BITLOCKER_STALE_KEY:-false}" = true ] || return 0
    if [ "${WOOTC_E2E_BITLOCKER:-off}" != on ]; then
        echo "[FAIL] --bitlocker-stale-key needs the BitLocker axis on (WOOTC_E2E_BITLOCKER=on)" >&2
        return 1
    fi
}

# bitlocker_stale_key_scenario_valid <scenario> — only the full-cycle run
# reaches the second Phase-2 boot where the fixture runs; any other scenario
# ends earlier and could never emit the required assertion.
bitlocker_stale_key_scenario_valid() {
    [ "${BITLOCKER_STALE_KEY:-false}" = true ] || return 0
    if [ "${1:-}" != full-cycle ]; then
        echo "[FAIL] --bitlocker-stale-key only runs in the full-cycle scenario (this run is ${1:-unknown}); drop the flag or the other scenario option" >&2
        return 1
    fi
}

# bitlocker_stale_key_verdict <observations> — judges the fixture. The
# observations are lines of key=value, each value yes|no|unknown (key-hash:
# unchanged|changed|unknown; mount: absent|present|unknown):
#   protector-changed  the C: recovery protector ID was replaced
#   protected          C: is still protected after the replacement
#   linux-boot         Linux reached boot on the next start
#   mount              the unlocked Windows mount
#   journal-token      the passthrough journal shows the failed unlock
#   journal-guidance   and the next steps: files intact, save the current key
#   key-hash           the saved key file(s) in /etc/wootc, by hash
#   windows-boot       Windows started again
# Prints the reason. Returns 0 for a pass, 1 for a product failure, 2 when
# the fixture could not be set up or observed: never a pass.
bitlocker_stale_key_verdict() {
    local obs="$1" key value want
    local -A obsmap=()
    while IFS='=' read -r key value; do
        [ -n "$key" ] || continue
        obsmap[$key]="$value"
    done <<< "$obs"
    for key in protector-changed protected; do
        if [ "${obsmap[$key]:-unknown}" != yes ]; then
            echo "fixture not set up: $key=${obsmap[$key]:-unknown}"
            return 2
        fi
    done
    # A value that was observed and is wrong is a product failure, even when
    # other observations are missing: a Linux that did not start never gets
    # to produce them. Only then does a missing value make the run
    # inconclusive.
    for key in linux-boot mount journal-token journal-guidance key-hash windows-boot; do
        case "$key" in
            mount) want=absent ;;
            key-hash) want=unchanged ;;
            *) want=yes ;;
        esac
        value="${obsmap[$key]:-unknown}"
        if [ "$value" != unknown ] && [ "$value" != "$want" ]; then
            echo "$key=$value, expected $want"
            return 1
        fi
    done
    for key in linux-boot mount journal-token journal-guidance key-hash windows-boot; do
        if [ "${obsmap[$key]:-unknown}" = unknown ]; then
            echo "not observed: $key"
            return 2
        fi
    done
    echo "stale key handled: Linux booted without the Windows mount, logged the failed unlock, kept the key file, and Windows started again"
    return 0
}

# bitlocker_stale_key_key_hash — run in the Linux guest: one hash over the
# saved key file(s). Prints "none" when there is no file.
bitlocker_stale_key_key_hash() {
    # shellcheck disable=SC2016 # Runs in the guest.
    qga_call exec /bin/sh -c 'n=0; for f in /etc/wootc/bitlocker-key*; do [ -f "$f" ] && n=$((n+1)); done; if [ "$n" -eq 0 ]; then echo none; else for f in /etc/wootc/bitlocker-key*; do [ -f "$f" ] && sha256sum "$f"; done | sha256sum | cut -d" " -f1; fi' 2>/dev/null | tr -d '\r' | tail -1
}

# bitlocker_stale_key_hash_valid <value> — a SHA-256 hex digest; "none" and
# anything short or odd is not one.
bitlocker_stale_key_hash_valid() {
    [[ "${1:-}" =~ ^[0-9a-f]{64}$ ]]
}

# bitlocker_stale_key_hash_state <before> <after> — unchanged|changed|unknown.
# Unknown when either side is not a digest: no key file, or a failed read.
bitlocker_stale_key_hash_state() {
    if ! bitlocker_stale_key_hash_valid "${1:-}" || ! bitlocker_stale_key_hash_valid "${2:-}"; then
        echo unknown
    elif [ "$1" = "$2" ]; then
        echo unchanged
    else
        echo changed
    fi
}

# bitlocker_stale_key_baseline — while the second Phase-2 boot is up.
BITLOCKER_STALE_KEY_HASH_BEFORE=""
bitlocker_stale_key_baseline() {
    BITLOCKER_STALE_KEY_HASH_BEFORE=$(bitlocker_stale_key_key_hash || true)
    bitlocker_stale_key_hash_valid "$BITLOCKER_STALE_KEY_HASH_BEFORE" || BITLOCKER_STALE_KEY_HASH_BEFORE=""
    if [ -n "$BITLOCKER_STALE_KEY_HASH_BEFORE" ]; then
        info "BitLocker stale key: saved key file hash recorded before the change"
    else
        info "BitLocker stale key: no saved key file found to hash"
    fi
}

# bitlocker_stale_key_replace — in Windows: replace the recovery password
# protector of C:. Prints key=value lines; the new password is discarded in
# the guest and never reaches the output.
bitlocker_stale_key_replace() {
    local out old new oldset changed=no prot=unknown id
    # shellcheck disable=SC2016 # PowerShell variables.
    out=$(qga_powershell '$ErrorActionPreference="Stop"
try {
  $ids = { (Get-BitLockerVolume -MountPoint "C:").KeyProtector | Where-Object { $_.KeyProtectorType -eq "RecoveryPassword" } | ForEach-Object { $_.KeyProtectorId } }
  $old = @(& $ids)
  if ($old.Count -eq 0) { "stale-key error=no-recovery-protector" } else {
    foreach ($i in $old) { Remove-BitLockerKeyProtector -MountPoint "C:" -KeyProtectorId $i | Out-Null }
    Add-BitLockerKeyProtector -MountPoint "C:" -RecoveryPasswordProtector | Out-Null
    $new = @(& $ids)
    "old=" + ($old -join ";")
    "new=" + ($new -join ";")
    "protection=" + (Get-BitLockerVolume -MountPoint "C:").ProtectionStatus
  }
} catch { "stale-key error=replace-failed" }' 2>/dev/null | tr -d '\r') || out=""
    old=$(printf '%s\n' "$out" | sed -n 's/^old=//p' | head -1)
    new=$(printf '%s\n' "$out" | sed -n 's/^new=//p' | head -1)
    prot=$(printf '%s\n' "$out" | sed -n 's/^protection=//p' | head -1)
    old="${old,,}"
    oldset=";${old//[\{\}]/};"
    if [ -n "$old" ] && [ -n "$new" ]; then
        changed=yes
        for id in ${new//;/ }; do
            id="${id,,}"
            [[ "$id" =~ ^\{?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}?$ ]] || { changed=no; break; }
            id="${id//[\{\}]/}"
            case "$oldset" in *";$id;"*) changed=no; break ;; esac
        done
    fi
    printf 'protector-changed=%s\n' "$changed"
    case "$prot" in
        On|1) echo protected=yes ;;
        Off|0) echo protected=no ;;
        *) echo protected=unknown ;;
    esac
}

# bitlocker_stale_key_boot_linux <bcd-guid> — one Linux start. Prints
# linux-boot=yes|no|unknown.
bitlocker_stale_key_boot_linux() {
    local guid="$1" seen="" deadline
    qga_powershell "bcdedit --% /set {fwbootmgr} bootsequence $guid /addfirst" >/dev/null 2>&1 || true
    if ! qga_powershell "bcdedit --% /enum {fwbootmgr}" 2>/dev/null | tr -d '\r' | grep -qiF "$guid"; then
        echo linux-boot=unknown
        return 0
    fi
    qga_powershell 'cmd.exe /c "shutdown.exe /a >NUL 2>&1 & shutdown.exe /r /t 1 /f >NUL 2>&1"' >/dev/null 2>&1 || true
    # quiet: the fixture's verdict records this unobserved departure once.
    WOOTC_QGA_WAIT_DOWN_REPORT=quiet qga_wait_down "stale-key Linux boot" "$BITLOCKER_STALE_KEY_DEPARTURE_S" >/dev/null 2>&1 || { echo linux-boot=unknown; return 0; }
    deadline=$(deadline_in 600)
    while ! past_deadline "$deadline"; do
        if qga_linux_probe; then seen=linux; break; fi
        if qga_windows_probe; then seen=windows; break; fi
        sleep 10
    done
    case "$seen" in
        linux) echo linux-boot=yes ;;
        windows) echo linux-boot=no ;;
        *) echo linux-boot=unknown ;;
    esac
}

# bitlocker_stale_key_guidance — journal text on stdin. Prints yes only when
# the failed unlock is followed by all the next steps: the files are intact,
# and the user saves the current recovery key and restarts.
bitlocker_stale_key_guidance() {
    local journal
    journal=$(cat)
    printf '%s\n' "$journal" | grep -qF "$BITLOCKER_STALE_KEY_INTACT_TOKEN" || { echo no; return 0; }
    if printf '%s\n' "$journal" | grep -F "$BITLOCKER_STALE_KEY_NEXT_TOKEN" |
        grep -F "$BITLOCKER_STALE_KEY_SAVE_TOKEN" | grep -qF "$BITLOCKER_STALE_KEY_RESTART_TOKEN"; then
        echo yes
    else
        echo no
    fi
}

# bitlocker_stale_key_unit_state — in the Linux guest: wait up to about 120 s
# for wootc-passthrough.service to finish its run. QGA answers before the unit
# has run (it is not ordered after QGA), so an early read sees an empty
# journal. Prints active|failed|inactive (with an exit timestamp), or timeout
# when it never got there or could not be read.
bitlocker_stale_key_unit_state() {
    local out state
    # Same pattern as migration_check_phase2. Runs in the guest.
    # shellcheck disable=SC2016
    out=$(WOOTC_QGA_CALL_TIMEOUT=135 qga_call exec /bin/sh -c 'u=wootc-passthrough.service; for i in $(seq 1 40); do s=$(systemctl show -p ActiveState --value $u 2>/dev/null); case "$s" in active|failed) echo "UNIT_STATE=$s"; exit 0 ;; inactive) [ -n "$(systemctl show -p ExecMainExitTimestamp --value $u 2>/dev/null)" ] && { echo "UNIT_STATE=inactive"; exit 0; } ;; esac; sleep 3; done; echo "UNIT_STATE=timeout"' 2>/dev/null | tr -d '\r') || out=""
    state=$(printf '%s\n' "$out" | sed -n 's/^UNIT_STATE=//p' | tail -1)
    case "$state" in
        active|failed|inactive) echo "$state" ;;
        *) echo timeout ;;
    esac
}

# bitlocker_stale_key_observe_linux — in the Linux guest.
bitlocker_stale_key_observe_linux() {
    local mount journal after unit
    unit=$(bitlocker_stale_key_unit_state)
    # shellcheck disable=SC2016 # Runs in the guest.
    mount=$(qga_call exec /bin/sh -c 'if findmnt -n /run/wootc/bitlk-tmp >/dev/null 2>&1 || ls /dev/mapper/wootc-bitlk-* >/dev/null 2>&1 || findmnt -n -o SOURCE /home/wootc/Documents 2>/dev/null | grep -q "^/dev/mapper/wootc-bitlk-"; then echo mount=present; else echo mount=absent; fi; echo MOUNT_READ=complete' 2>/dev/null | tr -d '\r') || mount=""
    if printf '%s\n' "$mount" | grep -qx 'MOUNT_READ=complete'; then
        printf '%s\n' "$mount" | grep -E '^mount=(absent|present)$' | head -1
    else
        echo mount=unknown
    fi
    if [ "$unit" = timeout ]; then
        # The service never finished, or its state was unreadable: the
        # journal proves nothing either way. Inconclusive, not a product failure.
        info "BitLocker stale key: wootc-passthrough.service did not reach a final state; the journal is not judged"
        echo journal-token=unknown
        echo journal-guidance=unknown
        after=$(bitlocker_stale_key_key_hash || true)
        echo "key-hash=$(bitlocker_stale_key_hash_state "$BITLOCKER_STALE_KEY_HASH_BEFORE" "$after")"
        return 0
    fi
    journal=$(qga_call exec /bin/sh -c 'journalctl -b -u wootc-passthrough --no-pager 2>/dev/null; echo JOURNAL_READ=complete' 2>/dev/null | tr -d '\r') || journal=""
    if printf '%s\n' "$journal" | grep -qx 'JOURNAL_READ=complete'; then
        if printf '%s\n' "$journal" | grep -qF "$BITLOCKER_STALE_KEY_TOKEN"; then echo journal-token=yes; else echo journal-token=no; fi
        echo "journal-guidance=$(printf '%s\n' "$journal" | bitlocker_stale_key_guidance)"
    else
        echo journal-token=unknown
        echo journal-guidance=unknown
    fi
    after=$(bitlocker_stale_key_key_hash || true)
    echo "key-hash=$(bitlocker_stale_key_hash_state "$BITLOCKER_STALE_KEY_HASH_BEFORE" "$after")"
}

# bitlocker_stale_key_record <verdict-status> <reason> — one record per run:
# a pass, a product failure, or an inconclusive infrastructure failure.
bitlocker_stale_key_record() {
    case "$1" in
        0) product_pass bitlocker-stale-key "BitLocker stale key: $2" ;;
        1) product_fail "BitLocker stale key: $2" ;;
        *) infra_fail "BitLocker stale key: $2 (inconclusive, not a pass)" ;;
    esac
}

# bitlocker_stale_key_run <bcd-guid> <reset-command> — Windows is up after the
# second Phase-2 boot. Records the bitlocker-stale-key assertion once. Returns
# non-zero when the run cannot go on: the protector was not replaced, or
# Windows did not come back.
bitlocker_stale_key_run() {
    local guid="$1" reset="$2" obs="" replaced booted verdict rc=0 back=0
    step "BitLocker stale key: replacing C:'s recovery password protector (throwaway VM only) (#1129)"
    if ! qga_windows_probe; then
        infra_fail "BitLocker stale key: Windows is not answering; the protector was not replaced"
        return 1
    fi
    replaced=$(bitlocker_stale_key_replace)
    obs="$replaced"
    if ! printf '%s\n' "$replaced" | grep -qx 'protector-changed=yes' ||
        ! printf '%s\n' "$replaced" | grep -qx 'protected=yes'; then
        verdict=$(bitlocker_stale_key_verdict "$obs") || rc=$?
        bitlocker_stale_key_record "$rc" "$verdict"
        return 1
    fi
    info "BitLocker stale key: protector ID changed and C: is still protected"

    booted=$(bitlocker_stale_key_boot_linux "$guid")
    obs="$obs"$'\n'"$booted"
    if [ "$booted" = linux-boot=yes ]; then
        obs="$obs"$'\n'"$(bitlocker_stale_key_observe_linux)"
        WOOTC_QGA_CALL_TIMEOUT=5 qga_call exec /bin/sh -c 'systemctl reboot || systemctl reboot -ff' 2>/dev/null || true
        case "$(p2_reboot_observe)" in
            linux) "$reset" || true ;;
            *) ;;
        esac
    elif [ "$booted" = linux-boot=no ]; then
        info "BitLocker stale key: Windows answered instead of Linux"
    fi
    # The verdict alone decides the failure domain, so the wait only warns.
    if WOOTC_WINDOWS_WAIT_REPORT=warn qga_wait_windows 600; then
        obs="$obs"$'\n'"windows-boot=yes"
    else
        obs="$obs"$'\n'"windows-boot=no"
        back=1
    fi
    verdict=$(bitlocker_stale_key_verdict "$obs") || rc=$?
    bitlocker_stale_key_record "$rc" "$verdict"
    return "$back"
}
