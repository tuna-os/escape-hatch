#!/usr/bin/env bats
# deploy.sh runs under `set -e`: a call to a helper it never defines
# ("command not found") aborts the deploy instead of logging. Two
# best-effort branches once called an undefined `warn`.

DEPLOY="$BATS_TEST_DIRNAME/../../payload/deployer/deploy.sh"

@test "deploy.sh calls only the log helpers it defines" {
    defined=$(grep -oE '^[a-z_]+\(\) *\{' "$DEPLOY" | sed 's/().*//' | sort -u)
    for helper in warn info warning debug; do
        if grep -qE "^[[:space:]]*${helper}[[:space:]]+\"" "$DEPLOY"; then
            printf '%s\n' "$defined" | grep -qx "$helper" ||
                { echo "deploy.sh calls undefined helper '$helper'"; return 1; }
        fi
    done
}

# A key in <volume>/wootc/install/debug_authorized_keys gives root on the
# installed system through SSH. The file is on the Windows volume, so a
# normal install must not read it. A debug run and an observed run do.
staged_key() {
    local fn
    fn=$(sed -n '/^staged_debug_ssh_key()/,/^}/p' "$DEPLOY")
    [ -n "$fn" ] || return 1
    printf 'not a key\nssh-ed25519 AAAAfirst one\nssh-ed25519 AAAAsecond two\n' >"$BATS_TEST_TMPDIR/keys"
    WOOTC_OBSERVED="$1" DEBUG="$2" bash -c "log() { printf 'LOG %s\n' \"\$*\"; }
$fn
staged_debug_ssh_key '$BATS_TEST_TMPDIR/${3:-keys}'" 2>"$BATS_TEST_TMPDIR/stderr"
}

@test "a normal install ignores a staged debug SSH key and says so" {
    run staged_key "" ""
    [ "$status" -eq 0 ]
    [ -z "$output" ]
    grep -q '^LOG ' "$BATS_TEST_TMPDIR/stderr"
}

@test "a debug run and an observed run take the first staged debug SSH key" {
    run staged_key "" 1
    [ "$status" -eq 0 ]
    [ "$output" = "ssh-ed25519 AAAAfirst one" ]
    run staged_key 1 ""
    [ "$status" -eq 0 ]
    [ "$output" = "ssh-ed25519 AAAAfirst one" ]
}

@test "no staged debug SSH key file gives no key and no message" {
    run staged_key 1 1 absent
    [ "$status" -eq 0 ]
    [ -z "$output" ]
    [ ! -s "$BATS_TEST_TMPDIR/stderr" ]
}

@test "the deployer takes the staged debug SSH key only through the gated helper" {
    # Every line of deploy.sh that reads the staged file is in the helper.
    local outside
    outside=$(sed '/^staged_debug_ssh_key()/,/^}/d' "$DEPLOY" |
        grep -E '^[^#]*(grep|cat|head|read|<)[^#]*\$DEBUG_SSH_KEY_FILE' || true)
    [ -z "$outside" ] || { echo "$outside"; return 1; }
    grep -Fq 'DEBUG_SSH_KEY="$(staged_debug_ssh_key "$DEBUG_SSH_KEY_FILE")"' "$DEPLOY"
}

# The bare 'wootc.debug' flag (manual-testing.md, setup-wootc.ps1) must turn
# on debug mode, so a debug run takes the staged key as the log message says.
debug_from_cmdline() {
    local fns
    fns=$(sed -n '/^read_cmdline()/,/^}/p;/^debug_flag()/,/^}/p' "$DEPLOY")
    [ -n "$fns" ] || return 1
    printf '%s\n' "$1" >"$BATS_TEST_TMPDIR/cmdline"
    bash -c "$fns
debug_flag '$BATS_TEST_TMPDIR/cmdline'"
}

@test "the bare wootc.debug flag reads as debug mode 1" {
    run debug_from_cmdline "quiet wootc.debug wootc.image=x"
    [ "$status" -eq 0 ]
    [ "$output" = 1 ]
    run debug_from_cmdline "wootc.debug=2"
    [ "$output" = 2 ]
    run debug_from_cmdline "quiet wootc.debug_ssh_key=QUFB wootc.debugx"
    [ -z "$output" ]
    grep -Fqx 'DEBUG="$(debug_flag)"' "$DEPLOY"
}

@test "a debug run from the bare wootc.debug flag takes the staged debug SSH key" {
    run debug_from_cmdline "quiet wootc.debug"
    run staged_key "" "$output"
    [ "$status" -eq 0 ]
    [ "$output" = "ssh-ed25519 AAAAfirst one" ]
}
