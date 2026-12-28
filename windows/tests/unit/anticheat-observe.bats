#!/usr/bin/env bats
# `ujust check-anticheat` on the installed Bazzite (#112). The recipe exits 0
# when requirements fail, so the verdict must come from its result lines.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    T="$BATS_TEST_TMPDIR"
    ARTIFACT_DIR="$T/artifacts"
    RECORD="$ARTIFACT_DIR/anticheat.txt"
    mkdir -p "$T/bin" "$ARTIFACT_DIR"
    cat > "$T/bin/ujust" <<'SH'
#!/bin/sh
if [ "$*" = "check-anticheat --set-kargs" ]; then
    echo asked >> "$GUEST/set-kargs-calls"
    read -r answer
    echo "Set them? [y/N] $answer"
    [ "$answer" = y ] && [ ! -e "$GUEST/refuse-kargs" ] || exit "${SET_KARGS_EXIT:-0}"
    echo "$(/bin/cat "$GUEST/kargs") lockdown=integrity" > "$GUEST/kargs"
    exit 0
fi
[ "$*" = check-anticheat ] || exit 64
cat "$UJUST_OUTPUT"
exit "${UJUST_EXIT:-0}"
SH
    # The guest's firmware and kernel state, instead of the test machine's. A
    # missing fixture file is a file that the guest does not have.
    export GUEST="$T/guest"
    mkdir -p "$GUEST"
    cat > "$T/bin/cat" <<'SH'
#!/bin/sh
case "$1" in
    /sys/kernel/security/lockdown) exec /bin/cat "$GUEST/lockdown" ;;
    /proc/cmdline) exec /bin/cat "$GUEST/cmdline" ;;
    /proc/sys/kernel/random/boot_id) exec /bin/cat "$GUEST/boot_id" ;;
esac
exec /bin/cat "$@"
SH
    cat > "$T/bin/ls" <<'SH'
#!/bin/sh
[ "$*" = /sys/class/iommu ] || exit 64
exec /bin/ls "$GUEST/iommu"
SH
    cat > "$T/bin/od" <<'SH'
#!/bin/bash
case "${!#}" in
    /sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c) f=efivar ;;
    /sys/firmware/efi/efivars/Boot*-8be4df61-93ca-11d2-aa0d-00e098032b8c) f=${!#}; f=${f##*/}; f=${f%%-*} ;;
    *) exit 64 ;;
esac
exec /usr/bin/od "${@:1:$#-1}" "$GUEST/$f"
SH
    cat > "$T/bin/mokutil" <<'SH'
#!/bin/sh
[ "$*" = --sb-state ] || exit 64
[ ! -e "$GUEST/sb-state-stderr" ] || /bin/cat "$GUEST/sb-state-stderr" >&2
[ ! -e "$GUEST/sb-state" ] || /bin/cat "$GUEST/sb-state"
exit "${MOKUTIL_EXIT:-0}"
SH
    cat > "$T/bin/dmesg" <<'SH'
#!/bin/sh
/bin/cat "$GUEST/dmesg"
SH
    chmod +x "$T/bin/"*
    export UJUST_OUTPUT="$T/output"
    # shellcheck source=tests/e2e/lib/anticheat.sh
    source "$REPO_ROOT/tests/e2e/lib/anticheat.sh"
    qga_call() {
        [ "$1" = exec ] && [ "$2" = /bin/sh ] && [ "$3" = -c ] || return 99
        [ "${QGA_FAIL:-0}" = 1 ] && return 42
        # An agent that is lost while the recipe runs gives none of its output.
        [[ "$4" != *"ujust check-anticheat"* || "${QGA_RECIPE_FAIL:-0}" = 0 ]] || return "$QGA_RECIPE_FAIL"
        env PATH="$T/bin:$PATH" "${@:2}"
    }
    step() { :; }
    info() { printf 'INFO: %s\n' "$*"; }
    warn() { printf 'WARN: %s\n' "$*"; }
}

result() { printf '\033[32m\033[1m[%s]\033(B\033[0m %s\n' "$1" "$2"; }

