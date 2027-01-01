# shellcheck shell=bash
# Source-only: "Remove Windows", stage 4 of "Replace Windows" (#35).
#
# After stage 3 (lib/linux-graduation.sh) left Windows booted with Linux in
# its own partitions, this:
#   1. starts the native entry and, in Linux, runs the same engine command
#      that the Linux app runs after its dialog, in E2E drive mode (no wait
#      for 3 boots and 24 hours): wootc-graduate remove-windows run --confirm;
#   2. restarts; from then on wootc-remove-windows.service continues on each
#      boot by itself (delete Windows, make /var, move /var in the initramfs,
#      grow root, clean up), restarting when a step needs it, exactly as on a
#      person's PC; the harness only waits for the stage record to say done;
#   3. holds the result to its claims (windows-removed, windows-removed-boot,
#      windows-removed-files, windows-removed-space), restarts once more and
#      checks that Linux comes back (no Windows to return to).
# Returns non-zero only when no Linux could be reached; every other failure
# is a recorded product failure. The run ends in Linux.
#
# Callers provide the run's QGA helpers, the result API, ARTIFACT_DIR,
# SCRIPT_DIR, RUN_ID and USERDATA_PATH, with Windows booted after stage 3.

RW_ENGINE=/var/usrlocal/bin/wootc-graduate

# rw_cancel_observe <file> — what an unconfirmed removal must not change.
rw_cancel_observe() {
    # shellcheck disable=SC2016  # expanded in the guest
    rw_linux_sh 'echo "cmdline=$(cat /proc/cmdline)"
s=$(findmnt -n -o SOURCE /sysroot 2>/dev/null || findmnt -n -o SOURCE /)
echo "gpt=$(sfdisk -J "/dev/$(lsblk -no PKNAME "$s" | head -1)" 2>/dev/null | tr -d "\n")"
if test -e /var/lib/wootc/remove-windows.json; then echo state=present; else echo state=absent; fi' > "$1" || true
}

# rw_cancel_check <bcd-guid> <storage-root> <reset-command> — the person does
# not confirm (#949, --interrupt-removal cancel). The engine runs as
# wootc-remove-windows.service would, without --confirm; then Windows and
# Linux must both still start, with every partition as it was. Starts and ends
# in the native Linux. Returns 1 when Windows could not be brought back, 2
# when the stage cannot continue (the failure is recorded).
rw_cancel_check() {
    local guid="$1" root="$2" reset="$3" rc=0 out
    local before="$ARTIFACT_DIR/remove-windows-cancel-before.txt" after="$ARTIFACT_DIR/remove-windows-cancel-after.txt"
    step "Remove Windows: a removal that is not confirmed must change nothing..."
    rw_cancel_observe "$before"
    out=$(rw_linux_sh "WOOTC_E2E_DRIVE=1 $RW_ENGINE remove-windows run --resume --e2e >/dev/null 2>&1; echo exit=\$?")
    vm_screendump windows-removal-cancelled-linux
    graduation_back_to_windows "Cancelled removal" "$reset" || return 1
    vm_screendump windows-removal-cancelled-windows
    if ! graduation_restart_into_linux "$guid" "$root"; then
        infra_fail "Cancelled removal: BCD bootsequence was not set to $guid"
        return 2
    fi
    qga_wait_down "Cancelled removal: back to Linux" 300 || return 1
    rw_wait_linux "Cancelled removal: back to Linux" 900 || { rc=$?; [ "$rc" -eq 2 ] && return 2; return 1; }
    rw_cancel_observe "$after"
    printf '%s\n' "$out" >> "$after"
    if out=$(python3 "$SCRIPT_DIR/remove-windows-check.py" cancelled "$before" "$after" \
            "$ARTIFACT_DIR/linux-graduation-room.json" 2>&1); then
        product_pass windows-removal-cancelled "Remove Windows: without a confirmation nothing changed, and Windows and Linux both started"
    else
        printf '%s\n' "$out" | sed 's/^/    cancelled: /'
        product_fail "Remove Windows: a removal that was not confirmed did not leave the system as it was"
    fi
}

