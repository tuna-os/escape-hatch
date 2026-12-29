# shellcheck shell=bash
# Source-only: GUI Games Case A acceptance gate (issue #842).
#
# Drives the real Your Games window (wootc-games-gui), real pkexec polkit
# prompts, Heroic Flatpak access and sandbox read/write on the first Phase-2
# boot, then boots Phase 2 a second time (without requiring BitLocker) to prove
# wootc-games-overlay.service reboot remount and Copy to Linux.

gui_games_options_valid() {
    [ "${GUI_GAMES:-false}" = true ] || return 0
    local why=""
    if [ "${RUN_PHASE3:-false}" = true ]; then why="cannot combine with --phase3: gui_games returns to Windows for a second Phase-2 boot"
    elif [ "${OFFLINE:-false}" = true ]; then why="cannot combine with --offline: Heroic Flatpak is provisioned from Flathub"
    elif [ "${REPLACE_WINDOWS:-false}" = true ]; then why="cannot combine with --replace-windows"
    elif [ "${REMOVE_WINDOWS:-false}" = true ]; then why="cannot combine with --remove-windows"
    elif [ "${ENGINE_INSTALL:-false}" = true ]; then why="cannot combine with --engine-install"
    elif [ "${SMALL_ESP_REFUSAL:-false}" = true ]; then why="cannot combine with --small-esp-refusal"
    elif [ "${OWN_KERNEL:-false}" = true ]; then why="cannot combine with WOOTC_E2E_OWN_KERNEL=1"
    elif [ "${STAGE1:-false}" = true ]; then why="cannot combine with WOOTC_E2E_STAGE1=1"
    elif [ -n "${FAULT_INJECT:-}" ] || [ "${RECOVERY_CHECK:-false}" = true ]; then why="cannot combine with --fault-inject or --recovery-check"
    elif [ "${FIRMWARE_DB:-}" = none ]; then why="cannot combine with WOOTC_E2E_FIRMWARE_DB=none"
    elif [ -n "${WOOTC_E2E_SNAPSHOT_OUT:-}" ]; then why="cannot prepare a base image"
    elif [ "${LUKS_INSTALL:-false}" = true ]; then why="cannot combine with --luks-passphrase: the second Phase-2 boot does not answer the disk passphrase prompt"
    elif [ "${MOK_MISS_FIRST:-false}" = true ]; then why="cannot combine with --mok-miss-first"
    elif [ "${MSIX_UPDATE:-false}" = true ]; then why="cannot combine with --msix-update"
    elif [ "${MSIX_USB_WRITE:-false}" = true ]; then why="cannot combine with --msix-usb-write"
    elif [ "${MSIX_PACKAGE:-false}" = true ] || [ "${WOOTC_E2E_NATIVE_INSTALLER:-}" = msix ]; then why="cannot combine with --msix-package"
    fi
    [ -n "$why" ] || return 0
    echo "[FAIL] WOOTC_E2E_GUI_GAMES=1 $why" >&2
    return 1
}

# Name of the Windows account that owns the seeded profile. Read it from the
# #windowsUser= header the seed recorded in the host manifest: both gates run
# while Phase 2 Linux is up, so Windows cannot be asked, and the Enterprise and
# LTSC images log on as docker, not wootc. wootc only when the header is absent.
gui_games_windows_user() {
    local name=""
    if [ -n "${MIGRATION_EXPECTED:-}" ] && [ -s "$MIGRATION_EXPECTED" ]; then
        name=$(sed -n 's/^#windowsUser=//p' "$MIGRATION_EXPECTED" | head -1 | tr -d '[:space:]')
    fi
    printf '%s' "${name:-wootc}"
}

# The last reason in a proof's stderr file, as one bounded line.
gui_games_failure_reason() { # <stderr file>
    local line=""
    if [ -s "$1" ]; then
        line=$(tr -d '\r' < "$1" | grep -a '^GUI Games proof failed:' | tail -n 1) || true
        [ -n "$line" ] || line=$(tr -d '\r' < "$1" | grep -a '[^[:space:]]' | tail -n 1) || true
    fi
    [ -n "$line" ] || line="no reason was recorded"
    printf '%s' "${line:0:1500}"
}

gui_games_first_boot() {
    local pw win_user rc=0 errors="$ARTIFACT_DIR/gui-games/first-boot.stderr"
    pw=$(migration_password)
    win_user=$(gui_games_windows_user)
    mkdir -p "$ARTIFACT_DIR/gui-games"
    step "GUI Games (Case A): running Your Games prepare, polkit, Heroic access and sandbox proof..."
    WOOTC_E2E_GUI_GAMES_PASSWORD="$pw" python3 "$SCRIPT_DIR/gui-games-proof.py" first-boot \
        --runtime "$DOCKER" --container "$CONTAINER_NAME" --run-id "$RUN_ID" \
        --windows-user "$win_user" \
        --output "$ARTIFACT_DIR/gui-games/first-boot" \
        > "$ARTIFACT_DIR/gui-games-first.json" 2> "$errors" || rc=$?
    cat "$errors" >&2 || true
    if [ "$rc" -ne 0 ]; then
        product_fail "GUI Games: Your Games prepare, polkit, Heroic access or sandbox proof failed: $(gui_games_failure_reason "$errors")"
        return 1
    fi
    product_pass gui-games-prepare "GUI Games: Your Games prepared Wootc Quest after polkit cancel and accept, mounted overlay and copied saves"
    product_pass gui-games-heroic-access "GUI Games: Allow Access granted Heroic Flatpak access and verified sandbox read/write"
}

