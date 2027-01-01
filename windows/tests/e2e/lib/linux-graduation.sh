# shellcheck shell=bash
# Source-only: "Replace Windows" stage 3 (media-writer#35), the move of Linux
# from root.disk into the partitions that stage 1 set aside.
#
# With Windows booted after the first Phase 2 boot, this:
#   1. arms the move with `wootc.exe graduate` and restarts;
#   2. holds the Phase 2 boot that made the copy to its record
#      (\wootc\install\linux-graduation.json): "graduated", the room's two
#      partitions, a UUID of its own for each copy; this boot's root is still
#      the loop device;
#   3. returns to Windows (the way back still works);
#   4. starts Linux again: the menu now boots the native entry, so root must
#      be the room's root partition, with no loop= and no root.disk attached;
#   5. returns to Windows, where uninstall -remove-partition must refuse to
#      delete the partitions that now hold Linux, and leave both in place;
#   6. and a plain uninstall must refuse too and keep the boot entry and the
#      native kernel, or Linux would no longer start.
# Records linux-graduated, linux-graduated-windows-return, linux-native-boot
# linux-room-kept and linux-uninstall-kept. Returns non-zero only when Windows could not be
# brought back; every other failure is a recorded product failure.
# With WOOTC_E2E_OWN_KERNEL=1, step 4 also tests the native own-kernel entry
# (own-kernel.sh, which the caller then sources too).
#
# Callers provide the run's QGA helpers, the result API, ARTIFACT_DIR,
# SCRIPT_DIR, linux_room_observe (run-e2e.sh) and Windows booted and
# identified. Sourcing this file performs no guest or host action.

LINUX_GRADUATION_HOST='/run/initramfs/wootc-host/wootc/install'

# graduation_screen_changed: whether the captures of the Graduation boot differ.
graduation_screen_changed() {
    local shot first="" count=0 changed=no
    for shot in "$ARTIFACT_DIR"/graduation-boot-{wait-*,timeout}.{png,ppm}; do
        [ -f "$shot" ] || continue
        count=$((count + 1))
        if [ -z "$first" ]; then first="$shot"; elif ! cmp -s "$first" "$shot"; then changed=yes; fi
    done
    [ "$count" -ge 2 ] || changed=unknown
    echo "$changed"
}

# Run 52968101581: the initramfs of the Graduation boot could not mount the
# Windows drive, threw away ntfs-3g's error and waited for root.disk without a
# limit. The functions below get that error out of the stuck guest. They only
# collect evidence.

# graduation_arm_debug_shell — from Windows, after `wootc.exe graduate`: give
# the Graduation boot a root shell on tty9. An initrd honors only
# rd.systemd.debug_shell, which the booted system ignores.
#
# Change only EFI/wootc/grubenv. wootc-esp-control keeps a hash of the menus
# and refuses to write the native entry if one of them changed. The menus put
# ${wootc_graduate_args}, built from wootc_graduate, on the Phase 2 line
# unquoted, so GRUB splits it into arguments; it clears the variable first, so
# the shell lasts for this boot only.
graduation_arm_debug_shell() {
    local script
    # shellcheck source=tests/e2e/lib/engine-install.sh
    declare -F engine_install_esp_ps >/dev/null \
        || . "$(dirname "${BASH_SOURCE[0]}")/engine-install.sh"
    # shellcheck disable=SC2016  # PowerShell variables
    script='$ErrorActionPreference = "Stop"
'"$(engine_install_esp_ps)"'
    $path = $espRoot + "EFI/wootc/grubenv"
    $old = [IO.File]::ReadAllText($path)
    $new = $old -replace "(?m)^(wootc_graduate=[^\n]+)", "`$1 rd.systemd.debug_shell vconsole.keymap=us"
    # The block keeps its size: drop as much of the padding as was added.
    $added = $new.Length - $old.Length
    if ($added -gt 0 -and $old.Length -eq 1024 -and $new.EndsWith("#" * $added)) {
        [IO.File]::WriteAllText($path, $new.Substring(0, 1024))
        Write-Output "DEBUGSHELL=grubenv"
    }
'"$(engine_install_esp_release_ps)"
    qga_powershell "$script" 2>/dev/null | tr -d '\r' | grep '^DEBUGSHELL=' \
        || info "Graduation boot: no debug shell was armed; a silent boot will not name its mount error"
}

