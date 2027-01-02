# shellcheck shell=bash
# Source-only: the Phase 2 ESP power-loss lane (run-e2e.sh --esp-power-loss,
# WOOTC_E2E_ESP_POWER_LOSS=1, #1134), the windows-keep / bootloader /
# power-loss cell of docs/interruption-matrix.json.
#
# The deployer deletes its own initramfs from the EFI system partition and
# writes the Phase 2 files there. The power is cut in that window:
#
#   1. --gui-install arms the install (a real armed.json, with BootParams and
#      the ESP hashes) and a one-shot marker, C:\wootc\esp-power-loss.once, asks
#      the observed deployer (deploy.sh) to cut the power with Phase 2 half
#      staged: its exit trap does not run, state.json stays "deploying";
#   2. Windows starts normally with Windows Boot Manager first in displayorder:
#      recovery-verdict.json says interrupted, the deployer's initramfs is
#      missing and Phase 2 leftovers are on the ESP (esp-power-loss-interrupted);
#   3. `wootc.exe recover -try-again -no-reboot` removes the leftovers and puts
#      the deployer pair, the signed chain and the menus back at the recorded
#      hashes, and arms bootsequence (esp-power-loss-try-again);
#   4. `wootc.exe recover -repair-boot -no-reboot` on that ESP re-stages the
#      chain without a false free-space or ownership refusal
#      (esp-power-loss-repair-boot);
#   5. Windows restarts into the armed deployer and the run goes on as any
#      install: Phase 2, Linux, the return to Windows and, with
#      --uninstall-check, the uninstall.
#
# esp-power-loss-check.py gives the verdicts. Callers provide qga_powershell,
# qga_read, the result API, step, info, vm_screendump and ARTIFACT_DIR, and
# engine-install.sh (its ESP mount and its restart request).

# True when the catalog lists IMAGE_REF as composefs or systemd-boot: the hook,
# the snapshot and the check handle the GRUB menus only.
esp_power_loss_image_is_systemd_boot() {
    local catalog="${REPO_ROOT:-}/app/data/images.json"
    [ -r "$catalog" ] || return 1
    "${PYTHON_BIN:-python3}" -I -c '
import json, sys
try:
    entries = json.load(open(sys.argv[1]))
except Exception:
    sys.exit(1)
for e in entries if isinstance(entries, list) else []:
    if isinstance(e, dict) and e.get("imageRef") == sys.argv[2]:
        sys.exit(0 if e.get("composeFs") or e.get("bootloader") == "systemd-boot" else 1)
sys.exit(1)' "$catalog" "${IMAGE_REF:-}"
}

# Refuses, before any VM work, whatever cannot reach this proof or would leave
# a check out without a word.
esp_power_loss_options_valid() {
    local why=""
    [ "${ESP_POWER_LOSS:-false}" = true ] || return 0
    if [ "$GUI_INSTALL" != true ]; then why="needs --gui-install: the real app writes armed.json"
    elif [ "$GUI_FRONTEND" != native ]; then why="needs the native frontend, not '$GUI_FRONTEND'"
    elif [ "$ENGINE_INSTALL" = true ]; then why="cannot combine with --engine-install"
    elif [ "$LUKS_INSTALL" = true ]; then why="cannot combine with --luks-passphrase: the restart would wait at the passphrase prompt"
    elif [ "${RUN_PHASE3:-false}" = true ]; then why="cannot combine with --phase3"
    elif [ "$REPLACE_WINDOWS" = true ] || [ "$REMOVE_WINDOWS" = true ]; then why="cannot combine with --replace-windows or --remove-windows: it proves keep"
    elif [ "$STANDARD_USER" = true ]; then why="cannot combine with --standard-user"
    elif [ "$OFFLINE" = true ]; then why="cannot combine with --offline"
    elif [ "$MSIX_PACKAGE" = true ] || [ "${WOOTC_E2E_NATIVE_INSTALLER:-}" = msix ]; then why="cannot combine with --msix-package"
    elif [ "$MOK_MISS_FIRST" = true ]; then why="cannot combine with --mok-miss-first"
    elif [ -n "$FAULT_INJECT" ] || [ "$RECOVERY_CHECK" = true ]; then why="cannot combine with --fault-inject or --recovery-check"
    elif [ "$SMALL_ESP_REFUSAL" = true ]; then why="cannot combine with --small-esp-refusal: nothing is installed"
    elif [ "${SWITCH_KEEP:-false}" = true ]; then why="cannot combine with WOOTC_E2E_SWITCH_KEEP=1"
    elif [ "$SKIP_INSTALL" = true ]; then why="cannot combine with --skip-install"
    elif [ "$OWN_KERNEL" = true ] || [ "${STAGE1:-false}" = true ]; then why="cannot combine with the own-kernel or stage1 boot"
    elif [ "${WOOTC_E2E_BITLOCKER:-off}" = on ]; then why="cannot combine with WOOTC_E2E_BITLOCKER=on"
    elif [ "${WOOTC_E2E_NATIVE_PROOF:-0}" = 1 ]; then why="cannot combine with the native proof: no shell runs"
    elif [ "${WOOTC_E2E_ANTICHEAT:-0}" = 1 ]; then why="cannot combine with WOOTC_E2E_ANTICHEAT=1"
    elif [ -n "${WOOTC_E2E_SNAPSHOT_OUT:-}" ]; then why="cannot prepare a base image"
    elif [ "${FIRMWARE_DB:-}" = none ]; then why="cannot combine with WOOTC_E2E_FIRMWARE_DB=none: the plan gate refuses before the deployer runs"
    elif [ "${WOOTC_E2E_BOOTLOADER:-auto}" = systemd ] || [ "${WOOTC_E2E_COMPOSEFS:-auto}" = 1 ]; then why="is GRUB only: cannot combine with WOOTC_E2E_BOOTLOADER=systemd or WOOTC_E2E_COMPOSEFS=1"
    elif esp_power_loss_image_is_systemd_boot; then why="is GRUB only: $IMAGE_REF boots with systemd-boot (composefs)"
    fi
    [ -n "$why" ] || return 0
    echo "[FAIL] --esp-power-loss $why" >&2
    return 1
}