# The harness's hold on the boot service (#949, power-loss): a drop-in that
# skips it while the marker exists. It is not part of the product. Without it
# the service would continue the removal on the first boot after the reset,
# before anything could be checked.
RW_HOLD_MARKER=/var/lib/wootc/e2e-hold-removal
RW_HOLD_DIR=/etc/systemd/system/wootc-remove-windows.service.d

# rw_hold_removal — installed before the confirmation, so that its sync
# flushes nothing that the engine writes afterwards.
rw_hold_removal() {
    rw_linux_sh "mkdir -p $RW_HOLD_DIR /var/lib/wootc \
&& printf '[Unit]\nConditionPathExists=!$RW_HOLD_MARKER\n' > $RW_HOLD_DIR/e2e-hold.conf \
&& : > $RW_HOLD_MARKER && systemctl daemon-reload && sync && echo hold=installed" | grep -qx 'hold=installed'
}

rw_release_removal() {
    rw_linux_sh "rm -f $RW_HOLD_MARKER $RW_HOLD_DIR/e2e-hold.conf && systemctl daemon-reload && sync && echo hold=released" | grep -qx 'hold=released'
}

# rw_power_observe <file> — rw_cancel_observe, and which boot and stage this
# is, after the boot has finished.
rw_power_observe() {
    rw_cancel_observe "$1"
    # shellcheck disable=SC2016  # expanded in the guest
    rw_linux_sh 'systemctl is-system-running --wait >/dev/null 2>&1
echo "boot_id=$(cat /proc/sys/kernel/random/boot_id)"
echo "stage=$(python3 -c '\''import json; print(json.load(open("/var/lib/wootc/remove-windows.json")).get("stage",""))'\'' 2>/dev/null)"
echo "held=$(systemctl show -p ConditionResult --value wootc-remove-windows.service)"' 600 >> "$1" || true
}

# rw_power_loss_check <bcd-guid> <storage-root> <reset-command> — the power
# fails during a confirmed removal (#949, --interrupt-removal power-loss).
# Starts after the confirmed engine command returned for its first restart,
# with the boot service held: the VM is hard-reset there, before the commit
# point (windows-deleted). Then Linux and Windows must both start, with every
# partition as it was. Ends in the native Linux with the hold removed, so the
# caller's restart continues the removal. Returns 1 when an operating system
# could not be brought back, 2 when the stage cannot continue (the failure is
# recorded).
rw_power_loss_check() {
    local guid="$1" root="$2" reset="$3" rc=0 out deadline boot now=""
    local before="$ARTIFACT_DIR/remove-windows-power-loss-before.txt"
    local after="$ARTIFACT_DIR/remove-windows-power-loss-after.txt"
    local returned="$ARTIFACT_DIR/remove-windows-power-loss-returned.txt"
    local room="$ARTIFACT_DIR/linux-graduation-room.json"
    step "Remove Windows: a power loss during the removal must leave both systems..."
    rw_power_observe "$before"
    boot=$(sed -n 's/^boot_id=//p' "$before")
    "$reset" || { infra_fail "Interrupted removal: the VM could not be reset"; return 2; }
    deadline=$(deadline_in 900)
    while ! past_deadline "$deadline"; do
        now=$(rw_linux_sh 'cat /proc/sys/kernel/random/boot_id' 10 || true)
        [ -n "$now" ] && [ "$now" != "$boot" ] && break
        if qga_windows_probe; then
            product_fail "Interrupted removal: Windows started after the reset, but Linux is first"
            return 2
        fi
        sleep 10
    done
    if [ -z "$now" ] || [ "$now" = "$boot" ]; then
        product_fail "Interrupted removal: no new Linux boot after the reset"
        return 1
    fi
    rw_power_observe "$after"
    vm_screendump windows-removal-power-loss-linux
    info "Interrupted removal: stage before the reset: $(sed -n 's/^stage=//p' "$before"), after: $(sed -n 's/^stage=//p' "$after")"
    out=$(python3 "$SCRIPT_DIR/remove-windows-check.py" interrupted "$before" "$after" "$room" 2>&1) || rc=$?
    [ -z "$out" ] || printf '%s\n' "$out" | sed 's/^/    interrupted: /'
    if [ "$rc" -eq 4 ]; then
        infra_fail "Interrupted removal: the interruption point was missed"
    else
        # Linux is first in BootOrder now: ask the firmware for Windows once.
        # shellcheck disable=SC2016  # expanded in the guest
        if ! rw_linux_sh 'n=$(efibootmgr -v | grep -iF '\''\efi\microsoft\boot\bootmgfw.efi'\'' | head -1 | cut -c5-8)
