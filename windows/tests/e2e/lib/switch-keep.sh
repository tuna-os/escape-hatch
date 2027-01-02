# shellcheck shell=bash
# Source-only: "switch and keep" (#948), run-e2e.sh with WOOTC_E2E_SWITCH_KEEP=1.
#
# The deployer is asked for it (wootc.switch=keep): by setup-wootc.ps1
# -SwitchKeep on the script path, and with --gui-install by the app, from the
# drive directive's switchKeep (gui-drive-directive.py). In the installed Linux
# this:
#   1. waits for wootc-keep-default.service to finish;
#   2. reads efibootmgr: the booted Linux loader is first in BootOrder and
#      Windows Boot Manager is still listed (switch-keep-default);
#   3. restarts with no BootNext and sees Linux start again
#      (switch-keep-restart);
#   4. puts Windows Boot Manager first in BootOrder, keeping every other entry,
#      and sets BootNext to it. The run's return to Windows goes on as usual,
#      and so do its later Windows restarts, which have no BootNext (the OEM
#      summary check restarts Windows to repair the fixture account). The unit
#      does not write again after its first success.
# Between steps 3 and 4, when step 3 passed, "Go back to Windows" (#1164) runs in
# the same guest:
#   a. wootc-go-back-windows, its menu entry and its polkit action are installed;
#   b. --go against an efibootmgr stub with no Windows entry, and with an
#      inactive one, exits non-zero, says in plain words why, and leaves the real
#      BootNext unset (switch-keep-go-back-refusal);
#   c. with the guest's network switched off (nmcli, when present), --go starts
#      Windows once by BootNext (switch-keep-go-back). The network goes on again
#      as soon as --go returns, so a Linux boot later in the run is not offline;
#   d. a plain Windows restart starts Linux again, because BootOrder was never
#      changed (switch-keep-round-trip).
# The unit exits 0 also when it leaves the boot order alone, so its own result
# proves nothing: the firmware's list is the evidence.
#
# Callers provide qga_call, qga_windows_probe, qga_linux_probe, qga_wait_windows,
# qga_powershell, the result API, step, info, vm_screendump,
# capture_vm_diagnostics, deadline_in, past_deadline and ARTIFACT_DIR.

# switch_keep_options_valid — no stage that needs Windows to stay the default
# start, and no install that this check cannot restart or that installs nothing.
switch_keep_options_valid() {
    local why=""
    [ "${SWITCH_KEEP:-false}" = true ] || return 0
    if [ "${RUN_PHASE3:-false}" = true ]; then why="--phase3"
    elif [ "${LUKS_INSTALL:-false}" = true ]; then why="--luks-passphrase: the restart would wait at the passphrase prompt"
    elif [ "${SMALL_ESP_REFUSAL:-false}" = true ]; then why="--small-esp-refusal: nothing is installed"
    elif [ "${REPLACE_WINDOWS:-false}" = true ] || [ "${REMOVE_WINDOWS:-false}" = true ]; then why="--replace-windows or --remove-windows"
    elif [ "${ENGINE_INSTALL:-false}" = true ]; then why="--engine-install"
    elif [ "${OWN_KERNEL:-false}" = true ] || [ "${STAGE1:-false}" = true ]; then why="the own-kernel or stage1 boot"
    elif [ "${MOK_MISS_FIRST:-false}" = true ]; then why="--mok-miss-first"
    elif [ "${WOOTC_E2E_BITLOCKER:-off}" = on ]; then why="WOOTC_E2E_BITLOCKER=on: its second Linux boot returns to Windows by a plain restart"
    elif [ "${WOOTC_E2E_UNINSTALL:-0}" = 1 ]; then why="--uninstall-check: it restarts Windows"
    elif [ "${WOOTC_E2E_ANTICHEAT:-0}" = 1 ]; then why="WOOTC_E2E_ANTICHEAT=1"
    elif [ -n "${FAULT_INJECT:-}" ] || [ "${RECOVERY_CHECK:-false}" = true ]; then why="--fault-inject or --recovery-check"
    elif [ "${FIRMWARE_DB:-}" = none ]; then why="WOOTC_E2E_FIRMWARE_DB=none: nothing is installed"
    elif [ -n "${WOOTC_E2E_SNAPSHOT_OUT:-}" ]; then why="WOOTC_E2E_SNAPSHOT_OUT"
    fi
    [ -n "$why" ] || return 0
    echo "[FAIL] WOOTC_E2E_SWITCH_KEEP=1 cannot combine with $why" >&2
    return 1
}

