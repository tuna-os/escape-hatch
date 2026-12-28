#!/usr/bin/env bats

@test "native move summary accepts measured fields and rejects absent or malformed records" {
    run python3 - "$BATS_TEST_DIRNAME/../../payload/migration/wootc-go-native-gui" "$BATS_TEST_TMPDIR" <<'PY'
import importlib.machinery, importlib.util, json, pathlib, sys
loader = importlib.machinery.SourceFileLoader('native_gui', sys.argv[1])
spec = importlib.util.spec_from_loader(loader.name, loader)
module = importlib.util.module_from_spec(spec)
loader.exec_module(module)
path = pathlib.Path(sys.argv[2]) / 'summary.json'
assert module.firstboot_summary(path) is None
record = dict(kernel='6.12.1', sourceImageRef='ghcr.io/tuna-os/yellowfin:gnome',
              imageDigest='sha256:' + 'a'*64, writtenAt='2026-09-27T05:00:00Z',
              boundFolders=3, matchedUsers=1)
path.write_text(json.dumps(record))
assert module.firstboot_summary(path) == record
text = module.firstboot_summary_text(record)
assert 'Verified boot before this move' in text and '6.12.1' in text and '3 connected folders' in text
for broken in ({}, dict(record, boundFolders=-1), dict(record, matchedUsers=True), dict(record, imageDigest='')):
    path.write_text(json.dumps(broken))
    assert module.firstboot_summary(path) is None, broken
path.write_text('{' * 8193)
assert module.firstboot_summary(path) is None
PY
    [ "$status" -eq 0 ]
}

@test "E2E compares product firstboot record to current observed Linux facts" {
    # The comparison itself is tested in test_firstboot_record_check.py.
    local runner="$BATS_TEST_DIRNAME/../e2e/run-e2e.sh"
    local check="$BATS_TEST_DIRNAME/../e2e/lib/firstboot_record_check.py"
    grep -q 'python3 -c "$(cat "$SCRIPT_DIR/lib/firstboot_record_check.py")"' "$runner"
    grep -q 'current = module.collect(HOST)' "$check"
    grep -q 'wootc_firstboot_evidence.py' "$check"
    grep -q 'Installed Linux first-boot record is absent, incomplete or differs from this boot' "$runner"
}

# The runner's own block that judges the record, with only the guest stubbed.
record_section() {
    SCRIPT_DIR="$BATS_TEST_DIRNAME/../e2e"
    ARTIFACT_DIR="$BATS_TEST_TMPDIR"
    source "$SCRIPT_DIR/lib/result-runner.sh"
    P2_FIRST_BOOT_ID=oldest
    pass() { echo "PASS $*"; }
    fail() { echo "FAIL $*"; }
    native_proof_capture_linux() { :; }
    eval "$(sed -n '/^FIRSTBOOT_RECORD_FILE=/,/^fi$/p' "$SCRIPT_DIR/run-e2e.sh")"
    echo "expected=$P2_FIRST_BOOT_ID"
}

@test "a refused first-boot record names its reason in the failure itself" {
    qga_call() { printf 'Traceback (most recent call last):\nValueError: fixture reason\n\n' >&2; return 1; }
    run record_section
    [ "$status" -eq 0 ]
    grep -q '^FAIL .*ValueError: fixture reason$' <<<"$output"
    grep -qx 'expected=oldest' <<<"$output"
}

@test "the Windows check expects the boot that the Linux check found measured" {
    qga_call() { echo '{"firstBootId": "measured"}'; }
    run record_section
    [ "$status" -eq 0 ]
    grep -qx 'expected=measured' <<<"$output"
    qga_call() { echo 'not json'; }
    run record_section
    grep -qx 'expected=oldest' <<<"$output"
}

# A guest whose record check names a failed unit. The journal query prints
# $JOURNAL and returns $JOURNAL_RC.
failed_unit_guest() {
    qga_call() {
        if [ "$2" = /usr/bin/python3 ]; then
            echo 'ValueError: wootc units failed: wootc-esp-sync.service (in the running boot)' >&2
            return 1
        fi
        printf '%s\n' "$*" > "$BATS_TEST_TMPDIR/query"
        printf '%s' "$JOURNAL"
        [ "${JOURNAL_RC:-0}" -eq 0 ] || { echo 'guest-exec timed out' >&2; return "$JOURNAL_RC"; }
    }
}