@test "a failed requirement is named although the recipe exits 0" {
    {
        result PASS 'TPM 2.0'
        result FAIL 'Kexec disabled'
        printf '       %s\n' 'Kexec is enabled.' 'A second detail.'
        result FAIL 'Only well-known Machine Owner Keys'
        printf '\n%s\n' '2 of 3 checks failed. Fix the items above.'
    } > "$UJUST_OUTPUT"
    anticheat_observe ghcr.io/ublue-os/bazzite:stable
    cat "$RECORD"
    grep -qx 'image_ref=ghcr.io/ublue-os/bazzite:stable' "$RECORD"
    grep -qx 'ujust_exit=0' "$RECORD"
    grep -qx '\[PASS\] TPM 2.0' "$RECORD"
    grep -qx '       A second detail.' "$RECORD"
    grep -qx 'anticheat_failed=Kexec disabled: Kexec is enabled.' "$RECORD"
    grep -qx 'anticheat_failed=Only well-known Machine Owner Keys' "$RECORD"
    [ "$(tail -n 1 "$RECORD")" = anticheat_verdict=requirements_failed ]
}

@test "all_passed needs the recipe's own summary" {
    { result PASS 'TPM 2.0'; echo 'All 1 checks passed. This system meets them.'; } > "$UJUST_OUTPUT"
    anticheat_observe image
    [ "$(tail -n 1 "$RECORD")" = anticheat_verdict=all_passed ]

    result PASS 'TPM 2.0' > "$UJUST_OUTPUT"
    anticheat_observe image
    [ "$(tail -n 1 "$RECORD")" = anticheat_verdict=not_observed ]
}

@test "a recipe that stopped early is not observed, and its output is kept" {
    result FAIL 'TPM 2.0' > "$UJUST_OUTPUT"
    UJUST_EXIT=127 anticheat_observe image
    grep -qx 'ujust_exit=127' "$RECORD"
    grep -qx '\[FAIL\] TPM 2.0' "$RECORD"
    [ "$(tail -n 1 "$RECORD")" = anticheat_verdict=not_observed ]
}

@test "a lost guest agent is not observed and does not stop the run" {
    : > "$UJUST_OUTPUT"
    QGA_FAIL=1 anticheat_observe image
    grep -qx 'qga_exit=42' "$RECORD"
    [ "$(tail -n 1 "$RECORD")" = anticheat_verdict=not_observed ]
}

@test "a recipe call that is lost keeps the guest state, without a verdict" {
    : > "$UJUST_OUTPUT"
    guest_state '[none] integrity confidentiality' 'SecureBoot enabled' 001 'root=UUID=x quiet'
    QGA_RECIPE_FAIL=124 anticheat_observe image
    cat "$RECORD"
    grep -qx 'cmdline=root=UUID=x quiet' "$RECORD"
    grep -qxF 'lockdown=[none] integrity confidentiality' "$RECORD"
    grep -qx 'qga_exit=124' "$RECORD"
    [ "$(tail -n 1 "$RECORD")" = anticheat_verdict=not_observed ]
}

@test "the first record has the state, the marker, the recipe and the verdict, in this order" {
    { result FAIL 'Kexec disabled'; echo '1 of 1 checks failed.'; } > "$UJUST_OUTPUT"
    guest_state '[none] integrity confidentiality' 'SecureBoot enabled' 001 quiet
    anticheat_observe image yes
    cat "$RECORD"
    # Without the lines of the test machine's own os-release.
    diff <(sed -E '/^os_release_/d; /^$/d; s/^([a-z_]+)=.*/\1=/' "$RECORD") - <<'EOF'
date=
image_ref=
escape_hatch_commit=
escape_hatch_ref=
firstboot_settled=
kernel=
cmdline=
iommu=
lockdown=
sb_state=
efi_secureboot=
dmesg: unreadable
--- ujust check-anticheat ---
[FAIL] Kexec disabled
1 of 1 checks failed.
ujust_exit=
anticheat_failed=
anticheat_verdict=
EOF
}

@test "a check on a boot that did not settle says so and keeps its verdict" {
    { result PASS 'TPM 2.0'; echo 'All 1 checks passed.'; } > "$UJUST_OUTPUT"
    anticheat_observe image no
    grep -qx 'firstboot_settled=no' "$RECORD"
    [ "$(tail -n 1 "$RECORD")" = anticheat_verdict=all_passed ]
}

