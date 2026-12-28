#!/usr/bin/env bats
# e2e-failure-ledger.bats — a recorded failure must forbid "ALL TESTS PASSED".
#
# fail() used to only echo. A fail site that did not itself `exit 1` was
# therefore decorative, and the run continued to the success banner. That is
# how el10-gnome-win11pro-bitlocker (20260727T004500Z) reported
# "ALL TESTS PASSED" — and was recorded PASS by the matrix — while its own log
# contained:
#
#     [FAIL] Passthrough: errors detected in boot output:
#     [FAIL] User data NOT visible in Phase 2 $HOME (expected RUN_ID ...)
#
# The second is the North Star itself: the product's entire claim is that the
# user's data survives the migration. Both sites set PASSTHROUGH_OK=false and
# nothing in the script ever read that variable.
#
# The ledger must be a FILE. fail() is reached from inside command
# substitutions and pipelines, and a variable incremented there dies with the
# subshell — which is exactly the kind of "status taken from a proxy" defect
# this harness keeps producing.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    E2E="$REPO_ROOT/tests/e2e/run-e2e.sh"
    LEDGER="$BATS_TEST_TMPDIR/ledger"
    : > "$LEDGER"
    # Source the actual runner adapter; it starts no VM.
    RED=""; GREEN=""; NC=""
    WOOTC_FAILURE_LEDGER="$LEDGER"
    WOOTC_RESULT_LEDGER="$BATS_TEST_TMPDIR/results.jsonl"
    RUN_ID=test-run
    source "$REPO_ROOT/tests/e2e/lib/results.sh"
    source "$REPO_ROOT/tests/e2e/lib/result-runner.sh"
    wootc_result_init "$WOOTC_RESULT_LEDGER" "$RUN_ID" full-cycle

}

@test "run-e2e.sh is syntactically valid" {
    run bash -n "$E2E"
    [ "$status" -eq 0 ]
}

@test "fail() records to the ledger, not just stderr" {
    fail "something broke"
    [ -s "$LEDGER" ]
    grep -q "something broke" "$LEDGER"
}

@test "a fail inside a command substitution still reaches the ledger" {
    out=$(fail "raised in a subshell"; echo body)
    [ "$out" = "body" ]
    grep -q "raised in a subshell" "$LEDGER"
}

@test "a fail inside a pipeline still reaches the ledger" {
    echo x | { fail "raised in a pipeline"; cat >/dev/null; }
    grep -q "raised in a pipeline" "$LEDGER"
}

@test "the success banner is gated on the ledger being empty" {
    # The literal banner must not be reachable without passing the gate.
    gate_line=$(grep -n 'if \[ -s "\$WOOTC_FAILURE_LEDGER" \]' "$E2E" | tail -1 | cut -d: -f1)
    banner_line=$(grep -n 'ALL TESTS PASSED' "$E2E" | tail -1 | cut -d: -f1)
    [ -n "$gate_line" ]
    [ -n "$banner_line" ]
    [ "$gate_line" -lt "$banner_line" ]
}

@test "the gate exits non-zero and says TESTS FAILED when the ledger is non-empty" {
    grep -A 12 'if \[ -s "\$WOOTC_FAILURE_LEDGER" \]' "$E2E" | grep -q "TESTS FAILED"
    grep -A 14 'if \[ -s "\$WOOTC_FAILURE_LEDGER" \]' "$E2E" | grep -q "exit 1"
}

@test "the final gate exits 1 and the last-failure annotation names a real failure" {
    local gate
    # The last ledger gate of the script, run as it is.
    gate=$(awk '/^if \[ -s "\$WOOTC_FAILURE_LEDGER" \]; then$/{buf=""; on=1} on{buf=buf $0 "\n"} on&&/^fi$/{on=0; last=buf} END{printf "%s", last}' "$E2E")
    [ -n "$gate" ]
    fail "first real cause" 2>/dev/null
    fail "last real cause" 2>/dev/null
    export WOOTC_FAILURE_LEDGER WOOTC_RESULT_LEDGER RUN_ID
    run bash -c 'set -Eeuo pipefail; RED=""; NC=""; YELLOW=""; IMAGE_REF=test:image
        source "$1/results.sh"; source "$1/result-runner.sh"
        trap '"'"'rc=$?; wootc_report_failure "$rc"; exit "$rc"'"'"' EXIT
        eval "$2"; echo NOT-REACHED' _ "$REPO_ROOT/tests/e2e/lib" "$gate"
    [ "$status" -eq 1 ]
    [[ "$output" != *NOT-REACHED* ]]
    [[ "$output" == *"TESTS FAILED"* ]]
    # tools/release/matrix-evidence.py looks for this marker.
    [[ "$output" == *"2 failure(s) were recorded during this run"* ]]
    [[ "$output" == *"::error::"*"last failure (2 of 2): last real cause"* ]]
    [ "$(wc -l < "$LEDGER")" -eq 2 ]
    # An empty ledger does not stop at the gate.
    : > "$LEDGER"
    run bash -c 'eval "$1"; echo REACHED' _ "$gate"
    [ "$status" -eq 0 ]
    [ "$output" = REACHED ]
}