# The one annotation in $output; the first failure is unchanged and before it.
refusal_annotation() {
    [ "$(grep -c '^::error::' <<<"$output")" -eq 1 ]
    grep -q '^FAIL .*: ValueError: wootc units failed: wootc-esp-sync.service (in the running boot)$' <<<"$output"
    [ "$(grep -n '^FAIL ' <<<"$output" | cut -d: -f1)" -lt "$(grep -n '^::error::' <<<"$output" | cut -d: -f1)" ]
    grep -qx 'expected=oldest' <<<"$output"
    grep '^::error::' <<<"$output"
}

@test "a failed wootc unit puts the ESP sync refusals and their boots in one annotation" {
    JOURNAL='--- previous boot ---
[   80.1] bazzite wootc-esp-sync[90]: [wootc-esp-control] refusing refresh: reason A 100%
[   80.2] bazzite wootc-esp-sync[90]: [wootc-esp-sync] signed chain NOT refreshed; outcome A
--- this boot ---
[    9.0] bazzite wootc-esp-sync[70]: [wootc-esp-sync] signed chain NOT refreshed; outcome B
[    9.1] bazzite wootc-esp-sync[70]: [wootc-esp-control] refusing refresh: reason A 100%
[    9.2] bazzite wootc-esp-sync[70]: [wootc-esp-control] refusing refresh: reason B
[    9.3] bazzite wootc-esp-sync[70]: [wootc-esp-control] refusing refresh: reason B
--- unit state ---
Id=wootc-esp-sync.service
Result=exit-code
ExecMainStatus=1
'
    failed_unit_guest
    run record_section
    [ "$status" -eq 0 ]
    line=$(refusal_annotation)
    for text in 'previous boot and this boot: .*reason A 100%25' 'this boot: .*reason B' \
        'previous boot: .*outcome A' 'this boot: .*outcome B'; do
        grep -q "$text" <<<"$line"
    done
    for text in 'reason A' 'reason B' 'outcome A' 'outcome B'; do
        [ "$(grep -o "$text" <<<"$line" | wc -l)" -eq 1 ]
    done
    # Controller refusals first.
    grep -q 'reason B.*outcome A' <<<"$line"
    for text in 'journalctl -b -1 ' 'journalctl -b ' '-u wootc-esp-sync ' '-u wootc-esp-sync-shutdown '; do
        grep -qF -- "$text" "$BATS_TEST_TMPDIR/query"
    done
    [ "$(cat "$BATS_TEST_TMPDIR/esp-sync-refusal.log")" = "${JOURNAL%$'\n'}" ]
}

@test "a long refusal is bounded in the annotation and whole in the artifact" {
    JOURNAL="--- this boot ---
[wootc-esp-control] refusing refresh: $(printf 'x%.0s' $(seq 1 4000))
"
    failed_unit_guest
    run record_section
    line=$(refusal_annotation)
    [ "${#line}" -lt 1700 ]
    [ "$(wc -c < "$BATS_TEST_TMPDIR/esp-sync-refusal.log")" -gt 4000 ]
}

@test "without a refusal line the annotation has the unit result and its last journal lines" {
    JOURNAL='--- previous boot ---
-- No entries --
--- this boot ---
[    9.0] bazzite wootc-esp-sync[70]: fixture shell error
[    9.1] bazzite systemd[1]: wootc-esp-sync.service: Failed with result
--- unit state ---
Id=wootc-esp-sync.service
Result=exit-code
ExecMainStatus=7
'
    failed_unit_guest
    run record_section
    [ "$status" -eq 0 ]
    line=$(refusal_annotation)
    for text in 'no refusal' 'Result=exit-code' 'ExecMainStatus=7' 'fixture shell error'; do
        grep -q "$text" <<<"$line"
    done
}

@test "a failed ESP sync journal query keeps the run and the first failure" {
    JOURNAL='' JOURNAL_RC=124
    failed_unit_guest
    set_e_section() { set -Eeuo pipefail; trap 'echo ABORT' ERR; record_section; }
    run set_e_section
    [ "$status" -eq 0 ]
    line=$(refusal_annotation)
    grep -q '124.*guest-exec timed out' <<<"$line"
    [ "$(grep -c ABORT <<<"$output" || true)" -eq 0 ]
}