@test "a check that never ran records why, with the verdict last" {
    GITHUB_SHA=abc GITHUB_REF_NAME=main anticheat_not_observed image phase2-agent-silent
    grep -q '^date=.' "$RECORD"
    grep -qx 'image_ref=image' "$RECORD"
    grep -qx 'escape_hatch_commit=abc' "$RECORD"
    grep -qx 'escape_hatch_ref=main' "$RECORD"
    grep -qx 'reason=phase2-agent-silent' "$RECORD"
    [ "$(tail -n 1 "$RECORD")" = anticheat_verdict=not_observed ]
}

# guest_state <lockdown> <sb-state> <efivar data byte, octal> <cmdline>
guest_state() {
    echo "$1" > "$GUEST/lockdown"
    printf '%s\n' "$2" > "$GUEST/sb-state"
    # efivarfs: 4 attribute bytes, then the value.
    printf "\\006\\000\\000\\000\\$3" > "$GUEST/efivar"
    echo "$4" > "$GUEST/cmdline"
}

@test "the record tells Secure Boot off from lockdown none with Secure Boot on" {
    { result FAIL 'Kernel lockdown integrity mode'; echo '1 of 1 checks failed.'; } > "$UJUST_OUTPUT"
    printf '%s\n' '[    0.000000] secureboot: Secure boot enabled' '[    0.100000] usb 1-1: new device' \
        '[    0.200000] Kernel is locked down from command line; see man kernel_lockdown.7' > "$GUEST/dmesg"
    guest_state '[none] integrity confidentiality' 'SecureBoot enabled' 001 'root=UUID=x quiet'
    anticheat_observe image
    cat "$RECORD"
    grep -qxF 'lockdown=[none] integrity confidentiality' "$RECORD"
    grep -qx 'sb_state=SecureBoot enabled' "$RECORD"
    grep -qx 'efi_secureboot=1' "$RECORD"
    grep -qx 'cmdline=root=UUID=x quiet' "$RECORD"
    grep -qxF 'dmesg: [    0.000000] secureboot: Secure boot enabled' "$RECORD"
    grep -qF 'dmesg: [    0.200000] Kernel is locked down' "$RECORD"
    ! grep -q 'usb 1-1' "$RECORD" || false
    [ "$(tail -n 1 "$RECORD")" = anticheat_verdict=requirements_failed ]

    guest_state 'none [integrity] confidentiality' 'SecureBoot disabled' 000 'quiet lockdown=integrity'
    anticheat_observe image
    grep -qxF 'lockdown=none [integrity] confidentiality' "$RECORD"
    grep -qx 'sb_state=SecureBoot disabled' "$RECORD"
    grep -qx 'efi_secureboot=0' "$RECORD"
    grep -qx 'cmdline=quiet lockdown=integrity' "$RECORD"
}

@test "shim validation that is off stays on the Secure Boot line" {
    : > "$UJUST_OUTPUT"
    guest_state '[none] integrity confidentiality' $'SecureBoot enabled\nSecureBoot validation is disabled in shim' 001 quiet
    anticheat_observe image
    grep -qx 'sb_state=SecureBoot enabled SecureBoot validation is disabled in shim' "$RECORD"
}

@test "a mokutil that gives no Secure Boot state is unreadable, not a state" {
    : > "$UJUST_OUTPUT"
    # Not installed: the shell's own message, and nothing on stdout.
    echo 'sh: mokutil: not found' > "$GUEST/sb-state-stderr"
    MOKUTIL_EXIT=127 anticheat_observe image
    grep -qx 'sb_state=unreadable' "$RECORD"

    # A failure wins over what was printed before it.
    echo 'SecureBoot disabled' > "$GUEST/sb-state"
    MOKUTIL_EXIT=255 anticheat_observe image
    grep -qx 'sb_state=unreadable' "$RECORD"

    # Exit 0 without an answer.
    echo 'Cannot determine secure boot state.' > "$GUEST/sb-state"
    anticheat_observe image
    grep -qx 'sb_state=unreadable' "$RECORD"

    # A warning on stderr is not part of the state.
    echo 'SecureBoot enabled' > "$GUEST/sb-state"
    anticheat_observe image
    grep -qx 'sb_state=SecureBoot enabled' "$RECORD"
}

