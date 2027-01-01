# shellcheck shell=bash
# Source-only: WOOTC_E2E_OWN_KERNEL=1, the boot of the "(own kernel,
# experimental)" menu entry (#717).
#
# wootc-cfs-boot writes that entry only when Secure Boot is off, and makes it
# the default until a try of it fails. So this:
#   - gives Windows Setup a larger ESP than the 512 MiB of the other lanes;
#   - turns Secure Boot off in the VM's firmware variables, and in the template
#     that Dockur makes them from, before the VM starts, and once more after
#     the Windows install if Secure Boot is on (Dockur deletes the vars on a
#     fresh install), and requires Windows to say that it is off;
#   - after the first return to Windows, requires the menu on the ESP to make
#     the entry the default, adds two lines that make GRUB print what it read,
#     and starts Phase 2 one more time without selecting an entry;
#   - requires that Linux to run the image's own kernel, with a module of
#     that kernel loaded, and the boot-time sync to clear the recorded try;
#   - returns to Windows.
# Records own-kernel-boot.
#
# With --replace-windows also, linux_graduation_check (linux-graduation.sh)
# then tests the entry of the native system, which only the tester marker
# EFI/wootc/native-own-kernel turns on: own_kernel_native_arm and
# own_kernel_native_check. Records native-own-kernel-boot.
#
# Callers provide the run's QGA helpers, the result API, snapshot_serial,
# linux-graduation.sh (the restart helpers), engine-install.sh (the ESP mount and size),
# firmware_vars_from_template, the VM start helpers of vm-start.sh, SCRIPT_DIR,
# CONTAINER_NAME, STORAGE_DIR, ARTIFACT_DIR and PTY.
# Sourcing this file performs no guest or host action.

# Room for the kernel copy and the reserve of own_kernel_fits (wootc-cfs-boot).
# shellcheck disable=SC2034 # run-e2e.sh renders the answer file with it
OWN_KERNEL_ESP_MIB=1024

# Refuses, before any VM work, whatever would change what this run proves or
# never reach the boot.
own_kernel_options_valid() {
    local why=""
    [ "$OWN_KERNEL" = true ] || return 0
    if [ -n "$FIRMWARE_DB" ]; then why="WOOTC_E2E_FIRMWARE_DB: a db cell needs Secure Boot on"
    elif [ "$MOK_MISS_FIRST" = true ]; then why="--mok-miss-first: it needs Secure Boot on"
    elif [ "${WOOTC_E2E_BITLOCKER:-off}" = on ]; then why="WOOTC_E2E_BITLOCKER=on"
    elif [ "$OFFLINE" = true ]; then why="--offline"
    elif [ "$REMOVE_WINDOWS" = true ]; then why="--remove-windows: the run returns to Windows after each boot"
    elif [ "$MSIX_PACKAGE" = true ] || [ "${WOOTC_E2E_NATIVE_INSTALLER:-}" = msix ]; then why="--msix-package"
    elif [ "$ENGINE_INSTALL" = true ]; then why="--engine-install"
    elif [ "${RUN_PHASE3:-false}" = true ]; then why="--phase3: that run does not return to Windows"
    elif [ -n "$FAULT_INJECT" ] || [ "$RECOVERY_CHECK" = true ]; then why="--fault-inject or --recovery-check"
    elif [ -n "${WOOTC_E2E_SNAPSHOT_OUT:-}" ]; then why="WOOTC_E2E_SNAPSHOT_OUT"
    fi
    [ -n "$why" ] || return 0
    echo "[FAIL] WOOTC_E2E_OWN_KERNEL=1 cannot combine with $why" >&2
    return 1
}

# ── The firmware ────────────────────────────────────────────────────────────

# A run without the knob must not inherit Secure Boot off. Before
# seed_firmware_db, which may build its cell on the same file.
own_kernel_discard_vars() {
    local vars="$STORAGE_DIR/windows_secure.vars" marker="$STORAGE_DIR/windows_secure.vars.own-kernel"
    if [ "$OWN_KERNEL" = true ] || [ ! -e "$marker" ]; then return 0; fi
    info "Own-kernel boot off: discarding the vars with Secure Boot off that a previous run left"
    rm -f "$vars" "$marker"
}

# A full Windows install can replace the vars file that own_kernel_seed_vars
# wrote (run 51607343303), and Dockur then copies the image's template. So
# compose mounts a copy with Secure Boot off over that template. The copy is
# outside STORAGE_DIR, and is read from the image again on each run.
own_kernel_mount_template() {
    local template="$STORAGE_DIR.own-kernel-template.fd"
    rm -f "$template"
    firmware_vars_from_template "$template" "own-kernel boot" || return 1
    virt-fw-vars --loglevel warning --inplace "$template" --set-false SecureBootEnable || {
        infra_fail "Could not turn Secure Boot off in $template"
        return 1
    }
    export WOOTC_E2E_OVMF_VARS="$template"
    # shellcheck disable=SC2034 # wootc_vm_compose_up (vm-start.sh) reads it
    WOOTC_VM_COMPOSE_OVERRIDE="$SCRIPT_DIR/compose.own-kernel.yml"
}

