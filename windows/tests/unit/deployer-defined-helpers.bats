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

# failing_site <name>: the real code of deploy.sh that ends in one failure,
# with the state that makes it fail.
failing_site() {
    case "$1" in
        no-image) echo 'IMAGE=""'
            sed -n '/^if \[\[ -z "\$IMAGE" \]\]; then/,/^fi/p' "$DEPLOY" ;;
        no-root-disk) echo 'NTFS_PART=""'
            sed -n '/^if \[\[ -z "\$NTFS_PART" \]\]; then/,/^fi/p' "$DEPLOY" ;;
        ntfs-mount) echo 'NTFS_PART=/dev/absent; mount() { return 1; }'
            sed -n '/^if ! mount -t ntfs3 -o rw,force/,/^fi/p' "$DEPLOY" ;;
        scratch-too-small) sed -n '/^scratch_too_small()/,/^}/p' "$DEPLOY"
            echo 'scratch_too_small 30 0' ;;
        pull-no-space) echo 'timeout() { [[ "$*" != *"podman pull"* ]] || echo "no space left on device" >&2; return 1; }'
            sed -n '/^acquire_image()/,/^}/p' "$DEPLOY"
            echo 'acquire_image test' ;;
        no-checked-bundle) echo 'REQUIRE_BUNDLE=1 WOOTC_OFFLINE=0'
            sed -n '/^if \[\[ "\$REQUIRE_BUNDLE" == 1 &&/,/^fi/p' "$DEPLOY" ;;
        no-network) echo 'WOOTC_OFFLINE=0; ip() { :; }; phase() { :; }'
            sed -n '/^if \[\[ "\$WOOTC_OFFLINE" != 1 \]\]; then/,/^fi/p' "$DEPLOY" ;;
        no-registry) echo 'cp() { :; }; skopeo() { return 1; }'
            sed -n '/^if ! skopeo inspect/,/^fi/p' "$DEPLOY" | sed 's#/etc/resolv.conf#/dev/null#g' ;;
    esac
}

# fail_at <cmdline> <site>: fail there under the real EXIT trap. The Windows
# volume is a directory, and state.json gets the arguments of its writer.
# From the scratch setup on, a loop holds the scratch image on that volume
# open, and the volume does not unmount before the loop is detached.
fail_at() {
    local vol="$BATS_TEST_TMPDIR/ntfs" code loop=""
    rm -rf "$vol"
    mkdir -p "$vol"
    : >"$BATS_TEST_TMPDIR/loops"
    case "$2" in
        no-image | no-root-disk | ntfs-mount) ;;
        *) loop=/dev/loop7
            echo "$loop /mnt/ntfs/wootc/cache/deployer-scratch.img" >"$BATS_TEST_TMPDIR/loops" ;;
    esac
    code=$(printf '%s\n' \
        'err() { log "$@"; }; splash_set() { :; }; splash_stop() { :; }; sleep() { :; }' \
        'wootc_diagnostic_finish() { :; }; journalctl() { echo journal; }; sync() { :; }' \
        'mountpoint() { [[ "$2" == /mnt/ntfs ]]; }' \
        "LOOPS='$BATS_TEST_TMPDIR/loops'" \
        'losetup() { case "$1" in -d) sed -i "\\#^$2 #d" "$LOOPS" ;; *) cat "$LOOPS" ;; esac; }' \
        'umount() { [[ "$1" != /mnt/ntfs || ! -s "$LOOPS" ]] || return 32; echo "$1" >>/mnt/ntfs/umounted; }' \
        'write_ntfs_state() { echo "$1" >/mnt/ntfs/state.json; }' \
        'IMAGE=example.org/os SCRATCH_IMG=/dev/null SPLASH_TTY=/dev/null PERSIST_LOG=""' \
        'JOURNAL_STREAM_PID="" HEARTBEAT_PID="" VERIFY_CRYPT="" VERIFY_LOOP="" LOOP_DEV=""' \
        "SCRATCH_LOOP='$loop'"
        sed -n -e '/^unmount_source()/,/^}/p' -e '/^unmount_ntfs()/,/^}/p' \
            -e '/^report_ntfs_holders()/,/^}/p' -e '/^cleanup()/,/^}/p' -e '/^trap cleanup EXIT/p' "$DEPLOY"
        failing_site "$2"
        # The site must end the run by itself.
        echo 'echo PAST-THE-FAILURE; exit 97')
    debug_run "$1" "${code//\/mnt\/ntfs/$vol}" </dev/null
}

@test "every failure with a debug flag cleans up and records failed" {
    local cmdline site vol="$BATS_TEST_TMPDIR/ntfs"
    for cmdline in "wootc.debug" "wootc.debug=1" "quiet"; do
        for site in no-image no-root-disk ntfs-mount scratch-too-small \
            pull-no-space no-checked-bundle no-network no-registry; do
            echo "case: $site with $cmdline"
            run fail_at "$cmdline" "$site"
            [ "$status" -eq 1 ] || { echo "exit $status: $output"; cat "$BATS_TEST_TMPDIR/stderr"; return 1; }
            [ "$(cat "$vol/state.json")" = failed ]
            [ -s "$vol/wootc/logs/deployer-last-journal.log" ]
            [ -s "$vol/wootc/logs/deployer-last-mounts.log" ]
            grep -qxF "$vol" "$vol/umounted" || { echo "the Windows volume stays mounted"; return 1; }
        done
    done
}

@test "deploy.sh never replaces itself with a shell, which would skip cleanup" {
    run grep -nE '^[^#]*\bexec +[^ ]*(ba)?sh\b' "$DEPLOY"
    [ "$status" -eq 1 ] || { echo "$output"; return 1; }
}

# What a debug run prints for the MOK steps, when the splash is off.
@test "a debug run prints the Secure Boot key steps that the splash shows" {
    local cmdline code
    code="SPLASH_STATE='$BATS_TEST_TMPDIR/splash'
$(sed -n -e '/^splash_on()/p' -e '/^splash_set()/,/^}/p' "$DEPLOY")
SPLASH_TTY=/dev/null MOK_QUEUED=1 MOK_PASSWORD=test-password
sleep() { :; }
$(sed -n '/^if \[\[ "\$MOK_QUEUED" == 1 \]\]; then/,/^fi/p' "$DEPLOY")"
    for cmdline in "wootc.debug" "wootc.debug=1"; do
        run debug_run "$cmdline" "$code"
        [ "$status" -eq 0 ]
        [[ "$output" == LOG*test-password* ]] || { echo "$cmdline: $output"; return 1; }
    done
    # A normal run shows them on the splash only.
    run debug_run "quiet" "$code"
    [ "$status" -eq 0 ]
    [ -z "$output" ]
    grep -q test-password "$BATS_TEST_TMPDIR/splash"
}