@test "the user-data check records a failure — it is the North Star assertion" {
    # It set PASSTHROUGH_OK=false, which nothing read. It must call fail() so
    # the ledger — which IS read — carries it.
    grep -q 'fail "User data NOT visible in Phase 2' "$E2E"
}

@test "Phase-2 health failures preserve the firstboot unit result before reboot" {
    grep -q 'FIRSTBOOT_DIAG=' "$E2E"
    grep -q 'systemctl status --no-pager --full wootc-firstboot-evidence.service' "$E2E"
    grep -q 'journalctl -b -u wootc-firstboot-evidence.service' "$E2E"
    grep -q 'cat /run/initramfs/wootc-host/wootc/state.json' "$E2E"
}

@test "a recovered ntfs3 mount error does not fail the run" {
    # The passthrough tries ntfs3 and falls back to fuse-ntfs-3g. On EL10, whose
    # kernel has no ntfs3, a HEALTHY boot logs a mount failure and then mounts.
    # Treating that as fatal would trade the old false green for a false red.
    grep -q 'warn "Passthrough: mount errors in boot output' "$E2E"
    # Only unrecoverable conditions may fail.
    passthrough_scan 'wootc: ntfs3 mount failed: /dev/sda3: unknown filesystem type '"'ntfs3'"
    [ "$status" -eq 0 ]
    [ ! -s "$LEDGER" ]
    passthrough_scan 'ntfs3: error -22 mounting host'
    [ "$status" -eq 0 ]
    [[ "$output" == *"[WARN]"* ]]
    [[ "$output" == *"OK=true"* ]]
    [ ! -s "$LEDGER" ]
}

@test "the passthrough failure names the matching boot lines, clean and capped" {
    local serial long entry
    long=$(printf 'x%.0s' {1..500})
    serial=$(printf 'line %s\n' {1..100})
    serial+=$'\n\e[1;31m[   12.5]\e[0m Kernel panic - not syncing: \x01first\xff '"$long"$'\r\n'
    serial+=$(printf 'after %s\n' {1..100})
    serial+=$'\nkernel BUG at second\r\n'
    passthrough_scan "$serial"
    [ "$status" -eq 0 ]
    [[ "$output" == *"OK=false"* ]]
    [[ "$output" != *aborted* ]]
    [ "$(wc -l < "$LEDGER")" -eq 1 ]
    entry=$(cat "$LEDGER")
    [[ "$entry" == *"boot output: [   12.5] Kernel panic - not syncing: first xxx"* ]]
    [[ "$entry" == *" | kernel BUG at second" ]]
    ! LC_ALL=C grep -q '[^ -~]' "$LEDGER"
    entry="${entry#*boot output: }"
    entry="${entry%% | *}"
    [ "${#entry}" -le 203 ]
    # The log has every matching line and some lines around the first one.
    [[ "$output" == *"kernel BUG at second"* ]]
    [[ "$output" == *"line 100"* ]]
    [[ "$output" == *"after 1"* ]]
    [[ "$output" != *"line 50"* ]]
    [[ "$output" != *"after 70"* ]]
    [ "${#lines[@]}" -le 80 ]
}

@test "the excerpt shows the match when it is far into a long serial line" {
    passthrough_scan "$(printf 'y%.0s' {1..900}) kernel BUG at fs/inode.c:1"
    [[ "$output" == *"OK=false"* ]]
    grep -q 'kernel BUG at fs/inode.c:1' "$LEDGER"
    [ "$(wc -c < "$LEDGER")" -le 300 ]
}

