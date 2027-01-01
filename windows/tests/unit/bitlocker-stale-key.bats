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

# unit_state <qga_call output> — bitlocker_stale_key_unit_state with a stub
# that prints the given guest output.
unit_state() {
    STUB_OUT="$1" run bash -c 'source "$1"; qga_call() { printf "%s\n" "$STUB_OUT"; }; bitlocker_stale_key_unit_state' _ "$LIB"
}

@test "unit state: active, failed and a finished inactive unit are final" {
    for s in active failed inactive; do
        unit_state "UNIT_STATE=$s"
        [ "$output" = "$s" ]
    done
}

@test "unit state: a timeout, an empty answer or an odd state is timeout" {
    for out in "UNIT_STATE=timeout" "" "UNIT_STATE=activating" "garbage"; do
        unit_state "$out"
        [ "$output" = timeout ]
    done
}

@test "unit state: a failed guest call is timeout" {
    run bash -c 'source "$1"; qga_call() { return 1; }; bitlocker_stale_key_unit_state' _ "$LIB"
    [ "$output" = timeout ]
}

@test "unit state: the guest command waits on the unit the way the migration suite does" {
    local args="$BATS_TEST_TMPDIR/args"
    ARGS_FILE="$args" run bash -c 'source "$1"; qga_call() { echo "$*" > "$ARGS_FILE"; }; bitlocker_stale_key_unit_state' _ "$LIB"
    output=$(cat "$args")
    [[ "$output" == *"systemctl show -p ActiveState --value"* ]]
    [[ "$output" == *wootc-passthrough.service* ]]
    [[ "$output" == *ExecMainExitTimestamp* ]]
    [[ "$output" == *UNIT_STATE=timeout* ]]
}

# observe <unit state> <journal> — observe_linux with the guest stubbed. The
# journal read is marked in the output.
observe() {
    STUB_MARK="$BATS_TEST_TMPDIR/journal-read"; : > "$STUB_MARK"
    STUB_MARK="$STUB_MARK" STUB_UNIT="$1" STUB_JOURNAL="$2" run bash -c '
        source "$1"
        info() { :; }
        BITLOCKER_STALE_KEY_HASH_BEFORE=""
        bitlocker_stale_key_unit_state() { echo "$STUB_UNIT"; }
        bitlocker_stale_key_key_hash() { echo none; }
        qga_call() {
            case "$*" in
                *journalctl*) echo called >> "$STUB_MARK"; printf "%s\nJOURNAL_READ=complete\n" "$STUB_JOURNAL" ;;
                *findmnt*) printf "mount=absent\nMOUNT_READ=complete\n" ;;
            esac
        }
        bitlocker_stale_key_observe_linux' _ "$LIB" 2>&1
}

@test "observe: a service that never finished leaves the journal unknown and unread" {
    observe timeout ""
    [[ "$output" == *journal-token=unknown* ]]
    [[ "$output" == *journal-guidance=unknown* ]]
    [ ! -s "$STUB_MARK" ]
    verdict "$(printf '%s\n' "protector-changed=yes" "protected=yes" "linux-boot=yes" "windows-boot=yes"
        printf '%s\n' "$output" | grep -E '^(mount|journal-|key-hash)')"
    [ "$status" -eq 2 ]
}

@test "observe: a finished service reads the journal" {
    observe failed "bitlkOpen failed"
    [ -s "$STUB_MARK" ]
    [[ "$output" == *journal-token=yes* ]]
    observe active ""
    [[ "$output" == *journal-token=no* ]]
}

# boot_and_record <departure budget> [quiet] — bitlocker_stale_key_boot_linux
# with Windows that never leaves, then the record path. Prints each infra_fail.
boot_and_record() {
    STUB_QUIET="${2:-}" BITLOCKER_STALE_KEY_DEPARTURE_S="$1" run bash -c '
        source "$1"
        source "$2"
        info() { :; }; warn() { :; }; step() { :; }; pass() { :; }
        wootc_phase_boundary() { :; }
        qga_powershell() { echo "{guid-1}"; }
        qga_windows_probe() { return 0; }
        qga_linux_probe() { return 1; }
        product_pass() { echo "CALL product_pass"; }
        product_fail() { echo "CALL product_fail"; }
        infra_fail() { echo "CALL infra_fail"; }
        booted=$(bitlocker_stale_key_boot_linux "{guid-1}")
        echo "booted=$booted"
        obs="protector-changed=yes
protected=yes
$booted
windows-boot=yes"
        verdict=$(bitlocker_stale_key_verdict "$obs") || rc=$?
        bitlocker_stale_key_record "${rc:-0}" "$verdict"' _ "$LIB" "$BATS_TEST_DIRNAME/../e2e/lib/qga-transport.sh" 2>&1
}