@test "state the guest cannot read is said so and does not change the verdict" {
    { result PASS 'TPM 2.0'; echo 'All 1 checks passed.'; } > "$UJUST_OUTPUT"
    anticheat_observe image
    grep -qx 'cmdline=unreadable' "$RECORD"
    grep -qx 'iommu=unreadable' "$RECORD"
    grep -qx 'lockdown=unreadable' "$RECORD"
    grep -qx 'sb_state=unreadable' "$RECORD"
    grep -qx 'efi_secureboot=unreadable' "$RECORD"
    grep -qx 'dmesg: unreadable' "$RECORD"
    [ "$(tail -n 1 "$RECORD")" = anticheat_verdict=all_passed ]

    echo '[    0.100000] usb 1-1: new device' > "$GUEST/dmesg"
    anticheat_observe image
    grep -qx 'dmesg: no lockdown or Secure Boot line' "$RECORD"
}

@test "the record tells a guest with an IOMMU from one without" {
    { result FAIL 'IOMMU enabled, passthrough disabled'; echo '1 of 1 checks failed.'; } > "$UJUST_OUTPUT"
    mkdir "$GUEST/iommu"
    anticheat_observe image
    grep -qx 'iommu=none' "$RECORD"

    touch "$GUEST/iommu/0000:00:09.0" "$GUEST/iommu/dmar0"
    anticheat_observe image
    grep -qx 'iommu=0000:00:09.0 dmar0' "$RECORD"
    [ "$(tail -n 1 "$RECORD")" = anticheat_verdict=requirements_failed ]
}

# ── The user step: --set-kargs, then a restart (#735) ───────────────────────
# kargs_guest makes a guest whose first check is recorded with Secure Boot on.
# `systemctl reboot` runs $GUEST/on-restart: what the machine does next.
OLD_BOOT=11111111-1111-4111-8111-111111111111
NEW_BOOT=22222222-2222-4222-8222-222222222222

kargs_guest() {
    KARGS_RECORD="$ARTIFACT_DIR/anticheat-set-kargs.txt"
    export NEW_BOOT
    cat > "$T/bin/rpm-ostree" <<'SH'
#!/bin/sh
[ "$*" = kargs ] || exit 64
/bin/cat "$GUEST/kargs" && [ ! -e "$GUEST/kargs-fails" ]
SH
    cat > "$T/bin/efibootmgr" <<'SH'
#!/bin/sh
case "$*" in
    "-q -n 000A") [ -e "$GUEST/bootnext-readonly" ] || printf '\007\000\000\000\012\000' > "$GUEST/BootNext" ;;
    "-q -N") rm "$GUEST/BootNext" ;;
    *) exit 64 ;;
esac
SH
    cat > "$T/bin/systemctl" <<'SH'
#!/bin/sh
case "$*" in
    reboot)
        [ -e "$GUEST/BootNext" ] && echo armed >> "$GUEST/reboots" || echo unarmed >> "$GUEST/reboots"
        . "$GUEST/on-restart" ;;
    "is-system-running --wait") echo running ;;
    *) exit 64 ;;
esac
SH
    cat > "$T/bin/journalctl" <<'SH'
#!/bin/sh
case "$*" in *"-b -1"*) echo "wootc-esp-sync: menu written" ;; esac
SH
    chmod +x "$T/bin/"*
    printf '\006\000\000\000\012\000' > "$GUEST/BootCurrent"
    echo "$OLD_BOOT" > "$GUEST/boot_id"
    echo 'quiet rhgb' > "$GUEST/kargs"
    echo linux > "$GUEST/os"
    # The healthy restart: the menu has the arguments and the kernel obeys.
    cat > "$GUEST/on-restart" <<'SH'