@test "a large boot output does not abort the passthrough excerpt" {
    # The match is last: grep -q in the check reads all of the text first.
    passthrough_scan "$(seq 1 60000)"$'\nntfs3: volume is dirty, refusing\n'
    [ "$status" -eq 0 ]
    [[ "$output" != *aborted* ]]
    grep -q 'ntfs3: volume is dirty, refusing' "$LEDGER"
}

@test "a drm_panic handler registration is not a kernel panic" {
    # "[drm] Registered 1 planes with drm panic" is the kernel's drm_panic
    # HANDLER registering during a perfectly healthy boot. The bare "panic"
    # pattern matched it, and once failures became binding that turned every
    # fedora/bonito cell red (fedora-gnome/kde/niri, run 30230608430).
    [ "$(fatal_re)" = 'Kernel panic - not syncing|kernel BUG at|ntfs3.*refus' ]
    passthrough_scan '[   11.675448] virtio-pci 0000:00:01.0: [drm] Registered 1 planes with drm panic'
    [ "$status" -eq 0 ]
    [[ "$output" == *"OK=true"* ]]
    [ ! -s "$LEDGER" ]
    [ ! -e "$BATS_TEST_TMPDIR/passthrough-fatal.txt" ]
}

# The pattern of the passthrough scan, read from the harness.
fatal_re() { sed -n "s/^PASSTHROUGH_FATAL_RE='\(.*\)'$/\1/p" "$E2E"; }

# Runs the harness's own scan of the boot output $1 under the harness's shell
# options and ERR trap. Prints OK=<PASSTHROUGH_OK> when the scan came to its end.
passthrough_scan() {
    sed -n "/^PASSTHROUGH_FATAL_RE=/,/^fi$/p" "$E2E" > "$BATS_TEST_TMPDIR/scan.sh"
    [ -s "$BATS_TEST_TMPDIR/scan.sh" ]
    # A file, because one environment string holds at most 128 KiB.
    printf '%s' "$1" > "$BATS_TEST_TMPDIR/serial"
    SERIAL="$BATS_TEST_TMPDIR/serial" ARTIFACT_DIR="${2:-$BATS_TEST_TMPDIR}" \
        WOOTC_FAILURE_LEDGER="$LEDGER" WOOTC_RESULT_LEDGER="$WOOTC_RESULT_LEDGER" \
        RUN_ID="$RUN_ID" LIB="$REPO_ROOT/tests/e2e/lib" SCAN="$BATS_TEST_TMPDIR/scan.sh" \
        run bash -c 'set -Eeuo pipefail
            RED="" GREEN="" YELLOW="" NC="" PASSTHROUGH_OK=true
            source "$LIB/results.sh"
            source "$LIB/result-runner.sh"
            trap '"'"'wootc_report_abort "$?" "$BASH_COMMAND"'"'"' ERR
            PASSTHROUGH_MARKERS=$(cat "$SERIAL")
            source "$SCAN"
            echo "OK=$PASSTHROUGH_OK"'
}

@test "a kernel BUG in the boot output is named with its context" {
    text=$(seq -f 'before %g' 1 20)
    text+=$'\n[   20.1] kernel BUG at fs/ntfs3/inode.c:123!\r
[   20.2] CPU: 1 PID: 77 Comm: mount Not tainted 6.17.1\r
[   20.3] RIP: 0010:ntfs_evict_inode+0x10/0x20\r
[   20.4] Call Trace:\r
[   20.5]  <TASK>\r
[   20.6]  evict+0x100/0x2a0\r\n'
    text+=$(seq -f 'after %g' 1 100)
    passthrough_scan "$text"
    [ "$status" -eq 0 ]
    [[ "$output" == *"OK=false"* ]]
    [[ "$output" != *aborted* ]]
    # One failure, one line.
    [ "$(wc -l < "$LEDGER")" -eq 1 ]
    grep -qF 'kernel BUG at fs/ntfs3/inode.c:123!' "$LEDGER"
    # The context file has 5 lines before the match and 60 after it.
    file="$BATS_TEST_TMPDIR/passthrough-fatal.txt"
    [ "$(wc -l < "$file")" -eq 66 ]
    [ "$(head -1 "$file")" = 'before 16' ]
    grep -qF 'evict+0x100' "$file"
    [[ "$output" == *"    | before 16"* ]]
    # One annotation with the trace.
    [ "$(grep -c '^::warning::' <<<"$output")" -eq 1 ]
    warning=$(grep '^::warning::' <<<"$output")
    [[ "$warning" == *'Comm: mount'* ]]
    [[ "$warning" == *'RIP: 0010:ntfs_evict_inode'* ]]
    [[ "$warning" == *'Call Trace:'* ]]
    [[ "$warning" == *'evict+0x100'* ]]
    # The first-failure annotation carries the line.
    run wootc_report_failure 1
    [[ "$output" == *'first failure: '*'kernel BUG at fs/ntfs3/inode.c:123!'* ]]
}