# graduation_keys <text> — the QEMU key names that type <text> and Enter, on a
# US keyboard, one per line. Prints nothing if a character has no key: a part
# of a line, without Enter, would run into the next one.
graduation_keys() {
    local text="$1" i c
    local -a names=()
    local -A key=([' ']=spc ['-']=minus ['=']=equal ['/']=slash ['.']=dot [',']=comma
        [';']=semicolon [':']=shift-semicolon ["'"]=apostrophe ['?']=shift-slash
        ['>']=shift-dot ['&']=shift-7 ['$']=shift-4 ['(']=shift-9
        [')']=shift-0 ['|']=shift-backslash ['_']=shift-minus [*]=shift-8)
    for ((i = 0; i < ${#text}; i++)); do
        c="${text:i:1}"
        case "$c" in
            [a-z0-9]) names+=("$c") ;;
            [A-Z]) names+=("shift-${c,,}") ;;
            *) [ -n "${key[$c]:-}" ] || return 1; names+=("${key[$c]}") ;;
        esac
    done
    printf '%s\n' "${names[@]}" ret
}

# graduation_probe_mount — in the debug shell of a stuck Graduation boot, mount
# the Windows drive as wootc-attach did and send what the guest says to the
# serial console. Writes graduation-boot-probe.txt. The guest commands keep to
# what the initramfs has: it has sed, but cat and tail are not guaranteed.
graduation_probe_mount() {
    local line typed keys probe="$ARTIFACT_DIR/graduation-boot-probe.txt" out notes=""
    demo_sendkeys ctrl-alt-f9 || notes+=$'the switch to the debug shell was not sent\n'
    sleep 5
    # shellcheck disable=SC2016  # expanded in the guest
    for line in 'exec >/dev/ttyS0 2>&1' \
        'echo wootc-probe-begin; mkdir -p /run/p' \
        'for d in $(blkid -t TYPE=ntfs -o device); do echo $d; ntfs-3g -o rw,umask=000,nosuid,nodev $d /run/p; echo rc=$?; umount /run/p; done' \
        'p=$(command -v ntfs-3g); echo $p; ls -l $p /usr/lib*/libntfs-3g* /usr/lib/*/libntfs-3g*' \
        'ls -l /dev/fuse; sed -n p /proc/cmdline; dmesg | sed -e :a -e '\''$q;N;16,$D;ba'\' \
        'journalctl -b --no-pager -o short-monotonic -u wootc-attach'; do
        if ! typed=$(graduation_keys "$line"); then
            notes+="no key for a character, not typed: $line"$'\n'
            continue
        fi
        mapfile -t keys <<< "$typed"
        demo_sendkeys "${keys[@]}" || notes+="not all keys were sent: $line"$'\n'
        sleep 15
    done
    vm_screendump graduation-boot-shell || true
    snapshot_serial || notes+=$'the serial console could not be copied again\n'
    out=$(tail -c 65536 "$PTY" 2>/dev/null \
        | LC_ALL=C sed -E $'s/\x1b(\\[[0-9;?]*[A-Za-z]|\\(B)//g' \
        | LC_ALL=C tr -cd '\n\40-\176' | sed -n '/^wootc-probe-begin/,$p' | fold -w 200 | head -n 120 || true)
    printf '%s%s\n' "$notes" "${out:-no output from the debug shell (see graduation-boot-shell)}" > "$probe"
}

