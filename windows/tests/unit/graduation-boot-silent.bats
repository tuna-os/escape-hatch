#!/usr/bin/env bats
# A Graduation boot that never answers (#949, run 52908160158) leaves screen
# captures and a small record of what the host could see. A fake clock drives
# the wait.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    T="$BATS_TEST_TMPDIR"
    CLOCK="$T/clock" SHOTS="$T/shots" VERDICTS="$T/verdicts"
    ARTIFACT_DIR="$T/artifacts" PTY="$T/qemu.pty"
    SILENT="$ARTIFACT_DIR/graduation-boot-silent.txt"
    mkdir -p "$ARTIFACT_DIR"
    echo 1000 > "$CLOCK"
    : > "$SHOTS"; : > "$VERDICTS"
    printf 'early\n\033[0;32mlast serial line\033[0m\r\n' > "$PTY"
    # shellcheck source=tests/e2e/lib/linux-graduation.sh
    source "$REPO_ROOT/tests/e2e/lib/linux-graduation.sh"

    now() { cat "$CLOCK"; }
    sleep() { echo $(( $(now) + $1 )) > "$CLOCK"; }
    deadline_in() { echo $(( $(now) + $1 )); }
    past_deadline() { [ "$(now)" -ge "$1" ]; }
    qga_wait_down() { :; }
    qga_linux_probe() { return 1; }
    qga_windows_probe() { return 1; }
    snapshot_serial() { :; }
    host_status_report() { echo 'VM status: running'; }
    SCREEN=same
    vm_screendump() {
        echo "$1 $(now)" >> "$SHOTS"
        if [ "$SCREEN" = same ]; then echo frame; else echo "$1"; fi > "$ARTIFACT_DIR/$1.png"
    }
    pass() { :; }
    info() { :; }
    warn() { :; }
    infra_fail() { echo "$*" >> "$VERDICTS"; }
    product_fail() { echo "$*" >> "$VERDICTS"; }
    set -Eeuo pipefail
}

# The status of the wait, without losing errexit inside it.
wait_status() {
    local rc=0
    graduation_wait_linux "$@" || rc=$?
    echo "$rc"
}

@test "a silent Graduation boot keeps spaced captures and a record" {
    [ "$(wait_status 'Graduation boot' 2700)" = 1 ]
    [ "$(wc -l < "$VERDICTS")" -eq 1 ]
    # Distinct names, 5 to 10 minutes apart, and one at the timeout.
    [ "$(wc -l < "$SHOTS")" -ge 5 ]
    [ "$(cut -d' ' -f1 "$SHOTS" | sort -u | wc -l)" -eq "$(wc -l < "$SHOTS")" ]
    awk 'NR==1{p=1000} {d=$2-p; if (d>600 || (d<300 && !/-timeout /)) exit 1; p=$2}' "$SHOTS"
    grep -q '^graduation-boot-timeout ' "$SHOTS"
    grep -qx 'screen_changed=no' "$SILENT"
    grep -qx 'serial_snapshot=ok' "$SILENT"
    grep -qx 'last serial line' "$SILENT"
    grep -qx 'VM status: running' "$SILENT"
}

@test "the record says that the screen changed" {
    SCREEN=moving
    [ "$(wait_status 'Graduation boot' 2700)" = 1 ]
    grep -qx 'screen_changed=yes' "$SILENT"
}

@test "failed collection keeps the verdict and the original failure" {
    vm_screendump() { return 1; }
    snapshot_serial() { return 1; }
    host_status_report() { return 1; }
    rm "$PTY"
    [ "$(wait_status 'Graduation boot' 2700)" = 1 ]
    [ "$(wc -l < "$VERDICTS")" -eq 1 ]
    grep -qx 'screen_changed=unknown' "$SILENT"
    grep -qx 'serial_snapshot=failed' "$SILENT"
}

@test "a record that cannot be written keeps the verdict" {
    ARTIFACT_DIR="$T/absent"
    vm_screendump() { :; }
    [ "$(wait_status 'Graduation boot' 2700)" = 1 ]
    [ "$(wc -l < "$VERDICTS")" -eq 1 ]
}

@test "other boots and an answering boot write no record" {
    [ "$(wait_status 'Native boot' 900)" = 1 ]
    [ ! -s "$SHOTS" ]
    qga_linux_probe() { :; }
    [ "$(wait_status 'Graduation boot' 2700)" = 0 ]
    [ ! -e "$SILENT" ]
}