@test "a kernel panic and a refused ntfs3 mount are named, without a trace" {
    for line in 'Kernel panic - not syncing: VFS: Unable to mount root fs' \
        'ntfs3: /dev/sda3: volume is dirty, mount refused'; do
        : > "$LEDGER"
        passthrough_scan "$line"
        [ "$status" -eq 0 ]
        [[ "$output" == *"OK=false"* ]]
        [[ "$output" != *aborted* ]]
        [[ "$output" != *::warning::* ]]
        [ "$(wc -l < "$LEDGER")" -eq 1 ]
        grep -qF "$line" "$LEDGER"
    done
}

@test "an unwritable artifact folder does not hide the boot failure" {
    passthrough_scan 'kernel BUG at mm/slub.c:1!' "$BATS_TEST_TMPDIR/missing"
    [ "$status" -eq 0 ]
    [[ "$output" == *"OK=false"* ]]
    [[ "$output" != *aborted* ]]
    [ "$(wc -l < "$LEDGER")" -eq 1 ]
    grep -qF 'kernel BUG at mm/slub.c:1!' "$LEDGER"
}

@test "the named boot lines are distinct, few, short, clean and redacted" {
    long=$(printf 'x%.0s' $(seq 1 500))
    text=$'\e[1;31mkernel BUG at a.c:1!\e[0m\a 100% wootc-test-123!\r
kernel BUG at a.c:1! 100% wootc-test-123!
kernel BUG at b.c:2! '"$long"$'
healthy
kernel BUG at c.c:3!
kernel BUG at d.c:4!'
    run wootc_boot_fatal_summary "$text" "$(fatal_re)"
    [ "$status" -eq 0 ]
    [ "${#lines[@]}" -eq 1 ]
    # The ledger's reader escapes "%"; this function must not.
    [[ "$output" == 'kernel BUG at a.c:1! 100% (removed) | kernel BUG at b.c:2! x'*' | kernel BUG at c.c:3!' ]]
    [[ "$output" != *[[:cntrl:]]* ]]
    [ "${#output}" -lt 320 ]
    fail "$output"
    run wootc_report_failure 1
    [[ "$output" == *'100%25 (removed)'* ]]
    [[ "$output" != *'%2525'* ]]
}

@test "cleaning boot text removes whole escapes and keeps the visible text" {
    run wootc_clean_boot_text < <(printf '\e]0;title\a\e[1;2HAbc\e(B Def\r\n\e]8;;u\e\\link\e[m\303\251\tEnd\n')
    [ "${lines[0]}" = 'Abc Def' ]
    [ "${lines[1]}" = 'link End' ]
}

@test "text without a fatal line gives an empty summary and no error" {
    run bash -c 'set -Eeuo pipefail
        source "$1"
        trap "echo aborted" ERR
        wootc_boot_fatal_summary "healthy boot" "kernel BUG at"
        wootc_serial_matches "healthy boot" "kernel BUG at"
        wootc_boot_fatal_context "healthy boot" "kernel BUG at"
        wootc_boot_trace_summary "healthy boot"' _ "$REPO_ROOT/tests/e2e/lib/result-runner.sh"
    [ "$status" -eq 0 ]
    [ -z "$output" ]
}

@test "OEM payload transfers retry and report instead of aborting silently" {
    # An unguarded qga_call in the payload loop returned non-zero straight into
    # `set -e`, killing the run with NO message — the entire win10 axis in run
    # 30230608430 (8 cells) died there, in "Refreshing OEM payload", seconds
    # after QGA came up. The restore path holds C:\OEM open, so a first-attempt
    # failure is expected, not exceptional.
    grep -q 'OEM payload write failed for' "$E2E"
    grep -q 'Could not transfer OEM payload file to the guest' "$E2E"
    # And the caller states a verdict rather than relying on set -e.
    grep -q 'qga_sync_oem || { fail "Cannot proceed' "$E2E"
}