# graduation_windows_record <reset-command> <storage-root> — after a silent
# Graduation boot, reset to Windows and add what it saw of the drive and of the
# move to the record. The one-time boot is used up, so Windows starts.
graduation_windows_record() {
    local root="$2" out="$ARTIFACT_DIR/graduation-boot-windows.txt" script
    local silent="$ARTIFACT_DIR/graduation-boot-silent.txt"
    "$1" || { echo '--- Windows not asked: the reset failed ---' >> "$silent" || true; return 0; }
    WOOTC_WINDOWS_WAIT_REPORT=info qga_wait_windows 600 \
        || { echo '--- Windows not asked: it did not answer after the reset ---' >> "$silent" || true; return 0; }
    # shellcheck disable=SC2016  # PowerShell variables
    script='fsutil dirty query C:
"HiberbootEnabled=" + (Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power").HiberbootEnabled
Get-WinEvent -FilterHashtable @{LogName="System","Application"; StartTime=(Get-Date).AddHours(-2)} -ErrorAction SilentlyContinue |
    Where-Object { $_.ProviderName -match "Ntfs|Chkdsk|Wininit" -or $_.Id -in 1074, 6008 } | Select-Object -First 30 |
    ForEach-Object { "{0:o} {1} {2} {3}" -f $_.TimeCreated, $_.ProviderName, $_.Id, ($_.Message -replace "\s+", " ") }
foreach ($n in "json", "log") {
    $p = "'"$root"'\wootc\install\linux-graduation." + $n
    "--- $p"
    if (Test-Path -LiteralPath $p) { Get-Content -LiteralPath $p -Tail 30 } else { "absent" }
}'
    qga_powershell "$script" 2>/dev/null | tr -d '\r' | cut -c1-300 > "$out" || true
    { echo '--- Windows after a reset ---'; cat "$out"; } >> "$silent" || true
}

# graduation_silent_record — what the host can see of a Graduation boot that
# never answered (#949), in graduation-boot-silent.txt. The mount retry and the
# serial come first: CI shows only the start of the record. It never stops the run.
graduation_silent_record() {
    local record="$ARTIFACT_DIR/graduation-boot-silent.txt" snapshot=ok serial
    vm_screendump graduation-boot-timeout || true
    snapshot_serial || snapshot=failed
    # Before the probe: it copies the serial console again, with its own output.
    serial=$(tail -c 65536 "$PTY" 2>/dev/null \
        | LC_ALL=C sed -E $'s/\x1b(\\[[0-9;?]*[A-Za-z]|\\(B)//g' \
        | LC_ALL=C tr -cd '\n\40-\176' | grep '[^ ]' | tail -n 15 | cut -c1-160 || true)
    graduation_probe_mount || true
    {
        printf 'screen_changed=%s\nserial_snapshot=%s\n' "$(graduation_screen_changed)" "$snapshot"
        echo '--- mount retried in the debug shell ---'
        cat "$ARTIFACT_DIR/graduation-boot-probe.txt" 2>/dev/null || true
        echo '--- serial: last 15 lines ---'
        printf '%s\n' "$serial"
        echo '--- host storage and QEMU monitor ---'
        host_status_report | LC_ALL=C tr -cd '\n\40-\176' || true
    } > "$record" || { warn "Could not write $record"; return 0; }
    info "Graduation boot: no agent; recorded in $record"
}

# graduation_wait_linux <label> <seconds> — after a restart: Linux, or fail.
# The Graduation boot keeps a screen every 450 s. GRADUATION_SILENT says that
# Windows went down for it and then no agent answered. GRADUATION_LEFT says
# that Windows went down at all.
graduation_wait_linux() {
    local label="$1" budget="$2" deadline seen="" next="" shot=0
    GRADUATION_SILENT=false
    GRADUATION_LEFT=false
    qga_wait_down "$label" 300 || return 1
    # shellcheck disable=SC2034 # read by own_kernel_native_boot (own-kernel.sh)
    GRADUATION_LEFT=true
    deadline=$(deadline_in "$budget")
    if [ "$label" = "Graduation boot" ]; then next=$(deadline_in 450); fi
    while ! past_deadline "$deadline"; do
        if qga_linux_probe; then seen=linux; break; fi
        if qga_windows_probe; then seen=windows; break; fi
        if [ -n "$next" ] && past_deadline "$next"; then
            shot=$((shot + 1))
            vm_screendump "graduation-boot-wait-$shot" || true
            next=$(deadline_in 450)
        fi
        sleep 10
    done
    case "$seen" in
        linux) pass "$label: Linux agent identified" ;;
        windows) product_fail "$label did not happen: Windows answered after the one-time boot"; return 2 ;;
        *)
            infra_fail "$label: no agent identified itself within $((budget / 60)) minutes"
            if [ -n "$next" ]; then
                GRADUATION_SILENT=true
                graduation_silent_record || true
            fi
            return 1 ;;
    esac
}

# graduation_back_to_windows <label> <reset-command>
graduation_back_to_windows() {
    WOOTC_QGA_CALL_TIMEOUT=5 qga_call exec /bin/sh -c 'systemctl reboot || systemctl reboot -ff' 2>/dev/null || true
    case "$(p2_reboot_observe)" in
        linux) info "$1: Linux still answering after the reboot request — resetting"; "$2" || true ;;
        *) ;;
    esac
    qga_wait_windows 600
}

