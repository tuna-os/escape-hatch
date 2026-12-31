# shellcheck shell=bash
# The MSIX arm of the native GUI E2E (run-e2e.sh --msix-package, e2e-hosted.yml
# input msix_package): the guest installs the app as the dev-signed MSIX that
# the native-installer job packed from the same bundle, instead of the preview
# installer. It runs the items of the checklist in windows/docs/msix.md that
# a disposable Windows VM can do and an agent-free run can accept:
#
#   1  trust the dev certificate and install (this file: msix_install)
#   2  start through the package application id (the GUI launch; run-e2e.sh)
#   1, 2 and 3 again on the desktop, with pictures: Settings, the Start menu
#      and a link in Edge (msix_gui_checks)
#   4  the elevated engine runs from the package folder (gui-native.sh)
#   5  C:\wootc state, the ESP entries, the one-time BCD entry and the
#      deployer boot: the existing Phase-1 and Phase-2 checks, not copied here
#   6  the USB write, on a virtual USB disk, and then the start of a second VM
#      from that disk, on its own line (only with --msix-usb-write)
#   7  uninstall flow, then Remove-AppxPackage (needs --uninstall-check)
#   8  a higher version installed over the first one while the move is armed
#      (needs --msix-update)
#
# Each line is PASS, FAIL or NOT RUN with its checklist item number, the way
# shell/packaging/msix/test-msix-install.ps1 prints them. Item 6 without
# --msix-usb-write and item 8 without --msix-update stay manual and print as
# such. The run id in the workflow log is the evidence windows/docs/msix.md
# waits for; nothing is "proven" without it.
#
# Needs gui-native.sh, qga_powershell, wootc_annotation_field
# (result-runner.sh), migration_put (migration.sh, item 6), step/info/pass/fail/infra_fail/
# product_pass/product_fail (run-e2e.sh), MSIX_DIR on the host and
# WOOTC_FAILURE_LEDGER.

MSIX_GUEST_DIR='C:\ProgramData\wootc-e2e-msix'
MSIX_BUDGET="${MSIX_BUDGET:-900}"
MSIX_FAMILY='EscapeHatch.EscapeHatch_fjygz19jrdjsa'
MSIX_PUBLISHER='CN=00398F6B-4DAD-4526-90A6-2903E9F842C0'
# The versions e2e-hosted.yml packs: EscapeHatch.msix and, for --msix-update,
# EscapeHatch-update.msix.
MSIX_FIRST_VERSION='0.0.1.0'
MSIX_UPDATE_VERSION='0.0.2.0'
# The one full name that may be registered on the machine after the update.
MSIX_UPDATE_FULL_NAME="EscapeHatch.EscapeHatch_${MSIX_UPDATE_VERSION}_x64__${MSIX_FAMILY##*_}"
MSIX_USER_OUT=""
# shellcheck disable=SC2034 # Read by gui_native_observe_integrity (gui-native.sh).
MSIX_ITEM4_DONE=false

# msix_record N STATUS: keeps a result for the failure annotation
# (wootc_msix_checklist_summary, result-runner.sh). It is only a report: an
# error here changes nothing in the run.
msix_record() {
    [ -n "${WOOTC_MSIX_CHECKLIST:-}" ] || return 0
    { printf '%s=%s\n' "$1" "$2" >> "$WOOTC_MSIX_CHECKLIST"; } 2>/dev/null || true
}

# msix_note LINES: the reasons and details behind msix-checklist.txt, in
# msix-checklist-reasons.txt beside it (same artifact). Only a report too.
msix_note() {
    [ -n "${WOOTC_MSIX_CHECKLIST:-}" ] && [ ! -d "$WOOTC_MSIX_CHECKLIST" ] && [ -n "$1" ] || return 0
    { printf '%s\n' "$1" >> "${WOOTC_MSIX_CHECKLIST%.txt}-reasons.txt"; } 2>/dev/null || true
}

# msix_item PASS|FAIL|NOT_RUN N MESSAGE: one checklist line.
msix_item() {
    local status="$1" item="$2" message status_line annotation_type annotation
    shift 2
    message="$*"
    case "$status" in
        PASS) status_line="PASS: checklist item $item: $message"; annotation_type=notice ;;
        FAIL) status_line="FAIL: checklist item $item: $message"; annotation_type=error ;;
        NOT_RUN) status_line="NOT RUN: checklist item $item: $message"; annotation_type=notice ;;
        *) return 1 ;;
    esac
    msix_record "$item" "$status"
    msix_note "$item=$status ${message//[$'\r\n']/ }"
    annotation="$message"
    annotation="${annotation//'%'/'%25'}"
    annotation="${annotation//$'\r'/'%0D'}"
    annotation="${annotation//$'\n'/'%0A'}"
    annotation="::$annotation_type title=MSIX checklist item $item::$annotation"
    printf '%s\n%s\n' "$status_line" "$annotation"
    if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
        printf '%s\n%s\n' "$status_line" "$annotation" >> "$GITHUB_STEP_SUMMARY"
    fi
}

# Classify the environment captured by the activated shell, not the registry
# values that were staged before Explorer handed the package off.
msix_drive_mode_failure() {
    local out="${1//$'\r'/}"
    [[ "$out" =~ ^shell-env:\ WOOTC_E2E_DRIVE=([^[:space:]]+)\ WOOTC_PRELOAD=([^[:space:]]+)$ ]] || return 2
    [[ "${BASH_REMATCH[1]}" == 1 && "${BASH_REMATCH[2]}" == 0 ]] && return 1
    msix_item FAIL 4 "the activated shell process did not receive the drive-mode environment; the readiness marker was not written"
}

