#!/usr/bin/env bats
# uninstall-check.bats — leaving must be provably easy (#NS-7).
#
# Reversibility is half the North Star ("reversible, no data loss"). The
# uninstall path shipped fully built — BCD sweep, owned-ESP cleanup, install
# dir removal, power-state restore, Add/Remove entry — with NOTHING ever
# executing it on a real machine, while #264 proved the exact failure class
# it guards against (a zombie wootc firmware entry ahead of Windows) happens
# in practice. The E2E's uninstall stage runs the DOCUMENTED command
# (wootc.exe uninstall — the same string the Add/Remove entry points at) and
# holds it to each claim separately.

E2E=tests/e2e/run-e2e.sh

@test "the uninstall stage exists, opt-in, after Windows verifiably returned" {
    grep -q 'uninstall_check()' "$E2E"
    grep -q -- '--uninstall-check' "$E2E"
    # Opt-in: default off, so showcase timelapses keep their untouched-Windows
    # ending and no run pays the extra Windows reboot unasked.
    grep -q 'WOOTC_E2E_UNINSTALL:-0' "$E2E"
    # Called in the non-phase3 branch AFTER the Windows-returned assertion —
    # uninstalling before Windows is proven back would test nothing.
    local ret_line call_line
    ret_line=$(grep -n 'One-shot Phase 2 boot consumed; Windows returned successfully' "$E2E" | head -1 | cut -d: -f1)
    call_line=$(grep -n '^    uninstall_check$' "$E2E" | head -1 | cut -d: -f1)
    [ -n "$ret_line" ] && [ -n "$call_line" ]
    [ "$call_line" -gt "$ret_line" ]
}

@test "every cleanup claim is asserted separately, and data preservation is one of them" {
    # The documented command, not a bespoke test path.
    grep -q 'wootc.exe uninstall' "$E2E"
    # Claim: no wootc boot entry survives (the #264 zombie class).
    grep -q "a 'wootc' firmware boot entry survived" "$E2E"
    # Claim: the ESP carries nothing of ours — including the ownership-gated
    # EFI\fedora (never someone else's Linux).
    grep -q 'EFI\\\\wootc survived on the ESP' "$E2E"
    grep -q 'wootc-owned EFI\\\\fedora survived' "$E2E"
    # Claim: install state gone but root.disk PRESERVED — the default must
    # never delete the user's Linux data.
    grep -q 'INSTALL=False' "$E2E"
    grep -q 'ROOTDISK=True' "$E2E"
    grep -q 'root.disk vanished' "$E2E"
    # Claim: the Add/Remove Programs entry is unregistered.
    grep -q 'ARP=False' "$E2E"
    # Claim: the recovery scheduled tasks are unregistered.
    grep -q 'recovery scheduled tasks unregistered' "$E2E"
    # Claim: the machine then boots Windows cleanly on its own.
    grep -q 'rebooting to prove Windows boots cleanly' "$E2E"
    # Violations are fail() — collected by the ledger, not exit-on-first.
    grep -q 'fail "Uninstall:' "$E2E"
}

@test "a surviving EFI\\wootc is reported with what it still holds" {
    # Run 47456489028 failed with no listing, so the cause had to be inferred.
    # The probe lists the remaining tree as relative paths, bounded.
    grep -q 'Get-ChildItem -LiteralPath $wootcDir -Recurse -Force' "$E2E"
    grep -q 'Select-Object -First 50' "$E2E"
    grep -q "sed -n 's/^WOOTCLEFT=/    /p' | head -50" "$E2E"
}

@test "the workflow can request the uninstall stage" {
    grep -q 'uninstall_check: { type: boolean, default: false }' ../.github/workflows/windows-e2e-hosted.yml
    grep -q -- '--uninstall-check' ../.github/workflows/windows-e2e-hosted.yml
}