[ -n "$n" ] && efibootmgr -n "$n" >/dev/null && echo bootnext=ok' | grep -qx 'bootnext=ok'; then
            product_fail "Interrupted removal: no firmware entry could start Windows"
            return 2
        fi
        graduation_back_to_windows "Interrupted removal" "$reset" || return 1
        vm_screendump windows-removal-power-loss-windows
        if ! graduation_restart_into_linux "$guid" "$root"; then
            infra_fail "Interrupted removal: BCD bootsequence was not set to $guid"
            return 2
        fi
        qga_wait_down "Interrupted removal: back to Linux" 300 || return 1
        rw_wait_linux "Interrupted removal: back to Linux" 900 || { rc=$?; [ "$rc" -eq 2 ] && return 2; return 1; }
        rw_power_observe "$returned"
        out=$(python3 "$SCRIPT_DIR/remove-windows-check.py" interrupted "$before" "$returned" "$room" 2>&1) || rc=$?
        [ -z "$out" ] || printf '%s\n' "$out" | sed 's/^/    returned: /'
        if [ "$rc" -eq 0 ]; then
            product_pass windows-removal-power-loss "Remove Windows: after a power loss before the commit point, Linux and Windows both started with every partition as it was"
        else
            product_fail "Remove Windows: a power loss during the removal did not leave the system as it was"
        fi
    fi
    if ! rw_release_removal; then
        infra_fail "Interrupted removal: the hold on the boot service could not be removed"
        return 2
    fi
}

# rw_linux_sh <script> — run a shell script in the Linux guest as root.
rw_linux_sh() {
    WOOTC_QGA_CALL_TIMEOUT="${2:-120}" qga_call exec /bin/sh -c "$1" 2>/dev/null | tr -d '\r'
}

# rw_wait_linux <label> <seconds> — wait for a Linux agent (no Windows now).
rw_wait_linux() {
    local deadline
    deadline=$(deadline_in "$2")
    while ! past_deadline "$deadline"; do
        if qga_linux_probe; then return 0; fi
        if qga_windows_probe; then
            product_fail "$1: Windows started, but stage 4 puts Linux first"
            return 2
        fi
        sleep 10
    done
    infra_fail "$1: no Linux agent within $(($2 / 60)) minutes"
    return 1
}

rw_stage() {
    rw_linux_sh "python3 -c 'import json; print(json.load(open(\"/var/lib/wootc/remove-windows.json\")).get(\"stage\",\"\"))' 2>/dev/null"
}