# Read the startup probe written by Wootc.Shell itself. HKLM is verified during
# staging, but Explorer activation can start the shell with Explorer's older
# environment block.
msix_drive_mode_check() {
    local final="${1:-false}" probe query_rc check_rc shell_env
    if probe=$(qga_powershell '$ErrorActionPreference = "Stop"
$e = Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
Write-Output ("machine-env: WOOTC_E2E_DRIVE=" + $e.WOOTC_E2E_DRIVE + " WOOTC_PRELOAD=" + $e.WOOTC_PRELOAD)
$probe = "C:\ProgramData\wootc-e2e-msix\shell-environment.txt"
if (Test-Path -LiteralPath $probe) { Get-Content -LiteralPath $probe -Raw } else { Write-Output "shell-env: unavailable" }' 2>&1); then
        shell_env=$(printf '%s\n' "${probe//$'\r'/}" | grep '^shell-env:' | tail -n 1)
        if msix_drive_mode_failure "$shell_env"; then
            product_fail msix-item-4 "MSIX checklist item 4: the activated shell process did not receive drive mode"
            return 1
        else
            check_rc=$?
            if [ "$check_rc" -ne 1 ]; then
                if [ "$final" = true ]; then
                    info "MSIX checklist item 4: the activated shell did not leave an environment probe; readiness timeout remains unclassified"
                    printf '%s\n' "$probe" | sed 's/^/  environment probe: /'
                fi
            fi
        fi
    else
        query_rc=$?
        infra_fail "MSIX checklist item 4: QGA failed reading the activated shell environment probe (exit $query_rc)"
        if [ -n "$probe" ]; then
            printf '%s\n' "$probe" | sed 's/^/  QGA response: /'
        fi
        return 1
    fi
}

# PowerShell for msix_readiness_warning: at most four lines, each on its own
# try, so one failure does not hide the others. "refused" names the files the
# package checks of the shell and the engine refuse. "windows-owned" names the
# unrecorded files they accept (ProtectedPackage.cs, native_package_store.go).
msix_readiness_ps() {
    cat <<'PS'
try { Write-Output ("processes: shell=" + @(Get-Process -Name Wootc.Shell -ErrorAction SilentlyContinue).Count + " engine=" + @(Get-Process -Name wootc-engine -ErrorAction SilentlyContinue).Count) }
catch { Write-Output "processes: unavailable" }
$envLine = ""
try { $envLine = [string](Get-Content -LiteralPath "C:\ProgramData\wootc-e2e-msix\shell-environment.txt" -ErrorAction Stop | Where-Object { $_ -like "shell-env:*" } | Select-Object -First 1) } catch { $envLine = "" }
if ($envLine) { Write-Output $envLine } else { Write-Output "shell-env: unavailable" }
try {
    $root = (Get-AppxPackage -AllUsers -Name EscapeHatch.EscapeHatch | Select-Object -First 1).InstallLocation
    if (-not $root) { throw "the MSIX is not registered" }
    $root = $root.TrimEnd("\") + "\"
    $owned = "AppxManifest.xml","AppxBlockMap.xml","AppxSignature.p7x","[Content_Types].xml","AppxMetadata/CodeIntegrity.cat"
    $recorded = @((Get-Content -LiteralPath ($root + "native-package.json") -Raw -ErrorAction Stop | ConvertFrom-Json).files.PSObject.Properties | ForEach-Object { $_.Name })
    $extra = @(Get-ChildItem -LiteralPath $root -Recurse -File -Force -ErrorAction Stop | ForEach-Object { $_.FullName.Substring($root.Length).Replace("\", "/") } | Where-Object { $_ -cne "native-package.json" -and $recorded -cnotcontains $_ })
    $refused = @($extra | Where-Object { $owned -cnotcontains $_ })
    $names = @($refused | Select-Object -First 8) -join ", "
    if (-not $names) { $names = "none" }
    Write-Output ("unrecorded: refused=" + $refused.Count + " (" + $names + ")")
    Write-Output ("unrecorded: windows-owned=" + (@($extra | Where-Object { $owned -ccontains $_ }) -join ", "))
} catch { Write-Output ("unrecorded: unavailable (" + $_.Exception.Message + ")") }
PS
}

# The MSIX run missed readiness: one ::warning:: line with what the guest
# shows. One bounded call, best effort: it always returns 0 and records no
# failure, so the caller's own failure stands.
msix_readiness_warning() {
    local out line text="" lines=0
    out=$(WOOTC_QGA_CALL_TIMEOUT=60 qga_powershell "$(msix_readiness_ps)" 2>&1) \
        || out="${out:+$out$'\n'}the guest call failed"
    out="${out//$'\r'/}"
    [[ $'\n'"$out" == *$'\n'shell-env:* ]] || out="${out:+$out$'\n'}shell-env: unavailable"
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        # Four lines are normal; an error text could have many more.
        lines=$((lines + 1))
        [ "$lines" -gt 8 ] || text+="${text:+; }$(wootc_annotation_field "$line")"
    done <<< "$out"
    printf '::warning::MSIX readiness missed, guest: %s\n' "$text"
    return 0
}

# ── Checklist item 6: the USB write, on a virtual USB disk (#672) ──────────
# Off by default (run-e2e.sh --msix-usb-write). A blank file becomes a
# removable USB disk of the VM for this item only. The installed app writes
# to it in its own USB installer mode: the signed Bootables catalog names the
# image, the helper downloads it, and the app starts the helper again with
# administrator rights for the write. After the detach, a second VM starts from
# the disk (usb-boot-check.py), and its claim has its own line. Not shown here:
# a physical stick, and a physical computer.
MSIX_USB_FILE=/storage/msix-usb.img
MSIX_USB_SIZE=8G
# The smallest installer in that catalog (2.2 GB on 2026-12-23). The guest and
# the runner each hold it once.
MSIX_USB_SYSTEM="${MSIX_USB_SYSTEM:-arkane-linux}"
MSIX_USB_WATCH_DIR='C:\ProgramData\wootc-e2e-msix-usb'

# How the bytes on the disk compare with the image, from the evidence $1:
# "same", "relocated", "refuted" or "not-observed". The image is what the helper
# was given (hashed in the guest). The other hash is of the file behind the disk
# (hashed on the host, so not the helper's own read-back).
# "relocated": the raw hash differs, and usb-image-diff.py proved that the only
# change is a backup GPT moved to the end of the larger disk. Its line has the
# hash of the disk without that change. The helper has no code that edits a
# GPT, and it reads the disk back before Windows reads the new partition table.
# That Windows moves the backup GPT is an inference (run 51453832544).
msix_usb_bytes() {
    local out="${1//$'\r'/}" image written relocated
    image=$(printf '%s\n' "$out" | sed -n 's/^usb-image: \(bytes=[1-9][0-9]* sha256=[0-9a-f]\{64\}\)$/\1/p')
    written=$(printf '%s\n' "$out" | sed -n 's/^usb-written: \(bytes=[1-9][0-9]* sha256=[0-9a-f]\{64\}\)$/\1/p')
    # All lines of that name: with a second one, of any form, none counts.
    relocated=$(printf '%s\n' "$out" | grep '^usb-gpt-relocated:' || true)
    if [ -z "$image" ] || [ -z "$written" ]; then
        printf 'not-observed'
    elif [ "$image" = "$written" ]; then
        printf 'same'
    elif [ "$relocated" = "usb-gpt-relocated: $image" ]; then
        printf 'relocated'
    else
        printf 'refuted'
    fi
}

# The value of the field $2 (pid, rid, elevated, sid, error or path) of the
# usb-helper line $1; nothing when the line does not have it.
msix_usb_helper_field() {
    if [ "$2" = path ]; then
        [[ "$1" != *' path='* ]] || printf '%s' "${1##* path=}"
    elif [[ "${1%% device=*} " =~ \ $2=([^\ ]+)\  ]]; then
        printf '%s' "${BASH_REMATCH[1]}"
    fi
}

# What the usb-helper line $1 says about the elevated-helper claim: "good",
# "refuted" (a field that was read contradicts the claim) or "not-observed" (no
# contradiction, but a field could not be read).
msix_usb_helper_state() {
    local path_re rid elevated sid path
    path_re=$(gui_native_integrity_path_re 'tunaos-media-helper\.exe')
    if grep -qiE "^usb-helper: pid=[0-9]+ rid=0x3000 elevated=1 sid=S-1-5-21-[0-9-]+ device=.* path=$path_re$" <<< "$1"; then
        printf 'good'
        return 0
    fi
    rid=$(msix_usb_helper_field "$1" rid)
    elevated=$(msix_usb_helper_field "$1" elevated)
    sid=$(msix_usb_helper_field "$1" sid)
    path=$(msix_usb_helper_field "$1" path)
    if [ "${rid:-0x3000}" != 0x3000 ] || [ "${elevated:-1}" != 1 ] \
        || { [ "${sid:-unknown}" != unknown ] && [[ "$sid" != S-1-5-21-* ]]; } \
        || { [ -n "$path" ] && ! grep -qiE "^$path_re$" <<< "$path"; }; then
        printf 'refuted'
    else
        printf 'not-observed'
    fi
}

# The claims of item 6 that the evidence $1 does not prove, as space-separated
# <claim>=<status> entries; nothing when all hold. "refuted" means the
# evidence shows the opposite, "not-observed" that it has no answer.
msix_usb_failures() {
    local out="${1//$'\r'/}" helpers count good target bytes before after states line failed=""
    helpers=$(printf '%s\n' "$out" | grep '^usb-helper: ' || true)
    # Without its last line the watcher can have missed a helper.
    printf '%s\n' "$out" | grep -qx 'usb-watch-done' || helpers=""
    count=$(printf '%s' "$helpers" | grep -c '^usb-helper: ' || true)

    if [ "$count" -eq 0 ]; then
        failed+=" elevated-helper=not-observed"
    else
        states=$(while IFS= read -r line; do msix_usb_helper_state "$line"; echo; done <<< "$helpers")
        # One contradiction refutes the claim, also next to an unreadable helper.
        case "$states" in
            *refuted*) failed+=" elevated-helper=refuted" ;;
            *not-observed*) failed+=" elevated-helper=not-observed" ;;
        esac
    fi

    # Every write names the one USB disk, and the start of each other disk
    # (its partition table) is the same as before.
    target=$(printf '%s\n' "$out" | sed -n 's/^usb-target: \([0-9][0-9]*\)$/\1/p')
    before=$(printf '%s\n' "$out" | sed -n 's/^disk-head-before: \([0-9]* [0-9a-f]\{64\}\)$/\1/p' | sort)
    after=$(printf '%s\n' "$out" | sed -n 's/^disk-head-after: \([0-9]* [0-9a-f]\{64\}\)$/\1/p' | sort)
    good=$(printf '%s\n' "$helpers" | grep -ciE "^usb-helper: .* device=\\\\\\\\\\.\\\\PHYSICALDRIVE${target:-none}\\|" || true)
    if [ "$count" -eq 0 ] || [ -z "$target" ] || [ -z "$before" ] || [ -z "$after" ] \
        || ! printf '%s\n' "$out" | grep -q '^usb-disks-before: [0-9]'; then
        failed+=" only-virtual-disk=not-observed"
    elif [ "$good" -ne "$count" ] || [ "$before" != "$after" ] || ! printf '%s\n' "$out" | grep -qx 'usb-disks-before: 0'; then
        failed+=" only-virtual-disk=refuted"
    fi

    bytes=$(msix_usb_bytes "$out")
    case "$bytes" in
        same|relocated) ;;
        *) failed+=" written-bytes=$bytes" ;;
    esac
    printf '%s' "${failed# }"
}

# What the watch read of the first two helpers in the evidence $1 that do not
# prove elevated-helper: one line of at most 400 characters, or nothing. It
# gives the kind of the account, never the SID. The callers escape it.
msix_usb_helper_diagnosis() {
    local out="${1//$'\r'/}" line value account text="" shown=0
    while IFS= read -r line; do
        [ -n "$line" ] && [ "$(msix_usb_helper_state "$line")" != good ] || continue
        value=$(msix_usb_helper_field "$line" sid)
        case "$value" in
            S-1-5-21-*) account=user ;;
            ''|unknown) account=unknown ;;
            *) account=other ;;
        esac
        text+="${text:+; }helper pid=$(msix_usb_helper_field "$line" pid)"
        value=$(msix_usb_helper_field "$line" rid)
        text+=" rid=${value:-unknown}"
        value=$(msix_usb_helper_field "$line" elevated)
        text+=" elevated=${value:-unknown}"
        value=$(msix_usb_helper_field "$line" error)
        text+="${value:+ error=${value:0:20}} account=$account"
        # A path in the package folder has about 105 characters.
        value=$(msix_usb_helper_field "$line" path)
        [ "${#value}" -le 110 ] || value="${value:0:107}..."
        text+=" path=${value:-empty}"
        shown=$((shown + 1))
        [ "$shown" -lt 2 ] || break
    done < <(grep '^usb-helper: ' <<< "$out")
    [ "${#text}" -le 400 ] || text="${text:0:397}..."
    printf '%s' "$text"
}

# Why written-bytes is refuted, from the diagnostic lines of the evidence $1:
# what the app showed, why the change is no GPT relocation, how much differs,
# the first four runs of changed bytes and the first two ranges. One line of at
# most $2 characters (900 by default). The callers escape it for the annotation.
msix_usb_diagnosis() {
    local out="${1//$'\r'/}" limit="${2:-900}" app diff line text
    app=$(sed -n '/^usb-ui: result /{s///p;q}' <<< "$out")
    if [ -n "$app" ]; then
        text="the app showed '${app:0:120}'"
    else
        app=$(sed -n '/^usb-ui: error /{s///p;q}' <<< "$out")
        text="the app showed no result${app:+ (${app:0:120})}"
    fi
    line=$(sed -n '/^usb-gpt-relocated: no (/{s/^usb-gpt-relocated: //p;q}' <<< "$out")
    [ -z "$line" ] || text+="; GPT relocation: ${line:0:160}"
    diff=$(sed -n '/^usb-diff: /{s///p;q}' <<< "$out")
    if [[ "$diff" =~ ^chunks=([0-9]+)\ differ=([0-9]+)\  ]]; then
        text+="; differ=${BASH_REMATCH[2]}/${BASH_REMATCH[1]} chunks of 1 MiB"
        # The bytes come first: the limit below cuts the end.
        line=$(sed -n '/^usb-diff-bytes: /{s///p;q}' <<< "$out")
        [ -z "$line" ] || text+="; bytes: $line"
        while IFS= read -r line; do
            [ -z "$line" ] || text+="; $line"
        done < <(sed -n 's/^usb-diff-bytes-run: //p' <<< "$out" | sed -n '1,4p')
        while IFS= read -r line; do
            [ -z "$line" ] || text+="; $line"
        done < <(sed -n 's/^usb-diff-range: //p' <<< "$out" | sed -n '1,2p')
    else
        text+="; comparison ${diff:-not recorded}"
    fi
    [ "${#text}" -le "$limit" ] || text="${text:0:limit-3}..."
    printf '%s' "$text"
}

