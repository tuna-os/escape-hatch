# shellcheck shell=bash
# Source-only: Easy Anti-Cheat v2 readiness of the installed Bazzite (#112).
# Uses qga_call, step, info and warn of run-e2e.sh. The --set-kargs step also
# uses qga_windows_probe, qga_reconnect_cycle, phase2_latest_boot_emergency,
# snapshot_serial, deadline_in and past_deadline.

anticheat_header() {
    printf 'date=%s\nimage_ref=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1"
    printf 'escape_hatch_commit=%s\nescape_hatch_ref=%s\n' "${GITHUB_SHA:-unknown}" "${GITHUB_REF_NAME:-unknown}"
}

# anticheat_not_observed <image-ref> <reason> — the record of a check that
# could not be run at all. Like anticheat_observe, it never stops the run.
anticheat_not_observed() {
    {
        anticheat_header "$1"
        printf 'reason=%s\nanticheat_verdict=not_observed\n' "$2"
    } > "$ARTIFACT_DIR/anticheat.txt" || { warn "Could not write $ARTIFACT_DIR/anticheat.txt"; return 0; }
    warn "check-anticheat was not run: $2"
}

# The guest's kernel and firmware state. It only reads, so it can be repeated.
# shellcheck disable=SC2016  # expanded in the guest
ANTICHEAT_STATE_SCRIPT='
printf "kernel=%s\n" "$(uname -r)"
v=$(cat /proc/cmdline 2>/dev/null)
printf "cmdline=%s\n" "${v:-unreadable}"
sed -n "s/^\(OSTREE_VERSION\|IMAGE_VERSION\)=/os_release_&/p" /etc/os-release
if v=$(ls /sys/class/iommu 2>/dev/null); then v=${v:-none}; else v=unreadable; fi
printf "iommu=%s\n" "$(printf %s "$v" | tr "\n" " ")"
v=$(cat /sys/kernel/security/lockdown 2>/dev/null)
printf "lockdown=%s\n" "${v:-unreadable}"
v=$(mokutil --sb-state 2>/dev/null) || v=
case "$v" in
    "SecureBoot enabled"*|"SecureBoot disabled"*) ;;
    *) v=unreadable ;;
esac
printf "sb_state=%s\n" "$(printf %s "$v" | tr "\n" " ")"
v=$(od -An -tu1 -j4 -N1 /sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c 2>/dev/null | tr -d " ")
printf "efi_secureboot=%s\n" "${v:-unreadable}"
if v=$(dmesg 2>/dev/null); then
    v=$(printf "%s\n" "$v" | grep -iE "lockdown|locked down|secure ?boot" | head -n 40)
    printf "%s\n" "${v:-no lockdown or Secure Boot line}" | sed "s/^/dmesg: /"
else
    echo "dmesg: unreadable"
fi'

# The check itself, in a call of its own: the agent gives no output of a call
# that did not finish, so a recipe that hangs must not take the state with it.
# shellcheck disable=SC2016  # expanded in the guest
ANTICHEAT_RECIPE_SCRIPT='
echo "--- ujust check-anticheat ---"
timeout 240 ujust check-anticheat </dev/null 2>&1
printf "\nujust_exit=%s\n" "$?"'

# The guest's text without the colour codes that hide the [PASS] and [FAIL] labels.
anticheat_plain() {
    tr -d '\r' | sed -E $'s/\x1b(\\[[0-9;]*[A-Za-z]|\\(B)//g'
}

# anticheat_guest <seconds> <script> — runs a script in the guest; returns the
# agent's status.
anticheat_guest() {
    local out rc=0
    out=$(WOOTC_QGA_CALL_TIMEOUT="$1" qga_call exec /bin/sh -c "$2" 2>/dev/null) || rc=$?
    printf '%s\n' "$out" | anticheat_plain
    return "$rc"
}

anticheat_guest_state() { anticheat_guest 45 "$ANTICHEAT_STATE_SCRIPT"; }
anticheat_guest_recipe() { anticheat_guest 255 "$ANTICHEAT_RECIPE_SCRIPT"; }