remove_windows_check() {
    local guid="$1" root="$2" reset="${3:-}" out rc=0 stage="" deadline last=""
    step "Remove Windows: deleting Windows and giving its space to Linux (stage 4)..."
    if [ ! -s "$ARTIFACT_DIR/linux-graduation.json" ] \
        || ! python3 "$SCRIPT_DIR/linux-graduation-check.py" graduated \
            "$ARTIFACT_DIR/linux-graduation.json" "$ARTIFACT_DIR/linux-graduation-room.json" >/dev/null 2>&1; then
        product_fail "Remove Windows: stage 3 did not graduate, so stage 4 cannot run"
        return 0
    fi

    # On a BitLocker C:, Documents is a copy made at the first Linux boot
    # and never refreshed. A file the person saves in Windows after it must
    # reach Linux before Windows goes (#232): save one now, while Windows
    # runs, and rw_observe looks for it.
    if [ "${WOOTC_E2E_BITLOCKER:-off}" = on ]; then
        rw_seed_late_document || return 0
    fi

    # 1. Native boot, then the engine command of the dialog.
    if ! graduation_restart_into_linux "$guid" "$root"; then
        infra_fail "Remove Windows: BCD bootsequence was not set to $guid"
        return 0
    fi
    qga_wait_down "Remove Windows boot" 300 || return 1
    rw_wait_linux "Remove Windows boot" 900 || { rc=$?; [ "$rc" -eq 2 ] && return 0; return 1; }
    rw_notice_check due
    if [ "${INTERRUPT_REMOVAL:-none}" = cancel ]; then
        rw_cancel_check "$guid" "$root" "$reset" || { rc=$?; [ "$rc" -eq 2 ] && return 0; return 1; }
    fi
    if [ "${INTERRUPT_REMOVAL:-none}" = power-loss ] && ! rw_hold_removal; then
        infra_fail "Interrupted removal: the boot service could not be held"
        return 0
    fi
    out=$(rw_linux_sh "WOOTC_E2E_DRIVE=1 $RW_ENGINE remove-windows status --e2e; WOOTC_E2E_DRIVE=1 $RW_ENGINE remove-windows run --confirm --e2e 2>&1; echo EXIT=\$?" 1800)
    printf '%s\n' "$out" | tail -15 | sed 's/^/    remove-windows: /'
    if ! printf '%s' "$out" | grep -qx 'EXIT=10'; then
        product_fail "Remove Windows: the engine did not reach its first restart (exit 10)"
        rw_linux_sh "cat /var/lib/wootc/remove-windows.json" > "$ARTIFACT_DIR/remove-windows-state.json" || true
        return 0
    fi

    if [ "${INTERRUPT_REMOVAL:-none}" = power-loss ]; then
        rw_power_loss_check "$guid" "$root" "$reset" || { rc=$?; [ "$rc" -eq 2 ] && return 0; return 1; }
    fi

    # 2. Restart; the service continues on every boot and restarts by itself.
    WOOTC_QGA_CALL_TIMEOUT=5 qga_call exec /bin/sh -c 'systemctl reboot || systemctl reboot -ff' 2>/dev/null || true
    sleep 30
    deadline=$(deadline_in 3600)
    while ! past_deadline "$deadline"; do
        if qga_linux_probe; then
            stage=$(rw_stage || true)
            if [ -n "$stage" ] && [ "$stage" != "$last" ]; then
                info "Remove Windows: stage $stage"
                last=$stage
            fi
            [ "$stage" = "done" ] && break
            # A step that refused stops the service's progress: say why.
            if rw_linux_sh "systemctl is-failed --quiet wootc-remove-windows.service && echo failed" | grep -qx failed; then
                break
            fi
        elif qga_windows_probe; then
            product_fail "Remove Windows: Windows started during stage 4"
            return 0
        fi
        sleep 20
    done
    rw_linux_sh "cat /var/lib/wootc/remove-windows.json" > "$ARTIFACT_DIR/remove-windows-state.json" || true
    rw_linux_sh "journalctl -b -u wootc-remove-windows --no-pager | tail -40" | sed 's/^/    service: /' | tail -40
    if [ "$stage" != "done" ]; then
        sed 's/^/    state: /' "$ARTIFACT_DIR/remove-windows-state.json" 2>/dev/null | head -40
        product_fail "Remove Windows: stage 4 stopped at '${stage:-unknown}'"
        return 0
    fi

    # 3. The claims.
    rw_observe "$ARTIFACT_DIR/remove-windows-observed.txt"
    sed 's/^/    observed: /' "$ARTIFACT_DIR/remove-windows-observed.txt"
    if out=$(python3 "$SCRIPT_DIR/remove-windows-check.py" "$ARTIFACT_DIR/remove-windows-observed.txt" \
            "$ARTIFACT_DIR/remove-windows-state.json" "$ARTIFACT_DIR/linux-graduation-room.json" "$RUN_ID" 2>&1); then
        product_pass windows-removed "Remove Windows: C:, the MSR and WinRE are gone, and so are the Windows boot entry and EFI\\Microsoft"
        product_pass windows-removed-files "Remove Windows: the Windows Documents file is in the Linux home folder"
        product_pass windows-removed-space "Remove Windows: /var (and /var/home) is the partition that took the space of C:, and the Files app shows it"
    else
        printf '%s\n' "$out" | sed 's/^/    remove-windows: /'
        product_fail "Remove Windows: the result does not match its claims"
    fi
    # Linux must come back by itself: nothing else is left to start.
    WOOTC_QGA_CALL_TIMEOUT=5 qga_call exec /bin/sh -c 'systemctl reboot || systemctl reboot -ff' 2>/dev/null || true
    sleep 30
    if rw_wait_linux "Remove Windows: restart after stage 4" 900; then
        rw_observe "$ARTIFACT_DIR/remove-windows-reboot.txt"
        if grep -qx 'loop_devices=0' "$ARTIFACT_DIR/remove-windows-reboot.txt" \
            && ! grep -q 'wootc.host_uuid=' "$ARTIFACT_DIR/remove-windows-reboot.txt"; then
            product_pass windows-removed-boot "Remove Windows: Linux starts again by itself from its own partitions"
        else
            product_fail "Remove Windows: the restart after stage 4 did not start the native Linux"
        fi
        rw_notice_check quiet
    fi
    return 0
}