@test "a departure that cannot be observed is recorded once, by the verdict" {
    boot_and_record 1
    [[ "$output" == *booted=linux-boot=unknown* ]]
    [ "$(grep -c '^CALL infra_fail' <<< "$output")" -eq 1 ]
    [[ "$output" != *CALL\ product_pass* ]]
}

# wait_down <report> — qga_wait_down with Windows that never leaves.
wait_down() {
    STUB_REPORT="$1" run bash -c '
        source "$1"
        info() { :; }; warn() { echo "CALL warn"; }
        wootc_phase_boundary() { :; }
        qga_windows_probe() { return 0; }
        infra_fail() { echo "CALL infra_fail"; }
        if [ -n "$STUB_REPORT" ]; then WOOTC_QGA_WAIT_DOWN_REPORT="$STUB_REPORT"; fi
        qga_wait_down test 1; echo "RC=$?"' _ "$BATS_TEST_DIRNAME/../e2e/lib/qga-transport.sh" 2>&1
}

@test "qga_wait_down records a missed departure by default" {
    wait_down ""
    [[ "$output" == *"CALL infra_fail"* ]]
    [[ "$output" == *RC=1* ]]
}

@test "qga_wait_down with report=quiet returns 1 and records nothing" {
    wait_down quiet
    [[ "$output" != *"CALL infra_fail"* ]]
    [[ "$output" == *RC=1* ]]
}

# --- run-e2e.sh: the opt-in reaches the run and the required ledger ---------

E2E="$BATS_TEST_DIRNAME/../e2e/run-e2e.sh"

# required <BITLOCKER_STALE_KEY> — RESULT_REQUIRED from run-e2e.sh's own block.
required() {
    local contract="$BATS_TEST_TMPDIR/contract.sh"
    sed -n '/^RESULT_REQUIRED=""/,/^wootc_result_init /p' "$E2E" | sed '$d' > "$contract"
    [ -s "$contract" ]
    BITLOCKER_STALE_KEY="$1" GUI_INSTALL=false RECOVERY_CHECK=false RESULT_SCENARIO=full-cycle LUKS_INSTALL=false \
        WOOTC_E2E_BITLOCKER=on run bash -c 'set -eu; source "$1"; echo "$RESULT_REQUIRED"' _ "$contract"
}

@test "run-e2e.sh requires bitlocker-stale-key when the opt-in is on" {
    required true
    [ "$status" -eq 0 ]
    [[ ",$output," == *,bitlocker-stale-key,* ]]
}

@test "run-e2e.sh does not require bitlocker-stale-key when the opt-in is off" {
    required false
    [ "$status" -eq 0 ]
    [[ "$output" != *bitlocker-stale-key* ]]
}

# env_flag <value|unset> — run-e2e.sh's WOOTC_E2E_BITLOCKER_STALE_KEY parsing.
env_flag() {
    local block="$BATS_TEST_TMPDIR/env.sh"
    sed -n '/^case "${WOOTC_E2E_BITLOCKER_STALE_KEY:-0}" in/,/^esac/p' "$E2E" > "$block"
    [ -s "$block" ]
    if [ "$1" = unset ]; then
        run env -u WOOTC_E2E_BITLOCKER_STALE_KEY bash -c 'set -u; source "$1"; echo "$BITLOCKER_STALE_KEY"' _ "$block"
    else
        WOOTC_E2E_BITLOCKER_STALE_KEY="$1" run bash -c 'set -u; source "$1"; echo "$BITLOCKER_STALE_KEY"' _ "$block"
    fi
}

@test "run-e2e.sh env: 1 is on, 0 and unset are off" {
    env_flag 1
    [ "$status" -eq 0 ]
    [ "$output" = true ]
    env_flag 0
    [ "$status" -eq 0 ]
    [ "$output" = false ]
    env_flag unset
    [ "$status" -eq 0 ]
    [ "$output" = false ]
}

@test "run-e2e.sh env: any other value exits 2" {
    for v in true yes 2 on; do
        env_flag "$v"
        [ "$status" -eq 2 ]
        [[ "$output" == *WOOTC_E2E_BITLOCKER_STALE_KEY* ]]
    done
}

@test "run-e2e.sh parses --bitlocker-stale-key as an option" {
    local line
    line=$(grep -E '^[[:space:]]*--bitlocker-stale-key\)' "$E2E")
    [ -n "$line" ]
    run bash -c 'BITLOCKER_STALE_KEY=false; arg=--bitlocker-stale-key
        eval "case \$arg in
$1
*) BITLOCKER_STALE_KEY=unparsed ;;
esac"
        echo "$BITLOCKER_STALE_KEY"' _ "$line"
    [ "$status" -eq 0 ]
    [ "$output" = true ]
}