# graduation_restart_into_linux <bcd-guid> <storage-root>
graduation_restart_into_linux() {
    local guid="$1" root="$2" disk size
    # Phase 2 writes root.disk through NTFS; keep its ValidDataLength whole.
    disk="${root}\\wootc\\disks\\root.disk"
    # shellcheck disable=SC2016
    size=$(qga_powershell "(Get-Item '$disk').Length" 2>/dev/null | tr -d '\r\n' || true)
    if [[ "$size" =~ ^[0-9]+$ ]] && [ "$size" -gt 0 ]; then
        qga_powershell "fsutil file setvaliddata '$disk' $size" >/dev/null 2>&1 || true
    fi
    if [ -n "$guid" ]; then
        qga_powershell "bcdedit --% /set {fwbootmgr} bootsequence $guid /addfirst" >/dev/null 2>&1 || true
    fi
    if ! qga_powershell "bcdedit --% /enum {fwbootmgr}" 2>/dev/null | tr -d '\r' | grep -qiF "${guid:-bootsequence}"; then
        return 1
    fi
    qga_powershell 'cmd.exe /c "shutdown.exe /a >NUL 2>&1 & shutdown.exe /r /t 1 /f >NUL 2>&1"' >/dev/null 2>&1 || true
}

# graduation_native_observe <file> — what the booted native system says about
# its command line and its root.
graduation_native_observe() {
    # shellcheck disable=SC2016  # expanded in the guest
    qga_call exec /bin/sh -c 'echo "cmdline=$(cat /proc/cmdline)"
s=$(findmnt -n -o SOURCE /sysroot 2>/dev/null || findmnt -n -o SOURCE /)
echo "root_source=$s"
echo "root_partuuid=$(blkid -s PARTUUID -o value "$s" 2>/dev/null)"
echo "root_uuid=$(blkid -s UUID -o value "$s" 2>/dev/null)"
echo "loop_devices=$(losetup -n -l 2>/dev/null | grep -c root.disk)"
echo "host=$(findmnt -n -o SOURCE /run/initramfs/wootc-host 2>/dev/null)"' \
        2>/dev/null | tr -d '\r' > "$1" || true
}