# After seed_firmware_db, which discards the db cell of a previous run.
own_kernel_seed_vars() {
    local vars="$STORAGE_DIR/windows_secure.vars" marker="$STORAGE_DIR/windows_secure.vars.own-kernel"
    [ "$OWN_KERNEL" = true ] || return 0
    command -v virt-fw-vars >/dev/null || {
        infra_fail "Own-kernel boot needs virt-fw-vars: pip install virt-firmware"
        return 1
    }
    own_kernel_mount_template || return 1
    firmware_vars_from_template "$vars" "own-kernel boot" || return 1
    # The marker first: a half-done edit must not outlive this run either.
    echo secure-boot-off > "$marker"
    virt-fw-vars --loglevel warning --inplace "$vars" --set-false SecureBootEnable || {
        infra_fail "Could not turn Secure Boot off in $vars"
        return 1
    }
    info "Own-kernel boot: Secure Boot is off in $vars (checked again from inside Windows)"
}

# What Confirm-SecureBootUEFI says in Windows: True, False, error or nothing.
own_kernel_secure_boot_state() {
    qga_powershell 'try { Confirm-SecureBootUEFI -ErrorAction Stop } catch { "error" }' 2>/dev/null | tr -d '\r\n' || true
}

# Shuts Windows down and stops the VM container: QEMU must not run while the
# vars file is edited.
own_kernel_power_off() {
    local deadline procs off=false
    # The entrypoint of the image starts QEMU again as soon as it exits. Hold
    # it, or the stop would hit a Windows that is booting again.
    wootc_vm_call exec "$CONTAINER_NAME" pkill -STOP -f '^/bin/sh /usr/local/bin/wootc-entrypoint.sh' >/dev/null 2>&1 || {
        infra_fail "Own-kernel boot: could not hold the entrypoint of $CONTAINER_NAME, so the VM cannot be stopped cleanly"
        return 1
    }
    qga_powershell 'cmd.exe /c "shutdown.exe /a >NUL 2>&1 & shutdown.exe /s /t 1 /f >NUL 2>&1"' >/dev/null 2>&1 || true
    # windows.boot is Dockur's "Windows is installed" marker, which it writes at
    # the latest when QEMU exits. Without it a restart can install Windows again.
    deadline=$(deadline_in 600)
    while ! past_deadline "$deadline"; do
        if procs=$(wootc_vm_call exec "$CONTAINER_NAME" ps -ef 2>/dev/null) &&
            ! grep -q '[q]emu-system' <<<"$procs" && [ -e "$STORAGE_DIR/windows.boot" ]; then
            off=true
            break
        fi
        sleep 5
    done
    if [ "$off" != true ]; then
        infra_fail "Own-kernel boot: within 10 minutes of the shutdown, QEMU did not exit or $STORAGE_DIR/windows.boot did not appear"
        return 1
    fi
    wootc_vm_call stop -t 5 "$CONTAINER_NAME" >/dev/null 2>&1 || {
        infra_fail "Own-kernel boot: could not stop the VM container $CONTAINER_NAME"
        return 1
    }
}

# A new container on the same storage, ready for QGA calls again.
own_kernel_power_on() {
    compose_up_windows || { infra_fail "Own-kernel boot: could not start the VM container again"; return 1; }
    wootc_vm_wait_argv 900 started >/dev/null || { infra_fail "Own-kernel boot: QEMU did not start again"; return 1; }
    wootc_vm_call cp "$SCRIPT_DIR/qga.py" "$CONTAINER_NAME:/tmp/qga.py" || {
        infra_fail "Own-kernel boot: could not copy the QGA client into the new container"
        return 1
    }
    qga_wait_windows "${WOOTC_E2E_WINDOWS_QGA_TIMEOUT:-2700}" || return 1
    # QEMU starts the clock from UTC again; see the first boot in run-e2e.sh.
    qga_call settime >/dev/null 2>&1 || warn "Could not set the Windows clock over QGA"
    qga_wait_settled
}

# A fresh Windows install discards the vars file that own_kernel_seed_vars made:
# Dockur deletes *.vars when it starts Setup (run 51584202281). So turn Secure
# Boot off once more in the file of the installed VM, keeping its boot entries.
own_kernel_turn_secure_boot_off() {
    local vars="$STORAGE_DIR/windows_secure.vars" sb
    [ "$OWN_KERNEL" = true ] || return 0
    sb=$(own_kernel_secure_boot_state)
    info "Own-kernel boot: Confirm-SecureBootUEFI before the edit: '${sb:-<no answer>}'"
    [ "$sb" != False ] || return 0
    step "Own kernel: restarting the VM with Secure Boot off..."
    own_kernel_power_off || return 1
    virt-fw-vars --loglevel warning --inplace "$vars" --set-false SecureBootEnable || {
        infra_fail "Own-kernel boot: could not turn Secure Boot off in $vars"
        return 1
    }
    own_kernel_power_on || return 1
    sb=$(own_kernel_secure_boot_state)
    info "Own-kernel boot: Confirm-SecureBootUEFI after the restart: '${sb:-<no answer>}'"
}

