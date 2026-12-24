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
