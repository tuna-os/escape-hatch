# shellcheck shell=bash
# The 200 MiB ESP lane (run-e2e.sh --small-esp-refusal, #715): the startup
# files of Bluefin do not fit on the EFI system partition of a stock PC, so the
# engine must refuse the image while Windows still runs, and change nothing.
#
#   1. Windows Setup makes a 200 MiB ESP (small_esp_render);
#   2. the guest says how large its ESP is and how much is free;
#   3. `wootc-engine.exe install` downloads the image and must refuse it with
#      figures that agree with that measurement;
#   4. a snapshot from just before shows that only the download is new.
#
# The run ends there: no restart and no deployer. engine-install-check.py gives
# the verdicts.
#
# Needs engine-install.sh and what it needs.

SMALL_ESP_IMAGE=ghcr.io/projectbluefin/dakota:stable
SMALL_ESP_MIB=200
# C: must hold Windows, the 30 GB Linux disk, the deployer's working space and
# the downloaded image, or the engine refuses the plan for space on C: and
# never reads the ESP. The engine assumes 7 GiB when it cannot read the size of
# the image: 22 + 30 + 31 + 7 GiB, plus margin. The disk is sparse.
SMALL_ESP_GUEST_GIB=120

# Refuses, before any VM work, whatever cannot reach this proof or would leave
# a check out without a word: the run ends before any restart.
small_esp_options_valid() {
    local why=""
    if [ "$GUI_INSTALL" != true ]; then why="needs --gui-install: it uses that path's staging"
    elif [ "$GUI_FRONTEND" != native ]; then why="needs the native frontend, not '$GUI_FRONTEND'"
    elif [ "$ENGINE_INSTALL" = true ]; then why="cannot combine with --engine-install"
    elif [ "$LUKS_INSTALL" = true ]; then why="cannot combine with --luks-passphrase"
    elif [ "${RUN_PHASE3:-false}" = true ]; then why="cannot combine with --phase3"
    elif [ "$REPLACE_WINDOWS" = true ]; then why="cannot combine with --replace-windows"
    elif [ "$REMOVE_WINDOWS" = true ]; then why="cannot combine with --remove-windows"
    elif [ "$STANDARD_USER" = true ]; then why="cannot combine with --standard-user"
    elif [ "$OFFLINE" = true ]; then why="cannot combine with --offline: the engine downloads the image"
    elif [ "$MSIX_PACKAGE" = true ] || [ "${WOOTC_E2E_NATIVE_INSTALLER:-}" = msix ]; then why="cannot combine with --msix-package"
    elif [ "$MOK_MISS_FIRST" = true ]; then why="cannot combine with --mok-miss-first"
    elif [ -n "$FAULT_INJECT" ] || [ "$RECOVERY_CHECK" = true ]; then why="cannot combine with --fault-inject or --recovery-check"
    elif [ "${WOOTC_E2E_UNINSTALL:-0}" = 1 ]; then why="cannot combine with --uninstall-check: nothing is installed"
    elif [ "$SKIP_INSTALL" = true ]; then why="cannot combine with --skip-install: Windows Setup must make the small ESP"
    elif [ "$OWN_KERNEL" = true ]; then why="cannot combine with WOOTC_E2E_OWN_KERNEL=1"
    elif [ "${WOOTC_E2E_BITLOCKER:-off}" = on ]; then why="cannot combine with WOOTC_E2E_BITLOCKER=on"
    elif [ "${WOOTC_E2E_GUI_DOCUMENTS:-0}" = 1 ]; then why="cannot combine with the GUI Documents gate"
    elif [ "${WOOTC_E2E_NATIVE_PROOF:-0}" = 1 ]; then why="cannot combine with the native proof: no shell runs"
    elif [ "${WOOTC_E2E_ANTICHEAT:-0}" = 1 ]; then why="cannot combine with WOOTC_E2E_ANTICHEAT=1"
    elif [ "$WINDOWS_STYLE" = off ]; then why="cannot combine with WOOTC_E2E_WINDOWS_STYLE=off: it proves a choice of the shell"
    elif [ "$FIRMWARE_DB" = none ]; then why="cannot combine with WOOTC_E2E_FIRMWARE_DB=none: the engine then refuses for Secure Boot"
    elif [ -n "${WOOTC_E2E_SNAPSHOT_OUT:-}" ]; then why="cannot prepare a base image"
    elif [ "$IMAGE_REF" != "$SMALL_ESP_IMAGE" ]; then why="accepts only $SMALL_ESP_IMAGE, not $IMAGE_REF"
    fi
    [ -n "$why" ] || return 0
    echo "[FAIL] --small-esp-refusal $why" >&2
    return 1
}