@test "a non-matching grep in a checked assignment cannot abort the run" {
    # Under `set -o pipefail` a grep that matches NOTHING fails its pipeline, so
    # `X=$(... | grep ... )` aborts under set -e. Every instance of this sat in a
    # check whose whole purpose was to detect ABSENCE, so the one case each
    # existed to catch was the one case it could not report:
    #   - ATTACHED=   explains why Phase 2 emergency-shelled (it aborted instead)
    #   - PHASE2_PROOF= the hard gate's "NO proof of life" branch was unreachable
    #   - GUEST_CPU=   the "NO QEMU process — the guest is gone" branch likewise
    run bash -c 'set -euo pipefail; X=$(printf "nope\n" | grep -a "needle" | tail -1); echo reached'
    [ "$status" -ne 0 ]
    run bash -c 'set -euo pipefail; X=$(printf "nope\n" | grep -a "needle" | tail -1 || true); echo "reached:[$X]"'
    [ "$status" -eq 0 ]
    # No assignment in the harness may pipe through grep without a guard.
    run awk '/^[^#]*[A-Za-z_]+=\$\(/{buf=$0; while (buf !~ /\)$/ && (getline nxt)>0) buf=buf" "nxt; if (buf ~ /grep/ && buf !~ /\|\| true/) print}' "$E2E"
    [ -z "$output" ]
}

@test "a probe for something absent cannot print a [FAIL] that aborted nothing" {
    # -E propagates the ERR trap into command substitutions, so under pipefail
    # an optional probe whose first stage legitimately fails still prints
    #     [FAIL] run-e2e.sh aborted: awk '/inet /{...}' (exit 1)
    # while the run carries on. That happened on every hosted cell (no
    # tailscale0) — run 30707067821 — and the matrix takes the LAST [FAIL] as
    # the verdict, so on a silent failure this becomes the recorded reason.
    run bash -c 'set -Eeuo pipefail
        trap "printf \"[FAIL] aborted: %s\n\" \"\$BASH_COMMAND\" >&2" ERR
        for x in $(ip -4 addr show nosuchdev0 2>/dev/null | awk "{print \$2}"); do :; done
        echo done'
    [[ "$output" == *"[FAIL]"* ]]   # the shape being guarded against

    # The mirror probe is the instance that shipped it; both of its optional
    # `ip` calls must be guarded, in code and not merely in a comment.
    for probe in 'addr show tailscale0' 'route get 1\.1\.1\.1'; do
        run grep -cE "^[^#]*ip -4 $probe.*\|\| true" "$E2E"
        [ "$output" -ge 1 ]
    done
}

@test "log helpers do not mangle Windows paths" {
    # `echo -e` interprets escapes in the MESSAGE, so C:\OEM\run-wootc-e2e.ps1
    # printed as C:\OEMun-wootc-e2e.ps1 (\r became a carriage return) in the one
    # place it mattered — the line naming the file that could not be
    # transferred. \t, \n and \b corrupt just as silently.
    run bash -c 'RED="\033[0;31m"; NC="\033[0m"; printf "%b[FAIL]%b %s\n" "$RED" "$NC" "C:\OEM\run-wootc-e2e.ps1"'
    [[ "$output" == *'C:\OEM\run-wootc-e2e.ps1'* ]]
    # No helper may use `echo -e` with the message in the format position.
    run grep -nE '^(fail|warn|info|pass|step)\(\) \{[^}]*echo -e' "$E2E"
    [ -z "$output" ]
}

@test "a locked OEM payload file is force-replaced, not just unheld" {
    # Killing holders is not enough on the restore path: the file carries the
    # PRIME image's attributes/ACLs and the write still fails "Access is
    # denied". el10-gnome-win10pro burned all three attempts on
    # run-wootc-e2e.ps1 with holder-killing alone.
    grep -q 'attrib -r -s -h' "$E2E"
    grep -q 'takeown /f' "$E2E"
    # ...and the force-replace must be inside the payload retry, not only in the
    # config refresh that already had it.
    retry_line=$(grep -n 'OEM payload write failed for' "$E2E" | head -1 | cut -d: -f1)
    forced=$(awk -v s="$retry_line" 'NR>s && NR<s+15 && /takeown \/f/{print NR; exit}' "$E2E")
    [ -n "$forced" ]
}

