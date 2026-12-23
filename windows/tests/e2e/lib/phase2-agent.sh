# shellcheck shell=bash
# Source-only: the guest agent during Phase 2's first boot (#112).
# Uses the QGA helpers of qga-transport.sh, and snapshot_serial, past_deadline,
# qga_wait_windows, qga_wait_screen, capture_vm_diagnostics, infra_fail,
# info, warn, PTY, PHASE2_BYTE0 and ARTIFACT_DIR of run-e2e.sh.

PHASE2_AGENT_RECONNECTS=0
PHASE2_AGENT_RECONNECT_RESULTS=""
FIRSTBOOT_EMERGENCY=false

# phase2_settle_wait <deadline> — waits until wootc-boot-hold reports the first
# boot settled (FIRSTBOOT_SETTLED=true), Windows answers, or the deadline
# passes. FIRSTBOOT_HOLD keeps the last answer. After 180 s in which neither
# Linux nor Windows answered it runs one qga_reconnect_cycle and polls on, at
# most twice: an image may restart once here, which can wedge the channel again.
# When the serial shows the latest Phase-2 boot in emergency mode, no agent will
# ever answer: FIRSTBOOT_EMERGENCY=true, and the wait ends at once.
phase2_settle_wait() {
    local deadline="$1" quiet_since rc
    # A cycle takes up to about 66 s; one that starts later outlasts the wait.
    local quiet_limit=180 max_cycles=2 cycle_secs=70
    FIRSTBOOT_SETTLED=false
    FIRSTBOOT_HOLD=""
    FIRSTBOOT_EMERGENCY=false
    quiet_since=$(date +%s)
    while ! past_deadline "$deadline"; do
        rc=0
        FIRSTBOOT_HOLD=$(WOOTC_QGA_CALL_TIMEOUT=20 qga_call exec /bin/sh -c \
            'cat /var/lib/wootc/boot-hold.json 2>/dev/null; echo; systemctl is-system-running 2>/dev/null || true' \
            2>/dev/null) || { rc=$?; FIRSTBOOT_HOLD=""; }
        if grep -q '"released": true' <<<"$FIRSTBOOT_HOLD"; then
            # shellcheck disable=SC2034  # read by run-e2e.sh
            FIRSTBOOT_SETTLED=true
            return 0
        fi
        snapshot_serial || true
        # An image that restarts itself here asks for the disk passphrase again.
        if [ "${LUKS_INSTALL:-false}" = true ]; then luks_unlock_poll; fi
        if phase2_latest_boot_emergency; then
            FIRSTBOOT_EMERGENCY=true
            return 0
        fi
        if [ -z "$FIRSTBOOT_HOLD" ] && qga_windows_probe; then
            return 0
        fi
        if [ "$rc" -eq 0 ]; then
            quiet_since=$(date +%s)
        elif [ "$PHASE2_AGENT_RECONNECTS" -lt "$max_cycles" ] \
            && [ $(( $(date +%s) - quiet_since )) -ge "$quiet_limit" ] \
            && [ $(( $(date +%s) + cycle_secs )) -le "$deadline" ]; then
            PHASE2_AGENT_RECONNECTS=$((PHASE2_AGENT_RECONNECTS + 1))
            if qga_reconnect_cycle; then rc=recovered; else rc=no-answer; fi
            PHASE2_AGENT_RECONNECT_RESULTS+="${PHASE2_AGENT_RECONNECT_RESULTS:+,}$rc"
            quiet_since=$(date +%s)
        fi
        sleep 10
    done
}

# phase2_windows_return_recover: the first wait for Windows after Phase 2 ran
# out (#223). Keeps a screen, which qga_wait_windows takes only after 900 s,
# then reopens the agent channel once and asks for Windows once more. Never
# resets the VM: Windows may be starting. Succeeds only on a positive Windows
# identity.
phase2_windows_return_recover() {
    local why="one reconnect did not bring the guest agent back"
    qga_wait_screen 600 || true
    if qga_reconnect_cycle; then
        if WOOTC_WINDOWS_WAIT_REPORT=warn qga_wait_windows 300; then
            warn "return to Windows after Phase 2: Windows answered only after a guest-agent reconnect"
            return 0
        fi
        why="the guest agent channel reopened, but Windows did not identify itself in 300 s more"
    fi
    capture_vm_diagnostics || true
    infra_fail "return to Windows after Phase 2: no positive Windows identity within 600 s; $why"
    return 1
}

