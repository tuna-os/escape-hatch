# shellcheck shell=bash
# The disk passphrase cell (run-e2e.sh --luks-passphrase, #604): an install with
# passphrase encryption, where Phase 2 must ask for that passphrase and start
# from a root on LUKS.
#
#   1. gui-drive-directive.py adds the encryption and the passphrase to the
#      native shell's install directive (WOOTC_E2E_LUKS_PASSPHRASE_INSTALL=1).
#      With WOOTC_E2E_BACKEND=bootc (docs/adr/0001) the script path can do it:
#      setup-wootc.ps1 passes the same test passphrase on the deployer's
#      command line;
#   2. the Phase-2 wait finds systemd's prompt on the serial console and types
#      the passphrase on the VM's keyboard, as a person does;
#   3. the installed system says whether its root is on a LUKS mapping.
#
# systemd prints "Welcome to" in the initramfs, before the unlock. So in this
# cell only text after the typing can show a booted root (luks_root_output).
#
# Needs phase2-agent.sh, snapshot_serial, vm_screendump, demo_sendkeys,
# deadline_in, past_deadline, qga_call, info/warn/infra_fail/product_fail/
# product_pass, PTY, PHASE2_BYTE0, TIMEOUT and SCRIPT_DIR of run-e2e.sh.

LUKS_PROMPT='Please enter passphrase for disk'
LUKS_PROMPT_SEEN=false
# The state of the current Phase-2 boot: how often it was answered, and the
# serial size just before the last answer (empty: not answered).
LUKS_BOOTS=0
LUKS_ANSWERS=0
LUKS_TYPED_BYTE=""
# The next prompt is looked for after this byte (empty: from PHASE2_BYTE0).
LUKS_SCAN_BYTE=""

# Refuses, before any VM work, whatever would change what this cell proves or
# boot Phase 2 on a path that does not answer the prompt.
luks_options_valid() {
    local why=""
    if [ "$GUI_INSTALL" != true ] && [ "${WOOTC_E2E_BACKEND:-}" != bootc ]; then why="needs --gui-install: the wizard's path is what it proves (the script path only with WOOTC_E2E_BACKEND=bootc)"
    elif [ "$GUI_INSTALL" = true ] && [ "$GUI_FRONTEND" != native ]; then why="needs the native frontend, not '$GUI_FRONTEND'"
    elif [ "${RUN_PHASE3:-false}" = true ]; then why="cannot combine with --phase3"
    elif [ "$REPLACE_WINDOWS" = true ]; then why="cannot combine with --replace-windows"
    elif [ "$REMOVE_WINDOWS" = true ]; then why="cannot combine with --remove-windows"
    elif [ "$MOK_MISS_FIRST" = true ]; then why="cannot combine with --mok-miss-first"
    elif [ "$STANDARD_USER" = true ]; then why="cannot combine with --standard-user"
    elif [ "$OFFLINE" = true ]; then why="cannot combine with --offline"
    elif [ "$ENGINE_INSTALL" = true ]; then why="cannot combine with --engine-install: no shell runs"
    elif [ "$MSIX_UPDATE" = true ]; then why="cannot combine with --msix-update"
    elif [ "$MSIX_USB_WRITE" = true ]; then why="cannot combine with --msix-usb-write"
    elif [ "$MSIX_PACKAGE" = true ] || [ "${WOOTC_E2E_NATIVE_INSTALLER:-}" = msix ]; then why="cannot combine with --msix-package"
    elif [ -n "$FAULT_INJECT" ] || [ "$RECOVERY_CHECK" = true ]; then why="cannot combine with --fault-inject or --recovery-check"
    elif [ "${WOOTC_E2E_BITLOCKER:-off}" = on ]; then why="cannot combine with WOOTC_E2E_BITLOCKER=on: its second Phase-2 boot does not answer the prompt"
    elif [ "$FIRMWARE_DB" = none ]; then why="cannot combine with WOOTC_E2E_FIRMWARE_DB=none: nothing is installed"
    elif [ -n "${WOOTC_E2E_SNAPSHOT_OUT:-}" ]; then why="cannot prepare a base image"
    fi
    [ -n "$why" ] || return 0
    echo "[FAIL] --luks-passphrase $why" >&2
    return 1
}