gui_games_second_boot() {
    local pw win_user rc=0 errors="$ARTIFACT_DIR/gui-games/second-boot.stderr"
    pw=$(migration_password)
    win_user=$(gui_games_windows_user)
    mkdir -p "$ARTIFACT_DIR/gui-games"
    step "GUI Games (Case A): verifying real reboot remount and Copy to Linux..."
    WOOTC_E2E_GUI_GAMES_PASSWORD="$pw" python3 "$SCRIPT_DIR/gui-games-proof.py" copy \
        --runtime "$DOCKER" --container "$CONTAINER_NAME" --run-id "$RUN_ID" \
        --windows-user "$win_user" \
        --output "$ARTIFACT_DIR/gui-games/second-boot" \
        > "$ARTIFACT_DIR/gui-games-second.json" 2> "$errors" || rc=$?
    cat "$errors" >&2 || true
    if [ "$rc" -ne 0 ]; then
        product_fail "GUI Games: second-boot overlay remount or Copy to Linux proof failed: $(gui_games_failure_reason "$errors")"
        return 1
    fi
    product_pass gui-games-remount "GUI Games: wootc-games-overlay.service remounted Wootc Quest after real reboot with save marker intact"
    product_pass gui-games-copy "GUI Games: Copy to Linux copied Wootc Quest to native/, updated sideload manifest and passed wootc-go-native check"
}

# Boot Phase 2 a second time (without requiring BitLocker) so
# wootc-games-overlay.service remounts Wootc Quest and Copy to Linux runs, then
# return to Windows cleanly.
gui_games_second_boot_run() {
    local guid="$1" root="$2" reset="$3"
    local disk size deadline seen check_rc=0
    step "GUI Games: booting Phase 2 a second time to verify overlay remount and Copy to Linux..."

    disk="${root}\\wootc\\disks\\root.disk"
    # shellcheck disable=SC2016
    size=$(qga_powershell "(Get-Item '$disk').Length" 2>/dev/null | tr -d '\r\n' || true)
    if [[ "$size" =~ ^[0-9]+$ ]] && [ "$size" -gt 0 ]; then
        qga_powershell "fsutil file setvaliddata '$disk' $size" >/dev/null 2>&1 || true
    fi
    qga_powershell "bcdedit --% /set {fwbootmgr} bootsequence $guid /addfirst" >/dev/null 2>&1 || true
    if ! qga_powershell "bcdedit --% /enum {fwbootmgr}" 2>/dev/null | tr -d '\r' | grep -qiF "$guid"; then
        infra_fail "GUI Games second Phase 2 boot: BCD bootsequence was not set to $guid"
        return 1
    fi
    qga_powershell 'cmd.exe /c "shutdown.exe /a >NUL 2>&1 & shutdown.exe /r /t 1 /f >NUL 2>&1"' >/dev/null 2>&1 || true
    qga_wait_down "GUI Games second Phase 2 boot" 300 || return 1

    seen=""
    deadline=$(deadline_in 600)
    while ! past_deadline "$deadline"; do
        if qga_linux_probe; then seen=linux; break; fi
        if qga_windows_probe; then seen=windows; break; fi
        sleep 10
    done
    case "$seen" in
        linux) pass "GUI Games second Phase 2 boot: Linux agent identified" ;;
        windows)
            product_fail "GUI Games second Phase 2 boot did not happen: Windows answered after the one-shot reboot"
            return 1 ;;
        *)
            infra_fail "GUI Games second Phase 2 boot: no agent identified itself within 10 minutes"
            return 1 ;;
    esac

    # Wait for the boot-time bridge and overlay service to settle before running the GUI proof.
    # shellcheck disable=SC2016
    WOOTC_QGA_CALL_TIMEOUT=55 qga_call exec /bin/sh -c \
        'for i in $(seq 1 20); do s=$(systemctl show -p ActiveState --value wootc-games-overlay.service); [ "$s" = active ] || [ "$s" = failed ] && break; sleep 3; done; true' >/dev/null 2>&1 || true

    gui_games_second_boot || check_rc=$?

    WOOTC_QGA_CALL_TIMEOUT=5 qga_call exec /bin/sh -c 'systemctl reboot || systemctl reboot -ff' 2>/dev/null || true
    case "$(p2_reboot_observe)" in
        linux)
            info "GUI Games second Phase 2 boot: Linux still answering after the reboot request — resetting"
            "$reset" || true ;;
        *) ;;
    esac
    qga_wait_windows 600 || return 1
    pass "GUI Games second Phase 2 boot: Windows returned"
    return "$check_rc"
}