# Asks the deployer for one power cut. The deployer removes the marker first,
# so the retry boot does not cut the power again. This runs before the app is
# staged, so C:\wootc is made here the way the app makes it (state-trust.ps1):
# a plain New-Item would leave the ACL that C:\ gives it, which the installer's
# own state audit refuses.
esp_power_loss_arm() {
    local out
    out=$(qga_powershell '$ErrorActionPreference = "Stop"
. "\\host.lan\Data\state-trust.ps1"
Initialize-WootcStateDirectory -Path C:\wootc
Set-Content -LiteralPath C:\wootc\esp-power-loss.once -Value "cut" -Encoding ascii
if (Test-Path -LiteralPath C:\wootc\esp-power-loss.once) { Write-Output "esp-power-loss-armed" }' 2>/dev/null | tr -d '\r') || true
    printf '%s\n' "$out" | grep -qx esp-power-loss-armed && return 0
    infra_fail "ESP power loss: the one-shot marker could not be written in the guest"
    return 1
}

# True once the deployer has taken the marker, that is, has cut the power.
esp_power_loss_fired() {
    local out
    out=$(qga_powershell 'if (-not (Test-Path -LiteralPath C:\wootc\esp-power-loss.once)) { Write-Output "marker-gone" }' 2>/dev/null | tr -d '\r') || true
    printf '%s\n' "$out" | grep -qx marker-gone
}

# PowerShell that prints what the checks read: the verdict, the recorded ESP
# hashes, what the ESP holds now, the Phase 2 leftovers, and the firmware.
esp_power_loss_snapshot_ps() {
    # shellcheck disable=SC2016 # Literal PowerShell.
    printf '%s\n' '$ErrorActionPreference = "Stop"'
    engine_install_esp_ps
    cat <<'PS'
    Write-Output "snapshot-begin"
    $verdict = ""
    $vf = "C:\wootc\install\recovery-verdict.json"
    if (Test-Path -LiteralPath $vf) { $verdict = (Get-Content -LiteralPath $vf -Raw | ConvertFrom-Json).verdict }
    Write-Output "verdict=$verdict"
    $state = ""
    $sf = "C:\wootc\state.json"
    if (Test-Path -LiteralPath $sf) { $state = (Get-Content -LiteralPath $sf -Raw | ConvertFrom-Json).state }
    Write-Output "state=$state"
    $armed = Get-Content -LiteralPath "C:\wootc\install\armed.json" -Raw | ConvertFrom-Json
    Write-Output ("armed-guid=" + $armed.bcdGuid)
    $rels = @{}
    foreach ($p in $armed.espFileHashes.PSObject.Properties) {
        Write-Output ("armed-hash " + $p.Name + " " + $p.Value)
        $rels[$p.Name] = $true
    }
    foreach ($r in "EFI/wootc/deployer-vmlinuz", "EFI/wootc/deployer-initramfs.img", "EFI/fedora/grub.cfg", "EFI/wootc/grub.cfg") { $rels[$r] = $true }
    foreach ($r in $rels.Keys) {
        $f = Join-Path $espRoot ($r -replace "/", "\")
        $h = "missing"
        if (Test-Path -LiteralPath $f -PathType Leaf) { $h = (Get-FileHash -LiteralPath $f -Algorithm SHA256).Hash.ToLowerInvariant() }
        Write-Output "esp $r $h"
    }
    foreach ($n in "deployer-vmlinuz", "deployer-initramfs.img") {
        $f = "C:\wootc\install\$n"
        if (Test-Path -LiteralPath $f -PathType Leaf) { Write-Output ("canonical $n " + (Get-FileHash -LiteralPath $f -Algorithm SHA256).Hash.ToLowerInvariant()) }
    }
    $left = @(Get-ChildItem -LiteralPath (Join-Path $espRoot "EFI\wootc") -Filter "phase2-*" -File -ErrorAction SilentlyContinue | ForEach-Object { "EFI/wootc/" + $_.Name })
    $left += @(Get-ChildItem -LiteralPath (Join-Path $espRoot "EFI\fedora") -Filter "*.new" -File -ErrorAction SilentlyContinue | ForEach-Object { "EFI/fedora/" + $_.Name })
    foreach ($l in $left) { Write-Output "leftover $l" }
    Write-Output "firmware-begin"
    bcdedit.exe /enum firmware
    Write-Output "firmware-end"
    Write-Output "fwbootmgr-begin"
    bcdedit.exe /enum "{fwbootmgr}"
    Write-Output "fwbootmgr-end"
    Write-Output "snapshot-end"
PS
    engine_install_esp_release_ps
}

esp_power_loss_snapshot() { # <host file>
    qga_powershell "$(esp_power_loss_snapshot_ps)" 2>"$1.stderr" | tr -d '\r' > "$1" || true
}

# Runs a recover command of the installed app without a restart. Its output
# goes to <host file>, its exit code to ESP_POWER_LOSS_RC.
esp_power_loss_recover() { # <flag> <host file>
    local out rc=0
    case "$1" in -try-again|-repair-boot) ;; *) return 1 ;; esac
    out=$(qga_powershell '$exe = "C:\wootc\install\wootc.exe"
if (-not (Test-Path -LiteralPath $exe)) { $exe = "C:\wootc\wootc.exe" }
& cmd.exe /d /c ("`"" + $exe + "`" recover '"$1"' -no-reboot 2>&1"); exit $LASTEXITCODE' 2>&1) || rc=$?
    printf '%s\n' "${out//$'\r'/}" > "$2"
    ESP_POWER_LOSS_RC="$rc"
}

esp_power_loss_check() { # <assertion> <what holds> <check arg>...
    local assertion="$1" what="$2" out rc=0
    shift 2
    out=$(python3 "$SCRIPT_DIR/esp-power-loss-check.py" "$@") || rc=$?
    [ "$rc" -eq 0 ] || printf '%s\n' "$out" | head -n 40 | sed 's/^/    check: /'
    case "$rc" in
        0) product_pass "$assertion" "$what ($out)" ;;
        3) product_fail "$assertion: $what: $out"; return 1 ;;
        *) infra_fail "$assertion: $what: $out"; return 1 ;;
    esac
}

# From Windows' first start after the cut to the restart into the deployer.
# Returns 1 when the run cannot go on.
esp_power_loss_run() {
    local dir="$ARTIFACT_DIR/esp-power-loss" deadline
    mkdir -p "$dir"
    # QGA answers before the startup task (recover --startup) has written this
    # boot's verdict, and a recover run now would race that task. Any other
    # verdict is left to the check, after the deadline.
    deadline=$(deadline_in 180)
    while ! past_deadline "$deadline"; do
        qga_read 'C:\wootc\install\recovery-verdict.json' 2>/dev/null | tr -d '\r' \
            | grep -q '"verdict"[[:space:]]*:[[:space:]]*"interrupted"' && break
        sleep 5
    done
    step "ESP power loss: Windows started after the cut; the ESP and the boot order must be recoverable..."
    esp_power_loss_snapshot "$dir/interrupted.txt"
    vm_screendump esp-power-loss-windows
    esp_power_loss_check esp-power-loss-interrupted \
        "after the power cut during Phase 2 staging, Windows starts first and the install is recorded as interrupted" \
        interrupted "$dir/interrupted.txt" || return 1

    esp_power_loss_recover -try-again "$dir/try-again.out.txt"
    esp_power_loss_snapshot "$dir/try-again.txt"
    esp_power_loss_check esp-power-loss-try-again \
        "Try again put the installer's boot files back and armed the deployer; Windows stays first" \
        restored "$dir/interrupted.txt" "$dir/try-again.txt" "$dir/try-again.out.txt" "$ESP_POWER_LOSS_RC" || return 1

    esp_power_loss_recover -repair-boot "$dir/repair-boot.out.txt"
    esp_power_loss_snapshot "$dir/repair-boot.txt"
    esp_power_loss_check esp-power-loss-repair-boot \
        "Repair boot on the restored ESP re-staged the chain without a false refusal; Windows stays first" \
        repaired "$dir/try-again.txt" "$dir/repair-boot.txt" "$dir/repair-boot.out.txt" "$ESP_POWER_LOSS_RC" || return 1

    step "ESP power loss: restarting Windows into the armed deployer..."
    engine_install_restart || return 1
    # The loop that waits for the deployer must not take this Windows for the
    # one that came back; it goes on once the restart has begun.
    deadline=$(deadline_in 180)
    while ! past_deadline "$deadline" && qga_windows_probe 10; do sleep 5; done
    return 0
}
