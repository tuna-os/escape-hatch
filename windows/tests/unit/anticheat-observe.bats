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
[ "${!#}" = /sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c ] || exit 64
exec /usr/bin/od "${@:1:$#-1}" "$GUEST/efivar"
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