# Runs the real uninstall_check with a stubbed guest. $1 is the body of the
# stub for the uninstall call; its budget goes to $BATS_TEST_TMPDIR/budget.
# Every later guest call answers with clean claims. The function is cut at the
# next one, because its PowerShell text has lines that hold only a brace.
run_uninstall_check() {
    cat > "$BATS_TEST_TMPDIR/harness.sh" <<HARNESS
set -Eeuo pipefail
source tests/e2e/lib/result-runner.sh
WOOTC_E2E_UNINSTALL=1 REPLACE_WINDOWS=false
step() { echo "[STEP] \$*"; }
info() { echo "\$*"; }
pass() { echo "[PASS] \$*"; }
fail() { echo "[FAIL] \$*"; }
linux_room_returned_check() { :; }
qga_restart_windows() { :; }
guest_uninstall() { $1
}
qga_powershell() {
    case "\$1" in
        *'wootc.exe uninstall'*)
            echo "\${WOOTC_QGA_CALL_TIMEOUT:-default}" >> '$BATS_TEST_TMPDIR/budget'
            guest_uninstall ;;
        *) printf 'WOOTCDIR=False\nFEDORAOURS=False\nINSTALL=False\nROOTDISK=True\nARP=False\nTASKS=False\n' ;;
    esac
}
$(sed -n '/^uninstall_check() {/,/^recovery_evidence() {/p' "$E2E" | sed '$d')
uninstall_check
HARNESS
    run bash "$BATS_TEST_TMPDIR/harness.sh"
}

# The one ::error:: line of the last run.
error_annotation() {
    [ "$(grep -c '^::error::' <<<"$output")" -eq 1 ] || return 1
    grep '^::error::' <<<"$output"
}

@test "the plain uninstall runs once, with the 900 s budget" {
    run_uninstall_check 'echo uninstalled'
    [ "$status" -eq 0 ]
    [ "$(cat "$BATS_TEST_TMPDIR/budget")" = 900 ]
}

@test "a successful uninstall emits no error annotation" {
    run_uninstall_check 'echo uninstalled'
    [ "$status" -eq 0 ]
    ! grep -q '^::error::' <<<"$output" || false
    ! grep -qF '[FAIL]' <<<"$output" || false
}

@test "a failing uninstall names its reason in one redacted, escaped annotation" {
    run_uninstall_check 'printf "old noise\r\nuninstall cleanup incomplete:\r\n- ESP 100%% full\r\n\r\n- task kept wootc-test-123!\r\n"; return 1'
    [ "$status" -eq 0 ]
    grep -qF '[FAIL]' <<<"$output"
    local line; line=$(error_annotation)
    [[ "$line" == *'uninstall cleanup incomplete:%0A- ESP 100%25 full%0A- task kept '* ]]
    [[ "$line" != *'wootc-test-123!'* ]]
    [[ "$line" != *'%0D'* ]]
    [[ "$line" != *$'\r'* ]]
}

@test "the annotation keeps the last eight non-empty lines" {
    run_uninstall_check 'for i in 1 2 3 4 5 6 7 8 9; do printf "line-%s\n\n" "$i"; done; return 1'
    local line; line=$(error_annotation)
    [[ "$line" != *line-1* ]]
    [[ "$line" == *line-2%0A*line-9 ]]
}

@test "a guest call timeout is in the annotation, with or without a message" {
    run_uninstall_check 'echo "QGA: guest-exec timed out after 895s (pid=7): process has not exited" >&2; return 42'
    [ "$status" -eq 0 ]
    local line; line=$(error_annotation)
    [[ "$line" == *' exit=42 reason=QGA: guest-exec timed out after 895s'* ]]
    # The outer timeout kills the client, which then prints nothing.
    run_uninstall_check 'return 124'
    [ "$status" -eq 0 ]
    line=$(error_annotation)
    [[ "$line" =~ \ exit=124\ reason=[^[:space:]] ]]
}

@test "empty uninstall output is a failure, and its annotation still has a reason" {
    run_uninstall_check ':'
    [ "$status" -eq 0 ]
    grep -qF '[FAIL]' <<<"$output"
    local line; line=$(error_annotation)
    [[ "$line" =~ \ exit=0\ reason=[^[:space:]] ]]
}