linux_graduation_check() {
    local guid="$1" root="$2" reset="$3" out rc=0
    local record="$ARTIFACT_DIR/linux-graduation.json" room="$ARTIFACT_DIR/linux-graduation-room.json"
    step "Replace Windows: moving Linux from root.disk into its own partitions (stage 3)..."

    # 1. Arm. The engine writes the GRUB one-time variable and the BCD one-shot.
    out=$(qga_powershell 'cmd.exe /d /c "C:\wootc\wootc.exe graduate 2>&1"' 2>&1 || true)
    printf '%s\n' "$out" | tail -4 | sed 's/^/    graduate: /'
    if ! printf '%s' "$out" | grep -q 'graduation armed'; then
        product_fail "Replace Windows: wootc.exe graduate did not arm the move"
        return 0
    fi
    graduation_arm_debug_shell || true
    if ! graduation_restart_into_linux "$guid" "$root"; then
        product_fail "Replace Windows: the move was armed without a one-time boot of the wootc entry"
        return 0
    fi

    # 2. The boot that copies. The copy runs before the root is mounted, so
    #    this boot can take many minutes longer than a plain Phase 2 boot.
    rc=0
    graduation_wait_linux "Graduation boot" 2700 || rc=$?
    if [ "$rc" -eq 1 ]; then
        # Only a silent boot has used up the one-time boot. A reset at any
        # other failure could start the armed move.
        [ "$GRADUATION_SILENT" != true ] || graduation_windows_record "$reset" "$root" || true
        return 1
    fi
    [ "$rc" -eq 0 ] || return 0
    qga_call exec /bin/sh -c "cat $LINUX_GRADUATION_HOST/linux-graduation.json" > "$record" 2>/dev/null || true
    qga_call exec /bin/sh -c "cat $LINUX_GRADUATION_HOST/linux-room.json" > "$room" 2>/dev/null || true
    qga_call exec /bin/sh -c "cat $LINUX_GRADUATION_HOST/linux-graduation.log" \
        > "$ARTIFACT_DIR/linux-graduation.log" 2>/dev/null || true
    sed 's/^/    /' "$ARTIFACT_DIR/linux-graduation.log" 2>/dev/null | tail -20
    local graduated=false
    if out=$(python3 "$SCRIPT_DIR/linux-graduation-check.py" graduated "$record" "$room" 2>&1); then
        product_pass linux-graduated "Replace Windows: the copy in the partitions is verified and has UUIDs of its own"
        graduated=true
    else
        printf '%s\n' "$out" | sed 's/^/    linux-graduation: /'
        product_fail "Replace Windows: the move into the partitions did not complete"
    fi
    out=$(qga_call exec /bin/sh -c 'findmnt -n -o SOURCE /sysroot 2>/dev/null || findmnt -n -o SOURCE /' 2>/dev/null | tr -d '\r' || true)
    case "$out" in
        /dev/loop*) pass "Graduation boot: this boot still runs from root.disk ($out)" ;;
        *) product_fail "Graduation boot: the root is '$out', not root.disk" ;;
    esac
    # wootc-esp-sync writes the native entry on this boot; let it finish.
    local deadline state
    deadline=$(deadline_in 300)
    while ! past_deadline "$deadline"; do
        state=$(qga_call exec /bin/sh -c 'systemctl show -p ActiveState --value wootc-esp-sync.service' 2>/dev/null | tr -d '\r\n' || true)
        [ "$state" = activating ] || break
        sleep 5
    done
    qga_call exec /bin/sh -c 'journalctl -b -u wootc-esp-sync --no-pager 2>/dev/null | tail -15' 2>/dev/null \
        | sed 's/^/    esp-sync: /' || true

    # 3. The way back: Windows still starts.
    if ! graduation_back_to_windows "Graduation boot" "$reset"; then
        return 1
    fi
    product_pass linux-graduated-windows-return "Replace Windows: Windows returned after the move"

    # Without a graduated copy there is no native entry and nothing for
    # uninstall to keep: the steps below would only measure that again, and
    # the give-back of step 5 would really run and take the room the final
    # uninstall check needs (run 47516625850).
    if [ "$graduated" != true ]; then
        info "Replace Windows: no graduated copy, so the native boot and the kept-space checks do not run"
        return 0
    fi

    # 4. The native boot: the default entry of the wootc menu.
    if ! graduation_restart_into_linux "$guid" "$root"; then
        infra_fail "Native boot: BCD bootsequence was not set to $guid"
        return 0
    fi
    local native_ok=false own_armed=false
    rc=0
    graduation_wait_linux "Native boot" 900 || rc=$?
    [ "$rc" -ne 1 ] || return 1
    if [ "$rc" -eq 0 ]; then
        graduation_native_observe "$ARTIFACT_DIR/linux-native-boot.txt"
        sed 's/^/    native: /' "$ARTIFACT_DIR/linux-native-boot.txt"
        if out=$(python3 "$SCRIPT_DIR/linux-graduation-check.py" native "$ARTIFACT_DIR/linux-native-boot.txt" "$record" "$room" 2>&1); then
            product_pass linux-native-boot "Replace Windows: Linux started from its own root partition, with no root.disk"
            native_ok=true
        else
            printf '%s\n' "$out" | sed 's/^/    linux-native: /'
            product_fail "Replace Windows: the native boot did not start from the root partition"
        fi
        if graduation_record_is_composefs "$record"; then
            graduation_bootc_observe
        fi
        # The tester-only native own-kernel entry (#717): WOOTC_E2E_OWN_KERNEL=1.
        if [ "${OWN_KERNEL:-false}" = true ] && [ "$native_ok" = true ]; then
            own_armed=true
            own_kernel_native_arm || true
        fi
        if ! graduation_back_to_windows "Native boot" "$reset"; then
            return 1
        fi
        pass "Native boot: Windows returned"
        if [ "$own_armed" = true ]; then
            own_kernel_native_check "$guid" "$root" "$reset" "$record" "$room" || return 1
        fi
    fi

    # 5. The give-back must not delete the Linux that now runs from the room.
    step "Replace Windows: uninstall must keep the partitions that hold Linux..."
    # Exit 3 is the one refusal that counts: Linux runs from the space
    # (app/linux_graduation.go exitLinuxInRoom). Any other failure, such as
    # the install folder refused as unsafe (run 47502546559), is not a pass.
    # shellcheck disable=SC2016  # PowerShell variables
    # 900 s: a give-back that is not refused deletes partitions and extends
    # C:, which outlasts the 60 s default QGA budget (run 47516625850).
    out=$(WOOTC_QGA_CALL_TIMEOUT=900 qga_powershell '& cmd.exe /d /c "C:\wootc\wootc.exe uninstall -remove-partition 2>&1"; Write-Output ("EXIT=" + $LASTEXITCODE)' 2>&1 || true)
    printf '%s\n' "$out" | tail -4 | sed 's/^/    uninstall: /'
    if printf '%s' "$out" | grep -q 'uninstalled'; then
        product_fail "Replace Windows: uninstall gave the space back while Linux runs from it"
        return 0
    fi
    if ! printf '%s' "$out" | tr -d '\r' | grep -qx 'EXIT=3'; then
        product_fail "Replace Windows: uninstall failed, but not with the refusal for a Linux in the space (exit 3)"
        return 0
    fi
    if linux_room_observe "$ARTIFACT_DIR/linux-room-kept.json" \
        && python3 - "$ARTIFACT_DIR/linux-room-kept.json" "$room" <<'PY'