# swk_sh <script> [timeout] — run a shell script in the Linux guest as root.
swk_sh() {
    WOOTC_QGA_CALL_TIMEOUT="${2:-120}" qga_call exec /bin/sh -c "$1" 2>/dev/null | tr -d '\r'
}

# switch_keep_verdict <efibootmgr -v output> — prints what is wrong and returns
# 1, or prints the booted entry's number and returns 0.
switch_keep_verdict() {
    local text="$1" current order first entry number windows
    current=$(printf '%s\n' "$text" | sed -n 's/^BootCurrent: //p')
    order=$(printf '%s\n' "$text" | sed -n 's/^BootOrder: //p')
    first=${order%%,*}
    if [ -z "$current" ] || [ -z "$order" ]; then echo "efibootmgr gave no BootCurrent or BootOrder"; return 1; fi
    if [ "$first" != "$current" ]; then echo "BootOrder is $order: the booted entry Boot$current is not first"; return 1; fi
    entry=$(printf '%s\n' "$text" | grep -E "^Boot${current}\*? " | tr '[:upper:]' '[:lower:]')
    case "$entry" in
        *'\efi\microsoft\'*|*'\efi\boot\'*) echo "Boot$current is not a Linux loader"; return 1 ;;
        *shimx64.efi*|*shimaa64.efi*|*systemd-bootx64.efi*) ;;
        *) echo "Boot$current is not a Linux loader"; return 1 ;;
    esac
    windows=$(printf '%s\n' "$text" | grep -iF '\efi\microsoft\boot\bootmgfw.efi' | sed -n 's/^Boot\([0-9A-Fa-f]\{4\}\).*/\1/p')
    for number in $windows; do
        case ",$order," in *",$number,"*) echo "$current"; return 0 ;; esac
    done
    echo "Windows Boot Manager is not listed in BootOrder ($order)"
    return 1
}

# swk_observe <file> — efibootmgr -v, kept in <file>. Fails on a cut-off read.
swk_observe() {
    swk_sh 'efibootmgr -v && echo SWK_READ=complete' > "$1" || true
    grep -qx 'SWK_READ=complete' "$1"
}

# swk_unit_wait — 0 when wootc-keep-default ran and exited successfully, 1
# when the guest answered and it did not, 2 when the last read had no answer.
swk_unit_wait() {
    local deadline out=""
    deadline=$(deadline_in "${WOOTC_E2E_SWITCH_KEEP_UNIT_SECS:-900}")
    while :; do
        out=$(swk_sh 'systemctl show -p LoadState -p ActiveState -p Result -p ExecMainStatus -p ExecMainStartTimestampMonotonic wootc-keep-default.service' || true)
        if printf '%s\n' "$out" | grep -qx 'ActiveState=inactive' \
            && printf '%s\n' "$out" | grep -qx 'Result=success' \
            && printf '%s\n' "$out" | grep -qx 'ExecMainStatus=0' \
            && printf '%s\n' "$out" | grep -q '^ExecMainStartTimestampMonotonic=[1-9]'; then
            return 0
        fi
        if printf '%s\n' "$out" | grep -qxE 'LoadState=not-found|ActiveState=failed' || past_deadline "$deadline"; then
            printf '%s\n' "$out" | sed 's/^/    unit: /'
            printf '%s\n' "$out" | grep -q '^LoadState=' || return 2
            return 1
        fi
        sleep "${WOOTC_E2E_SWITCH_KEEP_POLL_SECS:-10}"
    done
}

