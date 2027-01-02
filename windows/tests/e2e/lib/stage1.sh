# shellcheck shell=bash
# Source-only: WOOTC_E2E_STAGE1=1, the Phase 2 boot through the small startup
# stage of ADR 0007 (#715). Run 53199049383 on main (commit ec4b8433) passed
# stage1-boot and stage1-changed-file; every record and both captures were
# opened. PROVEN, for this path only: Linux booted through the stage; with one
# byte of the staged initrd changed the stage printed "wootc: STOPPED: <path>
# has the wrong SHA-256"; Windows returned each time with C: not dirty and the
# file was restored to its SHA-256. The ESP grub.cfg files are present and
# their entry matches the command line. The captures are the Bluefin welcome
# dialog and the Windows sign-in screen (expired password), not a desktop.
# Secure Boot on is recorded, and no capture can show it.
# SAMPLES: the serial record has memory sample lines (MemAvailable 5744584 kB
# after check_memory down to 5302396 kB after the initrd unpack, with
# wootc.stage.mem=946017508). They are samples, not a measured peak.
# NOT RUN: a missing file (unit tests only), peak memory, CPU microcode on a
# real PC, Phase 1 through the stage, a 200 MiB ESP, uninstall. ADR 0007,
# "VM run harness", has the records.
#
# The run extracts stage1-initramfs.img from the deployer build, stages it in
# C:\wootc\install and gives the deployer its SHA-256 in
# wootc.stage1_sha256=. Records stage1-boot: the installed Linux booted through
# the stage (wootc.stage.* on its command line), then Windows returned with
# Secure Boot on and a volume that is not dirty.
#
# After that pass it changes one byte of the staged initramfs, boots Linux
# again and records stage1-changed-file: the stage stopped on the wrong
# SHA-256, a VM reset brought Windows back with a volume that is not dirty, and
# the file was restored.
#
# Callers provide the result API, qga_call, qga_powershell, qga_wait_down,
# qga_wait_windows, qga_linux_probe, qga_windows_probe, guest_wootc_root_wait,
# snapshot_serial,
# deadline_in, past_deadline,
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
    STAGE1_CMDLINE="$cmdline"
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
        STAGE1_BOOT_PASSED=true
        product_pass stage1-boot "Small startup stage: Linux booted through it, and Windows returned with a clean volume"
    fi
}

