# shellcheck shell=bash
# Source-only: WOOTC_E2E_STAGE1=1, the Phase 2 boot through the small startup
# stage of ADR 0007 (#715). Run 51799757566 on main passed stage1-boot, and its
# records and both captures were opened. PROVEN, for this path only: Linux
# booted through the stage and Windows returned to its sign-in screen (expired
# password). Secure Boot on and C: not dirty are recorded, and no capture can
# show them. That run kept no ESP menu. ADR 0007, "VM run harness", has the
# records.
# NOT RUN: a changed or missing file, peak memory, CPU microcode, Phase 1
# through the stage, a 200 MiB ESP, uninstall.
#
# The run extracts stage1-initramfs.img from the deployer build, stages it in
# C:\wootc\install and gives the deployer its SHA-256 in
# wootc.stage1_sha256=. Records stage1-boot: the installed Linux booted through
# the stage (wootc.stage.* on its command line), then Windows returned with
# Secure Boot on and a volume that is not dirty.
#
# Callers provide the result API, qga_call, qga_powershell,
# own_kernel_secure_boot_state, engine_install_esp_ps,
# engine_install_esp_release_ps, IMAGE_REF, REPO_ROOT, ARTIFACT_DIR and PTY.
# Sourcing this file performs no guest or host action.

# stage1_image_valid <catalog.json> <image-ref> — only a composefs deploy with
# bootc's systemd default reaches the signed-GRUB menu that can use the stage.
stage1_image_valid() {
    local composefs="${WOOTC_E2E_COMPOSEFS:-auto}" why=""
    if [ "$composefs" = auto ]; then
        composefs=$("${PYTHON_BIN:-python3}" -I -c '
import json, sys
print(int(any(e.get("imageRef") == sys.argv[2] and e.get("composeFs") is True
              for e in json.load(open(sys.argv[1])))))' "$1" "$2") || composefs=0
    fi
    if [ "$composefs" != 1 ]; then why="$2: it is not a composefs image"
    elif [ "${WOOTC_E2E_BOOTLOADER:-auto}" = grub2 ]; then why="the grub2 bootloader: that is not the composefs signed-GRUB chain"
    fi
    [ -n "$why" ] || return 0
    echo "[FAIL] WOOTC_E2E_STAGE1=1 cannot use $why" >&2
    return 1
}

# Refuses, before any VM work, whatever would never reach a boot through the
# stage. setup-wootc.ps1 adds the switch, so the app's own paths are out.
stage1_options_valid() {
    local why=""
    [ "$STAGE1" = true ] || return 0
    stage1_image_valid "$REPO_ROOT/app/data/images.json" "$IMAGE_REF" || return 1
    if [ "$GUI_INSTALL" = true ]; then why="--gui-install: the app renders the deployer's arguments"
    elif [ "$ENGINE_INSTALL" = true ]; then why="--engine-install"
    elif [ "$OWN_KERNEL" = true ]; then why="WOOTC_E2E_OWN_KERNEL: it needs Secure Boot off"
    elif [ -n "$FIRMWARE_DB" ]; then why="WOOTC_E2E_FIRMWARE_DB"
    elif [ "${WOOTC_E2E_BITLOCKER:-off}" = on ]; then why="WOOTC_E2E_BITLOCKER=on"
    elif [ "$SMALL_ESP_REFUSAL" = true ]; then why="--small-esp-refusal"
    elif [ "$REPLACE_WINDOWS" = true ]; then why="--replace-windows"
    elif [ "${RUN_PHASE3:-false}" = true ]; then why="--phase3: that run does not return to Windows"
    elif [ -n "$FAULT_INJECT" ] || [ "$RECOVERY_CHECK" = true ]; then why="--fault-inject or --recovery-check"
    fi
    [ -n "$why" ] || return 0
    echo "[FAIL] WOOTC_E2E_STAGE1=1 cannot combine with $why" >&2
    return 1
}

# stage1_config_line <image> — the wootc-config.txt line that run-wootc-e2e.ps1
# hands to setup-wootc.ps1. Nothing with the switch off.
stage1_config_line() {
    local sum
    [ "$STAGE1" = true ] || return 0
    [ -s "$1" ] || { echo "[FAIL] WOOTC_E2E_STAGE1=1 but $1 is missing" >&2; return 1; }
    sum=$(sha256sum < "$1") || return 1
    printf 'Stage1Sha256=%s\n' "${sum%% *}"
}

# In the installed Linux: its command line says whether it came through the
# stage, which alone reads the wootc.stage.* words that the menu carries.
stage1_linux_check() {
    local cmdline
    STAGE1_BOOTED=false
    cmdline=$(WOOTC_QGA_CALL_TIMEOUT=60 qga_call exec /bin/sh -c 'cat /proc/cmdline' 2>/dev/null | tr -d '\r\n' || true)
    echo "cmdline=$cmdline" >> "$ARTIFACT_DIR/stage1-boot.txt"
    info "Small startup stage: Linux command line: ${cmdline:-<not read>}"
    if [ -z "$cmdline" ]; then
        infra_fail "Small startup stage: could not read /proc/cmdline from the booted Linux"
    elif [[ " $cmdline " != *" wootc.stage.initrd="* || " $cmdline " != *" wootc.stage.overlay="* ]]; then
        product_fail "Small startup stage: the installed Linux did not boot through the stage (no wootc.stage.initrd= and wootc.stage.overlay= on its command line)"
    else
        STAGE1_BOOTED=true
        pass "Small startup stage: the installed Linux booted through the stage"
    fi
}

# The ESP menus that name the stage and its files, read by the returned Windows
# into stage1-esp-<dir>-grub.cfg. Evidence only: never fails. A run that does
# not get back to Windows keeps no menu.
stage1_record_menus() {
    local script dir data
    # shellcheck disable=SC2016 # PowerShell variables
    script='$ErrorActionPreference = "Stop"
'"$(engine_install_esp_ps)"'
    foreach ($dir in "fedora", "redhat", "wootc") {
        $path = $espRoot + "EFI/$dir/grub.cfg"
        if ([IO.File]::Exists($path)) {
            [Console]::Out.WriteLine("$dir " + [Convert]::ToBase64String([IO.File]::ReadAllBytes($path)))
        }
    }
'"$(engine_install_esp_release_ps)"
    while read -r dir data; do
        case "$dir" in
            fedora | redhat | wootc)
                printf '%s' "$data" | base64 -d > "$ARTIFACT_DIR/stage1-esp-$dir-grub.cfg" 2>/dev/null || true
                ;;
        esac
    done < <(qga_powershell "$script" 2>/dev/null | tr -d '\r')
}