# swk_restart <reset-command> — restart Linux and wait for a new Linux boot.
# Returns 2 when Windows started, 1 when no new boot was seen.
swk_restart() {
    local reset="$1" deadline forced boot now=""
    boot=$(swk_sh 'cat /proc/sys/kernel/random/boot_id' || true)
    [ -n "$boot" ] || return 1
    deadline=$(deadline_in "${WOOTC_E2E_SWITCH_KEEP_BOOT_SECS:-900}")
    forced=$(deadline_in 180)
    swk_sh 'systemctl reboot || systemctl reboot -ff' 5 || true
    while ! past_deadline "$deadline"; do
        now=$(swk_sh 'cat /proc/sys/kernel/random/boot_id' 10 || true)
        if [ -n "$now" ] && [ "$now" != "$boot" ]; then return 0; fi
        if qga_windows_probe; then return 2; fi
        # The same boot still answers: the restart request did nothing.
        if [ "$now" = "$boot" ] && [ -n "$forced" ] && past_deadline "$forced"; then
            "$reset" || true
            forced=""
        fi
        sleep "${WOOTC_E2E_SWITCH_KEEP_POLL_SECS:-10}"
    done
    return 1
}

# swk_restart_evidence — what the VM showed when the restart went wrong, before
# anything else touches it. Small copies for the run's own artifact; the
# workflow sanitizes them before it publishes them.
swk_restart_evidence() {
    vm_screendump switch-keep-restart-failed
    capture_vm_diagnostics || true
    tail -c 2097152 "$ARTIFACT_DIR/qemu.pty" > "$ARTIFACT_DIR/switch-keep-serial-tail.txt" 2>/dev/null || true
    cp "$ARTIFACT_DIR/qemu-status.txt" "$ARTIFACT_DIR/switch-keep-qemu-status.txt" 2>/dev/null || true
}

# swk_default_check <reset-command> — steps 1 to 3.
swk_default_check() {
    local reset="$1" why rc=0
    local first="$ARTIFACT_DIR/switch-keep-efibootmgr.txt"
    local armed="$ARTIFACT_DIR/switch-keep-before-restart.txt"
    local after="$ARTIFACT_DIR/switch-keep-after-restart.txt"
    swk_unit_wait || rc=$?
    case "$rc" in
        0) ;;
        2) infra_fail "Switch and keep: no answer about wootc-keep-default.service"; return 0 ;;
        *) product_fail "Switch and keep: wootc-keep-default.service did not finish successfully"; return 0 ;;
    esac
    swk_sh 'journalctl -b -u wootc-keep-default --no-pager | tail -20' | sed 's/^/    keep-default: /' || true
    if ! swk_observe "$first"; then
        infra_fail "Switch and keep: efibootmgr could not be read"
        return 0
    fi
    sed 's/^/    efi: /' "$first"
    if ! why=$(switch_keep_verdict "$(cat "$first")"); then
        product_fail "Switch and keep: $why"
        return 0
    fi
    product_pass switch-keep-default "Switch and keep: the booted Linux loader is first in BootOrder and Windows Boot Manager is still listed"

    # A pending BootNext would start Linux whatever the order says.
    swk_sh 'if efibootmgr -v | grep -q "^BootNext:"; then efibootmgr -N >/dev/null; fi' || true
    if ! swk_observe "$armed" || grep -q '^BootNext:' "$armed"; then
        infra_fail "Switch and keep: could not prove that no BootNext is pending before the restart"
        return 0
    fi
    swk_restart "$reset" || rc=$?
    [ "$rc" -eq 0 ] || swk_restart_evidence
    case "$rc" in
        0) ;;
        2) product_fail "Switch and keep: a restart with no BootNext started Windows"; return 0 ;;
        *) infra_fail "Switch and keep: no new Linux boot after the restart"; return 0 ;;
    esac
    vm_screendump switch-keep-restarted
    if ! swk_observe "$after"; then
        infra_fail "Switch and keep: efibootmgr could not be read after the restart"
    elif why=$(switch_keep_verdict "$(cat "$after")"); then
        product_pass switch-keep-restart "Switch and keep: a restart with no BootNext started Linux again (Boot$why)"
    else
        product_fail "Switch and keep: after the restart, $why"
        return 0
    fi
    SWK_DEFAULT_OK=true
}