@test "the serial arms the deployer-death detector, not just the heartbeat" {
    # Heartbeats fire only after the serial goes quiet, so a fisherman that
    # started and died between samples was never "seen" — the detector stayed
    # disarmed and the run waited out its full 90-minute budget. dakota did this
    # twice: serial showed "[fisherman] version: dev" at t=690s and its last
    # output at t=1124s while every heartbeat said fisherman=absent.
    grep -q "FISHERMAN_SEEN=true" "$E2E"
    # It must be armed from the serial scan as well as the heartbeat.
    run grep -c 'FISHERMAN_SEEN=true' "$E2E"
    [ "$output" -ge 2 ]
    grep -q "grep -qa '\\\\\[fisherman\\\\\]'" "$E2E"
}

@test "an unreachable Phase-2 agent is inconclusive, not proof of data loss" {
    # The North Star assertion and its diagnostic BOTH travel through QGA into
    # Phase-2 Linux. fedora-gnome-win11pro recorded "User data NOT visible" with
    # a completely EMPTY diagnostic block — every layer line blank, the
    # signature of an exec that never ran rather than a bridge that bound
    # nothing. Silence from the agent must not be read as absence of the file.
    grep -q 'WOOTC_AGENT_OK' "$E2E"
    grep -q 'the Phase-2 guest agent never answered, so the bridge was NOT measured' "$E2E"
    grep -q 'INCONCLUSIVE check, not proof of data loss' "$E2E"
    # The probe must precede the verdict.
    probe=$(grep -n 'USERDATA_PROBE=' "$E2E" | head -1 | cut -d: -f1)
    verdict=$(grep -n 'fail "User data NOT visible in Phase 2' "$E2E" | head -1 | cut -d: -f1)
    [ "$probe" -lt "$verdict" ]
}

@test "drive mode can only install the image the directive named" {
    # False-green class: with the requested image gated out of the catalog,
    # the drive loop used to fill the form and click Install on the DEFAULT
    # selection — a full E2E then went green against the wrong distribution
    # while .passed recorded the requested one (run 32581422435: "bazzite"
    # installed bluefin-lts; every image-agnostic assertion passed). Three
    # layers now close it:
    # 1. The drive loop refuses to click Install on a selection mismatch...
    grep -q 'ImageMismatch = true' shell/Wootc.Shell.Core/ConsumerConfiguration.cs
    # 2. ...reports the mismatch so the harness can see it...
    grep -q 'ImageMismatch' shell/Wootc.Shell.Core/ConsumerConfiguration.cs
    # ...and the harness fails FAST with both refs instead of timing out.
    # The scenario consumes a validated field; text in hint/error cannot
    # impersonate it. The actual consumer/parser countercontrols execute below.
    grep -q 'json.load(sys.stdin)\["imageMismatch"\] is True' tests/e2e/run-e2e.sh
    grep -q 'Drive mode cannot select the requested image' tests/e2e/run-e2e.sh
    # 3. Drive mode un-gates experimental images (the harness exists to test
    # images BEFORE they are green), so the requested card is selectable.
    grep -q 'WOOTC_E2E_DRIVE' app/app.go
}

