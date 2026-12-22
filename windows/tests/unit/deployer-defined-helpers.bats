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

# debug_run <cmdline> <command>: run <command> after the real cmdline parsing
# of deploy.sh (its helpers and its debug assignments, in file order), with
# <cmdline> in place of /proc/cmdline.
debug_run() {
    local code
    printf '%s\n' "$1" >"$BATS_TEST_TMPDIR/cmdline"
    code=$(sed -n -e '/^read_cmdline()/,/^}/p' \
        -e '/^debug_flag()/,/^}/p' \
        -e '/^staged_debug_ssh_key()/,/^}/p' \
        -e '/^WOOTC_OBSERVED=/p' -e "/^grep -q 'console=ttyS0'/p" \
        -e '/^DEBUG=/p' -e '/^DEBUG_SSH_OPT_IN=/p' "$DEPLOY" |
        sed "s#/proc/cmdline#$BATS_TEST_TMPDIR/cmdline#g")
    bash -c "set -Eeuo pipefail
log() { printf 'LOG %s\n' \"\$*\"; }
$code
$2" 2>"$BATS_TEST_TMPDIR/stderr"
}

debug_is() {
    run debug_run "$1" 'printf "[%s]" "$DEBUG"'
    [ "$status" -eq 0 ] || { cat "$BATS_TEST_TMPDIR/stderr"; return 1; }
    [ "$output" = "[$2]" ] || { echo "'$1' gave $output, want [$2]"; return 1; }
}

@test "the bare wootc.debug flag and wootc.debug=1 turn on debug" {
    debug_is "wootc.image=x wootc.debug" 1
    debug_is "wootc.debug wootc.image=x" 1
    debug_is "wootc.image=x wootc.debug=1 quiet" 1
}

@test "wootc.debug=<value> keeps its value, also next to the bare flag" {
    debug_is "wootc.debug=0" 0
    debug_is "wootc.debug wootc.debug=0" 0
}

@test "debug stays off without the flag" {
    debug_is "wootc.image=x quiet" ""
    debug_is "wootc.image=x wootc.debug_ssh_key=x" ""
}

@test "the bare flag does not change an observed run" {
    debug_is "wootc.debug console=ttyS0" ""
    debug_is "wootc.debug=1 console=ttyS0" 1
}

@test "debug_flag reads the cmdline source it is given" {
    printf 'wootc.debug\n' >"$BATS_TEST_TMPDIR/other"
    run debug_run "quiet" "debug_flag '$BATS_TEST_TMPDIR/other'"
    [ "$status" -eq 0 ]
    [ "$output" = 1 ]
}

# A key in <volume>/wootc/install/debug_authorized_keys gives root on the
# installed system through SSH. The file is on the Windows volume, so only
# wootc.debug=1 or an observed run reads it. The debug menu entry passes the
# bare flag, which must not be enough.
staged_key() {
    printf 'not a key\nssh-ed25519 AAAAfirst one\nssh-ed25519 AAAAsecond two\n' >"$BATS_TEST_TMPDIR/keys"
    debug_run "$1" "staged_debug_ssh_key '$BATS_TEST_TMPDIR/${2:-keys}'"
}

@test "a normal install and the bare debug flag ignore a staged debug SSH key and say so" {
    local cmdline
    for cmdline in "quiet" "wootc.debug" "wootc.debug=0"; do
        run staged_key "$cmdline"
        [ "$status" -eq 0 ]
        [ -z "$output" ]
        grep -q '^LOG ' "$BATS_TEST_TMPDIR/stderr"
    done
}

@test "wootc.debug=1 and an observed run take the first staged debug SSH key" {
    local cmdline
    for cmdline in "wootc.debug=1" "console=ttyS0" "wootc.debug console=ttyS0"; do
        run staged_key "$cmdline"
        [ "$status" -eq 0 ]
        [ "$output" = "ssh-ed25519 AAAAfirst one" ]
    done
}

@test "no staged debug SSH key file gives no key and no message" {
    run staged_key "wootc.debug=1 console=ttyS0" absent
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