# stage1_file_read <windows path> <offset> — "size byte sha256".
stage1_file_read() {
    WOOTC_QGA_CALL_TIMEOUT=300 qga_powershell '$ErrorActionPreference = "Stop"
$path = "'"$1"'"
$stream = [IO.File]::OpenRead($path)
$stream.Position = '"$2"'
$byte = $stream.ReadByte()
$stream.Close()
"{0} {1} {2}" -f (Get-Item -LiteralPath $path).Length, $byte, (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLower()' | tr -d '\r'
}

# stage1_file_write <windows path> <offset> <byte> — writes that one byte in
# place and prints "size sha256".
stage1_file_write() {
    WOOTC_QGA_CALL_TIMEOUT=300 qga_powershell '$ErrorActionPreference = "Stop"
$path = "'"$1"'"
$stream = [IO.File]::Open($path, "Open", "ReadWrite", "None")
$stream.Position = '"$2"'
$stream.WriteByte('"$3"')
$stream.Flush($true)
$stream.Close()
"{0} {1}" -f (Get-Item -LiteralPath $path).Length, (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLower()' | tr -d '\r'
}

# stage1_scan_serial <mark> <expected> — takes a fresh copy of the serial log
# and reads what follows <mark>. Sets STAGE1_STOP to <expected> when that text
# is anywhere there, else to the last STOPPED line. Sets STAGE1_SERIAL_READ to
# false when the copy failed. Returns 0 when the answer is final: the expected
# text, or a STOPPED line that the stage's next line shows to be complete. The
# log is copied while it is written, and the console and kernel log copies of a
# line can mix.
stage1_scan_serial() {
    local log
    STAGE1_SERIAL_READ=true
    snapshot_serial || STAGE1_SERIAL_READ=false
    log=$(tail -c +"$(($1 + 1))" "$PTY" 2>/dev/null |
        LC_ALL=C sed 's/\x1b\[[0-9;?]*[A-Za-z]//g' | LC_ALL=C tr '\r' '\n' |
        LC_ALL=C tr -cd '\11\12\40-\176') || true
    if grep -qF -- "$2" <<< "$log"; then
        STAGE1_STOP="$2"
        return 0
    fi
    STAGE1_STOP=$(grep -oE 'wootc: STOPPED: .*' <<< "$log" | tail -n 1) || true
    [ -n "$STAGE1_STOP" ] && grep -qF 'wootc: Linux did not start' <<< "$log"
}

# stage1_boot_changed <bcd-guid> <expected> — boot Linux once more with the
# changed file. Sets STAGE1_STOP and STAGE1_SERIAL_READ from the serial of this
# boot only, and STAGE1_SEEN to what was identified: linux or windows (their
# agent answered), stop (the stage's STOPPED line), or nothing. Returns
# non-zero when no boot could be made and watched.
stage1_boot_changed() {
    local guid="$1" expected="$2" mark deadline
    STAGE1_STOP="" STAGE1_SEEN=nothing STAGE1_SERIAL_READ=true
    qga_powershell "bcdedit --% /set {fwbootmgr} bootsequence $guid /addfirst" >/dev/null 2>&1 || true
    if ! qga_powershell "bcdedit --% /enum {fwbootmgr}" 2>/dev/null | tr -d '\r' | grep -qiF "$guid"; then
        infra_fail "Changed file: BCD bootsequence was not set to $guid"
        return 1
    fi
    # A stale copy would give the mark of an earlier boot.
    if ! snapshot_serial; then
        infra_fail "Changed file: the serial log could not be read before the reboot"
        return 1
    fi
    mark=$(wc -c < "$PTY" 2>/dev/null || echo 0)
    qga_powershell 'cmd.exe /c "shutdown.exe /a >NUL 2>&1 & shutdown.exe /r /t 1 /f >NUL 2>&1"' >/dev/null 2>&1 || true
    qga_wait_down "the boot with a changed file" 300 || return 1
    deadline=$(deadline_in 600)
    while ! past_deadline "$deadline"; do
        if stage1_scan_serial "$mark" "$expected"; then STAGE1_SEEN=stop; return 0; fi
        if qga_linux_probe; then STAGE1_SEEN=linux; return 0; fi
        if qga_windows_probe; then
            # A line can have arrived since the copy above.
            stage1_scan_serial "$mark" "$expected" || true
            STAGE1_SEEN=windows
            return 0
        fi
        sleep 5
    done
    [ -z "$STAGE1_STOP" ] || STAGE1_SEEN=stop
}

# stage1_changed_file_check <bcd-guid> <reset-command> — only after stage1-boot
# passed, with Windows up. One byte of the staged initramfs changes, its size
# does not; the stage must stop and name the file. The stage waits for Enter on
# the serial console, which the harness cannot type on, so it resets the VM,
# but only after it saw a STOPPED line: a reset without one could cut the power
# of a running Windows. Records stage1-changed-file. Returns non-zero only when
# Windows did not come back.
stage1_changed_file_check() {
    local guid="$1" reset="$2" record="$ARTIFACT_DIR/stage1-changed-file.txt"
    local re='wootc\.stage\.initrd=(/wootc/stage/initrd-([0-9a-f]{64})\.img),'
    local path sum root file size byte sha offset changed restored dirty expected stopped=false
    [ "${STAGE1_BOOT_PASSED:-false}" = true ] || return 0
    step "Small startup stage: a changed file must stop the boot..."
    if ! [[ "${STAGE1_CMDLINE:-}" =~ $re ]]; then
        product_fail "Changed file: the Linux command line names no staged initramfs"
        return 0
    fi
    path="${BASH_REMATCH[1]}" sum="${BASH_REMATCH[2]}"
    root=$(guest_wootc_root_wait 120) || { infra_fail "Changed file: cannot find the volume holding \\wootc"; return 0; }
    file="$root${path//\//\\}"
    read -r size byte sha < <(stage1_file_read "$file" 0) || true
    if ! [[ "$size" =~ ^[1-9][0-9]*$ ]]; then
        infra_fail "Changed file: could not read $file"
        return 0
    fi
    offset=$((size / 2))
    read -r size byte sha < <(stage1_file_read "$file" "$offset") || true
    if ! [[ "$byte" =~ ^[0-9]+$ ]] || [ "$sha" != "$sum" ]; then
        infra_fail "Changed file: $file does not have the SHA-256 of its name before the change ('$sha')"
        return 0
    fi
    printf 'file=%s\nsize=%s\nsha256=%s\noffset=%s\nbyte=%s\n' "$file" "$size" "$sum" "$offset" "$byte" > "$record"
    read -r size changed < <(stage1_file_write "$file" "$offset" "$((byte ^ 255))") || true
    echo "changed_size=$size" >> "$record"
    echo "changed_sha256=$changed" >> "$record"

    expected="wootc: STOPPED: $path has the wrong SHA-256"
    if [ "$size" != "$((offset * 2))" ] && [ "$size" != "$((offset * 2 + 1))" ] ||
        [ -z "$changed" ] || [ "$changed" = "$sum" ]; then
        infra_fail "Changed file: the byte of $file was not changed with its size kept"
    elif stage1_boot_changed "$guid" "$expected"; then
        printf 'seen=%s\nserial=%s\n' "$STAGE1_SEEN" "$STAGE1_STOP" >> "$record"
        # A failed boot is recorded now: the return to Windows can still fail.
        if [ "$STAGE1_SEEN" = linux ]; then
            product_fail "Changed file: Linux booted with a changed initramfs"
        elif [ "$STAGE1_STOP" = "$expected" ]; then
            stopped=true
        elif [ "$STAGE1_SEEN" = windows ] && [ -z "$STAGE1_STOP" ]; then
            product_fail "Changed file: the boot through the stage did not happen: Windows answered after the one-shot reboot"
        elif [ "$STAGE1_SERIAL_READ" != true ]; then
            infra_fail "Changed file: the serial console could not be read"
        else
            product_fail "Changed file: no '$expected' on the serial console (got '${STAGE1_STOP:-<no STOPPED line>}')"
        fi
        case "$STAGE1_SEEN" in
            stop) "$reset" || true ;;
            linux) WOOTC_QGA_CALL_TIMEOUT=5 qga_call exec /bin/sh -c 'systemctl reboot || systemctl reboot -ff' 2>/dev/null || true ;;
            windows) ;;
            # Nothing says what runs, so no reset and no wait for Windows.
            *) return 1 ;;
        esac
        qga_wait_windows 600 || return 1
    fi

    dirty=$(qga_powershell 'fsutil dirty query C:' 2>/dev/null | tr -d '\r\n' || true)
    echo "volume=$dirty" >> "$record"
    read -r size restored < <(stage1_file_write "$file" "$offset" "$byte") || true
    echo "restored_sha256=$restored" >> "$record"
    [ "$restored" = "$sum" ] || infra_fail "Changed file: $file was not restored"
    # Any other outcome is already recorded.
    [ "$stopped" = true ] || return 0

    if [[ "$dirty" == *"is Dirty"* ]]; then
        product_fail "Changed file: Windows returned with a dirty volume: $dirty"
    elif [[ "$dirty" != *"is NOT Dirty"* ]]; then
        infra_fail "Changed file: could not read the dirty state of C: ('$dirty')"
    elif [ "$restored" = "$sum" ]; then
        product_pass stage1-changed-file "Small startup stage: it stopped on a changed file, and Windows returned with a clean volume"
    fi
}

# The stage's own serial lines. Also after a failure: never fails.
stage1_record_serial() {
    { LC_ALL=C sed 's/\x1b\[[0-9;?]*[A-Za-z]//g' "$PTY" | LC_ALL=C tr '\r' '\n' |
        LC_ALL=C tr -cd '\11\12\40-\176' |
        grep -aoE '(wootc: (small startup stage|memory sample|STOPPED|Linux did not start)|Command line: .*wootc\.stage).*' \
        > "$ARTIFACT_DIR/stage1-serial.txt"; } 2>/dev/null || true
    sed 's/^/    stage1-serial: /' "$ARTIFACT_DIR/stage1-serial.txt" 2>/dev/null || true
}