@test "flake auto-retry: only harness-classified flakes are ever rerun" {
    # Two failure families are infrastructure losing the EVIDENCE channel,
    # not the product failing: QGA going deaf mid-run (#220) and the QEMU
    # serial feed freezing while the guest keeps working (aurora
    # 32631919777). Those — and ONLY those — earn one automated rerun.
    # The day this landed, two real bugs (#263 cert ordering, #264 firmware
    # boot-order leak) wore flake-shaped symptoms; an unclassified red must
    # therefore never be retried, and a retry is a fresh full run, never a
    # weakened gate.
    local E2E=tests/e2e/run-e2e.sh HOSTED=../.github/workflows/windows-e2e-hosted.yml GUI=../.github/workflows/windows-e2e-gui.yml LEDGER=../.github/workflows/windows-soak-ledger.yml
    # 1. The classifier writes a machine-readable verdict; stale verdicts
    #    from a previous run are cleared before this run can fail.
    grep -q 'note_flake()' "$E2E"
    grep -q 'flake-verdict.txt' "$E2E"
    grep -q 'rm -f "\$STORAGE_DIR/flake-verdict.txt"' "$E2E"
    # 2. Exactly the two known signatures, each behind its discriminator:
    #    qga-channel-lost only when QGA does NOT answer (a stall with a live
    #    channel is the installer's fault), serial-feed-lost only when dracut
    #    output proves the deployer's userspace was alive on the dead feed.
    grep -q 'note_flake "qga-channel-lost"' "$REPO_ROOT/tests/e2e/lib/qga-transport.sh"
    grep -B3 'note_flake "qga-channel-lost"' "$REPO_ROOT/tests/e2e/lib/qga-transport.sh" | grep -q 'QGA does NOT answer ping'
    grep -q 'note_flake "serial-feed-lost"' "$E2E"
    grep -B2 'note_flake "serial-feed-lost"' "$E2E" | grep -q "grep -aq 'dracut-initqueue'"
    # 3. The reusable workflow surfaces the verdict as an output...
    grep -q 'flake_verdict' "$HOSTED"
    grep -q 'steps.flake.outputs.verdict' "$HOSTED"
    # 4. ...and only a first, RED attempt is ever classified for a rerun.
    #    The E2E workflow never dispatches itself. The classifier has its own
    #    tests: .github/scripts/test_e2e_rerun.py.
    grep -qF '["failure", "timed_out"]' "$LEDGER"
    grep -q 'workflow_run.run_attempt == 1' "$LEDGER"
    ! grep -q 'gh workflow run' "$GUI"
    # 5. The green-only publish gate is untouched — retries never publish red.
    grep -q 'name .passed' tests/e2e/publish-visual.sh
}

@test "the North Star read polls the bridge, it does not race it" {
    # The user-data bridge is a boot-time SERVICE: on dakota (run
    # 32700041245) wootc-passthrough finished its binds 94 seconds after the
    # root was reached (its cloud-provider scan runs first), and the old
    # single-shot read declared the North Star failed while its own
    # diagnostic printed the completed Documents bind. The read must retry
    # under a deadline; the agent-answered gate and the layered diagnostic
    # stay as they were.
    local E2E=tests/e2e/run-e2e.sh
    grep -q '_ud_deadline=$(deadline_in 120)' "$E2E"
    grep -B10 'cat.*USERDATA_PATH' "$E2E" | grep -q 'while ! past_deadline "$_ud_deadline"'
    grep -q 'WOOTC_AGENT_OK' "$E2E"
    grep -q 'User data NOT visible in Phase 2' "$E2E"
}

@test "the agent-answered gate is re-asked across the poll window, not one shot" {
    # bazzite-deck (run 38832644743) recorded "the Phase-2 guest agent never
    # answered" from a single probe taken the moment the passthrough scan
    # ended. An agent that starts later in the window answered too; the gate
    # must keep asking inside the same bounded loop, and a silent agent must
    # leave the serial's view of it in the job log.
    local E2E=tests/e2e/run-e2e.sh
    loop=$(sed -n '/^while ! past_deadline "\$_ud_deadline"; do/,/^done/p' "$E2E")
    printf '%s\n' "$loop" | grep -q "USERDATA_PROBE=\$(WOOTC_QGA_CALL_TIMEOUT=10 qga_call exec /bin/sh -c 'echo WOOTC_AGENT_OK'"
    grep -A12 'Fix the agent in Phase 2' "$E2E" | grep -q "qemu-guest-agent|guest_agent|virtio.ports"
}

@test "deployer serial lines prove the deployer started; firmware and Windows lines do not" {
    # Run 38839917797 (bazzite-deck): fisherman ran at t=385s with no [wootc]
    # line before the 10-minute deployer-start deadline. Run 44733595826
    # (release gate): the deployer printed its phase events from t=7s and sat
    # in registry-preflight past 10 minutes. Both were failed as "Deployer did
    # NOT start" while the deployer was running.
    local E2E=tests/e2e/run-e2e.sh re
    re=$(sed -n "s/^DEPLOYER_START_RE='\(.*\)'$/\1/p" "$E2E")
    [ -n "$re" ]
    # The startup guard and the monitor loop must both use it.
    grep -qF "grep -aqE \"\$DEPLOYER_START_RE\"; then" "$E2E"
    grep -qF "grep -aqE \"\$DEPLOYER_START_RE\" && { DEPLOYER_STARTED=true" "$E2E"
    # Lines verbatim from those runs' serial logs.
    printf '%s\n' '[   23.740805] dracut-initqueue[467]: {"timestamp":"2026-11-20T12:59:17Z","attemptId":"21426afd-566f-4b28-8e68-c471221015c1","phase":"registry-preflight","event":"phase_start","duration_ms":0,"error_code":""}' \
        | grep -aqE "$re"
    printf '%s\n' '[  185.332657] dracut-initqueue[1948]: [fisherman] version: dev' | grep -aqE "$re"
    printf '%s\n' '[  812.968262] dracut-initqueue[462]: [wootc]   MOK: not requested; skipping' | grep -aqE "$re"
    # Firmware, the deployer kernel's own dracut output and Windows OEM
    # markers are not the deployer running.
    run grep -aqE "$re" <<'EOF'
BdsDxe: starting Boot0005 "wootc" from HD(1,GPT,646B5A27-5CF0-49D8-94D1-E594DB642A72,0x800,0x100000)/\EFI\fedora\shimx64.efi
[    4.199160] dracut-initqueue[530]:     sda    disk   80G
[wootc-oem] Setup started
EOF
    [ "$status" -ne 0 ]
}