import json, sys
observed = json.load(open(sys.argv[1]))
room = json.load(open(sys.argv[2], encoding='utf-8-sig'))
present = {str(p.get('guid', '')).strip('{}').lower() for p in observed.get('partitions', [])}
wanted = {room['bootPartitionGuid'].lower(), room['rootPartitionGuid'].lower()}
sys.exit(0 if wanted <= present and observed.get('receipt') else 3)
PY
    then
        product_pass linux-room-kept "Replace Windows: uninstall refused to delete the partitions that hold Linux, and both remain"
    else
        product_fail "Replace Windows: after the refused uninstall the partitions or their receipt are not all there"
    fi

    # 6. A plain uninstall (no -remove-partition) would delete the boot entry
    #    and EFI\wootc that start this Linux. It must refuse the same way and
    #    leave both in place, so Linux still starts.
    step "Replace Windows: a plain uninstall must not stop Linux from starting..."
    # shellcheck disable=SC2016  # PowerShell variables
    out=$(WOOTC_QGA_CALL_TIMEOUT=900 qga_powershell '& cmd.exe /d /c "C:\wootc\wootc.exe uninstall 2>&1"; Write-Output ("EXIT=" + $LASTEXITCODE)' 2>&1 || true)
    printf '%s\n' "$out" | tail -4 | sed 's/^/    uninstall: /'
    if ! printf '%s' "$out" | tr -d '\r' | grep -qx 'EXIT=3'; then
        product_fail "Replace Windows: a plain uninstall did not refuse while Linux runs from the space (exit 3)"
        return 0
    fi
    # shellcheck disable=SC2016  # PowerShell variables
    out=$(qga_powershell '$fw = (& bcdedit.exe /enum firmware | Out-String)
$sysDisk = (Get-Partition -DriveLetter C).DiskNumber
$p = Get-Partition -DiskNumber $sysDisk | Where-Object { $_.GptType -eq "{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}" } | Select-Object -First 1
$path = ($p.AccessPaths | Where-Object { $_ -like "\\?\Volume*" } | Select-Object -First 1)
Write-Output ("ENTRY=" + [bool]($fw -match [regex]::Escape("'"$guid"'")))
# A composefs system boots natively with the deployer kernel and the overlay
# (payload/migration/wootc-cfs-boot), not with a native-vmlinuz.
$native = [IO.File]::Exists([string]$path + "EFI\wootc\native-vmlinuz") -or ([IO.File]::Exists([string]$path + "EFI\wootc\deployer-vmlinuz") -and [IO.File]::Exists([string]$path + "EFI\wootc\phase2-overlay.cpio"))
Write-Output ("NATIVE=" + $native)' 2>&1 | tr -d '\r' || true)
    printf '%s\n' "$out" | grep -E '^(ENTRY|NATIVE)=' | sed 's/^/    boot: /'
    if printf '%s' "$out" | grep -qx 'ENTRY=True' && printf '%s' "$out" | grep -qx 'NATIVE=True'; then
        product_pass linux-uninstall-kept "Replace Windows: a plain uninstall refused, and the boot entry and the native kernel remain"
    else
        product_fail "Replace Windows: after the refused plain uninstall the boot entry or the native kernel is gone"
    fi
}

