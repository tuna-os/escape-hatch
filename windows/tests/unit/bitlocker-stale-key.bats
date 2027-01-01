#!/usr/bin/env bats
# bitlocker-stale-key.bats — the verdict of the opt-in fixture "the saved
# BitLocker key no longer opens the drive" (#1129). No VM: only the decision.

setup() {
    LIB="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)/tests/e2e/lib/bitlocker-stale-key.sh"
    GOOD='protector-changed=yes
protected=yes
linux-boot=yes
mount=absent
journal-token=yes
key-hash=unchanged
windows-boot=yes'
}

# verdict <observations>
verdict() {
    run bash -c 'source "$1"; bitlocker_stale_key_verdict "$2"' _ "$LIB" "$1"
}

# with <key=value> — GOOD with one line replaced.
with() {
    local key="${1%%=*}"
    printf '%s\n' "$GOOD" | sed "s/^${key}=.*/$1/"
}

@test "every observation as required is a pass" {
    verdict "$GOOD"
    [ "$status" -eq 0 ]
}

@test "the unlocked mount still present is a product failure" {
    verdict "$(with mount=present)"
    [ "$status" -eq 1 ]
}

@test "a missing failed-unlock line in the journal is a product failure" {
    verdict "$(with journal-token=no)"
    [ "$status" -eq 1 ]
}

@test "a changed saved key file is a product failure" {
    verdict "$(with key-hash=changed)"
    [ "$status" -eq 1 ]
}

@test "Windows not starting again is a product failure" {
    verdict "$(with windows-boot=no)"
    [ "$status" -eq 1 ]
}

@test "Linux not reaching boot is a product failure" {
    verdict "$(with linux-boot=no)"
    [ "$status" -eq 1 ]
}

@test "a protector that did not change means the fixture was not set up" {
    verdict "$(with protector-changed=no)"
    [ "$status" -eq 2 ]
}

@test "C: no longer protected means the fixture was not set up" {
    verdict "$(with protected=no)"
    [ "$status" -eq 2 ]
}

@test "an observation that is unknown or missing is inconclusive, never a pass" {
    verdict "$(with key-hash=unknown)"
    [ "$status" -eq 2 ]
    verdict "$(printf '%s\n' "$GOOD" | grep -v '^journal-token=')"
    [ "$status" -eq 2 ]
    verdict ""
    [ "$status" -eq 2 ]
}

@test "the fixture refuses to run without the BitLocker axis" {
    run bash -c 'source "$1"; BITLOCKER_STALE_KEY=true WOOTC_E2E_BITLOCKER=off bitlocker_stale_key_options_valid' _ "$LIB"
    [ "$status" -eq 1 ]
    run bash -c 'source "$1"; BITLOCKER_STALE_KEY=true WOOTC_E2E_BITLOCKER=on bitlocker_stale_key_options_valid' _ "$LIB"
    [ "$status" -eq 0 ]
    run bash -c 'source "$1"; BITLOCKER_STALE_KEY=false WOOTC_E2E_BITLOCKER=off bitlocker_stale_key_options_valid' _ "$LIB"
    [ "$status" -eq 0 ]
}