own_kernel_assert_secure_boot_off() {
    local sb
    [ "$OWN_KERNEL" = true ] || return 0
    sb=$(own_kernel_secure_boot_state)
    if [ "$sb" != False ]; then
        infra_fail "Own-kernel boot: Secure Boot is not off in the guest (Confirm-SecureBootUEFI: '${sb:-<no answer>}')"
        return 1
    fi
    infra_pass secure-boot-off "Own-kernel boot: Windows says that Secure Boot is off"
}

# ── The menu on the ESP ─────────────────────────────────────────────────────

# own_kernel_split <label> — the wootc menus of own-kernel-esp-<label>.txt,
# as artifacts; their list is in own-kernel-esp-<label>.list. Returns 1 when
# the observation is not complete, 3 when it has no wootc menu.
own_kernel_split() {
    local observation="$ARTIFACT_DIR/own-kernel-esp-$1.txt"
    grep -qx END "$observation" || return 1
    python3 "$SCRIPT_DIR/own-kernel-check.py" split "$observation" "$ARTIFACT_DIR" "$1" \
        > "$ARTIFACT_DIR/own-kernel-esp-$1.list"
}

# own_kernel_check <check> <label> — "entry" or "default" on those menus.
own_kernel_check() {
    local files=()
    mapfile -t files < <(cut -f2 "$ARTIFACT_DIR/own-kernel-esp-$2.list")
    python3 "$SCRIPT_DIR/own-kernel-check.py" "$1" "${files[@]}"
}

# own_kernel_read_esp <label> — from Windows. .NET calls only: a drive letter
# from this same process is not reliably visible to PowerShell's own provider.
own_kernel_read_esp() {
    local script
    # shellcheck disable=SC2016 # PowerShell variables
    script='$ErrorActionPreference = "Stop"
'"$(engine_install_esp_ps)"'
    foreach ($rel in "EFI/fedora/grub.cfg", "EFI/redhat/grub.cfg", "EFI/wootc/grub.cfg") {
        $path = $espRoot + $rel
        if ([IO.File]::Exists($path)) {
            [Console]::Out.WriteLine("CFG $rel " + [Convert]::ToBase64String([IO.File]::ReadAllBytes($path)))
        }
    }
    if ([IO.File]::Exists($espRoot + "EFI/wootc/grubenv")) {
        [Console]::Out.WriteLine("ENV " + [Convert]::ToBase64String([IO.File]::ReadAllBytes($espRoot + "EFI/wootc/grubenv")))
    }
    [Console]::Out.WriteLine("FREE " + (New-Object IO.DriveInfo $espRoot).AvailableFreeSpace)
    $dir = New-Object IO.DirectoryInfo ($espRoot + "EFI/wootc")
    if ($dir.Exists) { foreach ($f in $dir.GetFiles()) { [Console]::Out.WriteLine("SIZE " + $f.Length + " " + $f.Name) } }
    [Console]::Out.WriteLine("END")
'"$(engine_install_esp_release_ps)"
    qga_powershell "$script" 2>"$ARTIFACT_DIR/own-kernel-esp-$1.err" | tr -d '\r' \
        > "$ARTIFACT_DIR/own-kernel-esp-$1.txt" || return 1
    own_kernel_split "$1"
}

# own_kernel_write_esp <operation> <label> <written-label> — from Windows:
# rewrite the menus of <label> with that operation of own-kernel-check.py, then
# read them again as <written-label>.
own_kernel_write_esp() {
    local operation="$1" label="$2" written="$3" rel file script
    while IFS=$'\t' read -r rel file <&3; do
        python3 "$SCRIPT_DIR/own-kernel-check.py" "$operation" "$file" "$file.new" || return 1
        # shellcheck disable=SC2016 # PowerShell variables
        script='$ErrorActionPreference = "Stop"
'"$(engine_install_esp_ps)"'
    $bytes = [Convert]::FromBase64String("'"$(base64 -w0 < "$file.new")"'")
    $stream = New-Object IO.FileStream(($espRoot + "'"$rel"'"), [IO.FileMode]::Create, [IO.FileAccess]::Write)
    try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
'"$(engine_install_esp_release_ps)"
        qga_powershell "$script" >/dev/null || return 1
    done 3< "$ARTIFACT_DIR/own-kernel-esp-$label.list"
    own_kernel_read_esp "$written" || return 1
    while IFS=$'\t' read -r rel file <&3; do
        cmp -s "$file.new" "$ARTIFACT_DIR/own-kernel-$written-${rel//\//-}" || return 1
    done 3< "$ARTIFACT_DIR/own-kernel-esp-$label.list"
}

# own_kernel_probe <label> — add to the menus of <label> the lines that make
# GRUB print what it read. The default stays.
own_kernel_probe() {
    own_kernel_write_esp probe "$1" "$1-written"
}