echo "$NEW_BOOT" > "$GUEST/boot_id"
rm -f "$GUEST/BootNext"
cp "$GUEST/kargs" "$GUEST/cmdline"
echo 'none [integrity] confidentiality' > "$GUEST/lockdown"
SH
    CLOCK=1000
    date() { if [ "$*" = +%s ]; then echo "$CLOCK"; else command date "$@"; fi; }
    sleep() { CLOCK=$((CLOCK + $1)); }
    deadline_in() { echo $((CLOCK + $1)); }
    past_deadline() { [ "$CLOCK" -ge "$1" ]; }
    snapshot_serial() { :; }
    phase2_latest_boot_emergency() { [ -e "$GUEST/emergency" ]; }
    qga_reconnect_cycle() { echo cycle >> "$GUEST/reconnects"; return 1; }
    qga_windows_probe() { [ "$(cat "$GUEST/os")" = windows ]; }
    vm_reset() { echo reset >> "$GUEST/resets"; }
    qga_call() {
        [ "$1" = exec ] && [ "$2" = /bin/sh ] && [ "$3" = -c ] || return 99
        [ "$(cat "$GUEST/os")" = linux ] || return 42
        # An agent that is lost only while the arguments are read again.
        [[ "$4" != *rpm_ostree_kargs_after* || ! -e "$GUEST/kargs-call-lost" ]] || return 42
        # The state after the restart: that many calls are lost.
        if [[ "$4" = *security/lockdown* ]] && [ -s "$GUEST/state-calls-lost" ]; then
            echo lost >> "$GUEST/state-calls"
            sed -i 1d "$GUEST/state-calls-lost"
            [ ! -e "$GUEST/windows-next" ] || echo windows > "$GUEST/os"
            return 42
        fi
        [[ "$4" != *"ujust check-anticheat <"* || ! -e "$GUEST/recipe-call-lost" ]] || return 124
        env PATH="$T/bin:$PATH" "${@:2}"
    }
    { result FAIL 'Kernel lockdown integrity mode'; echo '1 of 1 checks failed.'; } > "$UJUST_OUTPUT"
    guest_state '[none] integrity confidentiality' 'SecureBoot enabled' 001 'quiet rhgb'
    anticheat_observe image
    cp "$RECORD" "$T/first-record"
}

# kargs_verdict <verdict> [<reason>]: runs the step under the options of
# run-e2e.sh. The first record must stay as it was.
kargs_verdict() {
    set -Eeuo pipefail
    anticheat_set_kargs_observe image "${SETTLED:-true}" vm_reset
    cat "$KARGS_RECORD"
    [ "$(tail -n 1 "$KARGS_RECORD")" = "set_kargs_verdict=$1" ]
    if [ -n "${2:-}" ]; then
        grep -qx "reason=$2" "$KARGS_RECORD"
    else
        ! grep -q '^reason=' "$KARGS_RECORD" || false
    fi
    cmp "$RECORD" "$T/first-record"
}

@test "set-kargs: the restart into Linux turns lockdown on" {
    kargs_guest
    kargs_verdict lockdown_on
    [ "$(cat "$GUEST/reboots")" = armed ]
    [ ! -e "$GUEST/resets" ]
    grep -qxF 'Set them? [y/N] y' "$KARGS_RECORD"
    grep -qx 'set_kargs_exit=0' "$KARGS_RECORD"
    grep -qx 'rpm_ostree_kargs=quiet rhgb lockdown=integrity' "$KARGS_RECORD"
    grep -qx "boot_id_before=$OLD_BOOT" "$KARGS_RECORD"
    grep -qx "boot_id_after=$NEW_BOOT" "$KARGS_RECORD"
    grep -qx 'boot_next=000A' "$KARGS_RECORD"
    grep -qx 'cmdline=quiet rhgb lockdown=integrity' "$KARGS_RECORD"
    grep -qxF 'lockdown=none [integrity] confidentiality' "$KARGS_RECORD"
    grep -qx 'sb_state=SecureBoot enabled' "$KARGS_RECORD"
    grep -qx 'efi_secureboot=1' "$KARGS_RECORD"
    grep -qx 'wootc-esp-sync: menu written' "$KARGS_RECORD"
    grep -qx 'ujust_exit=0' "$KARGS_RECORD"
    [ "$ANTICHEAT_GUEST_OS" = linux ]
}

@test "set-kargs: an argument that the boot menu lost is karg_lost" {
    kargs_guest
    # A longer argument is not the argument.
    echo 'echo "quiet xlockdown=integrity lockdown=integrity,x" > "$GUEST/cmdline"
          echo "[none] integrity confidentiality" > "$GUEST/lockdown"' >> "$GUEST/on-restart"
    kargs_verdict karg_lost
    grep -qx 'rpm_ostree_kargs_after=quiet rhgb lockdown=integrity' "$KARGS_RECORD"
}