@test "a refused record without a failed wootc unit asks for no ESP sync journal" {
    qga_call() {
        echo call >> "$BATS_TEST_TMPDIR/calls"
        echo 'ValueError: persisted firstboot record differs from current boot: image' >&2
        return 1
    }
    run record_section
    [ "$status" -eq 0 ]
    [ "$(grep -c '^::error::' <<<"$output" || true)" -eq 0 ]
    [ "$(wc -l < "$BATS_TEST_TMPDIR/calls")" -eq 1 ]
}

# The same block with the runner's real fail() and shell options, and the
# diagnostics $DIAG that it captured before. $STDERR is what the check prints.
ledger_section() {
    set -Eeuo pipefail
    trap 'echo ABORT' ERR
    SCRIPT_DIR="$BATS_TEST_DIRNAME/../e2e"
    ARTIFACT_DIR="$BATS_TEST_TMPDIR"
    RED="" GREEN="" YELLOW="" NC="" RUN_ID=test-run
    WOOTC_FAILURE_LEDGER="$BATS_TEST_TMPDIR/ledger"
    WOOTC_RESULT_LEDGER="$BATS_TEST_TMPDIR/results.jsonl"
    : > "$WOOTC_FAILURE_LEDGER"
    source "$SCRIPT_DIR/lib/results.sh"
    source "$SCRIPT_DIR/lib/result-runner.sh"
    wootc_result_init "$WOOTC_RESULT_LEDGER" "$RUN_ID" full-cycle
    P2_FIRST_BOOT_ID=oldest
    FIRSTBOOT_DIAG="$DIAG"
    qga_call() { [ "$2" != /usr/bin/python3 ] || { printf '%s' "$STDERR" >&2; return 1; }; }
    eval "$(sed -n '/^FIRSTBOOT_RECORD_FILE=/,/^fi$/p' "$SCRIPT_DIR/run-e2e.sh")"
    echo section-finished
}

# The section recorded one failure, as one clean line of bounded length. The
# part after the fixed sentence is in $reason.
ledger_reason() {
    [ "$status" -eq 0 ]
    grep -qx section-finished <<<"$output"
    [ "$(grep -c ABORT <<<"$output" || true)" -eq 0 ]
    [ "$(wc -l < "$BATS_TEST_TMPDIR/ledger")" -eq 1 ]
    local entry sentence='Installed Linux first-boot record is absent, incomplete or differs from this boot'
    entry=$(cat "$BATS_TEST_TMPDIR/ledger")
    [ "${entry#"$sentence"}" != "$entry" ]
    reason="${entry#"$sentence"}"
    [ "$(LC_ALL=C tr -d '\040-\176' <<<"$reason" | wc -c)" -eq 1 ]
    [ "${#reason}" -le 410 ]
}

# FIRSTBOOT_DIAG of run-e2e.sh: $1 unit result, $2 its journal, $3 the ESP sync
# journal. The JSON files end without a newline, as they can on the volume.
firstboot_diag() {
    printf 'LoadState=loaded\nActiveState=failed\nResult=%s\nExecMainStatus=1\n' "$1"
    printf -- '--- unit status ---\nDec 24 02:00:00 host wootc-firstboot-evidence[9]: [wootc-firstboot] ERROR: from the status section\n'
    printf -- '--- unit journal ---\n%s\n' "$2"
    printf -- '--- lifecycle state ---\n{"state": "deployed"}--- firstboot marker ---\n{"schema": 1}'
    printf -- '--- esp-sync unit (runs the ESP controller every Phase-2 boot) ---\nActiveState=failed\nResult=esp-result\n%s\n' "$3"
    printf -- '--- loop backing files ---\n/sys/block/loop1/loop/backing_file=/wootc/disks/root.disk'
}

ESP_JOURNAL='Dec 24 02:00:01 host wootc-esp-sync[70]: [wootc-esp-control] refusing refresh: reason one
Dec 24 02:00:02 host wootc-esp-sync[70]: [wootc-esp-control] refusing refresh: reason two
Dec 24 02:00:03 host wootc-esp-sync[70]: [wootc-esp-sync] signed chain NOT refreshed; outcome
Dec 24 02:00:04 host systemd[1]: wootc-esp-sync.service: Failed with result esp-exit.'

@test "the ledger names the exception of the first-boot record check" {
    STDERR=$'Traceback (most recent call last):\n  File "<string>", line 1\nValueError: fixture reason\r\n\n'
    DIAG=$(firstboot_diag success 'Dec 24 02:00:00 host wootc-firstboot-evidence[9]: [wootc-firstboot] phase: firstboot-evidence' "$ESP_JOURNAL")
    run ledger_section
    ledger_reason
    [ "$reason" = ': ValueError: fixture reason' ]
}