msix_usb_verdict() {
    local failed claims helper="" bytes="the bytes on it are the image"
    failed=$(msix_usb_failures "$1")
    if [ -z "$failed" ]; then
        [ "$(msix_usb_bytes "$1")" != relocated ] \
            || bytes="the bytes on it are the image except for three GPT header fields (CRC, backup LBA, last usable LBA), which were updated for the larger disk after the write"
        msix_item PASS 6 "on a virtual USB disk: tunaos-media-helper.exe ran elevated from the package folder under WindowsApps, wrote only that disk, and $bytes; this line does not cover a start from the disk (see the boot line), and no physical stick was written"
        product_pass msix-item-6 "MSIX checklist item 6: the packaged helper wrote the image to the virtual USB disk"
    else
        claims="$failed"
        [[ "$claims" != *elevated-helper=* ]] || helper=$(msix_usb_helper_diagnosis "$1")
        failed+="${helper:+; $helper}"
        # Both reasons together keep the limit of one.
        [[ "$claims" != *written-bytes=refuted* ]] || failed+="; $(msix_usb_diagnosis "$1" "$((900 - ${#helper}))")"
        msix_item FAIL 6 "on a virtual USB disk, not proven: $failed"
        product_fail "MSIX checklist item 6: the USB write is not proven ($failed)"
    fi
}

# The boot claim of item 6, from the usb-boot lines $1 of usb-boot-check.py. It
# has its own line. PASS needs the VM to start and the installer to report from
# inside it; a timeout or a missing line is never a PASS. The disk is blamed only
# when the check ran to its end; a second VM that broke, or a script that was
# cut off, is the runner's fault.
msix_usb_boot_verdict() {
    local out="${1//$'\r'/}" status=not-observed blame=infra why
    why=$(sed -n 's/^usb-boot: \(no-evidence\|vm-failed\|not-run\) //p' <<< "$out" | head -n 1)
    if grep -qx 'usb-boot: vm-started' <<< "$out"; then
        if grep -qx 'usb-boot: installer-running pid=[0-9]*' <<< "$out"; then
            status=proven
        elif grep -qx 'usb-boot: installer-absent' <<< "$out"; then
            status=refuted
            blame=product
            why='the system on the disk started, but the installer did not stay running'
        elif grep -q '^usb-boot: no-evidence ' <<< "$out"; then
            blame=product
        fi
    elif grep -q '^usb-boot: not-run ' <<< "$out"; then
        blame=none
    fi
    why="${why:-the boot check did not finish}"
    if [ "$status" = proven ]; then
        msix_item PASS '6 boot' "on a virtual USB disk: a second VM with only the written disk started from it, and the installer (os-installer) ran in its live session; no physical stick and no physical computer was used"
        product_pass msix-item-6-boot "MSIX checklist item 6: a VM started the installer from the written virtual USB disk"
        return 0
    fi
    msix_item FAIL '6 boot' "on a virtual USB disk, not proven: installer-start=$status (${why:0:200})"
    case "$blame" in
        product) product_fail "MSIX checklist item 6: the start from the written virtual USB disk is not proven (installer-start=$status)" ;;
        infra) infra_fail "MSIX checklist item 6: the second VM for the written virtual USB disk did not run to the end of its check" ;;
    esac
}

# Starts a second VM from the detached disk file, saves its evidence in the
# artifacts and prints the usb-boot lines. Always returns 0.
msix_usb_boot() {
    local out="" remote=/tmp/wootc-usb-boot-evidence local_dir="$ARTIFACT_DIR/msix-usb-boot"
    # shellcheck disable=SC2086 # DOCKER may carry a runtime prefix.
    if $DOCKER cp "$SCRIPT_DIR/usb-boot-check.py" "$CONTAINER_NAME:/tmp/usb-boot-check.py" >/dev/null 2>&1; then
        out=$($DOCKER exec "$CONTAINER_NAME" timeout -k 30 900 python3 /tmp/usb-boot-check.py "$MSIX_USB_FILE" "$remote" 720 \
            | grep '^usb-boot: ') || true
        $DOCKER cp "$CONTAINER_NAME:$remote" "$local_dir" >/dev/null 2>&1 || true
        $DOCKER exec "$CONTAINER_NAME" rm -rf "$remote" >/dev/null 2>&1 || true
        if command -v ffmpeg >/dev/null 2>&1 && [ -f "$local_dir/screen.ppm" ] \
            && ffmpeg -y -loglevel error -i "$local_dir/screen.ppm" "$local_dir/screen.png" </dev/null >/dev/null 2>&1; then
            rm -f "$local_dir/screen.ppm"
        fi
    fi
    printf '%s\n' "$out"
}

# PowerShell that prints the USB disks of Windows.
msix_usb_disks_ps() {
    cat <<'PS'
$usb = @(Get-CimInstance Win32_DiskDrive | Where-Object { $_.InterfaceType -eq "USB" })
Write-Output ("usb-disks: " + $usb.Count)
foreach ($d in $usb) { Write-Output ("usb-disk: " + $d.Index + " size=" + $d.Size + " media=" + $d.MediaType + " serial=" + $d.SerialNumber) }
PS
}

# PowerShell that hashes the first MiB of each disk except $1. A FileStream
# refuses a \\.\ path, so the handle comes from CreateFile.
msix_usb_heads_ps() { # <disk number to leave out> <before|after>
    printf '%s\n' "\$skip = $1" "\$when = '$2'"
    cat <<'PS'
$ErrorActionPreference = "Stop"
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
public static class WootcRawDisk {
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    public static extern SafeFileHandle CreateFile(string name, uint access, uint share, IntPtr security, uint mode, uint flags, IntPtr template);
}
'@
foreach ($d in @(Get-CimInstance Win32_DiskDrive | Where-Object { $_.Index -ne $skip })) {
    $handle = [WootcRawDisk]::CreateFile($d.DeviceID, 2147483648, 3, [IntPtr]::Zero, 3, 0, [IntPtr]::Zero)
    if ($handle.IsInvalid) { throw ("cannot read disk " + $d.Index) }
    $stream = New-Object IO.FileStream($handle, [IO.FileAccess]::Read, 65536)
    try {
        $head = New-Object byte[] 1048576
        $have = 0
        while ($have -lt $head.Length) {
            $n = $stream.Read($head, $have, $head.Length - $have)
            if ($n -le 0) { throw ("short read of disk " + $d.Index) }
            $have += $n
        }
    } finally { $stream.Dispose() }
    $digest = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($head)).Replace("-", "").ToLowerInvariant()
    Write-Output ("disk-head-" + $when + ": " + $d.Index + " " + $digest)
}
PS
}

# QMP helper in the container: attach or detach the disk.
msix_usb_qmp() {
    # The QMP client has its own 15 s deadline.
    # shellcheck disable=SC2086 # DOCKER may carry a runtime prefix.
    $DOCKER exec "$CONTAINER_NAME" python3 /tmp/qmp-usb-disk.py "$@"
}

# What the app showed at the end, from MSIX_USER_OUT, as evidence lines. $1 is
# the exit status of the drive script. A script that threw has no result line:
# its error text comes after its last own line and before PowerShell's "At
# <file>:<line> char:<column>". Only ASCII stays: Windows writes another code
# page, and grep would take the whole evidence for a binary file.
msix_usb_app_lines() {
    local out error
    out=$(printf '%s' "${MSIX_USER_OUT//$'\r'/}" | LC_ALL=C tr -c '\n -~' '?')
    grep -E '^usb-ui: (result|detail) ' <<< "$out" || true
    [ "$1" -ne 0 ] || return 0
    error=$(awk '/^usb-ui: /{ text = ""; ended = 0; next } /^At .*char:[0-9]+/{ ended = 1 } !ended { text = text " " $0 } END { print text }' <<< "$out" \
        | tr -s '[:space:]' ' ')
    error="${error# }"
    error="${error% }"
    error="${error:-no error text}"
    printf 'usb-ui: error %s\n' "${error:0:300}"
}

# The SHA-256 of the first $1 bytes of the file behind the disk.
msix_usb_disk_sha() {
    # shellcheck disable=SC2016,SC2086 # The command runs in the container.
    $DOCKER exec "$CONTAINER_NAME" sh -c 'head -c "$1" "$2" | sha256sum' sh "$1" "$MSIX_USB_FILE" | cut -d' ' -f1
}

# Where the first $1 bytes of the disk differ from the image, as the evidence
# lines of usb-image-diff.py. msix_usb_bytes reads the usb-gpt-relocated line;
# the usb-diff lines are diagnostics only. Always returns 0.
msix_usb_diff() {
    local bytes="$1" chunks="$ARTIFACT_DIR/usb-image-chunks.txt" head="$ARTIFACT_DIR/usb-image-head.txt" out=""
    # shellcheck disable=SC2086
    if ! qga_read "$MSIX_USB_WATCH_DIR\\usb-image-chunks.txt" > "$chunks" 2>/dev/null; then
        out='usb-diff: unavailable (the chunk digests could not be read from the guest)'
    elif ! $DOCKER cp "$chunks" "$CONTAINER_NAME:/tmp/usb-image-chunks.txt" >/dev/null 2>&1 \
        || ! $DOCKER cp "$SCRIPT_DIR/usb-image-diff.py" "$CONTAINER_NAME:/tmp/usb-image-diff.py" >/dev/null 2>&1; then
        out='usb-diff: unavailable (the comparison could not be copied into the container)'
    else
        # Without the head, usb-image-diff.py says so and compares the chunks.
        if qga_read "$MSIX_USB_WATCH_DIR\\usb-image-head.txt" > "$head" 2>/dev/null; then
            $DOCKER cp "$head" "$CONTAINER_NAME:/tmp/usb-image-head.txt" >/dev/null 2>&1 || true
        fi
        # The limit keeps a stuck read from holding up the detach.
        out=$($DOCKER exec "$CONTAINER_NAME" timeout 600 python3 /tmp/usb-image-diff.py "$MSIX_USB_FILE" "$bytes" /tmp/usb-image-chunks.txt /tmp/usb-image-head.txt 2>/dev/null \
            | grep -E '^usb-(diff|gpt-relocated)') || true
    fi
    printf '%s\n' "${out:-usb-diff: unavailable (the comparison did not run)}"
}