# Back in Windows: the stage mounted its volume, so it must not be dirty.
stage1_windows_check() {
    local dirty sb
    stage1_record_menus
    sb=$(own_kernel_secure_boot_state)
    dirty=$(qga_powershell 'fsutil dirty query C:' 2>/dev/null | tr -d '\r\n' || true)
    printf 'secure_boot=%s\nvolume=%s\n' "$sb" "$dirty" >> "$ARTIFACT_DIR/stage1-boot.txt"
    case "$dirty" in
        *"is NOT Dirty"*) ;;
        *"is Dirty"*) product_fail "Small startup stage: Windows returned with a dirty volume: $dirty"; return 0 ;;
        *) infra_fail "Small startup stage: could not read the dirty state of C: ('$dirty')"; return 0 ;;
    esac
    if [ "$sb" != True ]; then
        infra_fail "Small startup stage: Secure Boot is not on in the guest (Confirm-SecureBootUEFI: '${sb:-<no answer>}')"
    elif [ "${STAGE1_BOOTED:-false}" = true ]; then
        product_pass stage1-boot "Small startup stage: Linux booted through it, and Windows returned with a clean volume"
    fi
}

# The stage's own serial lines. Also after a failure: never fails.
stage1_record_serial() {
    { LC_ALL=C sed 's/\x1b\[[0-9;?]*[A-Za-z]//g' "$PTY" | LC_ALL=C tr '\r' '\n' |
        LC_ALL=C tr -cd '\11\12\40-\176' |
        grep -aoE '(wootc: (small startup stage|STOPPED|Linux did not start)|Command line: .*wootc\.stage).*' \
        > "$ARTIFACT_DIR/stage1-serial.txt"; } 2>/dev/null || true
    sed 's/^/    stage1-serial: /' "$ARTIFACT_DIR/stage1-serial.txt" 2>/dev/null || true
}
