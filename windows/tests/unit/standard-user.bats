#!/usr/bin/env bats
# standard-user.bats — the UAC prompt probe of the standard-account E2E cell.
#
# Run 50201392457 aborted in the harness, not the product. The consent.exe
# probe was a pipeline under set -e and pipefail, and it failed while no
# prompt was on screen yet. The probe must say "no prompt" instead, so the
# wait loops can ask again.

setup() {
    LIB="$BATS_TEST_DIRNAME/../e2e/lib/standard-user.sh"
}

# Runs standard_user_answer_uac under the runner's own shell options and an
# ERR trap like run-e2e.sh's, with a stub QGA that answers $1 and exits $2.
answer() {
    bash -c '
set -Eeuo pipefail
trap '\''echo "ABORTED: $BASH_COMMAND"; exit 1'\'' ERR
source "$1"
qga_powershell() { printf "%b" "$QGA_OUT"; return "$QGA_EXIT"; }
info() { :; }; warn() { :; }; vm_screendump() { :; }; sleep() { :; }
demo_sendkeys() { echo "TYPED $#"; }
STANDARD_USER=true STANDARD_USER_ADMIN_PASSWORD=ab1 STANDARD_USER_PROMPTS=0
STANDARD_USER_LAST_CONSENT="" STANDARD_USER_LAST_TYPED=0
standard_user_answer_uac
echo "PROMPTS $STANDARD_USER_PROMPTS"
' _ "$LIB"
}

@test "a failed QGA probe before the prompt appears does not abort the run" {
    QGA_OUT="" QGA_EXIT=1 run answer
    [ "$status" -eq 0 ]
    [[ "$output" != *ABORTED* ]]
    [[ "$output" != *TYPED* ]]
    [[ "$output" == *"PROMPTS 0"* ]]
}

@test "no consent.exe yet is no prompt, and nothing is typed" {
    QGA_OUT="" QGA_EXIT=0 run answer
    [ "$status" -eq 0 ]
    [[ "$output" != *TYPED* ]]
    [[ "$output" == *"PROMPTS 0"* ]]
}

@test "a consent.exe on screen is answered once, with the password and Enter" {
    QGA_OUT='consent=4242\r\n' QGA_EXIT=0 run answer
    [ "$status" -eq 0 ]
    # a, b, 1, then ret.
    [[ "$output" == *"TYPED 4"* ]]
    [[ "$output" == *"PROMPTS 1"* ]]
}

@test "output that is not a consent PID is no prompt" {
    QGA_OUT='consent=12x\nconsent=\nnoise\n' QGA_EXIT=0 run answer
    [ "$status" -eq 0 ]
    [[ "$output" != *TYPED* ]]
}

@test "the consent PID is found among other output lines" {
    QGA_OUT='warning: slow\r\nconsent=7\r\n' QGA_EXIT=0 run answer
    [[ "$output" == *"TYPED 4"* ]]
}
