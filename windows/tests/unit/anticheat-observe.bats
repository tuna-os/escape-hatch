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
    chmod +x "$T/bin/ujust"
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

@test "the record says whether the guest sees an IOMMU" {
    { result FAIL 'IOMMU enabled, passthrough disabled'; echo '1 of 1 checks failed.'; } > "$UJUST_OUTPUT"
    anticheat_observe image
    grep -qxE 'acpi_dmar=(present|absent)' "$RECORD"
    grep -qE '^iommu_devices=.' "$RECORD"
    # Facts about the guest, before the recipe's own output.
    [ "$(grep -n '^iommu_devices=' "$RECORD" | cut -d: -f1)" -lt "$(grep -n '^--- ujust' "$RECORD" | cut -d: -f1)" ]
    [ "$(tail -n 1 "$RECORD")" = anticheat_verdict=requirements_failed ]
}