# Steps between the attach and the detach. Prints the evidence lines that
# msix_usb_failures reads into the file $1. A step that fails returns early:
# its claims then have no line and count as not observed.
msix_usb_write() {
    local evidence="$1" out="" target deadline bytes sha drive_rc=0 staged="$ARTIFACT_DIR/msix-usb-watch.ps1"
    deadline=$(( $(date +%s) + ${MSIX_USB_APPEAR_BUDGET:-90} ))
    while :; do
        out=$(qga_powershell "$(msix_usb_disks_ps)" 2>&1 | tr -d '\r' || true)
        target=$(printf '%s\n' "$out" | sed -n 's/^usb-disk: \([0-9][0-9]*\) .*/\1/p')
        if printf '%s\n' "$out" | grep -qx 'usb-disks: 1' && [ -n "$target" ]; then break; fi
        if [ "$(date +%s)" -ge "$deadline" ]; then
            infra_fail "MSIX checklist item 6: Windows does not show exactly one USB disk: $(printf '%s' "$out" | tr '\n' ' ' | cut -c1-200)"
            return 1
        fi
        sleep 3
    done
    info "  virtual USB disk: $(printf '%s\n' "$out" | grep '^usb-disk: ')"
    printf 'usb-target: %s\n' "$target" >> "$evidence"
    qga_powershell "$(msix_usb_heads_ps "$target" before)" >> "$evidence" 2>&1 || true

    # A clean app start: the running shell holds the pages of the move, and a
    # drive directive left on disk could act in the new one.
    # shellcheck disable=SC2016
    qga_powershell 'Stop-Process -Name Wootc.Shell -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath C:\wootc\e2e-drive.json -Force -ErrorAction SilentlyContinue
$dir = "'"$MSIX_USB_WATCH_DIR"'"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
Remove-Item -LiteralPath "$dir\usb-watch.log","$dir\usb-watch.stop","$dir\usb-image-chunks.txt","$dir\usb-image-head.txt" -Force -ErrorAction SilentlyContinue' >/dev/null 2>&1 || true
    # PS 5.1 needs BOM + CRLF (AGENTS.md R4).
    { printf '\xEF\xBB\xBF'; { gui_native_integrity_type_ps; cat "$SCRIPT_DIR/msix-usb-watch.ps1"; } | sed 's/$/\r/'; } > "$staged"
    migration_put "$staged" "$MSIX_USB_WATCH_DIR\\watch.ps1" || { infra_fail "MSIX checklist item 6: could not stage the helper watch"; return 1; }
    qga_powershell "Start-Process -FilePath powershell.exe -WindowStyle Hidden -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-File','$MSIX_USB_WATCH_DIR\\watch.ps1')" >/dev/null || true
    if ! msix_usb_wait_log usb-watching 90; then
        infra_fail "MSIX checklist item 6: the helper watch did not start"
        return 1
    fi

    MSIX_BUDGET=3300 msix_user_run usbwrite "\$System = '$MSIX_USB_SYSTEM'
\$DiskNumber = $target
$(cat "$SCRIPT_DIR/msix-usb-drive.ps1")" || { drive_rc=1; info "  the app's USB write did not reach its result screen"; }
    msix_usb_app_lines "$drive_rc" >> "$evidence" || true

    qga_powershell "Set-Content -LiteralPath '$MSIX_USB_WATCH_DIR\\usb-watch.stop' -Value stop" >/dev/null 2>&1 || true
    msix_usb_wait_log 'usb-watch-(done|failed: .*)' 600 || info "  the helper watch did not finish"
    qga_read "$MSIX_USB_WATCH_DIR\\usb-watch.log" >> "$evidence" 2>/dev/null || true
    qga_powershell "$(msix_usb_heads_ps "$target" after)" >> "$evidence" 2>&1 || true

    bytes=$(tr -d '\r' < "$evidence" | sed -n 's/^usb-image: bytes=\([1-9][0-9]*\) .*/\1/p')
    [ -n "$bytes" ] || return 0
    sha=$(msix_usb_disk_sha "$bytes") || return 0
    printf 'usb-written: bytes=%s sha256=%s\n' "$bytes" "$sha" >> "$evidence"
    # The usb-gpt-relocated line can explain another hash (msix_usb_bytes). The
    # usb-diff lines and usb-written-again do not affect the verdict.
    msix_usb_diff "$bytes" >> "$evidence"
    # Another hash than usb-written: something still changes the disk.
    sha=$(msix_usb_disk_sha "$bytes") || return 0
    printf 'usb-written-again: bytes=%s sha256=%s\n' "$bytes" "$sha" >> "$evidence"
}

# Waits until the watch log has a line that matches the ERE $1.
msix_usb_wait_log() { # <ERE> <seconds>
    local deadline
    deadline=$(( $(date +%s) + $2 ))
    while :; do
        if qga_read "$MSIX_USB_WATCH_DIR\\usb-watch.log" 2>/dev/null | tr -d '\r' | grep -qxE "$1"; then return 0; fi
        [ "$(date +%s)" -lt "$deadline" ] || return 1
        sleep 5
    done
}

# Returns 1 when the written disk may still be in the VM: the caller must stop.
msix_usb_check() {
    [ "${MSIX_USB_WRITE:-false}" = true ] || return 0
    local evidence="$ARTIFACT_DIR/msix-usb-evidence.txt" tool ready=true detached=true
    local booted='usb-boot: not-run the app wrote no image to the disk'
    step "MSIX checklist item 6: writing a virtual USB disk from the installed package..."
    : > "$evidence"
    qga_powershell "$(msix_usb_disks_ps)" 2>&1 | tr -d '\r' | sed -n 's/^usb-disks: /usb-disks-before: /p' >> "$evidence" || true
    # shellcheck disable=SC2086
    for tool in qmp-optical-media.py qmp-usb-disk.py; do
        $DOCKER cp "$SCRIPT_DIR/$tool" "$CONTAINER_NAME:/tmp/$tool" || ready=false
    done
    # shellcheck disable=SC2016,SC2086 # The command runs in the container.
    $DOCKER exec "$CONTAINER_NAME" sh -c 'rm -f "$1" && truncate -s "$2" "$1"' sh "$MSIX_USB_FILE" "$MSIX_USB_SIZE" || ready=false
    if [ "$ready" = true ] && msix_usb_qmp attach "$MSIX_USB_FILE"; then
        msix_usb_write "$evidence" || true
        # Before the uninstall restarts Windows: the disk now holds a system
        # that the firmware could start.
        if ! msix_usb_qmp detach; then
            detached=false
            infra_fail "MSIX checklist item 6: the virtual USB disk could not be detached; the run stops before Windows restarts"
        fi
    else
        infra_fail "MSIX checklist item 6: the virtual USB disk could not be attached"
    fi
    # Before the file goes: only a disk that left the Windows VM is booted.
    if [ "$detached" = false ]; then
        booted='usb-boot: not-run the disk is still attached to the Windows VM'
    elif grep -q '^usb-written: ' "$evidence"; then
        info "  starting a second VM from the written virtual USB disk..."
        booted=$(msix_usb_boot)
        printf '%s\n' "$booted" > "$ARTIFACT_DIR/msix-usb-boot.txt"
    fi
    # shellcheck disable=SC2016,SC2086
    $DOCKER exec "$CONTAINER_NAME" rm -f "$MSIX_USB_FILE" || true
    sed 's/^/    usb: /' "$evidence"
    msix_usb_verdict "$(cat "$evidence")"
    msix_usb_boot_verdict "$booted"
    [ "$detached" = false ] || return 0
    msix_item NOT_RUN 7 "the written virtual USB disk is still attached, so the uninstall flow, which restarts Windows, did not run"
    msix_not_run_items
    return 1
}

# ── Items 1, 2 and 3 on the VM desktop (#927) ──────────────────────────────
# These drive the desktop as a person does and take a picture of each result.
# Their lines are "1 gui", "2 gui" and "3 gui", apart from items 1 to 3 above.
# PASS needs the result to be observed. NOT RUN: the run could not drive or
# read the desktop. An agent opens the pictures (msix-gui-*.png).
MSIX_GUI_TARGET='yellowfin%3Agnome%3Alinux%2Famd64'
# The name Windows shows for the package: brand/apply.py rewrites it.
MSIX_GUI_NAME='Escape Hatch'
# Seconds the guest waits for the app, and seconds from the start of the Start
# search script to the first key (its console must be up before Start opens).
MSIX_GUI_APP_WAIT=60
MSIX_GUI_TYPE_DELAY=30

# The verdicts print "<PASS|FAIL|NOT_RUN> <reason>" for the evidence $1.
msix_gui_settings_verdict() {
    local out="${1//$'\r'/}"
    if ! grep -qx 'settings-window: found' <<< "$out"; then
        echo "NOT_RUN step=window: the Settings window was not found"
    elif grep -qx 'settings-failed: set-text' <<< "$out"; then
        echo "NOT_RUN step=set-text: the text of the search box of Installed apps could not be set"
    elif grep -qx 'settings-failed: read-list' <<< "$out"; then
        echo "NOT_RUN step=list-not-readable: an error stopped the read of the Installed apps list"
    elif ! grep -qx 'settings-search: done' <<< "$out"; then
        echo "NOT_RUN step=search-box: the search box of Installed apps was not found"
    elif ! grep -qx 'settings-done' <<< "$out"; then
        echo "NOT_RUN step=list-not-readable: the script stopped while it read the Installed apps list"
    elif grep -qx 'settings-entry: present' <<< "$out"; then
        echo "PASS Settings, Installed apps shows an $MSIX_GUI_NAME entry after a search for it"
    elif ! grep -qx 'settings-list: readable' <<< "$out"; then
        echo "NOT_RUN step=list-not-readable: no entry of the Installed apps list could be read, not even Microsoft Edge"
    else
        echo "FAIL Settings, Installed apps shows no $MSIX_GUI_NAME entry after a search for it"
    fi
}

msix_gui_start_verdict() {
    local out="${1//$'\r'/}" pid
    if ! grep -qx 'app-observed' <<< "$out"; then
        echo "NOT_RUN the processes of the guest could not be read"
        return 0
    fi
    pid=$(sed -n 's/^app-process: pid=\([0-9]*\) .*/\1/p' <<< "$out")
    if [ -z "$pid" ] && ! grep -qx 'start-search: shows-app' <<< "$out"; then
        echo "NOT_RUN Start search was not seen to show the app, and Enter started no app process"
    elif [ -z "$pid" ]; then
        echo "FAIL no app process from the package folder started after Start, a search for $MSIX_GUI_NAME and Enter"
    elif ! grep -qx 'window-observed' <<< "$out"; then
        echo "NOT_RUN the app process started, but its window could not be read"
    elif grep -qxF -f <(sed 's/.*/app-window: pid=&/' <<< "$pid") <(sed -n 's/ handle=[1-9][0-9]*$//p' <<< "$out"); then
        echo "PASS Start, a search for $MSIX_GUI_NAME and Enter started the app from the package folder, and it has a window"
    else
        echo "FAIL the app process started from the Start menu has no window"
    fi
}

msix_gui_link_verdict() {
    local out="${1//$'\r'/}" prompt='no browser prompt was accepted'
    ! grep -qx 'edge-prompt: accepted' <<< "$out" || prompt='the browser prompt was accepted'
    if ! grep -qx 'edge-page: shown' <<< "$out" || ! grep -qx 'edge-link: clicked' <<< "$out"; then
        echo "NOT_RUN Edge did not show the test page, or its link could not be clicked"
    elif ! grep -qx 'app-observed' <<< "$out"; then
        echo "NOT_RUN the processes of the guest could not be read"
    elif grep -qiE "^app-process: .*tunaos-media-writer://build/?\?target=${MSIX_GUI_TARGET//'%3A'/(%3A|:)}( |\"|$)" <<< "$out"; then
        echo "PASS a link on a page in Edge started the app from the package folder with that link ($prompt)"
    elif grep -q '^app-process: ' <<< "$out"; then
        echo "FAIL the app started from the Edge link, but its command line does not have that link ($prompt)"
    elif grep -qx 'edge-prompt: accepted' <<< "$out"; then
        echo "FAIL no app process from the package folder started from the Edge link ($prompt)"
    else
        echo "NOT_RUN the browser prompt could not be accepted, and no app process started"
    fi
}