# graduation_record_is_composefs <record.json> — the move was root only
# (an empty /boot pair): a bootc composefs system such as Bluefin Dakota.
graduation_record_is_composefs() {
    python3 - "$1" <<'PY' 2>/dev/null
import json, sys
r = json.load(open(sys.argv[1], encoding='utf-8-sig'))
sys.exit(0 if r.get('state') == 'graduated' and not r.get('sourceBootUuid') and not r.get('nativeBootUuid') else 1)
PY
}

# graduation_bootc_observe — bootc on the moved composefs system (#232). On a
# root.disk boot, `bootc status` failed with "ESP with uuid ... not found"
# (#225): GRUB names the Windows ESP, and bootc looks only on the disk of its
# root. After the move, root is on that disk. This records what bootc says
# and whether `bootc upgrade` runs; it is evidence, not a gate.
graduation_bootc_observe() {
    local out
    step "Replace Windows: bootc status and bootc upgrade on the moved system..."
    # shellcheck disable=SC2016  # expanded in the guest
    out=$(WOOTC_QGA_CALL_TIMEOUT=1000 qga_call exec /bin/sh -c 'bootc status --format=json > /run/wootc-e2e-bootc-status.json 2> /run/wootc-e2e-bootc-status.err
echo "status_exit=$?"
sed -n 1,5p /run/wootc-e2e-bootc-status.err | sed "s/^/status_err=/"
python3 -c "import json,sys; d=json.load(open(sys.argv[1])); s=d.get(\"status\",{}); b=(s.get(\"booted\") or {}); print(\"booted_image=\" + str(((b.get(\"image\") or {}).get(\"image\") or {}).get(\"image\",\"\"))); print(\"staged=\" + str(bool(s.get(\"staged\"))))" /run/wootc-e2e-bootc-status.json 2>/dev/null
timeout 900 bootc upgrade > /run/wootc-e2e-bootc-upgrade.log 2>&1
echo "upgrade_exit=$?"
tail -n 8 /run/wootc-e2e-bootc-upgrade.log | sed "s/^/upgrade_log=/"
bootc status --format=json 2>/dev/null | python3 -c "import json,sys; print(\"staged_after=\" + str(bool(json.load(sys.stdin).get(\"status\",{}).get(\"staged\"))))" 2>/dev/null
ls /sysroot/boot/loader/entries 2>/dev/null | sed "s/^/entry=/"' 2>/dev/null | tr -d '\r' || true)
    printf '%s\n' "$out" > "$ARTIFACT_DIR/linux-native-bootc.txt"
    printf '%s\n' "$out" | sed 's/^/    bootc: /'
    if printf '%s\n' "$out" | grep -qx 'status_exit=0'; then
        info "Replace Windows: bootc status works on the moved composefs system"
    else
        info "Replace Windows: bootc status FAILED on the moved composefs system (see linux-native-bootc.txt)"
    fi
    if printf '%s\n' "$out" | grep -qx 'upgrade_exit=0'; then
        info "Replace Windows: bootc upgrade exited 0 on the moved composefs system"
    else
        info "Replace Windows: bootc upgrade FAILED on the moved composefs system (see linux-native-bootc.txt)"
    fi
}

# phase2_bootc_observe <image-ref> — records the Dakota composefs root.disk
# boot. Whether check-only operations are read-only on this backend is
# unverified; this probe is non-gating.
phase2_bootc_observe() {
    local image_ref="$1" out rc=0 record="$ARTIFACT_DIR/phase2-bootc.txt"
    case "$image_ref" in
        ghcr.io/projectbluefin/dakota:*) ;;
        *) return 0 ;;
    esac
    # shellcheck disable=SC2016  # expanded in the guest
    out=$(WOOTC_QGA_CALL_TIMEOUT=1300 qga_call exec /bin/sh -c 'image_ref="$1"
record_lines() {
    label="$1"
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in
            *"ESP with uuid"*) esp=yes ;;
            *) esp=no ;;
        esac
        printf "%s=%s esp_uuid_error=%s\n" "$label" "$line" "$esp"
    done
}

