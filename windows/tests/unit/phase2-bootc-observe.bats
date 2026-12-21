#!/usr/bin/env bats

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    T="$BATS_TEST_TMPDIR"
    mkdir -p "$T/bin"
    export CALLS="$T/calls"
    : > "$CALLS"
    cat > "$T/bin/bootc" <<'SH'
#!/bin/sh
printf '%s\n' "$*" >> "$CALLS"
case "$*" in
    "status --format=json")
        if [ "${STATUS_WITHOUT_ESP:-0}" = 1 ]; then
            printf '%s\n' '{"status":{"booted":{"image":{"image":{"image":"ghcr.io/example/image:tag"}}}}}'
            exit "${STATUS_EXIT:-0}"
        fi
        printf 'first diagnostic\nESP with uuid\n' >&2
        printf 'third diagnostic\nfourth diagnostic\nfifth diagnostic\nsixth diagnostic\n' >&2
        exit 7
        ;;
    "upgrade --check")
        if [ "${UPGRADE_ESP_EARLY:-0}" = 1 ]; then
            printf '%s\n' 'ESP with uuid'
        fi
        printf 'upgrade line %s\n' 1 2 3 4 5 6 7 8 9 10
        exit "${UPGRADE_EXIT:-5}"
        ;;
    "switch --help")
        if [ "${SWITCH_CHECK_SUPPORTED:-1}" = 1 ]; then
            printf '%s\n' 'Usage: bootc switch [OPTIONS]' '--check'
        else
            printf '%s\n' 'Usage: bootc switch [OPTIONS]'
        fi
        exit 0
        ;;
    "switch --check ghcr.io/projectbluefin/dakota:stable")
        if [ "${SWITCH_ESP_EARLY:-0}" = 1 ]; then
            printf '%s\n' 'ESP with uuid'
            printf 'switch line %s\n' 1 2 3 4 5 6 7 8 9 10
        elif [ "${SWITCH_NO_ESP:-0}" = 1 ]; then
            printf '%s\n' 'switch line'
        else
            printf '%s\n' 'switch ESP with uuid'
        fi
        exit "${SWITCH_EXIT:-6}"
        ;;
esac
exit 2
SH
    chmod +x "$T/bin/bootc"
    # shellcheck source=tests/e2e/lib/linux-graduation.sh
    source "$REPO_ROOT/tests/e2e/lib/linux-graduation.sh"
    qga_call() {
        [ "$1" = exec ] && [ "$2" = /bin/sh ] && [ "$3" = -c ] \
            && [ "$5" = phase2-bootc-observe ] || return 99
        [ "${QGA_FAIL:-0}" = 1 ] && return 42
        local remote="${4//\/run\/wootc-e2e-/$T/}"
        env PATH="$T/bin:$PATH" /bin/sh -c "$remote" "$5" "$6"
    }
    step() { :; }
    info() { printf 'INFO: %s\n' "$*"; }
}

@test "Phase 2 observation records check-only results and ESP markers without gating" {
    ARTIFACT_DIR="$T/artifacts"
    mkdir -p "$ARTIFACT_DIR"

    phase2_bootc_observe ghcr.io/projectbluefin/dakota:stable

    [ -f "$ARTIFACT_DIR/phase2-bootc.txt" ]
    grep -qx 'status_exit=7 esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'status_err=ESP with uuid esp_uuid_error=yes' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'status_err=fifth diagnostic esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    run grep -q 'sixth diagnostic' "$ARTIFACT_DIR/phase2-bootc.txt"
    [ "$status" -ne 0 ]
    grep -qx 'booted_image_ref=unavailable esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'switch_target_ref=ghcr.io/projectbluefin/dakota:stable esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'upgrade_exit=5 esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'upgrade_log=upgrade line 3 esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'upgrade_log=upgrade line 10 esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    run grep -q 'upgrade line 2' "$ARTIFACT_DIR/phase2-bootc.txt"
    [ "$status" -ne 0 ]
    grep -qx 'switch_check_exit=6 esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'switch_check_log=switch ESP with uuid esp_uuid_error=yes' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'phase2_bootc_verdict=esp_error_seen' "$ARTIFACT_DIR/phase2-bootc.txt"
    run grep -Ex '(upgrade|switch)' "$CALLS"
    [ "$status" -ne 0 ]
    grep -qx 'upgrade --check' "$CALLS"
    grep -qx 'switch --check ghcr.io/projectbluefin/dakota:stable' "$CALLS"
}

@test "Phase 2 observation records unsupported switch check without staging" {
    ARTIFACT_DIR="$T/artifacts"
    mkdir -p "$ARTIFACT_DIR"

    SWITCH_CHECK_SUPPORTED=0 phase2_bootc_observe ghcr.io/projectbluefin/dakota:stable

    grep -qx 'switch_check=unsupported esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    run grep -q 'switch --check' "$CALLS"
    [ "$status" -ne 0 ]
}