# msix_gui_report N "<status> <reason>"
msix_gui_report() {
    local status="${2%% *}" reason="${2#* }"
    msix_item "$status" "$1 gui" "$reason"
    [ "$status" != FAIL ] || product_fail "MSIX checklist item $1 on the VM desktop: $reason"
}

# Closes the app, Edge and Settings, so that each check sees only what it
# started and the later items find none of them. "msix-gui-closed" is printed
# only when no process runs from the package folder.
msix_gui_close() {
    local out
    # shellcheck disable=SC2016
    out=$(qga_powershell '$ErrorActionPreference = "Stop"
$root = (Get-AppxPackage -AllUsers -Name EscapeHatch.EscapeHatch | Select-Object -First 1).InstallLocation
if (-not $root) { throw "the MSIX is not registered" }
Remove-Item -LiteralPath C:\wootc\e2e-drive.json -Force -ErrorAction SilentlyContinue
Stop-Process -Name msedge,SystemSettings -Force -ErrorAction SilentlyContinue
function Get-AppProcess { Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($root + "\", [StringComparison]::OrdinalIgnoreCase) } }
foreach ($p in @(Get-AppProcess)) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 2
if (@(Get-AppProcess).Count -ne 0) { throw "the app still runs" }
Write-Output "msix-gui-closed"' 2>&1) || true
    grep -qx 'msix-gui-closed' <<< "${out//$'\r'/}"
}

# Waits for an app process from the package folder, and prints it. The call
# gets a longer limit than the wait, or "no app" would never be reported.
msix_gui_observe_app() {
    # shellcheck disable=SC2016
    WOOTC_QGA_CALL_TIMEOUT=$((MSIX_GUI_APP_WAIT + 60)) qga_powershell '$ErrorActionPreference = "Stop"
$root = (Get-AppxPackage -AllUsers -Name EscapeHatch.EscapeHatch | Select-Object -First 1).InstallLocation
if (-not $root) { throw "the MSIX is not registered" }
$deadline = (Get-Date).AddSeconds('"$MSIX_GUI_APP_WAIT"')
do {
    $found = @(Get-CimInstance Win32_Process | Where-Object { $_.Name -eq "Wootc.Shell.exe" -and $_.ExecutablePath -and $_.ExecutablePath.StartsWith($root + "\", [StringComparison]::OrdinalIgnoreCase) })
    if ($found.Count -eq 0) { Start-Sleep -Seconds 2 }
} while ($found.Count -eq 0 -and (Get-Date) -lt $deadline)
foreach ($p in $found) { Write-Output ("app-process: pid=" + $p.ProcessId + " cmd=" + $p.CommandLine) }
Write-Output "app-observed"' 2>/dev/null | tr -d '\r' || true
}

# PowerShell (in the user's session) for the UI Automation of a window.
msix_gui_uia_ps() {
    local q="'"
    printf "\$product = '%s'\n" "${MSIX_GUI_NAME//$q/$q$q}"
    cat <<'PS'
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$Automation = [System.Windows.Automation.AutomationElement]
function Find-Window([string]$like) {
    $Automation::RootElement.FindAll("Children", [System.Windows.Automation.Condition]::TrueCondition) |
        Where-Object { $_.Current.Name -like $like } | Select-Object -First 1
}
function Find-In($window, [string]$type, [string]$like) {
    $window.FindAll("Descendants", [System.Windows.Automation.Condition]::TrueCondition) |
        Where-Object { $_.Current.ControlType.ProgrammaticName -like "ControlType.$type" -and $_.Current.Name -like $like } | Select-Object -First 1
}
# An entry of a list or of search results, never the box that holds the typed
# text, and nothing inside $box.
function Find-Entry($window, [string]$name, $box) {
    $typed = @(if ($box) { $box; $box.FindAll("Descendants", [System.Windows.Automation.Condition]::TrueCondition) })
    $window.FindAll("Descendants", [System.Windows.Automation.Condition]::TrueCondition) |
        Where-Object { ($_.Current.Name -eq $name -or $_.Current.Name.StartsWith("$name,", [StringComparison]::OrdinalIgnoreCase)) -and $_.Current.ControlType -ne [System.Windows.Automation.ControlType]::Edit -and $typed -notcontains $_ } | Select-Object -First 1
}
function Wait-For([scriptblock]$find) {
    foreach ($i in 1..30) { $found = & $find; if ($found) { return $found }; Start-Sleep -Seconds 1 }
}
PS
}

msix_gui_settings_ps() {
    msix_gui_uia_ps
    cat <<'PS'
# The box is an Edit named like "Search apps", or the Edit inside a control
# with that name. The page can also name it just "Search": then only its
# AutomationId tells it apart.
function Find-SearchBox($window) {
    $named = @($window.FindAll("Descendants", [System.Windows.Automation.Condition]::TrueCondition) |
        Where-Object { $_.Current.Name -like "*Search apps*" -or $_.Current.AutomationId -eq "SystemSettings_StorageSense_AppSizesListFilter_DisplayStringValue" })
    foreach ($e in $named) { if ($e.Current.ControlType -eq [System.Windows.Automation.ControlType]::Edit) { return $e } }
    foreach ($e in $named) { $inner = Find-In $e "Edit" "*"; if ($inner) { return $inner } }
}
function Limit([string]$text) {
    $text = $text -replace "\s+", " "
    $text.Substring(0, [Math]::Min(80, $text.Length))
}
# At most 30 candidates, for a run that could not drive the page. With -entries
# they are the list entries and then the other named elements.
function Write-Diag($root, [string]$scope, [string]$problem, [switch]$entries) {
    if ($problem) { Write-Output ("settings-diag: error=" + (Limit $problem)) }
    try {
        $found = @($root.FindAll($scope, [System.Windows.Automation.Condition]::TrueCondition))
        if ($entries) {
            $found = @($found | Where-Object { $_.Current.ControlType.ProgrammaticName -eq "ControlType.ListItem" }) +
                @($found | Where-Object { $_.Current.ControlType.ProgrammaticName -ne "ControlType.ListItem" -and $_.Current.Name })
        } elseif ($scope -eq "Descendants") {
            $found = @($found | Where-Object { $_.Current.ControlType.ProgrammaticName -match "Edit|ComboBox" -or $_.Current.Name -like "*Search*" -or $_.Current.AutomationId -like "*Search*" })
        }
        Write-Output ("settings-diag: candidates=" + $found.Count)
        foreach ($e in ($found | Select-Object -First 30)) {
            Write-Output ("settings-diag: type=" + $e.Current.ControlType.ProgrammaticName + " name=" + (Limit $e.Current.Name) + " id=" + (Limit $e.Current.AutomationId))
        }
    } catch { Write-Output ("settings-diag: error=" + (Limit $_.Exception.Message)) }
}
function Set-Search($box, [string]$text) {
    $box.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue($text)
}
# An error that no step below expects still reaches the reasons file.
trap { Write-Output ("settings-diag: error=" + (Limit $_.Exception.Message)); Write-Output "settings-done"; exit 1 }
# Waits as Wait-For does, and reads again after an error. $script:problem keeps
# the error of the last read, and is empty when that read was clean.
# Its parameter is not $find: Wait-For has one, which would hide it.
function Wait-Read([scriptblock]$read) {
    $script:problem = ""
    Wait-For { try { & $read; $script:problem = "" } catch { $script:problem = $_.Exception.Message } }
}
Start-Process "ms-settings:appsfeatures"
$window = Wait-Read { Find-Window "Settings" }
if ($window) {
    Write-Output "settings-window: found"
    # The page loads after its window appears; a tree that still changes throws.
    $box = Wait-Read { Find-SearchBox $window }
    if ($box) {
        try {
            Set-Search $box $product
            Write-Output "settings-search: done"
        } catch {
            Write-Output "settings-failed: set-text"
            Write-Diag $window "Descendants" $_.Exception.Message
            Write-Output "settings-done"
            return
        }
        Start-Sleep -Seconds 3
        if (Wait-Read { Find-Entry $window $product $box }) { Write-Output "settings-entry: present" }
        elseif ($script:problem) {
            # Not read is not absent.
            Write-Output "settings-failed: read-list"
            Write-Diag $window "Descendants" $script:problem -entries
        } else {
            Write-Output "settings-entry: absent"
            # Windows 11 always has Edge: without its entry the list was not read.
            $set = $false
            try {
                Set-Search $box "Microsoft Edge"
                $set = $true
            } catch {
                Write-Output "settings-failed: set-text"
                Write-Diag $window "Descendants" $_.Exception.Message
            }
            if ($set) {
                Start-Sleep -Seconds 3
                if (Wait-Read { Find-Entry $window "Microsoft Edge" $box }) { Write-Output "settings-list: readable" }
                else { Write-Diag $window "Descendants" $script:problem -entries }
            }
        }
    } else { Write-Diag $window "Descendants" $script:problem }
} else { Write-Diag $Automation::RootElement "Children" $script:problem }
Write-Output "settings-done"
PS
}

# Waits, while the host types, for Start search to show the app.
msix_gui_search_ps() {
    msix_gui_uia_ps
    cat <<'PS'
foreach ($i in 1..90) {
    $window = Find-Window "Search"
    if ($window -and (Find-Entry $window $product)) { Write-Output "start-search: shows-app"; break }
    Start-Sleep -Seconds 1
}
PS
}

# The sendkey names that type $1, or status 1 for a character with none.
msix_gui_keys() {
    local text="${1,,}" keys=() i c
    for ((i = 0; i < ${#text}; i++)); do
        c="${text:i:1}"
        case "$c" in
            [a-z0-9]) keys+=("$c") ;;
            ' ') keys+=(spc) ;;
            -) keys+=(minus) ;;
            .) keys+=(dot) ;;
            *) return 1 ;;
        esac
    done
    echo "${keys[*]}"
}

msix_gui_link_ps() {
    msix_gui_uia_ps
    printf '$dir = "%s"\n$link = "tunaos-media-writer://build?target=%s"\n' "$MSIX_GUEST_DIR" "$MSIX_GUI_TARGET"
    cat <<'PS'
Set-Content -LiteralPath "$dir\link.html" -Encoding ascii -Value "<title>wootc link test</title><a href=`"$link`">Open the test link</a>"
Start-Process -FilePath msedge.exe -ArgumentList "--no-first-run", ([Uri]"$dir\link.html").AbsoluteUri
$window = Wait-For { Find-Window "wootc link test*" }
if (-not $window) { return }
Write-Output "edge-page: shown"
$anchor = Wait-For { Find-In $window "Hyperlink" "Open the test link" }
if (-not $anchor) { return }
$anchor.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
Write-Output "edge-link: clicked"
$open = Wait-For { Find-In $window "Button" "Open" }
if ($open) {
    # Edge ignores a click on a prompt that has only just appeared.
    Start-Sleep -Seconds 2
    $open.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
    Write-Output "edge-prompt: accepted"
}
PS
}

# Always returns 0: the lines and the failure ledger carry the verdicts. It
# runs after item 5 and closes what it starts.
msix_gui_checks() {
    local out app keys search typing
    step "MSIX checklist items 1, 2 and 3 on the VM desktop..."
    demo_sendkeys shift || true

    if msix_gui_close; then
        msix_user_run settings "$(msix_gui_settings_ps)" || true
        sleep 3
        vm_screendump msix-gui-settings
        msix_gui_report 1 "$(msix_gui_settings_verdict "$MSIX_USER_OUT")"
        msix_note "$(printf '%s\n' "${MSIX_USER_OUT//$'\r'/}" | grep '^settings-diag: ' | head -n 40 | cut -c1-300 || true)"
    else
        msix_gui_report 1 "NOT_RUN the app, Edge and Settings could not be closed before the check"
    fi

    if ! msix_gui_close; then
        msix_gui_report 2 "NOT_RUN the app could not be closed before the check"
    elif ! keys=$(msix_gui_keys "$MSIX_GUI_NAME"); then
        msix_gui_report 2 "NOT_RUN the product name cannot be typed with the keys of the harness"
    else
        # The console of the search script would close an open Start menu, so
        # the script starts first and the keys follow while it waits.
        # shellcheck disable=SC2086 # One argument for each key.
        ( sleep "$MSIX_GUI_TYPE_DELAY"; demo_sendkeys esc && demo_sendkeys meta_l && sleep 3 && demo_sendkeys $keys || exit 1 ) &
        typing=$!
        msix_user_run start "$(msix_gui_search_ps)" || true
        search="$MSIX_USER_OUT"
        if ! wait "$typing"; then
            msix_gui_report 2 "NOT_RUN the keys could not be sent to the VM"
        else
            sleep 5
            vm_screendump msix-gui-start-search
            if ! demo_sendkeys ret; then
                msix_gui_report 2 "NOT_RUN the keys could not be sent to the VM"
            else
                app=$(msix_gui_observe_app)
                out=""
                if grep -q '^app-process: ' <<< "$app"; then
                    sleep 20
                    # shellcheck disable=SC2016
                    msix_user_run window 'foreach ($p in @(Get-Process -Name Wootc.Shell -ErrorAction SilentlyContinue)) { Write-Output ("app-window: pid=" + $p.Id + " handle=" + $p.MainWindowHandle) }
Write-Output "window-observed"' || true
                    out="$MSIX_USER_OUT"
                    sleep 3
                fi
                vm_screendump msix-gui-start-app
                msix_gui_report 2 "$(msix_gui_start_verdict "$search"$'\n'"$app"$'\n'"$out")"
            fi
        fi
    fi

    if msix_gui_close; then
        # Edge's first-run pages would cover the test page.
        qga_powershell 'New-Item -Path HKLM:\SOFTWARE\Policies\Microsoft\Edge -Force | Out-Null
Set-ItemProperty -Path HKLM:\SOFTWARE\Policies\Microsoft\Edge -Name HideFirstRunExperience -Value 1 -Type DWord' >/dev/null 2>&1 || true
        msix_user_run link "$(msix_gui_link_ps)" || true
        out="$MSIX_USER_OUT"
        app=""
        if grep -q '^edge-link: clicked' <<< "$out"; then
            app=$(msix_gui_observe_app)
            sleep 20
        fi
        vm_screendump msix-gui-browser-link
        msix_gui_report 3 "$(msix_gui_link_verdict "$out"$'\n'"$app")"
        qga_powershell 'Remove-ItemProperty -Path HKLM:\SOFTWARE\Policies\Microsoft\Edge -Name HideFirstRunExperience -ErrorAction SilentlyContinue' >/dev/null 2>&1 || true
    else
        msix_gui_report 3 "NOT_RUN the app and Edge could not be closed before the check"
    fi

    msix_gui_close || infra_fail "MSIX checklist items 1 to 3: the app could not be closed after the desktop checks"
    return 0
}

# The items no VM run does. Never a silent skip.
msix_not_run_items() {
    msix_item NOT_RUN 3 "the tunaos-media-writer link without a browser is proven by the windows-msix-spike install job on a hosted runner, not repeated in the VM; the link from a browser is the line of item 3 gui"
    # With --msix-usb-write, msix_usb_check printed the line of item 6.
    [ "${MSIX_USB_WRITE:-false}" = true ] || { msix_record 6 NOT_RUN; msix_note "6=NOT_RUN manual: no USB stick in the VM, and the write was not requested"; printf 'NOT RUN: manual checklist item 6: the helper writes a real USB device, and the device starts a computer (the VM has no USB stick to sacrifice)\n'; }
    [ "${MSIX_UPDATE:-false}" = true ] || { msix_record 8 NOT_RUN; msix_note "8=NOT_RUN manual: the update was not requested"; printf 'NOT RUN: manual checklist item 8: a higher-version package installed over this one, then the recovery task paths checked (needs --msix-update, the update_check input of windows-e2e-msix.yml; see "Updates and the recovery tasks" under Open problems in windows/docs/msix.md)\n'; }
}

# PowerShell for the stage script: sets $msix and, for an MSIX install, counts
# only the files native-package.json records (Windows adds the manifest, the
# block map and the signature) and prints the registered identity.
msix_verify_ps() {
    if [ "${NATIVE_INSTALLER:-}" != msix ]; then
        printf '%s\n' '$msix = $false'
        return 0
    fi
    # shellcheck disable=SC2016
    printf '%s\n' '$msix = $true' \
        '$present = @($m.files.PSObject.Properties | Where-Object { Test-Path -LiteralPath (Join-Path $bundle $_.Name) -PathType Leaf }).Count' \
        '$pk = @(Get-AppxPackage -AllUsers -Name EscapeHatch.EscapeHatch)' \
        'if ($pk.Count -ne 1) { Write-Output ("MSIX-REGISTERED: " + $pk.Count) } else { Write-Output ("msix-identity: " + $pk[0].Name + " " + $pk[0].PackageFamilyName + " " + $pk[0].Publisher + " " + $pk[0].Version) }'
}

# The package application id the launcher starts, as PowerShell that sets
# $launch (the e2e-ready marker comes from the shell the package starts).
msix_launch_ps() {
    # shellcheck disable=SC2016
    printf '%s\n' '$fam = (Get-AppxPackage -AllUsers -Name EscapeHatch.EscapeHatch | Select-Object -First 1).PackageFamilyName' \
        'if (-not $fam) { throw "the MSIX is not registered" }' \
        '$launch = "explorer.exe shell:AppsFolder\$fam!App"'
}

# Runs a PowerShell 5.1 script as the autologged user in their desktop session
# (Add-AppxPackage and Remove-AppxPackage act on the current user), through a
# one-shot scheduled task like the GUI launch. Sets MSIX_USER_OUT to its output.
# msix_user_run NAME BODY; returns 0 only when the script exited 0.
msix_user_run() {
    local name="$1" body="$2" b64 out rc=1
    [[ "$name" =~ ^[a-z]+$ ]] || return 1
    b64=$(printf '%s' "$body" | base64 -w0)
    # shellcheck disable=SC2016
    out=$(qga_powershell '$ErrorActionPreference = "Stop"
$dir = "'"$MSIX_GUEST_DIR"'"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$g = cmd.exe /d /c "icacls $dir /grant *S-1-5-32-545:(OI)(CI)M 2>&1"
[IO.File]::WriteAllBytes("$dir\'"$name"'.ps1", [Convert]::FromBase64String("'"$b64"'"))
Remove-Item "$dir\'"$name"'.rc","$dir\'"$name"'.log" -Force -ErrorAction SilentlyContinue
@"
@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$dir\'"$name"'.ps1" > "$dir\'"$name"'.log" 2>&1
>"$dir\'"$name"'.rc" echo rc=%ERRORLEVEL%
"@ | Set-Content -Path "$dir\'"$name"'.cmd" -Encoding ascii
$who = ""
foreach ($i in 1..36) {
    $who = (Get-CimInstance Win32_ComputerSystem).UserName -replace "^.*\\",""
    if ($who) { break }
    Start-Sleep -Seconds 5
}
if (-not $who) { throw "no interactive user to run the MSIX step as" }
Write-Output ("running as: " + $who)
$start = (Get-Date).AddMinutes(-1).ToString("HH:mm")
$mk = cmd.exe /d /c "schtasks /Create /TN wootc-msix-'"$name"' /SC ONCE /ST $start /TR $dir\'"$name"'.cmd /RU $who /IT /RL LIMITED /F 2>&1"
if ($LASTEXITCODE -ne 0) { throw ("schtasks /Create failed: " + ($mk -join " ")) }
$rn = cmd.exe /d /c "schtasks /Run /TN wootc-msix-'"$name"' 2>&1"
if ($LASTEXITCODE -ne 0) { throw ("schtasks /Run failed: " + ($rn -join " ")) }
Write-Output "task-started"' 2>&1) || true
    printf '%s\n' "$out" | sed 's/^/    msix: /'
    printf '%s\n' "${out//$'\r'/}" | grep -qx 'task-started' || { MSIX_USER_OUT="$out"; return 1; }
    if gui_native_wait_rc "$MSIX_GUEST_DIR\\$name.rc" "$MSIX_BUDGET" gui_native_exit_verdict >/dev/null; then rc=0; fi
    MSIX_USER_OUT=$(qga_powershell "Get-Content '$MSIX_GUEST_DIR\\$name.log' -ErrorAction SilentlyContinue; schtasks /Delete /TN wootc-msix-$name /F 2>&1 | Out-Null" 2>&1 | tr -d '\r' || true)
    printf '%s\n' "$MSIX_USER_OUT" | sed "s/^/    msix-$name: /"
    return "$rc"
}

# Checklist item 1: copy the package, trust the certificate for the machine,
# install for the autologged user.
msix_install() {
    local digest cer_digest out pk_ps
    [ -s "$MSIX_DIR/EscapeHatch.msix" ] && [ -s "$MSIX_DIR/EscapeHatch-dev.cer" ] \
        || { infra_fail "the MSIX or its certificate is missing in $MSIX_DIR"; return 1; }
    digest=$(sha256sum "$MSIX_DIR/EscapeHatch.msix" | cut -d' ' -f1)
    cer_digest=$(sha256sum "$MSIX_DIR/EscapeHatch-dev.cer" | cut -d' ' -f1)
    # shellcheck disable=SC2016
    out=$(WOOTC_QGA_CALL_TIMEOUT=900 qga_powershell '$ErrorActionPreference = "Stop"
$dir = "'"$MSIX_GUEST_DIR"'"
if (Test-Path -LiteralPath $dir) { Remove-Item -LiteralPath $dir -Recurse -Force }
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$g = cmd.exe /d /c "icacls $dir /grant *S-1-5-32-545:(OI)(CI)M 2>&1"
Copy-Item "\\host.lan\Data\native-msix\EscapeHatch.msix" "$dir\EscapeHatch.msix" -Force
Copy-Item "\\host.lan\Data\native-msix\EscapeHatch-dev.cer" "$dir\EscapeHatch-dev.cer" -Force
Write-Output ("msix-digest: " + (Get-FileHash -LiteralPath "$dir\EscapeHatch.msix" -Algorithm SHA256).Hash.ToLowerInvariant())
Write-Output ("cer-digest: " + (Get-FileHash -LiteralPath "$dir\EscapeHatch-dev.cer" -Algorithm SHA256).Hash.ToLowerInvariant())
$old = @(Get-AppxPackage -AllUsers -Name EscapeHatch.EscapeHatch)
foreach ($p in $old) { Remove-AppxPackage -Package $p.PackageFullName -AllUsers }
$cert = Import-Certificate -FilePath "$dir\EscapeHatch-dev.cer" -CertStoreLocation Cert:\LocalMachine\TrustedPeople
if ($cert.Subject -ne "'"$MSIX_PUBLISHER"'") { throw ("the certificate subject is " + $cert.Subject) }
if (-not (Test-Path ("Cert:\LocalMachine\TrustedPeople\" + $cert.Thumbprint))) { throw "the certificate is not in the store" }
Write-Output ("trusted: " + $cert.Thumbprint)' 2>&1) || true
    printf '%s\n' "$out" | sed 's/^/    msix: /'
    out="${out//$'\r'/}"
    if ! printf '%s\n' "$out" | grep -qx "msix-digest: $digest" || ! printf '%s\n' "$out" | grep -qx "cer-digest: $cer_digest" \
        || ! printf '%s\n' "$out" | grep -q '^trusted: [0-9A-F]\{40\}$'; then
        msix_item FAIL 1 "the package did not reach the guest whole, or its certificate was not trusted in LocalMachine\\TrustedPeople"
        infra_fail "MSIX copy or certificate trust failed in the guest"
        return 1
    fi
    pk_ps='$ErrorActionPreference = "Stop"
Add-AppxPackage -Path "'"$MSIX_GUEST_DIR"'\EscapeHatch.msix"
$found = @(Get-AppxPackage -Name EscapeHatch.EscapeHatch)
if ($found.Count -ne 1) { throw ("Get-AppxPackage found " + $found.Count + " packages") }
Write-Output ("registered: " + $found[0].PackageFullName)'
    if ! msix_user_run install "$pk_ps"; then
        msix_item FAIL 1 "Add-AppxPackage did not install the dev-signed package for the user"
        infra_fail "Add-AppxPackage failed in the guest"
        return 1
    fi
    msix_item PASS 1 "the dev certificate is trusted in LocalMachine\\TrustedPeople and Add-AppxPackage installed the package for the user"
}

# Checklist item 8, first half: bring the higher version to the guest, trust
# its own run-only certificate, then close the app. The install is done at this
# point, so the engine has nothing left to write; it gets 30 s to end by
# itself after its shell is gone. "msix-app-closed" is printed only when no
# process runs from the package folder.
msix_update_prepare_ps() {
    # shellcheck disable=SC2016
    printf '%s\n' '$ErrorActionPreference = "Stop"' '$dir = "'"$MSIX_GUEST_DIR"'"'
    cat <<'PS'
Copy-Item "\\host.lan\Data\native-msix\EscapeHatch-update.msix" "$dir\EscapeHatch-update.msix" -Force
Copy-Item "\\host.lan\Data\native-msix\EscapeHatch-update-dev.cer" "$dir\EscapeHatch-update-dev.cer" -Force
Write-Output ("msix-digest: " + (Get-FileHash -LiteralPath "$dir\EscapeHatch-update.msix" -Algorithm SHA256).Hash.ToLowerInvariant())
Write-Output ("cer-digest: " + (Get-FileHash -LiteralPath "$dir\EscapeHatch-update-dev.cer" -Algorithm SHA256).Hash.ToLowerInvariant())
$cert = Import-Certificate -FilePath "$dir\EscapeHatch-update-dev.cer" -CertStoreLocation Cert:\LocalMachine\TrustedPeople
if (-not (Test-Path ("Cert:\LocalMachine\TrustedPeople\" + $cert.Thumbprint))) { throw "the certificate is not in the store" }
Write-Output ("trusted: " + $cert.Thumbprint)
$root = (Get-AppxPackage -AllUsers -Name EscapeHatch.EscapeHatch | Select-Object -First 1).InstallLocation
if (-not $root) { throw "the MSIX is not registered" }
$root = $root.TrimEnd([char]92) + [char]92
function Get-AppProcess { Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($root, [StringComparison]::OrdinalIgnoreCase) } }
Stop-Process -Name Wootc.Shell -Force -ErrorAction SilentlyContinue
$deadline = (Get-Date).AddSeconds(30)
while (@(Get-AppProcess).Count -gt 0 -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 1 }
foreach ($p in @(Get-AppProcess)) {
    Write-Output ("still running, stopping: " + $p.Name)
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Seconds 2
$left = @(Get-AppProcess)
if ($left.Count -ne 0) { throw ("the app still runs: " + (($left | ForEach-Object { $_.Name }) -join ", ")) }
Write-Output "msix-app-closed"
PS
    # The recovery tasks before the update, read as SYSTEM.
    msix_recovery_tasks_ps before-
}

# PowerShell that prints both recovery tasks, each line with the prefix $1.
msix_recovery_tasks_ps() {
    sed "s/@P@/${1:-}/" <<'PS'
foreach ($name in "wootc-recovery","wootc-recovery-prompt") {
    try {
        $task = Get-ScheduledTask -TaskName $name -TaskPath "\" -ErrorAction SilentlyContinue
        if ($null -eq $task) { Write-Output ("@P@recovery-task-missing: " + $name); continue }
        $actions = @($task.Actions)
        Write-Output ("@P@recovery-task: " + $name + " actions=" + $actions.Count + " execute=" + $actions[0].Execute + " arguments=" + $actions[0].Arguments)
    } catch { Write-Output ("@P@recovery-task-error: " + $name + " " + ($_.Exception.Message -replace "\s+", " ")) }
}
PS
}

# What the recovery needs after the update, read as SYSTEM. It only observes:
# msix_update_failures has the expected values. Windows can remove the replaced
# version a moment after Add-AppxPackage returns, so the machine-wide list gets
# 60 s to come down to one package; what is left then is what it prints.
msix_update_observe_ps() {
    cat <<'PS'
$ErrorActionPreference = "Stop"
$deadline = (Get-Date).AddSeconds(60)
while (@(Get-AppxPackage -AllUsers -Name EscapeHatch.EscapeHatch).Count -gt 1 -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 2 }
foreach ($p in @(Get-AppxPackage -AllUsers -Name EscapeHatch.EscapeHatch)) { Write-Output ("all-users: " + $p.PackageFullName) }
PS
    msix_recovery_tasks_ps
    cat <<'PS'
$actual = ""
$armed = ""
try { $actual = (Get-FileHash -LiteralPath "C:\wootc\install\wootc.exe" -Algorithm SHA256).Hash.ToLowerInvariant() } catch { Write-Output ("engine copy: " + $_.Exception.Message) }
try { $armed = [string](Get-Content -LiteralPath "C:\wootc\install\armed.json" -Raw | ConvertFrom-Json).exeHash } catch { Write-Output ("armed.json: " + $_.Exception.Message) }
Write-Output ("engine-copy: actual=" + $actual + " armed=" + $armed)
$fw = (bcdedit.exe /enum "{fwbootmgr}") -join " "
if ($fw -match "bootsequence") { Write-Output "bcd-one-shot: armed" } else { Write-Output "bcd-one-shot: absent" }
Write-Output "msix-update-observed"
PS
}

# The claims of item 8 that the output $1 does not prove, space-separated;
# nothing when every claim holds.
msix_update_failures() {
    local out="${1:-}" failed="" line hash=""
    out="${out//$'\r'/}"
    _msix_update_claim() {
        printf '%s\n' "$out" | grep -qxF -- "$2" || failed+="${failed:+ }$1"
    }
    _msix_update_claim first-version "msix-update-from: $MSIX_FIRST_VERSION"
    _msix_update_claim startup-task-before 'before-recovery-task: wootc-recovery actions=1 execute=C:\wootc\install\wootc.exe arguments=recover --startup'
    _msix_update_claim logon-task-before 'before-recovery-task: wootc-recovery-prompt actions=1 execute=C:\wootc\install\wootc.exe arguments=recover --prompt'
    _msix_update_claim "one-package-at-$MSIX_UPDATE_VERSION" "msix-update-to: registered=1 version=$MSIX_UPDATE_VERSION"
    # Every machine-wide line counts, not only the expected one: a version that
    # stayed for another user is a second line.
    [ "$(printf '%s\n' "$out" | grep '^all-users:' || true)" = "all-users: $MSIX_UPDATE_FULL_NAME" ] \
        || failed+="${failed:+ }one-package-machine-wide"
    _msix_update_claim startup-task 'recovery-task: wootc-recovery actions=1 execute=C:\wootc\install\wootc.exe arguments=recover --startup'
    _msix_update_claim logon-task 'recovery-task: wootc-recovery-prompt actions=1 execute=C:\wootc\install\wootc.exe arguments=recover --prompt'
    while IFS= read -r line; do
        if [[ "$line" =~ ^engine-copy:\ actual=([0-9a-f]{64})\ armed=([0-9a-f]{64})$ ]] \
            && [ "${BASH_REMATCH[1]}" = "${BASH_REMATCH[2]}" ]; then hash=match; fi
    done <<< "$out"
    [ "$hash" = match ] || failed+="${failed:+ }engine-copy-hash"
    _msix_update_claim one-shot 'bcd-one-shot: armed'
    _msix_update_claim done-marker 'msix-update-observed'
    printf '%s' "$failed"
}

# Checklist item 8: install the higher version over the first one while the
# move is armed, before the restart into the deployer. A healthy first boot
# removes the recovery tasks, so a later update would have none to check.
# It always returns 0: the failure ledger carries the verdict, and the run
# goes on to the deployer boot.
msix_update_check() {
    local out digest cer_digest user_ps failed before
    step "MSIX checklist item 8: installing $MSIX_UPDATE_VERSION over $MSIX_FIRST_VERSION while the move is armed..."
    digest=$(sha256sum "$MSIX_DIR/EscapeHatch-update.msix" | cut -d' ' -f1)
    cer_digest=$(sha256sum "$MSIX_DIR/EscapeHatch-update-dev.cer" | cut -d' ' -f1)
    out=$(WOOTC_QGA_CALL_TIMEOUT=900 qga_powershell "$(msix_update_prepare_ps)" 2>&1) || true
    printf '%s\n' "$out" | sed 's/^/    msix-update: /'
    out="${out//$'\r'/}"
    before=$(printf '%s\n' "$out" | grep '^before-recovery-task' || true)
    msix_note "$before"
    if ! printf '%s\n' "$out" | grep -qx "msix-digest: $digest" || ! printf '%s\n' "$out" | grep -qx "cer-digest: $cer_digest" \
        || ! printf '%s\n' "$out" | grep -q '^trusted: [0-9A-F]\{40\}$' || ! printf '%s\n' "$out" | grep -qx 'msix-app-closed'; then
        msix_item FAIL 8 "the update was not installed: the second package did not reach the guest whole, its certificate was not trusted, or the app did not close"
        product_fail "MSIX checklist item 8: the update could not be prepared"
        return 0
    fi
    # shellcheck disable=SC2016
    user_ps='$ErrorActionPreference = "Stop"
$before = @(Get-AppxPackage -Name EscapeHatch.EscapeHatch)
Write-Output ("msix-update-from: " + (($before | ForEach-Object { $_.Version }) -join ","))
Add-AppxPackage -Path "'"$MSIX_GUEST_DIR"'\EscapeHatch-update.msix"
$after = @(Get-AppxPackage -Name EscapeHatch.EscapeHatch)
Write-Output ("msix-update-to: registered=" + $after.Count + " version=" + (($after | ForEach-Object { $_.Version }) -join ","))'
    if ! msix_user_run update "$user_ps"; then
        msix_item FAIL 8 "Add-AppxPackage did not install $MSIX_UPDATE_VERSION over $MSIX_FIRST_VERSION for the user"
        product_fail "MSIX checklist item 8: the package update failed"
        return 0
    fi
    out=$(WOOTC_QGA_CALL_TIMEOUT=180 qga_powershell "$(msix_update_observe_ps)" 2>&1 | tr -d '\r') || true
    printf '%s\n' "$out" | sed 's/^/    msix-update: /'
    msix_note "$(printf '%s\n' "$out" | grep '^recovery-task' || true)"
    failed=$(msix_update_failures "$MSIX_USER_OUT"$'\n'"$before"$'\n'"$out")
    if [ -z "$failed" ]; then
        msix_item PASS 8 "$MSIX_UPDATE_VERSION replaced $MSIX_FIRST_VERSION while the move was armed: one package is registered for the user and on the machine, both recovery tasks point at C:\\wootc\\install\\wootc.exe before and after, and the hash of that file matches armed.json"
        product_pass msix-item-8 "MSIX checklist item 8: the recovery tasks and their engine copy survive the update from $MSIX_FIRST_VERSION to $MSIX_UPDATE_VERSION"
    else
        msix_item FAIL 8 "the update is not proven: $failed"
        product_fail "MSIX checklist item 8: the update check is not proven: $failed"
    fi
}

# The update closed the app, so its done screen cannot restart Windows. This
# is the command the engine runs for that button (rebootWindows in
# app/installer_windows.go).
msix_update_restart() {
    local out
    # shellcheck disable=SC2016
    out=$(qga_powershell '$r = cmd.exe /d /c "shutdown /r /t 5 /f 2>&1"
if ($LASTEXITCODE -ne 0) { throw ("shutdown failed: " + ($r -join " ")) }
Write-Output "msix-restart-scheduled"' 2>&1) || true
    printf '%s\n' "${out//$'\r'/}" | grep -qx 'msix-restart-scheduled' && return 0
    infra_fail "MSIX checklist item 8: Windows did not accept the restart after the update"
    return 1
}

# The verdict on the removal output: every claim, positively.
msix_removal_proven() {
    local out="${1:-}"
    out="${out//$'\r'/}"
    printf '%s\n' "$out" | grep -qx 'msix-removed: registered=0' || return 1
    printf '%s\n' "$out" | grep -qx 'msix-folder: gone' || return 1
    printf '%s\n' "$out" | grep -qx 'msix-scheme: unresolved' || return 1
    printf '%s\n' "$out" | grep -qx 'wootc-state: install=absent state=absent' || return 1
    printf '%s\n' "$out" | grep -qx 'msix-removal-done' || return 1
}

# The claims in the removal output $1 that msix_removal_proven refuses, as
# space-separated <claim>=<status> entries; nothing when every claim holds.
# The status is "present" when the thing is still there, and "not-observed"
# when the output has no line for the claim. The unit tests read these tokens.
msix_removal_failures() {
    local out="${1:-}" claim good seen status failed=""
    out="${out//$'\r'/}"
    # claim | line that proves the claim | line that shows it was looked at
    while IFS='|' read -r claim good seen; do
        if printf '%s\n' "$out" | grep -qxE "$good"; then continue; fi
        status=not-observed
        if printf '%s\n' "$out" | grep -qE "$seen"; then status=present; fi
        failed+="${failed:+ }$claim=$status"
    done <<'CLAIMS'
registration|msix-removed: registered=0|^msix-removed: registered=
package-folder|msix-folder: gone|^msix-folder:
link-scheme|msix-scheme: unresolved|^msix-scheme:
C:\wootc\install|wootc-state: install=absent state=.*|^wootc-state: install=
C:\wootc\state.json|wootc-state: install=.* state=absent|^wootc-state: .* state=
done-marker|msix-removal-done|^msix-removal-done$
CLAIMS
    printf '%s' "$failed"
}

# Checklist item 5: reads what the run already proved. The Phase-1 checks
# (ESP entries, the one-time BCD entry, C:\wootc state) and the Phase-2 boot
# are the run's own; this line only refuses to call them the item's proof when
# any failure is on the ledger or the deployer never booted.
msix_item5_check() {
    local state
    if [ -s "$WOOTC_FAILURE_LEDGER" ]; then
        msix_item FAIL 5 "the run recorded failures in the Phase-1 or Phase-2 checks (see the failure list)"
        product_fail "MSIX checklist item 5: earlier failures in the ESP, BCD and deployer checks"
        return 0
    fi
    if [ "${BOOT_SUCCESS:-false}" != true ]; then
        msix_item FAIL 5 "the guest did not boot the deployer to its real root"
        product_fail "MSIX checklist item 5: the deployer boot was not observed"
        return 0
    fi
    state=$(qga_powershell 'Write-Output ("state=" + (Test-Path C:\wootc\state.json))' 2>&1 | tr -d '\r' || true)
    if ! printf '%s\n' "$state" | grep -qx 'state=True'; then
        msix_item FAIL 5 "C:\\wootc\\state.json is missing after the move"
        product_fail "MSIX checklist item 5: C:\\wootc\\state.json is missing"
        return 0
    fi
    msix_item PASS 5 "the packaged engine wrote C:\\wootc state, the ESP entries and the one-time BCD entry (Phase-1 checks), the guest booted the deployer once (Phase-2 boot) and returned to Windows"
    product_pass msix-item-5 "MSIX checklist item 5: the package's engine did the ESP and BCD write, and the guest booted the deployer once"
}

# Checklist item 7, after the app's uninstall flow (uninstall_check) and its
# reboot: remove the package as the user, then hold the removal to its claims.
# C:\wootc itself keeps root.disk by the documented default (the user's Linux
# data), so the claim is that the install state and state.json are gone.
msix_removal_check() {
    local user_ps sys_out
    if [ "${WOOTC_E2E_UNINSTALL:-0}" != 1 ]; then
        msix_item NOT_RUN 7 "needs uninstall_check: the app's uninstall flow must run before the package is removed, so the package was left installed"
        return 0
    fi
    step "MSIX checklist item 7: removing the package after the uninstall flow..."
    # shellcheck disable=SC2016
    user_ps='$ErrorActionPreference = "Stop"
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class EscapeHatchScheme {
    [DllImport("shlwapi.dll", CharSet = CharSet.Unicode)]
    private static extern int AssocQueryStringW(int flags, int str, string assoc, string extra, StringBuilder output, ref uint length);
    public static string Query(string scheme) {
        uint length = 1024;
        var output = new StringBuilder((int)length);
        int hr = AssocQueryStringW(0x1000 | 0x20, 21, scheme, null, output, ref length);
        return hr == 0 ? output.ToString() : null;
    }
}
"@
$pk = @(Get-AppxPackage -Name EscapeHatch.EscapeHatch)
if ($pk.Count -ne 1) { throw ("Get-AppxPackage found " + $pk.Count + " packages before the removal") }
$root = $pk[0].InstallLocation
Remove-AppxPackage -Package $pk[0].PackageFullName
Write-Output ("msix-removed: registered=" + @(Get-AppxPackage -Name EscapeHatch.EscapeHatch).Count)
$deadline = (Get-Date).AddSeconds(60)
while ((Test-Path -LiteralPath $root) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 1 }
if (Test-Path -LiteralPath $root) { Write-Output "msix-folder: present" } else { Write-Output "msix-folder: gone" }
if ([EscapeHatchScheme]::Query("tunaos-media-writer") -eq "'"$MSIX_FAMILY"'!App") { Write-Output "msix-scheme: resolved" } else { Write-Output "msix-scheme: unresolved" }'
    if ! msix_user_run remove "$user_ps"; then
        msix_item FAIL 7 "Remove-AppxPackage did not complete for the user"
        product_fail "MSIX checklist item 7: the package removal failed"
        return 0
    fi
    # shellcheck disable=SC2016
    sys_out=$(qga_powershell '$i = if (Test-Path C:\wootc\install) { "present" } else { "absent" }
$s = if (Test-Path C:\wootc\state.json) { "present" } else { "absent" }
Write-Output ("wootc-state: install=" + $i + " state=" + $s)
Write-Output ("wootc-left: " + ((Get-ChildItem C:\wootc -Force -ErrorAction SilentlyContinue | ForEach-Object { $_.Name }) -join ","))
Write-Output "msix-removal-done"' 2>&1 | tr -d '\r' || true)
    printf '%s\n' "$sys_out" | sed 's/^/    msix-state: /'
    if msix_removal_proven "$MSIX_USER_OUT"$'\n'"$sys_out"; then
        msix_item PASS 7 "after the app's uninstall flow, Remove-AppxPackage left no registration, no package folder and no tunaos-media-writer handler, and C:\\wootc\\install and state.json are gone (root.disk stays by the documented default)"
        product_pass msix-item-7 "MSIX checklist item 7: the package, its folder and its scheme are gone after the uninstall flow"
    else
        msix_item FAIL 7 "the removal is not proven: $(msix_removal_failures "$MSIX_USER_OUT"$'\n'"$sys_out")"
        product_fail "MSIX checklist item 7: the removal is incomplete"
    fi
}