# Runs the deploy monitor's own check of the serial chunk $1 under the
# harness's shell options. Prints FATAL=<DEPLOYER_FATAL_SEEN> and NEXT when the
# loop would go on.
deploy_monitor_scan() {
    sed -n '/^        if echo "$NEW_OUTPUT" | grep -qE "fatal|panic|/,/^        fi$/p' "$E2E" > "$BATS_TEST_TMPDIR/scan.sh"
    [ -s "$BATS_TEST_TMPDIR/scan.sh" ]
    printf '%s' "$1" > "$BATS_TEST_TMPDIR/serial"
    SERIAL="$BATS_TEST_TMPDIR/serial" \
        WOOTC_FAILURE_LEDGER="$LEDGER" WOOTC_RESULT_LEDGER="$WOOTC_RESULT_LEDGER" \
        RUN_ID="$RUN_ID" LIB="$REPO_ROOT/tests/e2e/lib" SCAN="$BATS_TEST_TMPDIR/scan.sh" \
        run bash -c 'set -Eeuo pipefail
            RED="" GREEN="" YELLOW="" NC="" DEPLOYER_FATAL_SEEN=false
            source "$LIB/results.sh"
            source "$LIB/result-runner.sh"
            trap '"'"'wootc_report_abort "$?" "$BASH_COMMAND"'"'"' ERR
            NEW_OUTPUT=$(cat "$SERIAL")
            for _ in 1; do
                source "$SCAN"
                echo NEXT
            done
            echo "FATAL=$DEPLOYER_FATAL_SEEN"'
}

@test "the deployer failure names the first matching serial line, clean and capped" {
    local long
    long=$(printf 'x%.0s' {1..900})
    deploy_monitor_scan $'healthy\n[    9.1] [wootc]   [WARN] bundle rejected: reason-one\r\n\e[1;31m[   10.5]\e[0m [wootc]   [FAIL] \x01first\xff '"$long"$'\r\n[   11.0] [FAIL] second\r\n'
    [ "$status" -eq 0 ]
    [[ "$output" == *"FATAL=true"* ]]
    [[ "$output" != *NEXT* ]]
    [[ "$output" != *aborted* ]]
    [ "$(wc -l < "$LEDGER")" -eq 1 ]
    grep -qF '[   10.5] [wootc]   [FAIL] first xxx' "$LEDGER"
    ! grep -q second "$LEDGER"
    ! LC_ALL=C grep -q '[^ -~]' "$LEDGER"
    [ "$(wc -c < "$LEDGER")" -le 330 ]
    # Every matching line, and why a bundle was rejected, stay in the log.
    [[ "$output" == *"[FAIL] second"* ]]
    [[ "$output" == *"reason-one"* ]]
}

@test "a serial chunk without a deployer error does not end the monitor" {
    deploy_monitor_scan $'[wootc] [PASS] fine\n[wootc] [WARN] bundle rejected: metadata\n'
    [ "$status" -eq 0 ]
    [[ "$output" == *NEXT* ]]
    [[ "$output" == *"FATAL=false"* ]]
    [ ! -s "$LEDGER" ]
    # The excerpt itself must not abort either when nothing matches.
    run bash -c 'set -Eeuo pipefail; source "$1"; x=$(wootc_first_serial_match healthy "fatal|panic"); echo "[$x]"' _ \
        "$REPO_ROOT/tests/e2e/lib/result-runner.sh"
    [ "$status" -eq 0 ]
    [ "$output" = "[]" ]
}