@test "Phase 2 observation always runs check-only operations when status has no ESP error" {
    ARTIFACT_DIR="$T/artifacts"
    mkdir -p "$ARTIFACT_DIR"

    STATUS_WITHOUT_ESP=1 phase2_bootc_observe ghcr.io/projectbluefin/dakota:stable

    grep -qx 'upgrade_exit=5 esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'switch_check_exit=6 esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'phase2_bootc_verdict=esp_error_seen' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'upgrade --check' "$CALLS"
    grep -qx 'switch --check ghcr.io/projectbluefin/dakota:stable' "$CALLS"
}

@test "Phase 2 verdict is inconclusive when checks fail without ESP markers" {
    ARTIFACT_DIR="$T/artifacts"
    mkdir -p "$ARTIFACT_DIR"

    STATUS_WITHOUT_ESP=1 SWITCH_NO_ESP=1 phase2_bootc_observe ghcr.io/projectbluefin/dakota:stable

    grep -qx 'upgrade_exit=5 esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'switch_check_exit=6 esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'phase2_bootc_verdict=inconclusive' "$ARTIFACT_DIR/phase2-bootc.txt"
}

@test "Phase 2 verdict is inconclusive when status fails without an ESP marker" {
    ARTIFACT_DIR="$T/artifacts"
    mkdir -p "$ARTIFACT_DIR"

    STATUS_WITHOUT_ESP=1 STATUS_EXIT=9 UPGRADE_EXIT=0 SWITCH_EXIT=0 SWITCH_NO_ESP=1 \
        phase2_bootc_observe ghcr.io/projectbluefin/dakota:stable

    grep -qx 'status_exit=9 esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'phase2_bootc_verdict=inconclusive' "$ARTIFACT_DIR/phase2-bootc.txt"
}

@test "Phase 2 verdict reports no ESP error when all checks succeed without markers" {
    ARTIFACT_DIR="$T/artifacts"
    mkdir -p "$ARTIFACT_DIR"

    STATUS_WITHOUT_ESP=1 UPGRADE_EXIT=0 SWITCH_EXIT=0 SWITCH_NO_ESP=1 \
        phase2_bootc_observe ghcr.io/projectbluefin/dakota:stable

    grep -qx 'status_exit=0 esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'upgrade_exit=0 esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'switch_check_exit=0 esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'phase2_bootc_verdict=no_esp_error' "$ARTIFACT_DIR/phase2-bootc.txt"
}

@test "Phase 2 verdict detects an ESP error before the upgrade log tail" {
    ARTIFACT_DIR="$T/artifacts"
    mkdir -p "$ARTIFACT_DIR"

    STATUS_WITHOUT_ESP=1 UPGRADE_ESP_EARLY=1 SWITCH_CHECK_SUPPORTED=0 \
        phase2_bootc_observe ghcr.io/projectbluefin/dakota:stable

    grep -qx 'upgrade_full_log_esp_uuid_error=yes' "$ARTIFACT_DIR/phase2-bootc.txt"
    run grep -q '^upgrade_log=.*esp_uuid_error=yes$' "$ARTIFACT_DIR/phase2-bootc.txt"
    [ "$status" -ne 0 ]
    grep -qx 'phase2_bootc_verdict=esp_error_seen' "$ARTIFACT_DIR/phase2-bootc.txt"
}

@test "Phase 2 verdict detects an ESP error before the switch log tail" {
    ARTIFACT_DIR="$T/artifacts"
    mkdir -p "$ARTIFACT_DIR"

    STATUS_WITHOUT_ESP=1 SWITCH_ESP_EARLY=1 \
        phase2_bootc_observe ghcr.io/projectbluefin/dakota:stable

    grep -qx 'switch_check_full_log_esp_uuid_error=yes' "$ARTIFACT_DIR/phase2-bootc.txt"
    run grep -q '^switch_check_log=.*esp_uuid_error=yes$' "$ARTIFACT_DIR/phase2-bootc.txt"
    [ "$status" -ne 0 ]
    grep -qx 'phase2_bootc_verdict=esp_error_seen' "$ARTIFACT_DIR/phase2-bootc.txt"
}

@test "Phase 2 observation reports not observed when QGA fails" {
    ARTIFACT_DIR="$T/artifacts"
    mkdir -p "$ARTIFACT_DIR"

    QGA_FAIL=1 phase2_bootc_observe ghcr.io/projectbluefin/dakota:stable

    grep -qx 'qga_exit=42 esp_uuid_error=no' "$ARTIFACT_DIR/phase2-bootc.txt"
    grep -qx 'phase2_bootc_verdict=not_observed' "$ARTIFACT_DIR/phase2-bootc.txt"
}

@test "Phase 2 observer skips non-Dakota images" {
    ARTIFACT_DIR="$T/artifacts"
    mkdir -p "$ARTIFACT_DIR"

    phase2_bootc_observe ghcr.io/tuna-os/yellowfin:gnome

    [ ! -s "$CALLS" ]
    [ ! -e "$ARTIFACT_DIR/phase2-bootc.txt" ]
}
