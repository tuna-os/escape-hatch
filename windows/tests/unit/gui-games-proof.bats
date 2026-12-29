#!/usr/bin/env bats

setup() {
    ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
}

@test "GUI Games proof unit tests pass and reject broken prepare/polkit/sandbox/remount/copy" {
    run python3 -m unittest discover -s "$ROOT/tests/unit" -p test_gui_games_proof.py -v
    [ "$status" -eq 0 ]
}

@test "GUI Games dispatch is an explicit opt-in Case A gate without forcing BitLocker" {
    grep -Fq "gui_games:" "$ROOT/../.github/workflows/windows-e2e-nightly.yml"
    run python3 -m unittest discover -s "$ROOT/tests/unit" -p test_nightly_schedule.py
    [ "$status" -eq 0 ]
    grep -Fq "WOOTC_E2E_GUI_GAMES: \${{ inputs.gui_games && '1' || '0' }}" "$ROOT/../.github/workflows/windows-e2e-hosted.yml"
    grep -Fq 'gui-games-proof.py" first-boot' "$ROOT/tests/e2e/lib/gui-games.sh"
    grep -Fq 'gui-games-proof.py" copy' "$ROOT/tests/e2e/lib/gui-games.sh"
}

@test "gui_games_second_boot_run arms second boot, runs copy, and returns to Windows" {
    run bash -c '
        set -uo pipefail
        source "$1/tests/e2e/lib/gui-games.sh"
        CALLS="$BATS_TEST_TMPDIR/calls"
        : > "$CALLS"
        step() { :; }; pass() { echo "pass $*" >> "$CALLS"; }; info() { :; }; warn() { echo "warn $*" >> "$CALLS"; }
        product_pass() { echo "product_pass $1" >> "$CALLS"; }
        product_fail() { echo "product_fail $*" >> "$CALLS"; }
        infra_fail() { echo "infra_fail $*" >> "$CALLS"; }
        deadline_in() { echo 3; }
        T=0; past_deadline() { T=$((T + 1)); [ "$T" -gt "$1" ]; }
        sleep() { :; }
        qga_powershell() {
            case "$1" in
                *"/enum {fwbootmgr}"*) echo "bootsequence {guid-1}" ;;
                *Length*) echo 1024 ;;
                *shutdown.exe*) echo "win-reboot" >> "$CALLS" ;;
                *bootsequence*) echo "arm" >> "$CALLS" ;;
            esac
            return 0
        }
        qga_wait_down() { echo "wait-down" >> "$CALLS"; }
        qga_linux_probe() { return 0; }
        qga_windows_probe() { return 1; }
        qga_call() {
            case "$*" in
                *"systemctl reboot"*) echo "linux-reboot" >> "$CALLS" ;;
                *) echo "active" ;;
            esac
            return 0
        }
        p2_reboot_observe() { echo windows; }
        reset_guest() { echo "reset" >> "$CALLS"; }
        qga_wait_windows() { echo "wait-windows" >> "$CALLS"; }
        gui_games_second_boot() { echo "second-boot-hook" >> "$CALLS"; }
        gui_games_second_boot_run "{guid-1}" "C:" reset_guest
        cat "$CALLS"
    ' adapter "$ROOT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"arm"* ]]
    [[ "$output" == *"win-reboot"* ]]
    [[ "$output" == *"second-boot-hook"* ]]
    [[ "$output" == *"linux-reboot"* ]]
    [[ "$output" == *"wait-windows"* ]]
}

@test "gui_games_second_boot_run rejects Windows return without running gui_games_second_boot" {
    run bash -c '
        set -uo pipefail
        source "$1/tests/e2e/lib/gui-games.sh"
        CALLS="$BATS_TEST_TMPDIR/calls"
        : > "$CALLS"
        step() { :; }; pass() { echo "pass $*" >> "$CALLS"; }; info() { :; }; warn() { echo "warn $*" >> "$CALLS"; }
        product_pass() { echo "product_pass $1" >> "$CALLS"; }
        product_fail() { echo "product_fail $*" >> "$CALLS"; }
        infra_fail() { echo "infra_fail $*" >> "$CALLS"; }
        deadline_in() { echo 3; }
        T=0; past_deadline() { T=$((T + 1)); [ "$T" -gt "$1" ]; }
        sleep() { :; }
        qga_powershell() {
            case "$1" in
                *"/enum {fwbootmgr}"*) echo "bootsequence {guid-1}" ;;
                *Length*) echo 1024 ;;
                *shutdown.exe*) echo "win-reboot" >> "$CALLS" ;;
                *bootsequence*) echo "arm" >> "$CALLS" ;;
            esac
            return 0
        }
        qga_wait_down() { echo "wait-down" >> "$CALLS"; }
        qga_linux_probe() { return 1; }
        qga_windows_probe() { return 0; }
        qga_call() { echo "qga-call $*" >> "$CALLS"; return 0; }
        p2_reboot_observe() { echo windows; }
        reset_guest() { echo "reset" >> "$CALLS"; }
        qga_wait_windows() { echo "wait-windows" >> "$CALLS"; }
        gui_games_second_boot() { echo "second-boot-hook" >> "$CALLS"; }
        rc=0
        gui_games_second_boot_run "{guid-1}" "C:" reset_guest || rc=$?
        cat "$CALLS"
        exit "$rc"
    ' adapter "$ROOT"
    [ "$status" -eq 1 ]
    [[ "$output" == *"product_fail "* ]]
    [[ "$output" != *"second-boot-hook"* ]]
    [[ "$output" != *"linux-reboot"* ]]
}