# Raises the VM disk to what the download needs; a larger one stays.
small_esp_guest_disk() {
    local have
    have=$(printf '%s' "${WOOTC_E2E_DISK_SIZE:-80G}" | tr -dc '0-9')
    [ "${have:-0}" -ge "$SMALL_ESP_GUEST_GIB" ] || export WOOTC_E2E_DISK_SIZE="${SMALL_ESP_GUEST_GIB}G"
}

# Makes the EFI partition of answer file $1 200 MiB and changes no other byte.
# Fails when the file does not have exactly one such partition with a size.
small_esp_render() {
    python3 - "$1" "$SMALL_ESP_MIB" <<'PY'
import re
import sys
path, size = sys.argv[1], sys.argv[2].encode()
with open(path, 'rb') as f:
    text = f.read()
text, count = re.subn(rb'(<Type>EFI</Type>\s*<Size>)\d+(</Size>)', rb'\g<1>' + size + rb'\g<2>', text)
if count != 1:
    sys.exit(f'{count} EFI partitions with a size, not 1')
with open(path, 'wb') as f:
    f.write(text)
PY
}

# PowerShell that prints the size of the ESP and its free space, in bytes. It
# asks Windows for the free space as the engine does (GetDiskFreeSpaceEx).
small_esp_measure_ps() {
    # shellcheck disable=SC2016 # Literal PowerShell.
    printf '%s\n' '$ErrorActionPreference = "Stop"'
    engine_install_esp_ps
    cat <<'PS'
    $size = $esp.Size
    $free = (New-Object IO.DriveInfo $espRoot).AvailableFreeSpace
    Write-Output "esp-size=$size"
    Write-Output "esp-free=$free"
PS
    engine_install_esp_release_ps
}

# From the installed package to the last verdict.
small_esp_refusal_run() {
    local dir="$ARTIFACT_DIR/engine-install" failed=0 out engine_rc
    local -a args
    mkdir -p "$dir"
    engine_install_package_check || return 1
    qga_powershell "$(small_esp_measure_ps)" > "$dir/small-esp.txt" 2> "$dir/small-esp.txt.stderr" || true
    engine_install_check small-esp-size "Windows Setup made a $SMALL_ESP_MIB MiB EFI system partition" \
        esp-size "$dir/small-esp.txt" "$SMALL_ESP_MIB" || return 1
    engine_install_stage || return 1

    step "Small ESP: $IMAGE_REF must be refused for the space on the EFI system partition..."
    mapfile -t args < <(engine_install_args "$IMAGE_REF")
    out=$(qga_powershell 'Remove-Item -LiteralPath C:\wootc\state.json -Force -ErrorAction SilentlyContinue
if (-not (Test-Path -LiteralPath C:\wootc\state.json)) { Write-Output "state-removed" }' 2>/dev/null | tr -d '\r') || true
    if ! printf '%s\n' "$out" | grep -qx state-removed; then
        infra_fail "Small ESP: an old state.json could not be removed"
        return 1
    fi
    engine_install_snapshot "$dir/small-esp.before"
    # The engine reads the startup files from the downloaded image, so it needs
    # the time of a download, and the download must be on.
    ENGINE_INSTALL_PRELOAD=true engine_install_run small-esp "$ENGINE_INSTALL_BUDGET" wootc-engine.exe "${args[@]}" || return 1
    engine_rc="$ENGINE_INSTALL_RC"
    engine_install_snapshot "$dir/small-esp.after"
    engine_install_read_state "$dir/small-esp.state.json"
    out=$(engine_install_redact "$(cat "$dir/small-esp.state.json")")
    printf '%s\n' "$out" > "$dir/small-esp.state.json"
    qga_read 'C:\wootc\bundle\bundle.json' > "$dir/small-esp.bundle.json" 2>/dev/null || true

    engine_install_check small-esp-refused "wootc-engine.exe install refused $IMAGE_REF for the space on the ESP" \
        esp-refusal "$IMAGE_REF" "$engine_rc" "$dir/small-esp.state.json" "$dir/small-esp.bundle.json" "$dir/small-esp.txt" || failed=1
    engine_install_check small-esp-unchanged "after the refusal: no root.disk, ESP file or boot entry is new" \
        unchanged-but-bundle "$dir/small-esp.before" "$dir/small-esp.after" || failed=1
    return "$failed"
}
