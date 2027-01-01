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

@test "Linux not reaching boot is a product failure with only the observations the run makes" {
    # The run sets no mount, journal or key-hash line when Windows answers
    # instead of Linux.
    verdict "protector-changed=yes
protected=yes
linux-boot=no
windows-boot=yes"
    [ "$status" -eq 1 ]
    [[ "$output" == linux-boot=no* ]]
}

@test "a failure that was observed wins over a missing observation" {
    verdict "protector-changed=yes
protected=yes
linux-boot=unknown
windows-boot=no"
    [ "$status" -eq 1 ]
    verdict "$(with mount=present | sed 's/^key-hash=.*/key-hash=unknown/')"
    [ "$status" -eq 1 ]
}

@test "Linux with an unknown boot and nothing else is inconclusive" {
    verdict "protector-changed=yes
protected=yes
linux-boot=unknown
windows-boot=yes"
    [ "$status" -eq 2 ]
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

# hash_state <before> <after>
hash_state() {
    run bash -c 'source "$1"; bitlocker_stale_key_hash_state "$2" "$3"' _ "$LIB" "$1" "$2"
}

@test "key hash: equal digests are unchanged, different digests are changed" {
    local a b
    a=$(printf 'a' | sha256sum | cut -d' ' -f1)
    b=$(printf 'b' | sha256sum | cut -d' ' -f1)
    hash_state "$a" "$a"
    [ "$output" = unchanged ]
    hash_state "$a" "$b"
    [ "$output" = changed ]
}

@test "key hash: none, a short value or an empty value is unknown" {
    local a
    a=$(printf 'a' | sha256sum | cut -d' ' -f1)
    hash_state none "$a"
    [ "$output" = unknown ]
    hash_state "$a" none
    [ "$output" = unknown ]
    hash_state "" ""
    [ "$output" = unknown ]
    hash_state "abc123" "abc123"
    [ "$output" = unknown ]
    hash_state "${a}0" "${a}0"
    [ "$output" = unknown ]
}

# replace <qga_powershell output> — bitlocker_stale_key_replace with a stub
# that prints the given guest output.
replace() {
    STUB_OUT="$1" run bash -c 'source "$1"; qga_powershell() { printf "%s\n" "$STUB_OUT"; }; bitlocker_stale_key_replace' _ "$LIB"
}

ID1='{11111111-1111-1111-1111-111111111111}'
ID2='{22222222-2222-2222-2222-222222222222}'
ID3='{33333333-3333-3333-3333-333333333333}'

@test "replace: a new protector ID and protection On is changed and protected" {
    replace "old=$ID1
new=$ID2
protection=On"
    [[ "$output" == *protector-changed=yes* ]]
    [[ "$output" == *protected=yes* ]]
}

@test "replace: the same protector ID is not a change" {
    replace "old=$ID1
new=$ID1
protection=On"
    [[ "$output" == *protector-changed=no* ]]
}

@test "replace: a new ID that equals one of several old IDs is not a change" {
    replace "old=$ID1;$ID2
new=$ID2
protection=On"
    [[ "$output" == *protector-changed=no* ]]
    replace "old=$ID1;$ID2
new=$ID3;$ID2
protection=On"
    [[ "$output" == *protector-changed=no* ]]
    replace "old=$ID1;$ID2
new=$ID3
protection=On"
    [[ "$output" == *protector-changed=yes* ]]
}

@test "replace: the ID case and braces do not hide an unchanged ID" {
    replace "old=$ID1
new=11111111-1111-1111-1111-111111111111
protection=On"
    [[ "$output" == *protector-changed=no* ]]
}

@test "replace: protection Off or a missing line is not protected" {
    replace "old=$ID1
new=$ID2
protection=Off"
    [[ "$output" == *protected=no* ]]
    replace "old=$ID1
new=$ID2"
    [[ "$output" == *protected=unknown* ]]
}

@test "replace: an error output is neither changed nor protected" {
    replace "stale-key error=replace-failed"
    [[ "$output" == *protector-changed=no* ]]
    [[ "$output" == *protected=unknown* ]]
    replace "stale-key error=no-recovery-protector"
    [[ "$output" == *protector-changed=no* ]]
    replace ""
    [[ "$output" == *protector-changed=no* ]]
}

@test "replace: a new ID that is not a GUID is not a change" {
    replace "old=$ID1
new=not-a-guid
protection=On"
    [[ "$output" == *protector-changed=no* ]]
    replace "old=$ID1
new=------------------------------------
protection=On"
    [[ "$output" == *protector-changed=no* ]]
}

@test "replace: no password text reaches the output" {
    replace "old=$ID1
new=$ID2
protection=On
123456-123456-123456-123456-123456-123456-123456-123456"
    [[ "$output" != *123456* ]]
}

# run_fixture <replace-out> <boot> <observe-out> <windows back: 0|1>
# — bitlocker_stale_key_run with every guest call stubbed. Prints the calls
# that matter and the return code.
run_fixture() {
    STUB_REPLACE="$1" STUB_BOOT="$2" STUB_OBSERVE="$3" STUB_WIN="$4" STUB_PROBE="${5:-0}" \
        run bash -c '
            source "$1"
            step() { :; }
            info() { :; }
            qga_windows_probe() { return "$STUB_PROBE"; }
            bitlocker_stale_key_replace() { printf "%s\n" "$STUB_REPLACE"; }
            bitlocker_stale_key_boot_linux() { printf "%s\n" "$STUB_BOOT"; }
            bitlocker_stale_key_observe_linux() { printf "%s\n" "$STUB_OBSERVE"; }
            qga_call() { return 0; }
            p2_reboot_observe() { echo linux; }
            qga_wait_windows() { echo "wait-report=$WOOTC_WINDOWS_WAIT_REPORT" >&2; return "$STUB_WIN"; }
            product_pass() { echo "CALL product_pass $1"; }
            product_fail() { echo "CALL product_fail"; }
            infra_fail() { echo "CALL infra_fail"; }
            reset() { :; }
            bitlocker_stale_key_run guid reset
            echo "RC=$?"' _ "$LIB" 2>&1
}

SET_UP='protector-changed=yes
protected=yes'
OBSERVED='mount=absent
journal-token=yes
journal-guidance=yes
key-hash=unchanged'

@test "run: every observation as required records one pass" {
    run_fixture "$SET_UP" linux-boot=yes "$OBSERVED" 0
    [[ "$output" == *"CALL product_pass bitlocker-stale-key"* ]]
    [[ "$output" != *CALL\ product_fail* && "$output" != *CALL\ infra_fail* ]]
    [[ "$output" == *RC=0* ]]
}

@test "run: Windows answering instead of Linux is one product failure" {
    run_fixture "$SET_UP" linux-boot=no "" 0
    [ "$(grep -c '^CALL' <<< "$output")" -eq 1 ]
    [[ "$output" == *"CALL product_fail"* ]]
    [[ "$output" == *RC=0* ]]
}

@test "run: Windows not coming back is one product failure, and the run stops" {
    run_fixture "$SET_UP" linux-boot=yes "$OBSERVED" 1
    [ "$(grep -c '^CALL' <<< "$output")" -eq 1 ]
    [[ "$output" == *"CALL product_fail"* ]]
    [[ "$output" == *RC=1* ]]
}

@test "run: the Windows wait only warns, so the verdict decides the domain" {
    run_fixture "$SET_UP" linux-boot=yes "$OBSERVED" 0
    [[ "$output" == *wait-report=warn* ]]
}

@test "run: a changed key file is a product failure" {
    run_fixture "$SET_UP" linux-boot=yes "$(printf '%s\n' "$OBSERVED" | sed 's/^key-hash=.*/key-hash=changed/')" 0
    [[ "$output" == *"CALL product_fail"* ]]
    [[ "$output" != *CALL\ product_pass* ]]
}

@test "run: an unread observation is inconclusive, never a pass" {
    run_fixture "$SET_UP" linux-boot=yes "$(printf '%s\n' "$OBSERVED" | sed 's/^key-hash=.*/key-hash=unknown/')" 0
    [[ "$output" == *"CALL infra_fail"* ]]
    [[ "$output" != *CALL\ product_pass* ]]
}

@test "run: a Linux start that could not be observed is inconclusive" {
    run_fixture "$SET_UP" linux-boot=unknown "" 0
    [[ "$output" == *"CALL infra_fail"* ]]
    [[ "$output" != *CALL\ product_pass* ]]
}

@test "run: a protector that was not replaced is inconclusive and the run stops" {
    run_fixture "protector-changed=no
protected=unknown" linux-boot=yes "$OBSERVED" 0
    [ "$(grep -c '^CALL' <<< "$output")" -eq 1 ]
    [[ "$output" == *"CALL infra_fail"* ]]
    [[ "$output" == *RC=1* ]]
}

@test "run: C: no longer protected after the replacement is inconclusive" {
    run_fixture "protector-changed=yes
protected=no" linux-boot=yes "$OBSERVED" 0
    [[ "$output" == *"CALL infra_fail"* ]]
    [[ "$output" == *RC=1* ]]
}

@test "run: Windows not answering at the start is inconclusive and the run stops" {
    run_fixture "$SET_UP" linux-boot=yes "$OBSERVED" 0 1
    [[ "$output" == *"CALL infra_fail"* ]]
    [[ "$output" == *RC=1* ]]
}