# anticheat_observe <image-ref> [<firstboot-settled>] — runs
# `ujust check-anticheat` in the booted Phase-2 Linux and keeps the full output
# in $ARTIFACT_DIR/anticheat.txt. It never stops the run: the "Show EAC
# readiness" step of windows-e2e-hosted.yml reports the verdict, which is the
# last line of the record:
#   all_passed           the recipe finished and says that every check passed
#   requirements_failed  the recipe finished; anticheat_failed= names each one
#   not_observed         no complete result, so no claim either way
# The recipe exits 0 when requirements fail, so its exit status only says
# whether it finished. The result comes from its [FAIL] and summary lines.
# <firstboot-settled> is recorded when given: "no" marks a check that ran on a
# boot that never reported settled.
# The lines before the recipe's output say why its lockdown check failed (#735):
# cmdline= (is lockdown=integrity there?), lockdown= (the active mode is in
# brackets), sb_state= (mokutil), efi_secureboot= (the firmware variable, 1 is
# on) and dmesg: (the kernel's own lockdown and Secure Boot lines). A value that
# the guest could not read is "unreadable", never an error text or an empty value.
# iommu= lists the IOMMUs that the guest kernel uses, or "none" (#734). With
# "none", the recipe's IOMMU check measured the VM and not the install.
anticheat_observe() {
    local image_ref="$1" settled="${2:-}" record="$ARTIFACT_DIR/anticheat.txt" out recipe rc=0 recipe_rc=0 failed verdict=not_observed
    step "Easy Anti-Cheat v2: ujust check-anticheat on the installed system..."
    out=$(anticheat_guest_state) || rc=$?
    recipe=$(anticheat_guest_recipe) || recipe_rc=$?
    out+=$'\n'"$recipe"
    # A result needs both calls.
    [ "$rc" -ne 0 ] || rc=$recipe_rc
    # The requirement, with the first line of the recipe's explanation.
    failed=$(printf '%s\n' "$out" | awk '
        function flush() { if (name != "") print "anticheat_failed=" name; name = "" }
        name != "" && /^ +[^ ]/ { sub(/^ +/, ""); name = name ": " $0; flush(); next }
        { flush() }
        /^\[FAIL\] / { name = substr($0, 8) }
        END { flush() }')
    if [ "$rc" -eq 0 ] && grep -qx 'ujust_exit=0' <<<"$out"; then
        if [ -n "$failed" ]; then
            verdict=requirements_failed
        elif grep -qE '^All [0-9]+ checks passed' <<<"$out"; then
            verdict=all_passed
        fi
    fi
    {
        anticheat_header "$image_ref"
        [ -z "$settled" ] || printf 'firstboot_settled=%s\n' "$settled"
        printf '%s\n' "$out"
        [ "$rc" -eq 0 ] || printf 'qga_exit=%s\n' "$rc"
        [ -z "$failed" ] || printf '%s\n' "$failed"
        printf 'anticheat_verdict=%s\n' "$verdict"
    } > "$record" || { warn "Could not write $record"; return 0; }
    while IFS= read -r out; do
        info "check-anticheat: $out"
    done < "$record"
}

# ── The user step for lockdown (#735) ───────────────────────────────────────
# `ujust check-anticheat --set-kargs` and a restart, on the installed system.

# The system that has the machine after the extra restart: "windows" tells
# run-e2e.sh that there is no Linux left to restart.
ANTICHEAT_GUEST_OS=linux
ANTICHEAT_KARG=lockdown=integrity

# anticheat_value <key>: a state value from a record on stdin, first match. The
# output of the recipe comes after the marker and is never read as state.
anticheat_value() {
    awk -v key="$1=" '
        /^--- ujust check-anticheat ---$/ { exit }
        index($0, key) == 1 { print substr($0, length(key) + 1); exit }'
}

anticheat_has_karg() { [[ " $1 " == *" $ANTICHEAT_KARG "* ]]; }

# rpm_kargs <key>: the arguments of the default deployment as <key>=. The output
# of a command that failed is not the arguments: that is "unreadable" too.
# shellcheck disable=SC2016  # expanded in the guest
ANTICHEAT_RPM_KARGS='
rpm_kargs() {
    v=$(timeout 60 rpm-ostree kargs 2>/dev/null) || v=
    v=$(printf "%s\n" "$v" | tr "\n" " " | sed "s/ *$//")
    printf "%s=%s\n" "$1" "${v:-unreadable}"
}'

# shellcheck disable=SC2016  # expanded in the guest
ANTICHEAT_SET_KARGS_SCRIPT="$ANTICHEAT_RPM_KARGS"'
printf "y\n" | timeout 240 ujust check-anticheat --set-kargs 2>&1
printf "\nset_kargs_exit=%s\n" "$?"
rpm_kargs rpm_ostree_kargs'

# Let the new boot finish: the check and the return to Windows expect that.
# shellcheck disable=SC2016  # expanded in the guest
ANTICHEAT_SETTLE_SCRIPT="$ANTICHEAT_RPM_KARGS"'
v=$(timeout 240 systemctl is-system-running --wait 2>/dev/null)
printf "system_state=%s\n" "${v:-unreadable}"
rpm_kargs rpm_ostree_kargs_after'

# Point the one-shot next boot at the entry this boot came from, as
# wootc-mok-rearm does, and read it back: the next boot is Windows otherwise.
# shellcheck disable=SC2016  # expanded in the guest
ANTICHEAT_BOOTNEXT_SCRIPT='
number() {
    od -An -tx1 -j4 -N2 "/sys/firmware/efi/efivars/$1-8be4df61-93ca-11d2-aa0d-00e098032b8c" 2>/dev/null |
        awk "NF == 2 { printf \"%s%s\", toupper(\$2), toupper(\$1) }"
}
current=$(number BootCurrent)
[ -z "$current" ] || efibootmgr -q -n "$current" >/dev/null 2>&1
printf "boot_id_before=%s\n" "$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)"
printf "boot_current=%s\n" "$current"
printf "boot_next=%s\n" "$(number BootNext)"'

# anticheat_restart_wait <boot-id-before> <budget>: sets ANTICHEAT_RESTART to
#   restarted  a Linux agent answered with another boot ID (ANTICHEAT_BOOT_ID)
#   windows    Windows answered
#   emergency  the serial shows the new Linux boot in emergency mode
#   same-boot  at the deadline the old Linux still answered
#   silent     at the deadline nothing answered
# A restart can wedge the agent channel: after 180 s of silence it is reopened,
# at most twice. Never resets the machine.
anticheat_restart_wait() {
    local before="$1" deadline out quiet_since cycles=0
    ANTICHEAT_RESTART=silent
    ANTICHEAT_BOOT_ID=""
    deadline=$(deadline_in "$2")
    quiet_since=$(date +%s)
    while ! past_deadline "$deadline"; do
        out=$(WOOTC_QGA_CALL_TIMEOUT=10 qga_call exec /bin/sh -c \
            'uname -s; cat /proc/sys/kernel/random/boot_id' 2>/dev/null | tr -d '\r') || out=""
        if [[ "$out" =~ ^Linux$'\n'([0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12})$ ]]; then
            ANTICHEAT_BOOT_ID="${BASH_REMATCH[1]}"
            if [ "$ANTICHEAT_BOOT_ID" != "$before" ]; then ANTICHEAT_RESTART=restarted; return 0; fi
            ANTICHEAT_RESTART=same-boot
            quiet_since=$(date +%s)
        else
            ANTICHEAT_RESTART=silent
            if qga_windows_probe; then ANTICHEAT_RESTART=windows; return 0; fi
            snapshot_serial || true
            if phase2_latest_boot_emergency; then ANTICHEAT_RESTART=emergency; return 0; fi
            if [ "$cycles" -lt 2 ] && [ $(($(date +%s) - quiet_since)) -ge 180 ]; then
                cycles=$((cycles + 1))
                qga_reconnect_cycle || true
                quiet_since=$(date +%s)
            fi
        fi
        sleep 10
    done
}

# anticheat_state_after_restart <record>: sets ANTICHEAT_STATE to the guest's
# state. A call that is lost, or that answers without cmdline=, is written to
# the record as state_qga_exit= and repeated, at most 3 tries in all. The first
# lost call also reopens the agent channel. Returns the status of the last
# call. Sets ANTICHEAT_GUEST_OS=windows and stops when Windows answers instead.
anticheat_state_after_restart() {
    local try rc
    for try in 1 2 3; do
        rc=0
        ANTICHEAT_STATE=$(anticheat_guest_state) || rc=$?
        if [ "$rc" -eq 0 ] && [ -n "$(printf '%s\n' "$ANTICHEAT_STATE" | anticheat_value cmdline)" ]; then return 0; fi
        echo "state_qga_exit=$rc" >> "$1"
        if [ "$rc" -ne 0 ] && qga_windows_probe; then ANTICHEAT_GUEST_OS=windows; return "$rc"; fi
        [ "$try" -lt 3 ] || break
        if [ "$rc" -ne 0 ] && [ "$try" -eq 1 ]; then qga_reconnect_cycle || true; fi
        sleep 5
    done
    return "$rc"
}

# The steps of anticheat_set_kargs_observe. Sets its verdict and reason, and
# writes to its record.
anticheat_set_kargs_steps() {
    local settled="$1" reset="$2" first="$ARTIFACT_DIR/anticheat.txt" out rc=0 state_rc=0 before next kargs kargs_after cmdline lockdown
    if [ "$settled" != true ]; then reason="firstboot-not-settled"; return 0; fi
    case "$(tail -n 1 "$first" 2>/dev/null)" in
        anticheat_verdict=all_passed|anticheat_verdict=requirements_failed) ;;
        *) reason="first-check-incomplete"; return 0 ;;
    esac
    if [ "$(anticheat_value efi_secureboot < "$first")" != 1 ] \
        || [ "$(anticheat_value sb_state < "$first")" != "SecureBoot enabled" ]; then
        reason="secure-boot-not-on"
        return 0
    fi

    echo "--- ujust check-anticheat --set-kargs ---" >> "$record"
    out=$(WOOTC_QGA_CALL_TIMEOUT=330 qga_call exec /bin/sh -c "$ANTICHEAT_SET_KARGS_SCRIPT" 2>/dev/null) || rc=$?
    out=$(printf '%s\n' "$out" | anticheat_plain)
    printf '%s\n' "$out" >> "$record"
    [ "$rc" -eq 0 ] || echo "set_kargs_qga_exit=$rc" >> "$record"
    # The last match: the recipe's own output comes first.
    kargs=$(printf '%s\n' "$out" | sed -n 's/^rpm_ostree_kargs=//p' | tail -n 1)
    if [ -z "$kargs" ] || [ "$kargs" = unreadable ]; then reason="kargs-unreadable"; return 0; fi
    if ! anticheat_has_karg "$kargs"; then reason="karg-not-set"; return 0; fi

    echo "--- restart into Linux ---" >> "$record"
    out=$(WOOTC_QGA_CALL_TIMEOUT=30 qga_call exec /bin/sh -c "$ANTICHEAT_BOOTNEXT_SCRIPT" 2>/dev/null | tr -d '\r') || true
    printf '%s\n' "$out" >> "$record"
    before=$(printf '%s\n' "$out" | anticheat_value boot_id_before)
    next=$(printf '%s\n' "$out" | anticheat_value boot_next)
    if ! [[ "$next" =~ ^[0-9A-F]{4}$ ]] || [ "$next" != "$(printf '%s\n' "$out" | anticheat_value boot_current)" ]; then
        reason="bootnext-not-set"
    elif ! [[ "$before" =~ ^[0-9a-f-]{36}$ ]]; then
        reason="boot-id-unreadable"
    fi
    if [ -n "$reason" ]; then anticheat_clear_bootnext; return 0; fi
    # An orderly restart, never -ff: wootc-esp-sync-shutdown copies the new
    # arguments to the ESP menu on the way down. One attempt of at most 5 s: a
    # request that is still queued would restart the next system too.
    out=$(WOOTC_QGA_CALL_TIMEOUT=5 qga_call exec /bin/sh -c 'systemctl reboot 2>&1' 2>/dev/null | anticheat_plain) || true
    [ -z "$out" ] || printf '%s\n' "$out" >> "$record"
    # The menu copy may take 5 minutes of this (TimeoutStopSec of that unit).
    anticheat_restart_wait "$before" 900
    echo "restart=$ANTICHEAT_RESTART" >> "$record"
    case "$ANTICHEAT_RESTART" in
        restarted) echo "boot_id_after=$ANTICHEAT_BOOT_ID" >> "$record" ;;
        windows) ANTICHEAT_GUEST_OS=windows; reason="windows-answered"; return 0 ;;
        same-boot) anticheat_clear_bootnext; reason="linux-did-not-restart"; return 0 ;;
        emergency)
            # The serial names this Linux, so a reset cannot hit a Windows that
            # is starting. Its one-shot is spent: Windows is next.
            "$reset" >/dev/null 2>&1 || true
            echo guest_reset=yes >> "$record"
            ANTICHEAT_GUEST_OS=windows
            reason="emergency-after-restart"
            return 0 ;;
        *) reason="no-agent-after-restart"; return 0 ;;
    esac

    # Each call that is lost from here on leaves its status in the record.
    rc=0
    out=$(anticheat_guest 330 "$ANTICHEAT_SETTLE_SCRIPT") || rc=$?
    printf '%s\n' "$out" >> "$record"
    [ "$rc" -eq 0 ] || echo "settle_qga_exit=$rc" >> "$record"
    kargs_after=$(printf '%s\n' "$out" | anticheat_value rpm_ostree_kargs_after)
    anticheat_state_after_restart "$record" || state_rc=$?
    printf '%s\n' "$ANTICHEAT_STATE" >> "$record"
    if [ "$ANTICHEAT_GUEST_OS" = windows ]; then reason="windows-answered"; return 0; fi
    # Not after three lost calls: the recipe's limit is long. Its result is only
    # recorded; the verdict comes from the state.
    if [ "$state_rc" -eq 0 ]; then
        rc=0
        anticheat_guest_recipe >> "$record" || rc=$?
        [ "$rc" -eq 0 ] || echo "recipe_qga_exit=$rc" >> "$record"
    fi
    echo "--- previous boot: wootc-esp-sync, wootc-esp-sync-shutdown, ostree-finalize-staged ---" >> "$record"
    rc=0
    anticheat_guest 60 \
        'journalctl -b -1 -o short-monotonic --no-pager -u wootc-esp-sync -u wootc-esp-sync-shutdown -u ostree-finalize-staged 2>&1 | tail -100' \
        >> "$record" || rc=$?
    [ "$rc" -eq 0 ] || echo "journal_qga_exit=$rc" >> "$record"

    if [ "$state_rc" -ne 0 ]; then reason="state-call-failed"; return 0; fi
    cmdline=$(printf '%s\n' "$ANTICHEAT_STATE" | anticheat_value cmdline)
    lockdown=$(printf '%s\n' "$ANTICHEAT_STATE" | anticheat_value lockdown)
    if [ -z "$cmdline" ] || [ "$cmdline" = unreadable ]; then
        reason="cmdline-unreadable"
    elif ! anticheat_has_karg "$cmdline"; then
        # The boot menu lost it only if the deployment still has it. The value
        # from before the restart cannot say that: finalizing may have failed.
        if [ -z "$kargs_after" ] || [ "$kargs_after" = unreadable ]; then
            reason="kargs-unreadable-after-restart"
        elif anticheat_has_karg "$kargs_after"; then
            verdict=karg_lost
        else
            reason="karg-not-in-deployment"
        fi
    elif [ -z "$lockdown" ] || [ "$lockdown" = unreadable ]; then
        reason="lockdown-unreadable"
    elif [[ "$lockdown" == *"[integrity]"* ]]; then
        verdict=lockdown_on
    else
        verdict=karg_ignored
    fi
}