@test "gui_games_windows_user reads the seeded #windowsUser header and falls back to wootc" {
    run bash -c '
        set -uo pipefail
        source "$1/tests/e2e/lib/gui-games.sh"
        MIGRATION_EXPECTED="$BATS_TEST_TMPDIR/expected.tsv"
        printf "#schema=1\r\n#runId=X\r\n#windowsUser=docker\r\n#profileRoot=C:/Users/docker\r\n" > "$MIGRATION_EXPECTED"
        echo "header=$(gui_games_windows_user)"
        printf "#schema=1\n" > "$MIGRATION_EXPECTED"
        echo "absent=$(gui_games_windows_user)"
        MIGRATION_EXPECTED="$BATS_TEST_TMPDIR/missing.tsv"
        echo "nofile=$(gui_games_windows_user)"
    ' adapter "$ROOT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"header=docker"* ]]
    [[ "$output" == *"absent=wootc"* ]]
    [[ "$output" == *"nofile=wootc"* ]]
}

@test "gui_games_first_boot and gui_games_second_boot pass the #windowsUser header to --windows-user" {
    run bash -c '
        set -uo pipefail
        source "$1/tests/e2e/lib/gui-games.sh"
        MIGRATION_EXPECTED="$BATS_TEST_TMPDIR/expected.tsv"
        printf "#schema=1\n#windowsUser=docker\n" > "$MIGRATION_EXPECTED"
        ARTIFACT_DIR="$BATS_TEST_TMPDIR"; mkdir -p "$ARTIFACT_DIR/gui-games"
        SCRIPT_DIR="$BATS_TEST_TMPDIR/e2e"; mkdir -p "$SCRIPT_DIR"
        printf "import sys\nprint(sys.argv[1:])\n" > "$SCRIPT_DIR/gui-games-proof.py"
        DOCKER=docker; CONTAINER_NAME=c; RUN_ID=R1
        migration_password() { echo pw; }
        step() { :; }; product_pass() { :; }; product_fail() { echo "product_fail $*"; }
        gui_games_first_boot || exit 1
        gui_games_second_boot || exit 1
        cat "$ARTIFACT_DIR/gui-games-first.json" "$ARTIFACT_DIR/gui-games-second.json"
    ' adapter "$ROOT"
    [ "$status" -eq 0 ]
    [[ "$output" == *"'first-boot'"*"'--windows-user', 'docker'"* ]]
    [[ "$output" == *"'copy'"*"'--windows-user', 'docker'"* ]]
}

@test "gui_games_options_valid refuses incompatible options and allows BitLocker and --gui-install" {
    run bash -c '
        set -euo pipefail
        source "$1/tests/e2e/lib/gui-games.sh"
        for var in LUKS_INSTALL MOK_MISS_FIRST MSIX_PACKAGE MSIX_UPDATE MSIX_USB_WRITE \
                   RUN_PHASE3 OFFLINE REPLACE_WINDOWS REMOVE_WINDOWS ENGINE_INSTALL \
                   SMALL_ESP_REFUSAL OWN_KERNEL STAGE1 RECOVERY_CHECK; do
            rc=0
            ( export GUI_GAMES=true "$var=true"; gui_games_options_valid ) 2>/dev/null || rc=$?
            [ "$rc" -eq 1 ] || { echo "accepted $var=true"; exit 1; }
        done
        for pair in WOOTC_E2E_NATIVE_INSTALLER=msix FIRMWARE_DB=none FAULT_INJECT=broken WOOTC_E2E_SNAPSHOT_OUT=/tmp/s; do
            rc=0
            ( export GUI_GAMES=true "$pair"; gui_games_options_valid ) 2>/dev/null || rc=$?
            [ "$rc" -eq 1 ] || { echo "accepted $pair"; exit 1; }
        done
        ( export GUI_GAMES=true WOOTC_E2E_BITLOCKER=on GUI_INSTALL=true; gui_games_options_valid )
    ' adapter "$ROOT"
    [ "$status" -eq 0 ]
}