# The serial since the Phase-2 one-shot, without colour codes, control
# characters or non-ASCII bytes.
phase2_serial() {
    tail -c +"$((PHASE2_BYTE0 + 1))" "$PTY" 2>/dev/null \
        | LC_ALL=C sed -E $'s/\x1b(\\[[0-9;?]*[A-Za-z]|\\(B)//g' \
        | LC_ALL=C tr -cd '\n\40-\176' || true
}

phase2_kernel_boots() {
    phase2_serial | grep -c 'Command line: BOOT_IMAGE=/EFI/wootc/phase2-vmlinuz' || true
}

# Whether the latest Phase-2 kernel boot on the serial reached emergency mode.
phase2_latest_boot_emergency() {
    phase2_serial | awk '
        /Command line: BOOT_IMAGE=\/EFI\/wootc\/phase2-vmlinuz/ { boot = 1; hit = 0; next }
        boot && /Entering emergency mode|Reached target emergency\.target/ { hit = 1 }
        END { exit !hit }'
}

# phase2_boot_<n>_ostree=<path> for each Phase-2 kernel boot: the same path
# before and after a restart that changed kernel arguments is a stale menu.
phase2_ostree_paths() {
    phase2_serial | awk '
        /Command line: BOOT_IMAGE=\/EFI\/wootc\/phase2-vmlinuz/ {
            path = "none"
            for (i = 1; i <= NF; i++) if ($i ~ /^ostree=/) { path = substr($i, 8); break }
            printf "phase2_boot_%d_ostree=%s\n", ++boot, path
        }' | cut -c1-220
}

# Each message once: the console can show it with and without its `[ time]`.
phase2_unique_lines() {
    awk '{ key = $0; sub(/^ *(\[ *[0-9.]+\] *)?/, "", key) } !seen[key]++'
}

# The failure lines of the serial, in three shares, so that no other line can
# push out why the ESP sync refused. CI shows only the start of the record, so
# the refusals come first. A unit's audit and start/stop lines say nothing
# about the reason and are left out.
phase2_failure_lines() {
    local lines esp refusal='wootc-esp-sync: (prepare|write|prepare-menu|write-menu): '
    lines=$(phase2_serial | grep -E 'wootc-esp-sync|Failed to start|Dependency failed|Timed out|emergency|reboot: ' || true)
    esp=$(grep 'wootc-esp-sync' <<<"$lines" | phase2_unique_lines || true)
    {
        echo '--- serial: ESP sync refusals (last 6) ---'
        grep -E "$refusal" <<<"$esp" | tail -n 6 || true
        echo '--- serial: other ESP sync lines (last 4) ---'
        grep -vE "$refusal|audit[:(]|Start(ed|ing) |Stopp(ed|ing) " <<<"$esp" | tail -n 4 || true
        echo '--- serial: failures and restarts (last 12) ---'
        grep -v 'wootc-esp-sync' <<<"$lines" | tail -n 12 || true
    } | cut -c1-220
}

# phase2_agent_silent_record — writes what the host can see of a Phase 2 that
# did not settle, or whose agent never answered, to phase2-agent-silent.txt.
# Its first line names who answers now, because an unsettled boot can still
# have a live agent. It never stops the run.
phase2_agent_silent_record() {
    local record="$ARTIFACT_DIR/phase2-agent-silent.txt"
    local state=silent ping=no linux=no windows=no snapshot=ok
    if qga_probe; then ping=yes; state="ping-only"; fi
    if qga_linux_probe; then linux=yes; state=linux; fi
    if qga_windows_probe; then windows=yes; state=windows; fi
    if [ "$FIRSTBOOT_EMERGENCY" = true ]; then state=emergency; fi
    snapshot_serial || snapshot=failed
    {
        printf 'agent_state=%s\nqga_ping=%s\nlinux_identity=%s\nwindows_identity=%s\n' \
            "$state" "$ping" "$linux" "$windows"
        printf 'reconnect_cycles=%s\nreconnect_results=%s\n' \
            "$PHASE2_AGENT_RECONNECTS" "${PHASE2_AGENT_RECONNECT_RESULTS:-none}"
        printf 'serial_snapshot=%s\nphase2_kernel_boots=%s\n' "$snapshot" "$(phase2_kernel_boots)"
        phase2_ostree_paths || true
        phase2_failure_lines || true
        echo '--- serial: guest agent (last 12) ---'
        phase2_serial | grep -iE 'qemu-ga|qemu-guest-agent|guest_agent|virtio.ports|virtio_console' \
            | tail -n 12 | cut -c1-220 || true
        echo '--- serial: last 5 lines ---'
        phase2_serial | grep '[^ ]' | tail -n 5 | cut -c1-220 || true
    } > "$record" || { warn "Could not write $record"; return 0; }
    info "Phase 2 guest agent: $state; recorded in $record"
}
