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