# own_kernel_windows_back — after a failure, with nothing to put back (the
# default of the menu was not changed): does Windows answer?
own_kernel_windows_back() {
    qga_windows_probe && return 0
    warn "Own-kernel boot: Windows does not answer"
    return 1
}

# own_kernel_missing <label> — true when a wootc menu has no such entry.
own_kernel_missing() {
    local rel file
    while IFS=$'\t' read -r rel file; do
        grep -q "^menuentry '.* (own kernel, experimental)'" "$file" || return 0
    done < "$ARTIFACT_DIR/own-kernel-esp-$1.list"
    return 1
}

# own_kernel_space <label> — whether space explains a missing entry. The reserve
# is that of own_kernel_fits in wootc-cfs-boot: 16 MiB. The kernel copy needs its
# own size on top, which is not on the ESP to read.
own_kernel_space() {
    local free need=$((16 * 1024 * 1024))
    free=$(sed -n 's/^FREE \([0-9][0-9]*\)$/\1/p' "$ARTIFACT_DIR/own-kernel-esp-$1.txt")
    if [ -z "$free" ]; then
        echo "the free space of the ESP is unknown, so space is not ruled out"
    elif [ "$free" -lt "$need" ]; then
        echo "the ESP is too small for the entry: $free bytes free, and the reserve alone is $need bytes"
    else
        echo "the ESP has room for the reserve ($free bytes free, $need needed before the kernel copy), so look at the wootc-esp-sync warning (it gives the size that the kernel copy needs), the SecureBoot variable as Linux reads it, or the path or the copy of the kernel"
    fi
}

# ── The boot ────────────────────────────────────────────────────────────────

# The two boots of a combined run keep their records apart: own_kernel_native_boot
# sets OWN_KERNEL_RECORD and OWN_KERNEL_WHAT, which name the files and the
# failures of its own boot.

# The serial log from where this boot started (OWN_KERNEL_SERIAL_START, noted
# before the restart): what an earlier boot printed says nothing about this one.
own_kernel_serial_since() {
    local start="${OWN_KERNEL_SERIAL_START:-0}" size
    size=$(stat -c%s "$PTY" 2>/dev/null || echo 0)
    [ "$size" -ge "$start" ] || start=0
    tail -c "+$((start + 1))" "$PTY" 2>/dev/null
}

# own_kernel_no_linux <why> — the entry did not reach Linux: the serial tail
# is what says why.
own_kernel_no_linux() {
    local tail_file="$ARTIFACT_DIR/${OWN_KERNEL_RECORD:-own-kernel}-serial-tail.txt"
    snapshot_serial || warn "Own-kernel boot: the serial copy is stale"
    own_kernel_serial_since | tail -c 8000 | LC_ALL=C tr -cd '\11\12\40-\176' | tail -n 30 > "$tail_file" || true
    sed 's/^/    serial: /' "$tail_file"
    product_fail "${OWN_KERNEL_WHAT:-Own-kernel boot}: $1; last serial line: $(grep -v '^[[:space:]]*$' "$tail_file" | tail -n 1 | cut -c1-200)"
}