# swk_go_back_installed — 0 when the program, its menu entry and its polkit
# action are in the guest, 1 when one is missing, 2 when there was no answer.
swk_go_back_installed() {
    local out
    out=$(swk_sh 'for f in /var/usrlocal/bin/wootc-go-back-windows /var/usrlocal/share/applications/wootc-go-back-windows.desktop /etc/polkit-1/actions/org.tunaos.wootc.policy; do [ -e "$f" ] || echo "missing=$f"; done; echo SWK_DONE') || true
    printf '%s\n' "$out" | grep -qx SWK_DONE || return 2
    printf '%s\n' "$out" | grep '^missing=' | sed 's/^/    go-back: /' || true
    ! printf '%s\n' "$out" | grep -q '^missing='
}

# swk_go_back_fixture <missing|broken> — runs --go against an efibootmgr stub
# whose list has no Windows entry, or an inactive one. Nothing may restart.
swk_go_back_fixture() {
    local script
    script=$(cat <<'EOF'
d=$(mktemp -d) || exit 1
trap 'rm -rf "$d"' EXIT
printf '%s\n' 'BootCurrent: 0004' 'BootOrder: 0004' 'Boot0004* wootc HD(1,GPT,aa)/File(\EFI\fedora\shimx64.efi)' > "$d/list"
[ "$kind" = broken ] && printf '%s\n' 'Boot0000 Windows Boot Manager HD(1,GPT,aa)/File(\EFI\Microsoft\Boot\bootmgfw.efi)' >> "$d/list"
printf '#!/bin/sh\ncat "%s/list"\n' "$d" > "$d/efi"
chmod 755 "$d/efi"
out=$(EFIBOOTMGR="$d/efi" WOOTC_SYSTEMCTL_BIN=/bin/false /var/usrlocal/bin/wootc-go-back-windows --go 2>/dev/null)
echo "rc=$?"
printf '%s' "$out" | python3 -c '
import importlib.machinery, importlib.util, json, sys
a = json.load(sys.stdin)
m = a["message"]
loader = importlib.machinery.SourceFileLoader("wootc_go_back", "/var/usrlocal/bin/wootc-go-back-windows")
mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("wootc_go_back", loader))
loader.exec_module(mod)
other = "entry-broken" if a["state"] == "entry-missing" else "entry-missing"
ok = m == mod.explain(a["state"], a["drive"]) and len(m.split("\n\n")) == 3 and m != mod.explain(other, a["drive"])
print("state=" + a["state"])
print("drive=" + a["drive"])
print("message=" + ("match" if ok else "differs"))
print("raw=" + ("yes" if any(w in m.lower() for w in ("traceback", "efibootmgr:", "errno", "exception", "command not found")) else "no"))
' || echo parse=failed
if bv=$(efibootmgr -v); then
    if printf '%s\n' "$bv" | grep -q '^BootNext:'; then echo bootnext=set; else echo bootnext=none; fi
else
    echo bootnext=unreadable
fi
echo SWK_DONE
EOF
)
    swk_sh "kind=$1
$script" 120
}

# swk_go_back_refusal — the refusals of --go, as a newcomer would meet them.
swk_go_back_refusal() {
    local kind state out
    for kind in missing broken; do
        state=entry-$kind
        out=$(swk_go_back_fixture "$kind")
        if ! printf '%s\n' "$out" | grep -qx SWK_DONE; then
            infra_fail "Go back to Windows: no answer to the $state check"
            return 1
        fi
        printf '%s\n' "$out" | sed "s/^/    go-back $kind: /"
        if printf '%s\n' "$out" | grep -qE '^rc=[1-9][0-9]*$' \
            && printf '%s\n' "$out" | grep -qx "state=$state" \
            && printf '%s\n' "$out" | grep -qx 'drive=found' \
            && printf '%s\n' "$out" | grep -qx 'message=match' \
            && printf '%s\n' "$out" | grep -qx 'raw=no' \
            && printf '%s\n' "$out" | grep -qx 'bootnext=none'; then
            continue
        fi
        if printf '%s\n' "$out" | grep -qx 'bootnext=unreadable'; then
            product_fail "Go back to Windows: the firmware could not be read to check that no restart was armed after the refusal ($kind entry)"
            return 1
        fi
        product_fail "Go back to Windows: with the Windows entry $kind it did not refuse in plain words ($state, drive found, no BootNext)"
        return 1
    done
    product_pass switch-keep-go-back-refusal "Go back to Windows: it refuses, in plain words and with no restart, when the Windows entry is missing or inactive, and says the Windows drive is still here"
}