RW_LATE_FILE=wootc-e2e-late.txt
RW_LATE_LINUX="/home/wootc/Documents/From Windows (before Windows was removed)/$RW_LATE_FILE"

# rw_seed_late_document — save a file in the Windows Documents on C: after
# the first Linux boot copied that folder.
rw_seed_late_document() {
    local guser out
    guser=$(guest_windows_user) || { infra_fail "Remove Windows: no Windows user for the late document"; return 1; }
    out=$(qga_powershell "\$p = 'C:\\Users\\${guser}\\Documents\\${RW_LATE_FILE}'
Set-Content -LiteralPath \$p -Value 'wootc-e2e-late ${RUN_ID}' -Encoding ascii
if ((Get-Content -LiteralPath \$p) -eq 'wootc-e2e-late ${RUN_ID}') { 'late-document=saved' }" 2>/dev/null | tr -d '\r') || out=""
    if ! printf '%s\n' "$out" | grep -qx 'late-document=saved'; then
        infra_fail "Remove Windows: could not save the late document in Windows"
        return 1
    fi
    info "Remove Windows: saved $RW_LATE_FILE in the Windows Documents of $guser after the first copy"
}

# rw_observe <file> — what the Linux guest says about itself after stage 4.
rw_observe() {
    local script userdata
    # shellcheck disable=SC2016  # expanded in the guest
    script='echo "cmdline=$(cat /proc/cmdline)"
s=$(findmnt -n -o SOURCE /sysroot 2>/dev/null || findmnt -n -o SOURCE /)
echo "root_source=$s"
d=/dev/$(lsblk -no PKNAME "$s" 2>/dev/null | head -1)
echo "disk=$d"
echo "gpt=$(sfdisk -J "$d" 2>/dev/null | tr -d "\n")"
v=$(findmnt -n -o SOURCE /var 2>/dev/null)
echo "var_source=$v"
echo "var_partuuid=$(blkid -s PARTUUID -o value "$v" 2>/dev/null)"
echo "var_fsuuid=$(blkid -s UUID -o value "$v" 2>/dev/null)"
echo "home_source=$(findmnt -n -o SOURCE -T /var/home 2>/dev/null)"
echo "home_size=$(df -B1 --output=size /var/home 2>/dev/null | tail -1 | tr -d " ")"
echo "var_size=$(df -B1 --output=size /var 2>/dev/null | tail -1 | tr -d " ")"
h=$(getent passwd 1000 | cut -d: -f6)
echo "user_home=$h"
# What the Files app shows: GIO filesystem::size/free of the home folder.
gio info -f -a filesystem::size,filesystem::free "${h:-/var/home}" 2>/dev/null | sed -n "s/^ *filesystem::\(size\|free\): */files_\1=/p"
echo "loop_devices=$(losetup -n -l 2>/dev/null | wc -l)"
echo "host_mount=$(findmnt -n -o SOURCE /run/initramfs/wootc-host 2>/dev/null)"
efibootmgr -v 2>/dev/null | sed "s/^/efi=/"
esp=$(. /etc/wootc/host-esp.conf 2>/dev/null; echo "$HOST_ESP_UUID")
mkdir -p /run/wootc-e2e-esp && mount -o ro "/dev/disk/by-uuid/$esp" /run/wootc-e2e-esp 2>/dev/null
echo "esp_microsoft=$(test -e /run/wootc-e2e-esp/EFI/Microsoft && echo present || echo absent)"
umount /run/wootc-e2e-esp 2>/dev/null
'
    userdata=$(printf '%q' "$USERDATA_PATH")
    script+="echo \"userdata=\$(cat $userdata 2>/dev/null | head -1)\""
    if [ "${WOOTC_E2E_BITLOCKER:-off}" = on ]; then
        script+=$'\n'"echo late_expected=1; echo \"late_userdata=\$(cat $(printf '%q' "$RW_LATE_LINUX") 2>/dev/null | head -1)\""
    fi
    rw_linux_sh "$script" 300 > "$1" || true
}

# rw_notice_check <due|quiet> — the login notice (#231), as the person.
# due: with the gates met (drive mode drops the wait for 3 boots and 24
# hours), the boot service publishes the offer and the notice is due, with
# its autostart entry in place. quiet: after the removal, it is not. The
# notification itself needs a desktop session, which this cell has not;
# tests/unit/test_remove_windows_notice.py covers the D-Bus side.
rw_notice_check() {
    local want="$1" publish="" out
    # The service runs `boot` at each start; in drive mode the harness runs
    # it again so the offer has no wait in it.
    # The timer's own command (#231): it publishes the offer, nothing else.
    [ "$want" = due ] && publish="WOOTC_E2E_DRIVE=1 $RW_ENGINE remove-windows offer --e2e >/dev/null 2>&1"
    # shellcheck disable=SC2016  # expanded in the guest
    out=$(rw_linux_sh "$publish"'
for i in $(seq 1 30); do [ -s /run/wootc/remove-windows-offer.json ] && break; sleep 2; done
echo "offer=$(cat /run/wootc/remove-windows-offer.json 2>/dev/null)"
u=$(getent passwd 1000 | cut -d: -f1)
notice=/var/usrlocal/bin/wootc-remove-windows-notice
if command -v runuser >/dev/null; then n=$(runuser -u "$u" -- "$notice" --check 2>&1)
else n=$(setpriv --reuid "$u" --regid "$u" --init-groups env HOME="$(getent passwd "$u" | cut -d: -f6)" "$notice" --check 2>&1); fi
echo "notice_exit=$?"
echo "notice=$n"
test -f /etc/xdg/autostart/wootc-remove-windows-notice.desktop && echo autostart=yes
echo "offer_timer=$(systemctl is-enabled wootc-remove-windows-offer.timer 2>/dev/null)/$(systemctl is-active wootc-remove-windows-offer.timer 2>/dev/null)"' 120 || true)
    printf '%s\n' "$out" | sed 's/^/    notice: /'
    if [ "$want" = due ]; then
        if printf '%s\n' "$out" | grep -qx 'notice_exit=0' && printf '%s\n' "$out" | grep -qx 'autostart=yes' \
            && printf '%s\n' "$out" | grep -q '^offer=.*"offered":true' \
            && printf '%s\n' "$out" | grep -qx 'offer_timer=enabled/active'; then
            product_pass windows-removal-notice "Remove Windows: once it is offered, the login notice is due for the person and starts with each login"
        else
            product_fail "Remove Windows: the offer stands, but the login notice is not due or not installed"
        fi
    elif printf '%s\n' "$out" | grep -qx 'notice_exit=1' && printf '%s\n' "$out" | grep -q '^offer=.*"stage":"done"'; then
        product_pass windows-removal-notice-quiet "Remove Windows: after the removal, the login notice is quiet"
    else
        product_fail "Remove Windows: after the removal, the login notice is still due or the offer is not published"
    fi
}