@test "a missing record also names why the product unit did not write it" {
    STDERR=$'Traceback (most recent call last):\nFileNotFoundError: [Errno 2] no record\n'
    DIAG=$(firstboot_diag exit-code 'Dec 24 02:00:00 host wootc-firstboot-evidence[9]: first-boot evidence unavailable: earlier cause
Dec 24 02:00:01 host wootc-firstboot-evidence[9]: first-boot evidence unavailable: sysroot cause
Dec 24 02:00:01 host wootc-firstboot-evidence[8]: [wootc-firstboot] ERROR: generic follow-up
Dec 24 02:00:02 host systemd[1]: wootc-firstboot-evidence.service: Failed with result exit-code.' "$ESP_JOURNAL")
    run ledger_section
    ledger_reason
    for text in '^: FileNotFoundError: \[Errno 2\] no record; ' 'Result=exit-code' 'sysroot cause'; do
        grep -q "$text" <<<"$reason"
    done
    # Not an earlier attempt, the line that only follows the cause, the status
    # section or the ESP sync.
    for text in 'earlier cause' 'generic follow-up' 'status section' 'reason two' 'esp-result' 'Dec 24'; do
        [ "$(grep -c "$text" <<<"$reason" || true)" -eq 0 ]
    done
}

@test "an ERROR line of the product unit is its reason when no exception came with it" {
    STDERR=''
    DIAG=$(firstboot_diag exit-code 'Dec 24 02:00:01 host wootc-firstboot-evidence[9]: first-boot evidence unavailable: earlier cause
Dec 24 02:00:02 host wootc-firstboot-evidence[8]: [wootc-firstboot] phase: firstboot-evidence
Dec 24 02:00:03 host wootc-firstboot-evidence[8]: [wootc-firstboot] ERROR: host not mounted' "$ESP_JOURNAL")
    run ledger_section
    ledger_reason
    grep -q 'Result=exit-code.*ERROR: host not mounted$' <<<"$reason"
    [ "$(grep -c 'earlier cause' <<<"$reason" || true)" -eq 0 ]
}

@test "a failed wootc unit adds the last ESP sync error to the ledger" {
    STDERR=$'ValueError: wootc units failed: wootc-esp-sync.service (in the running boot)\n'
    DIAG=$(firstboot_diag success '-- No entries --' "$ESP_JOURNAL")
    run ledger_section
    ledger_reason
    grep -q 'wootc-esp-sync.service (in the running boot); .*reason two$' <<<"$reason"
    [ "$(grep -c 'reason one' <<<"$reason" || true)" -eq 0 ]
    # Without a refusal: the last error line, not systemd's own.
    DIAG=$(firstboot_diag success '-- No entries --' 'Dec 24 02:00:01 host wootc-esp-sync[70]: cp: cannot stat fixture
Dec 24 02:00:04 host systemd[1]: wootc-esp-sync.service: Failed with result esp-exit.')
    run ledger_section
    ledger_reason
    grep -q 'cannot stat fixture$' <<<"$reason"
}

@test "without any reason the ledger has the plain sentence and the run goes on" {
    STDERR='' DIAG=''
    run ledger_section
    ledger_reason
    [ -z "$reason" ]
    # The function itself, with no arguments at all.
    source "$BATS_TEST_DIRNAME/../e2e/lib/result-runner.sh"
    run wootc_firstboot_record_reason
    [ "$status" -eq 0 ]
    [ -z "$output" ]
}

@test "a long reason with control characters is one bounded line that keeps both parts" {
    local long
    long=$(printf 'x%.0s' $(seq 1 3000))
    STDERR=$'first\r\nsecond line\nValueError: start \e[31mred\e[0m\ttab\a '"$long"$'\r\n\r\n'
    DIAG=$(firstboot_diag exit-code "Dec 24 02:00:01 host wootc-firstboot-evidence[9]: first-boot evidence unavailable: unit cause $long"$'\r' '')
    run ledger_section
    ledger_reason
    grep -q '^: ValueError: start red tab x' <<<"$reason"
    grep -q 'Result=exit-code.*unit cause' <<<"$reason"
    # The console still has the whole text.
    grep -q "$long" <<<"$output"
}