# Give the next boot back to the firmware's default, Windows.
anticheat_clear_bootnext() {
    WOOTC_QGA_CALL_TIMEOUT=30 qga_call exec /bin/sh -c 'efibootmgr -q -N' >/dev/null 2>&1 || true
}

# anticheat_set_kargs_observe <image-ref> <firstboot-settled> <reset-command> —
# takes the documented user step on the installed system and records in
# $ARTIFACT_DIR/anticheat-set-kargs.txt whether lockdown turns on. Call it in
# Linux, after anticheat_observe. That function's anticheat.txt is only read: it
# stays the record of the default install. Never stops the run itself. Leaves
# the machine in Linux with Windows next, or sets ANTICHEAT_GUEST_OS=windows. The
# exception is reason=no-agent-after-restart: that guest is left as it is, and
# the return to Windows in run-e2e.sh can then fail the run. The last line of the
# record is set_kargs_verdict=:
#   lockdown_on   the argument is in /proc/cmdline and [integrity] is active
#   karg_lost     after the restart it is in `rpm-ostree kargs` but not in
#                 /proc/cmdline: a product bug
#   karg_ignored  it is in /proc/cmdline but integrity is not active
#   not_observed  no result; the reason= line before it says why
anticheat_set_kargs_observe() {
    local record="$ARTIFACT_DIR/anticheat-set-kargs.txt" verdict=not_observed reason="" line
    step "Easy Anti-Cheat v2: ujust check-anticheat --set-kargs, then a restart into Linux..."
    # shellcheck disable=SC2034  # read by run-e2e.sh
    ANTICHEAT_GUEST_OS=linux
    anticheat_header "$1" > "$record" || { warn "Could not write $record"; return 0; }
    anticheat_set_kargs_steps "$2" "$3" || reason="${reason:-harness-error}"
    {
        [ -z "$reason" ] || printf 'reason=%s\n' "$reason"
        printf 'set_kargs_verdict=%s\n' "$verdict"
    } >> "$record" || warn "Could not write $record"
    while IFS= read -r line; do
        info "set-kargs: $line"
    done < "$record"
}
