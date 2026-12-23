#!/usr/bin/env bats
# After a failed deploy, deploy-hook.sh opens a shell only for the bare word
# wootc.debug or for wootc.debug=1. Every other run reports the failure and
# reboots to Windows: a shell there leaves the PC at a prompt.

HOOK="$BATS_TEST_DIRNAME/../../payload/deployer/deploy-hook.sh"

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
    # The debug entry of the E2E menu.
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