bootc status --format=json > /run/wootc-e2e-phase2-bootc-status.json 2> /run/wootc-e2e-phase2-bootc-status.err
status_rc=$?
printf "status_exit=%s esp_uuid_error=no\n" "$status_rc"
sed -n "1,5p" /run/wootc-e2e-phase2-bootc-status.err | record_lines status_err
booted_image_ref=$(python3 -c '\''import json,sys; d=json.load(open(sys.argv[1])); s=d.get("status",{}); b=s.get("booted") or {}; print((((b.get("image") or {}).get("image") or {}).get("image") or ""))'\'' /run/wootc-e2e-phase2-bootc-status.json 2>/dev/null)
if [ -n "$booted_image_ref" ]; then
    case "$booted_image_ref" in *"ESP with uuid"*) esp=yes ;; *) esp=no ;; esac
    printf "booted_image_ref=%s esp_uuid_error=%s\n" "$booted_image_ref" "$esp"
else
    printf "booted_image_ref=unavailable esp_uuid_error=no\n"
fi
case "$image_ref" in *"ESP with uuid"*) esp=yes ;; *) esp=no ;; esac
printf "switch_target_ref=%s esp_uuid_error=%s\n" "$image_ref" "$esp"

timeout 600 bootc upgrade --check > /run/wootc-e2e-phase2-bootc-upgrade.log 2>&1
upgrade_rc=$?
printf "upgrade_exit=%s esp_uuid_error=no\n" "$upgrade_rc"
tail -n 8 /run/wootc-e2e-phase2-bootc-upgrade.log | record_lines upgrade_log
if grep -q "ESP with uuid" /run/wootc-e2e-phase2-bootc-upgrade.log; then upgrade_esp=yes; else upgrade_esp=no; fi
printf "upgrade_full_log_esp_uuid_error=%s\n" "$upgrade_esp"

bootc switch --help >/run/wootc-e2e-phase2-bootc-switch-help.txt 2>&1
help_rc=$?
if [ "$help_rc" -eq 0 ] && grep -q -- "--check" /run/wootc-e2e-phase2-bootc-switch-help.txt; then
    timeout 600 bootc switch --check "$image_ref" > /run/wootc-e2e-phase2-bootc-switch.log 2>&1
    switch_rc=$?
    printf "switch_check_exit=%s esp_uuid_error=no\n" "$switch_rc"
    tail -n 8 /run/wootc-e2e-phase2-bootc-switch.log | record_lines switch_check_log
    if grep -q "ESP with uuid" /run/wootc-e2e-phase2-bootc-switch.log; then switch_esp=yes; else switch_esp=no; fi
    printf "switch_check_full_log_esp_uuid_error=%s\n" "$switch_esp"
else
    printf "switch_check=unsupported esp_uuid_error=no\n"
fi
exit 0' phase2-bootc-observe "$image_ref" 2>/dev/null) || rc=$?

    if ! : > "$record"; then
        info "Phase 2 bootc observation could not write $record"
        return 0
    fi
    if [ -n "$out" ]; then
        printf '%s\n' "$out" >> "$record"
    fi
    if [ "$rc" -ne 0 ]; then
        printf 'qga_exit=%s esp_uuid_error=no\n' "$rc" >> "$record"
    fi
    if [ ! -s "$record" ]; then
        printf '%s\n' 'observation_output=unavailable esp_uuid_error=no' >> "$record"
    fi
    if [ "$rc" -ne 0 ]; then
        printf '%s\n' 'phase2_bootc_verdict=not_observed' >> "$record"
    elif printf '%s\n' "$out" | grep -q 'esp_uuid_error=yes'; then
        printf '%s\n' 'phase2_bootc_verdict=esp_error_seen' >> "$record"
    elif printf '%s\n' "$out" | grep -Eq '^(status|upgrade|switch_check)_exit=[1-9][0-9]* esp_uuid_error=no$' \
        || ! printf '%s\n' "$out" | grep -qx 'status_exit=0 esp_uuid_error=no' \
        || ! printf '%s\n' "$out" | grep -qx 'upgrade_exit=0 esp_uuid_error=no' \
        || { ! printf '%s\n' "$out" | grep -qx 'switch_check=unsupported esp_uuid_error=no' \
            && ! printf '%s\n' "$out" | grep -qx 'switch_check_exit=0 esp_uuid_error=no'; }; then
        printf '%s\n' 'phase2_bootc_verdict=inconclusive' >> "$record"
    else
        printf '%s\n' 'phase2_bootc_verdict=no_esp_error' >> "$record"
    fi
    while IFS= read -r out; do
        info "Phase 2 bootc: $out"
    done < "$record"
}