# swk_go_back_evidence — the screen and the diagnostics of a go back that failed.
swk_go_back_evidence() {
    vm_screendump switch-keep-go-back-failed
    capture_vm_diagnostics || true
}

# Guest scripts: network off, confirmed, and on again. Without nmcli every
# interface other than lo is taken down, and brought up again from the list
# that the kernel gives, so nothing has to survive the reboot.
# shellcheck disable=SC2016 # runs in the guest
SWK_NET_OFF='if command -v nmcli >/dev/null 2>&1; then
    nmcli networking off >/dev/null 2>&1
    if [ "$(nmcli networking 2>/dev/null)" = disabled ]; then echo network=off; else echo network=failed; fi
    exit 0
fi
names() { ip -o link show "$@" 2>/dev/null | awk -F": " "{print \$2}" | sed "s/@.*//" | grep -vx lo; }
for dev in $(names); do ip link set "$dev" down >/dev/null 2>&1; done
if [ -z "$(names up)" ] && ip -o link show up >/dev/null 2>&1; then echo network=off; else echo network=failed; fi
exit 0'
# shellcheck disable=SC2016
SWK_NET_ON='if command -v nmcli >/dev/null 2>&1; then
    nmcli networking on >/dev/null 2>&1
else
    for dev in $(ip -o link show 2>/dev/null | awk -F": " "{print \$2}" | sed "s/@.*//" | grep -vx lo); do
        ip link set "$dev" up >/dev/null 2>&1
    done
fi
exit 0'

# swk_go_back_run — Go back with the network off, then the plain restart of
# Windows. Returns 0 when Linux is up again at the end, 1 otherwise.
swk_go_back_run() {
    local net after="$ARTIFACT_DIR/switch-keep-after-round-trip.txt" why deadline seen="" wait_secs
    wait_secs="${WOOTC_E2E_SWITCH_KEEP_BOOT_SECS:-900}"
    net=$(swk_sh "$SWK_NET_OFF" 60 || true)
    if ! printf '%s\n' "$net" | grep -qx 'network=off'; then
        swk_go_back_evidence
        if printf '%s\n' "$net" | grep -qx 'network=failed'; then
            product_fail "Go back to Windows: the offline condition could not be set, so the offline go back was not checked"
        else
            infra_fail "Go back to Windows: no answer when the network was switched off"
        fi
        swk_sh "$SWK_NET_ON" 60 || true
        return 1
    fi
    net="with the network confirmed off"
    # The restart can end the guest agent's session before it answers. The
    # program has finished its work when it returns: BootNext is set and the
    # restart is requested. The network goes on again at once, while Linux is
    # still up, because NetworkManager keeps "networking off" across reboots and
    # a Windows that does not return to Linux would leave the next Linux boot
    # of the run offline.
    swk_sh "/var/usrlocal/bin/wootc-go-back-windows --go >/dev/null 2>&1
$SWK_NET_ON" 60 || true
    if ! WOOTC_WINDOWS_WAIT_REPORT=warn qga_wait_windows "$wait_secs"; then
        swk_go_back_evidence
        if qga_linux_probe; then
            swk_sh "$SWK_NET_ON" 60 || true
            product_fail "Go back to Windows: $net, it did not start Windows"
        else
            infra_fail "Go back to Windows: no answer from the guest after the request"
        fi
        return 1
    fi
    product_pass switch-keep-go-back "Go back to Windows: $net, BootNext started Windows"
    vm_screendump switch-keep-go-back-windows

    # A plain restart, as a person does next: only BootOrder decides.
    qga_powershell 'cmd.exe /c "shutdown.exe /r /t 1 /f >NUL 2>&1"' >/dev/null 2>&1 || true
    deadline=$(deadline_in "$wait_secs")
    while ! past_deadline "$deadline"; do
        if qga_linux_probe; then seen=linux; break; fi
        sleep "${WOOTC_E2E_SWITCH_KEEP_POLL_SECS:-10}"
    done
    if [ "$seen" != linux ]; then
        swk_go_back_evidence
        if qga_windows_probe; then
            product_fail "Go back to Windows: a plain Windows restart did not start Linux again"
        else
            infra_fail "Go back to Windows: no answer from the guest after the Windows restart"
        fi
        return 1
    fi
    # The network was switched off for this check only.
    swk_sh "$SWK_NET_ON" 60 || true
    if ! swk_observe "$after"; then
        infra_fail "Go back to Windows: efibootmgr could not be read after the round trip"
        return 1
    fi
    sed 's/^/    efi: /' "$after"
    if grep -q '^BootNext:' "$after"; then
        product_fail "Go back to Windows: BootNext is still pending after the round trip"
    elif why=$(switch_keep_verdict "$(cat "$after")"); then
        product_pass switch-keep-round-trip "Go back to Windows: Windows started once, then a plain restart started Linux again (Boot$why first in BootOrder)"
    else
        product_fail "Go back to Windows: after the round trip, $why"
    fi
}

