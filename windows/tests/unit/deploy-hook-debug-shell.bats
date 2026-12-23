#!/usr/bin/env bats
# After a failed deploy, deploy-hook.sh opens a shell only for the bare word
# wootc.debug or for wootc.debug=1, with the precedence of debug_flag in
# deploy.sh. Every other run reports the failure and reboots to Windows: a
# shell there leaves the PC at a prompt.

HOOK="$BATS_TEST_DIRNAME/../../payload/deployer/deploy-hook.sh"
DEPLOY="$BATS_TEST_DIRNAME/../../payload/deployer/deploy.sh"

# after_failed_deploy <cmdline>: run the real end of the hook, from the
# deployer call on, with a deployer that exits 7. The code before it starts
# qemu-ga and defines force_reboot, which would reboot this machine.
after_failed_deploy() {
    local dir="$BATS_TEST_TMPDIR" code
    printf '%s\n' "$1" >"$dir/cmdline"
    : >"$dir/kmsg"
    code=$(sed -n '/^status=0$/,$p' "$HOOK" |
        sed -e "s#/proc/cmdline#$dir/cmdline#g" \
            -e "s#> /dev/kmsg#>> $dir/kmsg#g" \
            -e 's#/usr/bin/wootc-deploy#deployer#' \
            -e 's#exec /bin/bash#exec echo SHELL#')
    run bash -c "set -e
deployer() { return 7; }
sleep() { :; }
force_reboot() { echo REBOOT; }
$code"
    [ "$status" -eq 0 ] || { echo "hook exited $status: $output"; return 1; }
    kmsg=$(cat "$dir/kmsg")
}

opens_shell() {
    after_failed_deploy "$1"
    [[ "$output" == *SHELL* && "$output" != *REBOOT* && "$kmsg" != *'[FAIL]'* ]] ||
        { echo "'$1' did not open the shell: $output / $kmsg"; return 1; }
}

reboots() {
    after_failed_deploy "$1"
    [[ "$output" == *REBOOT* && "$output" != *SHELL* && "$kmsg" == *'[wootc] [FAIL]'* ]] ||
        { echo "'$1' did not report and reboot: $output / $kmsg"; return 1; }
}

@test "the bare wootc.debug flag opens the shell" {
    opens_shell "wootc.image=x wootc.debug"
    opens_shell "wootc.debug wootc.image=x"
    # The debug entry of the E2E menu. debug_flag ignores the bare word in an
    # observed run (console=ttyS0); the hook must keep opening the shell.
    opens_shell "wootc.image=x wootc.debug console=ttyS0"
}

@test "wootc.debug=1 opens the shell" {
    opens_shell "wootc.image=x wootc.debug=1"
    opens_shell "wootc.debug=1 quiet"
}

@test "wootc.debug=0 reports the failure and reboots" {
    reboots "wootc.image=x wootc.debug=0 quiet"
    reboots "wootc.debug=10"
}

@test "wootc.debug_ssh_key alone reports the failure and reboots" {
    reboots "wootc.image=x wootc.debug_ssh_key=x"
}

@test "no debug flag reports the failure and reboots" {
    reboots "wootc.image=x quiet console=ttyS0"
    reboots "xwootc.debug wootcxdebug"
}

@test "the first wootc.debug=<value> wins over the bare flag and later values" {
    reboots "wootc.debug wootc.debug=0"
    reboots "wootc.debug=0 wootc.debug"
    reboots "wootc.debug=0 wootc.debug=1"
    reboots "wootc.debug wootc.debug="
    reboots "wootc.debug= wootc.debug=1"
    opens_shell "wootc.debug=1 wootc.debug=0"
    opens_shell "wootc.debug=1 wootc.debug"
    opens_shell "wootc.debug wootc.debug=1"
    opens_shell "wootc.debug wootc.debug_ssh_key=x"
}

# deploy_debug <cmdline>: what the real debug_flag of deploy.sh gives for it
# outside an observed run.
deploy_debug() {
    printf '%s\n' "$1" >"$BATS_TEST_TMPDIR/deploy-cmdline"
    bash -c "set -Eeuo pipefail
WOOTC_OBSERVED=
$(sed -n -e '/^read_cmdline()/,/^}/p' -e '/^debug_flag()/,/^}/p' "$DEPLOY")
debug_flag '$BATS_TEST_TMPDIR/deploy-cmdline'"
}

@test "the hook opens the shell exactly when debug_flag in deploy.sh gives 1" {
    local words=("" wootc.debug wootc.debug=0 wootc.debug=1 wootc.debug= wootc.debug=10 wootc.debug_ssh_key=x)
    local first second debug
    for first in "${words[@]}"; do
        for second in "${words[@]}"; do
            debug=$(deploy_debug "quiet $first $second")
            if [ "$debug" = 1 ]; then
                opens_shell "quiet $first $second"
            else
                reboots "quiet $first $second"
            fi
        done
    done
}