# The serial after byte $1 as one line, without what the console mixes into a
# prompt: escape codes, kernel lines and systemd's status lines.
luks_serial_line() {
    tail -c +"$(($1 + 1))" "$PTY" 2>/dev/null \
        | LC_ALL=C tr '\r' '\n' \
        | LC_ALL=C sed -E $'s/\x1b\\[[0-9;?]*[A-Za-z]//g; s/\x1b\\][^\x07\x1b]*(\x07|\x1b\\\\)//g; s/\x1b\\(B//g' \
        | LC_ALL=C sed -E 's/\[ *[0-9]+\.[0-9]+\] .*$//; s/\[(  OK  |FAILED|DEPEND| INFO | SKIP |[ *]{6})\] .*$//' \
        | LC_ALL=C tr -cd '\40-\176' || true
}

luks_prompt_after() {
    local line
    line=$(luks_serial_line "$1")
    [[ "$line" == *"$LUKS_PROMPT"* ]]
}

# The passphrase as QEMU sendkey names, one for each line. The subshell keeps
# standard-user.sh's own settings out of this run.
luks_keys() {
    local passphrase
    passphrase=$(python3 "$SCRIPT_DIR/gui-drive-directive.py" --luks-passphrase) || return 1
    (
        # shellcheck source=tests/e2e/lib/standard-user.sh
        source "$SCRIPT_DIR/lib/standard-user.sh"
        standard_user_keys "$passphrase"
    )
}

# luks_unlock_poll: answers a prompt that the last serial snapshot shows. Call
# it from every loop that waits while Phase 2 may boot. Each boot is answered
# once, and once more when the prompt is printed again.
luks_unlock_poll() {
    local boots keys
    boots=$(phase2_kernel_boots)
    if [ "${boots:-0}" -gt "$LUKS_BOOTS" ]; then
        LUKS_BOOTS=$boots
        LUKS_ANSWERS=0
        LUKS_TYPED_BYTE=""
    fi
    [ "$LUKS_ANSWERS" -lt 2 ] || return 0
    luks_prompt_after "${LUKS_SCAN_BYTE:-$PHASE2_BYTE0}" || return 0
    if [ "$LUKS_PROMPT_SEEN" = false ]; then
        LUKS_PROMPT_SEEN=true
        product_pass luks-unlock-prompt "Phase 2 asks for the disk passphrase (systemd's prompt on the serial console)"
        vm_screendump luks-unlock-prompt || true
    else
        info "The disk passphrase prompt is on screen again"
        vm_screendump luks-unlock-prompt-again || true
    fi
    LUKS_ANSWERS=$((LUKS_ANSWERS + 1))
    keys=$(luks_keys) || { infra_fail "The disk passphrase cannot be typed with sendkey"; return 0; }
    # The keyboard's console can get its prompt a moment after the serial one.
    sleep 2
    snapshot_serial || true
    LUKS_TYPED_BYTE=$(stat -c%s "$PTY" 2>/dev/null || echo 0)
    info "Typing the disk passphrase on the VM keyboard (answer $LUKS_ANSWERS of at most 2 for this boot)"
    # shellcheck disable=SC2086 # one sendkey name per word
    if ! demo_sendkeys $keys ret; then
        warn "sendkey failed; the prompt is still unanswered"
        LUKS_TYPED_BYTE=""
        return 0
    fi
    # The console can draw the prompt again for each key. Those copies are not
    # a refusal; a refusal comes after the key derivation, which takes longer.
    sleep 1
    snapshot_serial || true
    LUKS_SCAN_BYTE=$(stat -c%s "$PTY" 2>/dev/null || echo 0)
    # shellcheck disable=SC2034 # read by run-e2e.sh's wait loop
    BOOT_DEADLINE=$(deadline_in "$TIMEOUT")
}

# The serial that can show a booted root: only what follows the typing, and
# nothing when Linux has restarted since then.
luks_root_output() {
    local boots
    [ -n "$LUKS_TYPED_BYTE" ] || return 0
    boots=$(phase2_kernel_boots)
    [ "${boots:-0}" -le "$LUKS_BOOTS" ] || return 0
    tail -c +"$((LUKS_TYPED_BYTE + 1))" "$PTY" 2>/dev/null | tr -d '\000' || true
}

# True when Phase 2 reached its real root and no prompt was ever seen. A
# "Welcome to" does not count: the initramfs prints it too.
luks_root_without_prompt() {
    local out
    [ "$LUKS_PROMPT_SEEN" = false ] || return 1
    out=$(phase2_serial)
    [[ "$out" =~ Reached\ target\ (multi-user|graphical)|login: ]]
}

# Why the wait ended with no booted root.
luks_boot_failed_report() {
    if [ "$LUKS_PROMPT_SEEN" = false ]; then
        product_fail "Phase 2 showed no disk passphrase prompt before the deadline"
    elif [ -z "$LUKS_TYPED_BYTE" ]; then
        infra_fail "Phase 2 waits for the disk passphrase, and the harness did not type it"
    else
        product_fail "Phase 2 asked for the disk passphrase, but its root did not start after the passphrase was typed"
    fi
}