@test "set-kargs: an argument that the deployment lost is not karg_lost" {
    kargs_guest
    # The changed deployment did not become the default: the menu is right.
    echo 'echo "quiet rhgb" | tee "$GUEST/kargs" > "$GUEST/cmdline"
          echo "[none] integrity confidentiality" > "$GUEST/lockdown"' >> "$GUEST/on-restart"
    kargs_verdict not_observed karg-not-in-deployment
    grep -qx 'rpm_ostree_kargs=quiet rhgb lockdown=integrity' "$KARGS_RECORD"
    grep -qx 'rpm_ostree_kargs_after=quiet rhgb' "$KARGS_RECORD"
}

@test "set-kargs: deployment arguments that cannot be read after the restart are not karg_lost" {
    local how
    kargs_guest
    { cat "$GUEST/on-restart"; echo 'echo "quiet rhgb" > "$GUEST/cmdline"'; } > "$T/lost"
    # No output, then output from a command that failed, then no agent.
    for how in 'rm "$GUEST/kargs"' 'touch "$GUEST/kargs-fails"' 'touch "$GUEST/kargs-call-lost"'; do
        kargs_guest
        { cat "$T/lost"; echo "$how"; } > "$GUEST/on-restart"
        kargs_verdict not_observed kargs-unreadable-after-restart
        rm -f "$GUEST/kargs-fails"
        [ -e "$GUEST/kargs-call-lost" ] || grep -qx 'rpm_ostree_kargs_after=unreadable' "$KARGS_RECORD"
    done
}

@test "set-kargs: an argument that the kernel ignored is karg_ignored" {
    kargs_guest
    echo 'echo "[none] integrity confidentiality" > "$GUEST/lockdown"' >> "$GUEST/on-restart"
    kargs_verdict karg_ignored
}

@test "set-kargs: state that cannot be read after the restart is no verdict" {
    kargs_guest
    cp "$GUEST/on-restart" "$T/healthy"
    echo 'rm "$GUEST/cmdline"' >> "$GUEST/on-restart"
    kargs_verdict not_observed cmdline-unreadable

    kargs_guest
    { cat "$T/healthy"; echo 'rm "$GUEST/lockdown"'; } > "$GUEST/on-restart"
    kargs_verdict not_observed lockdown-unreadable
}

@test "set-kargs: a state call that is lost once is asked again" {
    kargs_guest
    echo 'echo 1 > "$GUEST/state-calls-lost"' >> "$GUEST/on-restart"
    kargs_verdict lockdown_on
    [ "$(grep -cx 'state_qga_exit=42' "$KARGS_RECORD")" = 1 ]
    [ "$(wc -l < "$GUEST/reconnects")" = 1 ]
    # Only the read is repeated.
    [ "$(wc -l < "$GUEST/set-kargs-calls")" = 1 ]
    [ "$(wc -l < "$GUEST/reboots")" = 1 ]
}

@test "set-kargs: a state call that is always lost ends after three tries" {
    kargs_guest
    echo 'seq 9 > "$GUEST/state-calls-lost"' >> "$GUEST/on-restart"
    kargs_verdict not_observed state-call-failed
    [ "$(wc -l < "$GUEST/state-calls")" = 3 ]
    [ "$(grep -cx 'state_qga_exit=42' "$KARGS_RECORD")" = 3 ]
    [ ! -e "$GUEST/resets" ]
    [ "$ANTICHEAT_GUEST_OS" = linux ]
}

@test "set-kargs: Windows that answers instead of the state is named" {
    kargs_guest
    echo 'echo 1 > "$GUEST/state-calls-lost"; touch "$GUEST/windows-next"' >> "$GUEST/on-restart"
    kargs_verdict not_observed windows-answered
    [ "$ANTICHEAT_GUEST_OS" = windows ]
}