# swk_go_back_check — steps a to d of the header. Leaves Linux up when it can.
swk_go_back_check() {
    local rc=0
    swk_go_back_installed || rc=$?
    case "$rc" in
        0) ;;
        2) infra_fail "Go back to Windows: no answer about what is installed"; return 0 ;;
        *) product_fail "Go back to Windows: the program, its menu entry or its polkit action is not installed"; return 0 ;;
    esac
    swk_go_back_refusal || return 0
    swk_go_back_run || true
}

# switch_keep_check <reset-command> — starts in the installed Linux. Whatever
# the checks found, leaves Windows first in BootOrder and in BootNext for the
# rest of the run. Returns 1 only when that could not be done.
switch_keep_check() {
    step "Switch and keep: Linux must be the default start, with Windows kept..."
    SWK_DEFAULT_OK=false
    swk_default_check "$1"
    # A restart that fell into Windows is already where the run goes next.
    if qga_windows_probe; then return 0; fi
    if [ "$SWK_DEFAULT_OK" = true ]; then
        swk_go_back_check
        if qga_windows_probe; then return 0; fi
    fi
    local answer
    # A refusal is an answer of its own: silence, or a list that could not be
    # read, says nothing about the product.
    # shellcheck disable=SC2016  # expanded in the guest
    answer=$(swk_sh 'list=$(efibootmgr -v) || exit 1
n=$(printf "%s\n" "$list" | grep -iF '\''\efi\microsoft\boot\bootmgfw.efi'\'' | head -1 | cut -c5-8)
order=$(printf "%s\n" "$list" | sed -n "s/^BootOrder: //p")
[ -n "$order" ] || exit 1
if [ -z "$n" ]; then echo windows=none; exit 0; fi
rest=$(printf "%s\n" "$order" | tr , "\n" | grep -vixF "$n" | paste -sd, -)
wanted=$n${rest:+,$rest}
if ! efibootmgr -o "$wanted" >/dev/null; then echo windows=none; exit 0; fi
list=$(efibootmgr -v) || exit 1
if [ "$(printf "%s\n" "$list" | sed -n "s/^BootOrder: //p")" = "$wanted" ] && efibootmgr -n "$n" >/dev/null; then echo windows=ok; else echo windows=none; fi' || true)
    case "$answer" in
        windows=ok) return 0 ;;
        windows=none) product_fail "Switch and keep: the firmware could not be set to start Windows" ;;
        *) infra_fail "Switch and keep: no answer to the request to start Windows again" ;;
    esac
    return 1
}