# own_kernel_serial_boot — what the serial has of this boot, from its start
# (own_kernel_serial_since) to shortly after the
# kernel's command line, at most 64 KiB: GRUB and the firmware print before
# that line. Never fails: it only adds evidence to a recorded failure.
own_kernel_serial_boot() {
    local file="$ARTIFACT_DIR/${OWN_KERNEL_RECORD:-own-kernel}-serial-boot.txt" text="" note=""
    snapshot_serial || note="the serial copy is stale: it could not be read from the VM again"
    text=$(own_kernel_serial_since | LC_ALL=C tr -cd '\11\12\40-\176' |
        awk '{ line[NR] = $0 } /Command line: / && !/Kernel command line/ { at = NR }
            END { last = at && at + 20 < NR ? at + 20 : NR
                  for (i = 1; i <= last; i++) print line[i] }') || true
    # With a command line, what is before it matters; without one, the start.
    if grep -q 'Command line: ' <<<"$text"; then text=$(tail -c 65000 <<<"$text")
    else text=$(head -c 65000 <<<"$text"); fi
    [ -n "$text" ] || note="${note:+$note; }the serial of this boot is empty"
    { [ -z "$note" ] || echo "NOTE: $note"; [ -z "$text" ] || printf '%s\n' "$text"; } > "$file" || true
    sed 's/^/    serial-boot: /' "$file" || true
}

# ── The diagnosis ───────────────────────────────────────────────────────────

# own_kernel_menu_lines <label> — the default line and the top-level entries of
# the menus of <label>; the indented defaults of the hooks are not among them.
own_kernel_try_line() {
    sed -n 's/^ENV //p' "$ARTIFACT_DIR/own-kernel-esp-$1.txt" 2>/dev/null | base64 -d 2>/dev/null |
        grep -a '^wootc_own_try=' | cut -c1-200 | sed "s/^/$2 grubenv: /"
}

own_kernel_menu_lines() {
    local file files=("$ARTIFACT_DIR/own-kernel-$1-"EFI-*)
    for file in "${files[@]}"; do
        [ -f "$file" ] || continue
        sed -nE "/^(set default=|menuentry )/s|^|${2:-$1} EFI/$(basename "$file" | sed "s/^own-kernel-$1-EFI-//; s|-|/|"): |p" "$file" | cut -c1-240
    done
}

# The serial log of this boot without the terminal's escapes; CR ends a line on it.
own_kernel_serial_text() {
    own_kernel_serial_since | LC_ALL=C sed 's/\x1b\[[0-9;?]*[A-Za-z]//g' | LC_ALL=C tr '\r' '\n' |
        LC_ALL=C tr -cd '\11\12\40-\176'
}

# own_kernel_diagnose <what booted> [serial-tail] — after a boot that was not
# shown to be the own kernel: what
# GRUB was given, what booted, what is on the ESP now, what GRUB said, and the
# config file and default that it printed (own-kernel-check.py probe).
# Printed here, and again at the end of the run, so that the tail of the job log is enough. With "serial-tail",
# also the last serial lines whatever they say: a panic or a hung initramfs.
own_kernel_diagnose() {
    local out="$ARTIFACT_DIR/own-kernel-diagnosis.txt" cmdline after=after-boot label="${OWN_KERNEL_AFTER_LABEL:-after}"
    # Without Windows, the menus that Linux read after its sync are the latest.
    # The native boot has no such copy: "synced" is from the Phase 2 boot.
    if ! own_kernel_read_esp "$label" >/dev/null 2>&1; then
        label=${OWN_KERNEL_SYNCED_LABEL-synced} after=synced-in-linux
    fi
    cmdline=$(sed -n 's/^cmdline=//p' "$ARTIFACT_DIR/${OWN_KERNEL_RECORD:-own-kernel}-boot.txt" 2>/dev/null | head -n 1)
    snapshot_serial || warn "Own-kernel boot: the serial copy is stale"
    {
        echo "booted: $1"
        own_kernel_menu_lines "${OWN_KERNEL_BEFORE_LABEL:-before}"
        echo "cmdline: ${cmdline:-<not read from a booted Linux>}"
        if [ -n "$label" ]; then
            own_kernel_menu_lines "$label" "$after"
            own_kernel_try_line "$label" "$after"
        else
            echo "after-boot menu: <the ESP could not be read after this boot>"
        fi
        # Apart from the lines below, whose tail could drop them.
        own_kernel_serial_text | grep -a 'wootc-e2e-grub:' | tail -n 2 | cut -c1-200 | sed 's/^/grub-saw: /' ||
            echo "grub-saw: <no probe line on the serial console>"
        own_kernel_serial_text |
            grep -aiE 'grub|error:|Booting |BdsDxe|Command line:' | tail -n 15 | cut -c1-200 | sed 's/^/serial: /'
        if [ "${2:-}" = serial-tail ]; then
            own_kernel_serial_text | grep -v '^[[:space:]]*$' | tail -n 5 | cut -c1-200 | sed 's/^/last-serial: /'
        fi
    } | sed 's/^/own-kernel-diag: /' >> "$out" || true
    own_kernel_print_diagnosis
}

# own_kernel_print_diagnosis — nothing when no boot needed one.
own_kernel_print_diagnosis() {
    cat "$ARTIFACT_DIR/own-kernel-diagnosis.txt" 2>/dev/null || true
}

# own_kernel_linux_checks — the booted system runs the image's own kernel.
# Returns 3 when it does not, 5 when the facts could not be read, 1 when only
# module loading could not be told.
own_kernel_linux_checks() {
    local facts="$ARTIFACT_DIR/${OWN_KERNEL_RECORD:-own-kernel}-boot.txt" out rc=0
    local what="${OWN_KERNEL_WHAT:-Own-kernel boot}"
    # The first module that this kernel ships as a file and that is not loaded.
    # shellcheck disable=SC2016 # expanded in the guest
    qga_call exec /bin/sh -c 'r=$(uname -r)
echo "cmdline=$(cat /proc/cmdline)"
echo "release=$r"
if [ -d "/usr/lib/modules/$r" ]; then echo modules_dir=present; else echo modules_dir=absent; fi
for m in dummy zram nbd ifb veth macvlan vxlan; do
    grep -q "^$m " /proc/modules && continue
    f=$(modinfo -k "$r" -F filename "$m" 2>/dev/null | head -n 1)
    case "$f" in /*.ko|/*.ko.*) ;; *) continue ;; esac
    echo "module=$m"
    echo "module_file=$f"
    out=$(modprobe "$m" 2>&1); echo "modprobe_exit=$?"
    [ -z "$out" ] || printf "%s\n" "$out" | sed "s/^/modprobe_output=/"
    if grep -q "^$m " /proc/modules; then echo module_loaded=yes; else echo module_loaded=no; fi
    break
done
echo END' 2>/dev/null | tr -d '\r' > "$facts" || true
    qga_call exec /bin/sh -c 'lsmod' > "$ARTIFACT_DIR/${OWN_KERNEL_RECORD:-own-kernel}-lsmod.txt" 2>/dev/null || true
    sed 's/^/    own-kernel: /' "$facts"
    if ! grep -qx END "$facts"; then
        infra_fail "$what: could not read the kernel facts from the booted Linux"
        return 5
    fi
    out=$(python3 "$SCRIPT_DIR/own-kernel-check.py" boot "$facts" 2>&1) || rc=$?
    case "$rc" in
        0) pass "$what: the image's own kernel runs, and one of its modules loaded" ;;
        4) infra_fail "$what: no candidate module is a loadable file of this kernel, so module loading is not proven"
            return 1 ;;
        *) printf '%s\n' "$out" | sed 's/^/    own-kernel: /'
            own_kernel_serial_boot
            product_fail "$what: Linux does not run the image's own kernel with its modules: $(head -n 1 <<<"$out")"
            return 3 ;;
    esac
}

# own_kernel_menu_reset <kernel-rc> — wait for this boot's sync, then require
# `set default=0` on the ESP and, after a boot of the own kernel, its try
# cleared. Read in Linux: the sync at shutdown would hide a boot-time sync that
# did nothing.
own_kernel_menu_reset() {
    local kernel_rc="$1" state ran=false deadline out
    deadline=$(deadline_in 600)
    while ! past_deadline "$deadline"; do
        # A oneshot unit is "inactive" before it ran too; the exit time tells.
        state=$(qga_call exec /bin/sh -c 'systemctl show -p ActiveState -p Result -p ExecMainExitTimestampMonotonic wootc-esp-sync.service' 2>/dev/null | tr -d '\r' || true)
        if grep -qE '^ExecMainExitTimestampMonotonic=[1-9]' <<<"$state" && grep -qE '^ActiveState=(inactive|failed)$' <<<"$state"; then
            ran=true
            break
        fi
        sleep 5
    done
    qga_call exec /bin/sh -c 'journalctl -b -u wootc-esp-sync --no-pager 2>&1' \
        > "$ARTIFACT_DIR/own-kernel-esp-sync.txt" 2>/dev/null || true
    tail -n 15 "$ARTIFACT_DIR/own-kernel-esp-sync.txt" | sed 's/^/    esp-sync: /'
    if [ "$ran" != true ]; then
        product_fail "Own-kernel boot: wootc-esp-sync did not finish within 10 minutes of the boot"
        return 1
    fi
    # Mounted as the sync mounts it: a read-only mount would refuse a sync
    # that starts meanwhile.
    # shellcheck disable=SC2016 # expanded in the guest
    qga_call exec /bin/sh -c 'uuid=$(sed -n "s/^HOST_ESP_UUID=//p" /etc/wootc/host-esp.conf)
m=$(mktemp -d /run/wootc-e2e-esp.XXXXXX) || exit 1
mount -t vfat "/dev/disk/by-uuid/$uuid" "$m" || { rmdir "$m"; exit 1; }
for rel in EFI/fedora/grub.cfg EFI/redhat/grub.cfg EFI/wootc/grub.cfg; do
    [ ! -f "$m/$rel" ] || echo "CFG $rel $(base64 -w0 < "$m/$rel")"
done
[ ! -f "$m/EFI/wootc/grubenv" ] || echo "ENV $(base64 -w0 < "$m/EFI/wootc/grubenv")"
echo END
umount "$m" && rmdir "$m"' 2>/dev/null | tr -d '\r' > "$ARTIFACT_DIR/own-kernel-esp-synced.txt" || true
    if ! out=$(own_kernel_split synced 2>&1); then
        infra_fail "Own-kernel boot: could not read the boot menu on the ESP from Linux${out:+: $out}"
        return 1
    fi
    if ! out=$(own_kernel_check default synced 2>&1); then
        product_fail "Own-kernel boot: the boot-time sync did not reset the default entry: $(head -n 1 <<<"$out")"
        return 1
    fi
    # rc 0 and 1: the own kernel runs.
    if [ "$kernel_rc" -le 1 ] && ! out=$(python3 "$SCRIPT_DIR/own-kernel-check.py" cleared \
        "$ARTIFACT_DIR/own-kernel-boot.txt" "$ARTIFACT_DIR/own-kernel-esp-sync.txt" \
        "$ARTIFACT_DIR/own-kernel-esp-synced.txt" 2>&1); then
        product_fail "Own-kernel boot: the boot-time sync did not clear the try: $(head -n 1 <<<"$out")"
        return 1
    fi
    pass "Own-kernel boot: the boot-time sync left the menu and grubenv ready for the next boot"
}

# own_kernel_boot_check <bcd-guid> <storage-root> <reset-command>
# With Windows booted and identified. Returns non-zero only when Windows could
# not be brought back; every other failure is recorded.
own_kernel_boot_check() {
    local guid="$1" root="$2" reset="$3" deadline seen="" ok=true rc=0 out why="" kernel_rc=0 booted=""
    step "Own kernel: a normal Phase 2 boot, which starts the '(own kernel, experimental)' entry (#717)..."

    out=$(own_kernel_read_esp before 2>&1) || rc=$?
    if [ "$rc" -eq 0 ]; then out=$(own_kernel_check entry before 2>&1) || rc=$?; fi
    if [ "$rc" -eq 3 ]; then
        printf '%s\n' "$out" | sed 's/^/    menu: /'
        grep -E '^(FREE|SIZE) ' "$ARTIFACT_DIR/own-kernel-esp-before.txt" | sed 's/^/    esp: /'
        if own_kernel_missing before; then why="; $(own_kernel_space before)"; fi
        product_fail "Own-kernel boot: the menu does not have one own-kernel entry as its default: $(head -n 1 <<<"$out") (ESP free: $(sed -n 's/^FREE //p' "$ARTIFACT_DIR/own-kernel-esp-before.txt") bytes)$why"
        return 0
    elif [ "$rc" -ne 0 ]; then
        infra_fail "Own-kernel boot: could not read the boot menu on the ESP from Windows"
        return 0
    fi

    if ! own_kernel_probe before; then
        infra_fail "Own-kernel boot: could not add the probe lines to the boot menu on the ESP"
        return 0
    fi
    # Where this boot starts in the serial; a stale copy only moves it earlier.
    snapshot_serial || warn "Own-kernel boot: the serial copy is stale before the restart"
    OWN_KERNEL_SERIAL_START=$(stat -c%s "$PTY" 2>/dev/null || echo 0)
    if ! graduation_restart_into_linux "$guid" "$root"; then
        infra_fail "Own-kernel boot: BCD bootsequence was not set to $guid"
        return 0
    fi

    # qga_wait_down records its own failure: Windows never left.
    if ! qga_wait_down "own-kernel boot" 300; then
        own_kernel_diagnose "Windows did not leave"
        own_kernel_windows_back
        return $?
    fi
    deadline=$(deadline_in 600)
    while ! past_deadline "$deadline"; do
        if qga_linux_probe; then seen=linux; break; fi
        if qga_windows_probe; then seen=windows; break; fi
        sleep 10
    done
    case "$seen" in
        linux) pass "Own-kernel boot: Linux agent identified" ;;
        windows)
            own_kernel_no_linux "Windows answered instead of Linux"
            own_kernel_diagnose "Windows answered instead of Linux"
            return 0 ;;
        *)
            own_kernel_no_linux "no agent identified itself within 10 minutes"
            own_kernel_diagnose "no agent identified itself" serial-tail
            own_kernel_windows_back
            return $? ;;
    esac

    own_kernel_linux_checks || { kernel_rc=$?; ok=false; }
    own_kernel_menu_reset "$kernel_rc" || ok=false

    case "$kernel_rc" in
        3) booted="Linux, not on the image's own kernel with its modules" ;;
        5) booted="Linux, its kernel could not be read" ;;
    esac
    # Read the ESP from Windows when it is back; without it, diagnose all the same.
    rc=0
    graduation_back_to_windows "Own-kernel boot" "$reset" || rc=1
    [ -z "$booted" ] || own_kernel_diagnose "$booted"
    [ "$rc" -eq 0 ] || return 1
    if [ "$ok" = true ]; then
        product_pass own-kernel-boot "Own-kernel boot: a normal boot started the image's own kernel, its try was cleared, and Windows returned"
    fi
}

# ── The native system, after "Replace Windows" ──────────────────────────────

# own_kernel_native_arm — on the native boot: put the tester marker on the ESP
# and run the sync, which then adds the entry.
own_kernel_native_arm() {
    local out
    step "Own kernel: turning the native entry on with EFI/wootc/native-own-kernel (#717)..."
    # shellcheck disable=SC2016 # expanded in the guest
    out=$(WOOTC_QGA_CALL_TIMEOUT=600 qga_call exec /bin/sh -c 'uuid=$(sed -n "s/^HOST_ESP_UUID=//p" /etc/wootc/host-esp.conf)
m=$(mktemp -d /run/wootc-e2e-esp.XXXXXX) || exit 1
mount -t vfat "/dev/disk/by-uuid/$uuid" "$m" || { rmdir "$m"; exit 1; }
touch "$m/EFI/wootc/native-own-kernel"; rc=$?
umount "$m" && rmdir "$m"
[ "$rc" -eq 0 ] || exit 1
systemctl restart wootc-esp-sync.service; rc=$?
journalctl -b -u wootc-esp-sync --no-pager 2>&1 | tail -n 15
[ "$rc" -ne 0 ] || echo ARMED' 2>/dev/null | tr -d '\r' || true)
    printf '%s\n' "$out" > "$ARTIFACT_DIR/own-kernel-native-arm.txt"
    sed 's/^/    esp-sync: /' "$ARTIFACT_DIR/own-kernel-native-arm.txt"
    grep -qx ARMED <<<"$out" || infra_fail "Native own-kernel boot: could not create the marker and run the sync"
}

# own_kernel_native_boot <bcd-guid> <storage-root> <reset-command> <record> <room>
# With Windows booted and the entry on the menu: select it for one boot and
# require the image's own kernel on the native root. Returns non-zero only when
# Windows could not be brought back.
own_kernel_native_boot() {
    local guid="$1" root="$2" reset="$3" record="$4" room="$5" out rc=0 kernel_rc=0 root_ok=true
    local facts="$ARTIFACT_DIR/own-kernel-native-root.txt"
    # own_kernel_diagnose shows these as the menus that GRUB was given, and
    # reads the latest ones as native-after, with no copy to fall back on.
    local OWN_KERNEL_BEFORE_LABEL=native-selected OWN_KERNEL_AFTER_LABEL=native-after OWN_KERNEL_SYNCED_LABEL=""
    local OWN_KERNEL_RECORD=own-kernel-native OWN_KERNEL_WHAT="Native own-kernel boot"

    if ! own_kernel_read_esp native-before; then
        infra_fail "Native own-kernel boot: could not read the boot menu on the ESP from Windows"
        return 0
    fi
    if ! out=$(own_kernel_check spare native-before 2>&1); then
        own_kernel_menu_lines native-before
        product_fail "Native own-kernel boot: the menu does not have one own-kernel entry beside the default: $(head -n 1 <<<"$out")"
        return 0
    fi
    if ! own_kernel_write_esp select native-before native-selected; then
        infra_fail "Native own-kernel boot: could not select the entry in the boot menu on the ESP"
        return 0
    fi
    snapshot_serial || warn "Own-kernel boot: the serial copy is stale before the restart"
    OWN_KERNEL_SERIAL_START=$(stat -c%s "$PTY" 2>/dev/null || echo 0)
    if ! graduation_restart_into_linux "$guid" "$root"; then
        infra_fail "Native own-kernel boot: BCD bootsequence was not set to $guid"
        return 0
    fi
    graduation_wait_linux "Native own-kernel boot" 900 || rc=$?
    # qga_wait_down records its own failure: the entry was never started.
    if [ "$rc" -ne 0 ] && [ "$GRADUATION_LEFT" != true ]; then
        own_kernel_diagnose "Windows did not leave"
        own_kernel_windows_back
        return $?
    fi
    if [ "$rc" -ne 0 ]; then
        [ "$rc" -eq 2 ] || own_kernel_no_linux "the native entry did not reach Linux"
        own_kernel_diagnose "no native Linux from the selected entry" serial-tail
        qga_windows_probe && return 0
        "$reset" || true
        qga_wait_windows 600
        return $?
    fi

    own_kernel_linux_checks || kernel_rc=$?
    graduation_native_observe "$facts"
    if ! out=$(python3 "$SCRIPT_DIR/linux-graduation-check.py" native "$facts" "$record" "$room" 2>&1); then
        printf '%s\n' "$out" | sed 's/^/    linux-native: /'
        product_fail "Native own-kernel boot: Linux did not start from the native root partition"
        root_ok=false
    fi
    rc=0
    graduation_back_to_windows "Native own-kernel boot" "$reset" || rc=$?
    # Without Windows too: the serial is then the evidence that is left.
    [ "$kernel_rc" -eq 0 ] || own_kernel_diagnose "the native system, kernel check $kernel_rc"
    [ "$rc" -eq 0 ] || return "$rc"
    if [ "$kernel_rc" -eq 0 ] && [ "$root_ok" = true ]; then
        product_pass native-own-kernel-boot "Native own-kernel boot: the selected entry started the image's own kernel on the native root, and Windows returned"
    fi
}

# own_kernel_native_restore — from Windows: take the marker, the kernel copy
# and the entry off the ESP, so that the later stages run as without the knob.
own_kernel_native_restore() {
    local script
    # shellcheck disable=SC2016 # PowerShell variables
    script='$ErrorActionPreference = "Stop"
'"$(engine_install_esp_ps)"'
    [IO.File]::Delete($espRoot + "EFI/wootc/native-own-kernel")
    foreach ($f in [IO.Directory]::GetFiles($espRoot + "EFI/wootc", "bootc_composefs-*-vmlinuz*")) { [IO.File]::Delete($f) }
'"$(engine_install_esp_release_ps)"
    if qga_powershell "$script" >/dev/null && own_kernel_read_esp native-restore &&
        own_kernel_write_esp drop native-restore native-restored; then
        return 0
    fi
    infra_fail "Native own-kernel boot: could not put the boot menu and the marker back"
}

own_kernel_native_check() {
    local rc=0
    step "Own kernel: one boot of the native system from the '(own kernel, experimental)' entry (#717)..."
    own_kernel_native_boot "$@" || rc=$?
    [ "$rc" -ne 0 ] || own_kernel_native_restore
    return "$rc"
}