@test "set-kargs: a lost recipe call does not change what the state proves" {
    kargs_guest
    echo 'touch "$GUEST/recipe-call-lost"' >> "$GUEST/on-restart"
    cp "$GUEST/on-restart" "$T/healthy"
    kargs_verdict lockdown_on
    grep -qx 'recipe_qga_exit=124' "$KARGS_RECORD"

    rm "$GUEST/recipe-call-lost"
    kargs_guest
    { cat "$T/healthy"; echo 'echo "[none] integrity confidentiality" > "$GUEST/lockdown"'; } > "$GUEST/on-restart"
    kargs_verdict karg_ignored
}

@test "set-kargs: the other lost calls after the restart are in the record" {
    kargs_guest
    echo 'touch "$GUEST/kargs-call-lost"' >> "$GUEST/on-restart"
    kargs_verdict lockdown_on
    grep -qx 'settle_qga_exit=42' "$KARGS_RECORD"
}

@test "set-kargs: no restart when the argument was not set" {
    kargs_guest
    touch "$GUEST/refuse-kargs"
    kargs_verdict not_observed karg-not-set
    [ ! -e "$GUEST/reboots" ]
    [ ! -e "$GUEST/BootNext" ]

    kargs_guest
    rm "$GUEST/kargs"
    kargs_verdict not_observed kargs-unreadable
    [ ! -e "$GUEST/reboots" ]

    # Output of a command that failed is not the arguments.
    kargs_guest
    touch "$GUEST/kargs-fails"
    kargs_verdict not_observed kargs-unreadable
    [ ! -e "$GUEST/reboots" ]
}

@test "set-kargs: no restart when BootNext does not read back" {
    kargs_guest
    touch "$GUEST/bootnext-readonly"
    kargs_verdict not_observed bootnext-not-set
    [ ! -e "$GUEST/reboots" ]
}

@test "set-kargs: runs only after a settled boot and a complete check with Secure Boot on" {
    kargs_guest
    SETTLED=false kargs_verdict not_observed firstboot-not-settled

    guest_state '[none] integrity confidentiality' $'SecureBoot enabled\nSecureBoot validation is disabled in shim' 001 quiet
    anticheat_observe image; cp "$RECORD" "$T/first-record"
    kargs_verdict not_observed secure-boot-not-on

    guest_state '[none] integrity confidentiality' 'SecureBoot enabled' 000 quiet
    # The recipe's own text is not the state.
    echo 'efi_secureboot=1' >> "$UJUST_OUTPUT"
    anticheat_observe image; cp "$RECORD" "$T/first-record"
    kargs_verdict not_observed secure-boot-not-on

    anticheat_not_observed image phase2-agent-silent; cp "$RECORD" "$T/first-record"
    kargs_verdict not_observed first-check-incomplete
    [ ! -e "$GUEST/set-kargs-calls" ]
}

@test "set-kargs: Windows after the restart is not observed, and the caller knows" {
    kargs_guest
    echo 'echo windows > "$GUEST/os"' > "$GUEST/on-restart"
    kargs_verdict not_observed windows-answered
    [ "$ANTICHEAT_GUEST_OS" = windows ]
}

@test "set-kargs: a Linux that did not restart gets its next boot back" {
    kargs_guest
    echo 'echo "Operation inhibited"; exit 1' > "$GUEST/on-restart"
    kargs_verdict not_observed linux-did-not-restart
    grep -qx 'Operation inhibited' "$KARGS_RECORD"
    # The return to Windows needs the firmware's default order.
    [ ! -e "$GUEST/BootNext" ]
    [ ! -e "$GUEST/resets" ]
    [ "$ANTICHEAT_GUEST_OS" = linux ]
}

@test "set-kargs: a silent guest is reconnected but never reset" {
    kargs_guest
    echo 'echo silent > "$GUEST/os"' > "$GUEST/on-restart"
    kargs_verdict not_observed no-agent-after-restart
    [ -s "$GUEST/reconnects" ]
    [ ! -e "$GUEST/resets" ]
}

@test "set-kargs: an emergency shell is reset once, and the record says so" {
    kargs_guest
    echo 'echo silent > "$GUEST/os"; touch "$GUEST/emergency"' > "$GUEST/on-restart"
    kargs_verdict not_observed emergency-after-restart
    grep -qx 'guest_reset=yes' "$KARGS_RECORD"
    [ "$(cat "$GUEST/resets")" = reset ]
    [ "$ANTICHEAT_GUEST_OS" = windows ]
}