# What the serial says about a Phase 2 that did not reach its root, as one short
# block at the end of the output. It is no verdict: the report above and the
# required assertions decide. The passphrase never goes into it.
luks_phase2_diagnostics() {
    local serial cmdline passphrase luks_arg=no
    snapshot_serial || true
    serial=$(phase2_serial)
    passphrase=$(python3 "$SCRIPT_DIR/gui-drive-directive.py" --luks-passphrase 2>/dev/null) || passphrase=""
    [ -z "$passphrase" ] || serial=${serial//"$passphrase"/[passphrase]}
    cmdline=$(grep 'Command line: BOOT_IMAGE=/EFI/wootc/phase2-vmlinuz' <<<"$serial" | tail -n 1 || true)
    if [ -z "$cmdline" ]; then luks_arg="unknown (no Phase 2 kernel command line on the serial)"
    elif [[ "$cmdline" == *" rd.luks."* ]]; then luks_arg=yes
    fi
    {
        echo "prompt seen: $([ "$LUKS_PROMPT_SEEN" = true ] && echo yes || echo no)"
        echo "answer typed: $([ -n "$LUKS_TYPED_BYTE" ] && echo yes || echo no)"
        echo "rd.luks on the kernel command line: $luks_arg"
        echo "last lines of the attach hook:"
        grep 'wootc:' <<<"$serial" | phase2_unique_lines | tail -n 8 | cut -c1-220 || true
        echo "last lines about the unlock:"
        grep -iE 'cryptsetup|dm[-_]crypt|Timed out waiting for device|Dependency failed' <<<"$serial" \
            | phase2_unique_lines | tail -n 12 | cut -c1-220 || true
        echo "end"
    } | sed 's/^/luks-diagnostics: /'
}

# Runs in the installed system: the device of the root filesystem and every
# device under it. On ostree and composefs / is an overlay, so /sysroot first.
# shellcheck disable=SC2016 # expanded in the guest
LUKS_ROOT_PROBE='
sys=${WOOTC_SYS_BLOCK:-/sys/class/block}
src=
for m in /sysroot /; do
    src=$(findmnt -n -o SOURCE "$m" 2>/dev/null | tail -n 1)
    src=${src%%\[*}
    case "$src" in /dev/*) break ;; *) src= ;; esac
done
echo "source=$src"
[ -z "$src" ] || lsblk -s -n -r -o KNAME,TYPE "$src" 2>/dev/null | while read -r node type; do
    line="node=$node type=$type"
    [ ! -r "$sys/$node/dm/uuid" ] || line="$line uuid=$(cat "$sys/$node/dm/uuid")"
    [ ! -r "$sys/$node/loop/backing_file" ] || line="$line file=$(cat "$sys/$node/loop/backing_file")"
    echo "$line"
done
echo luks-root-done'

# luks_root_verdict <probe output>: the root is on a LUKS mapping (not another
# crypt type, such as BitLocker's) that lies on a loop device, root.disk.
luks_root_verdict() {
    grep -q '^source=/dev/' <<<"$1" \
        && grep -qE '^node=[^ ]+ type=crypt uuid=CRYPT-LUKS' <<<"$1" \
        && grep -qE '^node=loop[0-9]+ type=loop' <<<"$1"
}

# Asks the installed system. Never ends the run: a missing luks-root assertion
# keeps it red.
luks_root_check() {
    local out="" deadline
    step "Checking that the installed root filesystem is on LUKS..."
    deadline=$(deadline_in 180)
    while ! past_deadline "$deadline"; do
        out=$(WOOTC_QGA_CALL_TIMEOUT=20 qga_call exec /bin/sh -c "$LUKS_ROOT_PROBE" 2>/dev/null | tr -d '\r') || true
        if grep -qx 'luks-root-done' <<<"$out"; then break; fi
        sleep 10
    done
    printf '%s\n' "$out" > "$ARTIFACT_DIR/luks-root.txt" || true
    if ! grep -qx 'luks-root-done' <<<"$out"; then
        infra_fail "The Linux guest agent did not answer, so the devices under the root filesystem were not read"
    elif luks_root_verdict "$out"; then
        product_pass luks-root "The root filesystem is on a LUKS mapping inside root.disk"
    else
        product_fail "The root filesystem is not on a LUKS mapping inside root.disk: $(tr '\n' ';' <<<"$out")"
    fi
}
