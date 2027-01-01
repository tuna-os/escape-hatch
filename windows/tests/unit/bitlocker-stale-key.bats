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
journal-guidance=yes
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

@test "a failed unlock logged without the next steps is a product failure" {
    verdict "$(with journal-guidance=no)"
    [ "$status" -eq 1 ]
}

@test "unread next steps are inconclusive, never a pass" {
    verdict "$(printf '%s\n' "$GOOD" | grep -v '^journal-guidance=')"
    [ "$status" -eq 2 ]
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

@test "the fixture refuses a scenario that ends before the second boot" {
    for s in small-esp-refusal secure-boot-refusal recovery snapshot-prime native-cycle; do
        run bash -c 'source "$1"; BITLOCKER_STALE_KEY=true bitlocker_stale_key_scenario_valid "$2"' _ "$LIB" "$s"
        [ "$status" -eq 1 ]
    done
    run bash -c 'source "$1"; BITLOCKER_STALE_KEY=true bitlocker_stale_key_scenario_valid full-cycle' _ "$LIB"
    [ "$status" -eq 0 ]
    run bash -c 'source "$1"; BITLOCKER_STALE_KEY=false bitlocker_stale_key_scenario_valid recovery' _ "$LIB"
    [ "$status" -eq 0 ]
}

# guidance <journal text> — the next-steps judgement on a journal excerpt.
guidance() {
    run bash -c 'source "$1"; printf "%s\n" "$2" | bitlocker_stale_key_guidance' _ "$LIB" "$1"
}

@test "the journal with every next step is accepted" {
    guidance "bitlkOpen failed
your Windows files are still on the Windows drive, and Windows still starts
get the current 48-digit BitLocker recovery key in Windows, save it as /etc/wootc/bitlocker-key and restart"
    [ "$output" = yes ]
}

@test "the journal without saving the key or restarting is rejected" {
    guidance "bitlkOpen failed
your Windows files are still on the Windows drive, and Windows still starts
get the current 48-digit BitLocker recovery key in Windows"
    [ "$output" = no ]
    guidance "your Windows files are still on the Windows drive
get the current 48-digit BitLocker recovery key in Windows, save it as /etc/wootc/bitlocker-key"
    [ "$output" = no ]
    guidance "your Windows files are still on the Windows drive
get the current 48-digit BitLocker recovery key in Windows and restart"
    [ "$output" = no ]
}

@test "the journal without the files-are-intact line is rejected" {
    guidance "get the current 48-digit BitLocker recovery key in Windows, save it as /etc/wootc/bitlocker-key and restart"
    [ "$output" = no ]
}
