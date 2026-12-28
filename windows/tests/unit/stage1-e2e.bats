#!/usr/bin/env bats
# stage1-e2e.bats — WOOTC_E2E_STAGE1=1 (ADR 0007, #715): the opt-in E2E of the
# small startup stage. The guest is stubbed; these tests do not run a VM.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    E2E_DIR="$REPO_ROOT/tests/e2e"
    WORKFLOWS="$REPO_ROOT/../.github/workflows"
    CALLS="$BATS_TEST_TMPDIR/calls"
    : > "$CALLS"
}

# stage <commands...>: lib/stage1.sh with the run's helpers stubbed. The knobs
# are the environment: a plain valid run unless the caller says otherwise.
stage() {
    # shellcheck disable=SC2016 # expanded in the inner shell
    run env E2E_DIR="$E2E_DIR" CALLS="$CALLS" CATALOG="$REPO_ROOT/app/data/images.json" \
        ARTIFACT_DIR="$BATS_TEST_TMPDIR" bash -c '
        set -euo pipefail
        STAGE1=${STAGE1:-true}
        IMAGE_REF=${IMAGE_REF:-ghcr.io/projectbluefin/dakota:stable}
        GUI_INSTALL=${GUI_INSTALL:-false} OWN_KERNEL=${OWN_KERNEL:-false}
        RUN_PHASE3=${RUN_PHASE3:-false} FAULT_INJECT=${FAULT_INJECT:-}
        RECOVERY_CHECK=${RECOVERY_CHECK:-false} REPLACE_WINDOWS=${REPLACE_WINDOWS:-false}
        ENGINE_INSTALL=${ENGINE_INSTALL:-false} SMALL_ESP_REFUSAL=${SMALL_ESP_REFUSAL:-false}
        FIRMWARE_DB=${FIRMWARE_DB:-}
        REPO_ROOT=${E2E_DIR%/tests/e2e}
        for f in pass info product_pass product_fail infra_fail; do
            eval "$f() { echo \"$f \$*\" >> \"\$CALLS\"; }"
        done
        qga_call() { [ -n "${CMDLINE-}" ] && printf "%s\r\n" "$CMDLINE"; }
        qga_powershell() { printf "%s\r\n" "${DIRTY-Volume - C: is NOT Dirty}"; }
        own_kernel_secure_boot_state() { echo "${SECURE_BOOT:-True}"; }
        engine_install_esp_ps() { :; }
        engine_install_esp_release_ps() { :; }
        source "$E2E_DIR/lib/stage1.sh"
        eval "$1"' _ "$1"
}

STAGED='BOOT_IMAGE=/EFI/wootc/deployer-vmlinuz wootc.stage1=1 wootc.stage.mem=3 wootc.stage.overlay=/o,1,aa wootc.stage.initrd=/i,1,bb'

@test "the option check accepts a composefs image on the signed-GRUB chain" {
    stage stage1_options_valid
    [ "$status" -eq 0 ]
    WOOTC_E2E_BOOTLOADER=systemd stage stage1_options_valid
    [ "$status" -eq 0 ]
    IMAGE_REF=example.invalid/custom:1 WOOTC_E2E_COMPOSEFS=1 stage stage1_options_valid
    [ "$status" -eq 0 ]
}

@test "the option check refuses every other combination" {
    local knob
    for knob in IMAGE_REF=ghcr.io/tuna-os/yellowfin:gnome IMAGE_REF=example.invalid/custom:1 \
                WOOTC_E2E_COMPOSEFS=0 WOOTC_E2E_BOOTLOADER=grub2 GUI_INSTALL=true OWN_KERNEL=true \
                RUN_PHASE3=true FAULT_INJECT=pre-reboot FIRMWARE_DB=none WOOTC_E2E_BITLOCKER=on \
                ENGINE_INSTALL=true SMALL_ESP_REFUSAL=true REPLACE_WINDOWS=true RECOVERY_CHECK=true; do
        export "${knob?}"
        stage stage1_options_valid
        [ "$status" -eq 1 ] || { echo "accepted $knob"; return 1; }
        [[ "$output" == *'[FAIL] WOOTC_E2E_STAGE1=1'* ]]
        unset "${knob%%=*}"
    done
}

@test "the option check says nothing with the switch off" {
    STAGE1=false IMAGE_REF=ghcr.io/tuna-os/yellowfin:gnome GUI_INSTALL=true stage stage1_options_valid
    [ "$status" -eq 0 ]
    [ -z "$output" ]
}

@test "the config line carries the image's SHA-256 only with the switch on" {
    echo stage > "$BATS_TEST_TMPDIR/img"
    stage "stage1_config_line '$BATS_TEST_TMPDIR/img'"
    [ "$status" -eq 0 ]
    [ "$output" = "Stage1Sha256=$(sha256sum < "$BATS_TEST_TMPDIR/img" | cut -d' ' -f1)" ]
    STAGE1=false stage "stage1_config_line '$BATS_TEST_TMPDIR/img'"
    [ "$status" -eq 0 ]
    [ -z "$output" ]
    stage "stage1_config_line '$BATS_TEST_TMPDIR/missing'"
    [ "$status" -ne 0 ]
}

# The two PowerShell steps from the config line to the deployer's arguments.
@test "setup renders wootc.stage1_sha256= only when the config carries it" {
    command -v pwsh >/dev/null || skip "pwsh is not installed"
    local script="$BATS_TEST_TMPDIR/render.ps1"
    {
        echo 'param([string]$Sha = "")'
        echo '$cfg = @{}; if ($Sha) { $cfg.Stage1Sha256 = $Sha }; $setupArgs = @{}'
        grep -F '$cfg.ContainsKey("Stage1Sha256")' "$E2E_DIR/oem/run-wootc-e2e.ps1"
        echo '$Stage1Sha256 = [string]$setupArgs.Stage1Sha256'
        echo '$Bootloader = "auto"; $Filesystem = "auto"; $ComposeFs = $false; $MokEnroll = $false; $FaultInject = ""'
        sed -n '/^\$WootcKargs = "wootc.bootloader=/,/^# ── BitLocker/p' "$E2E_DIR/setup-wootc.ps1"
        echo 'Write-Output $WootcKargs'
    } > "$script"
    run pwsh -NoProfile -File "$script"
    [ "$status" -eq 0 ]
    [ "$output" = "wootc.bootloader=auto" ]
    run pwsh -NoProfile -File "$script" -Sha abc123
    [ "$status" -eq 0 ]
    [ "$output" = "wootc.bootloader=auto wootc.stage1_sha256=abc123" ]
}

# result <commands>: the result check, then the assertions it recorded.
passed() { grep -q '^product_pass stage1-boot ' "$CALLS"; }
# A bare "! passed" cannot fail a test unless it is the last command.
not_passed() { if passed; then echo "stage1-boot was recorded" >&2; return 1; fi; }
check() { : > "$CALLS"; rm -f "$BATS_TEST_TMPDIR/stage1-boot.txt"; stage 'stage1_linux_check; stage1_windows_check'; [ "$status" -eq 0 ]; }

@test "a boot through the stage with a clean return records stage1-boot" {
    CMDLINE="$STAGED" check
    passed
    grep -qxF "cmdline=$STAGED" "$BATS_TEST_TMPDIR/stage1-boot.txt"
}

@test "a boot without the stage, or a bad return, records no stage1-boot" {
    local cmdline
    for cmdline in 'root=UUID=1 wootc.stage1=1' "${STAGED/wootc.stage.initrd=/x=}" "${STAGED/wootc.stage.overlay=/x=}"; do
        CMDLINE="$cmdline" check
        not_passed
        grep -q '^product_fail' "$CALLS"
    done
    CMDLINE='' check
    not_passed
    grep -q '^infra_fail' "$CALLS"
    DIRTY='Volume - C: is Dirty' CMDLINE="$STAGED" check
    not_passed
    grep -q '^product_fail' "$CALLS"
    DIRTY='' CMDLINE="$STAGED" check
    not_passed
    grep -q '^infra_fail' "$CALLS"
    SECURE_BOOT=False CMDLINE="$STAGED" check
    not_passed
    grep -q '^infra_fail' "$CALLS"
}

@test "the returned Windows gives the ESP menus to the records" {
    # shellcheck disable=SC2016 # expanded in the inner shell
    stage 'engine_install_esp_ps() { :; }; engine_install_esp_release_ps() { :; }
        qga_powershell() { printf "fedora %s\r\nwootc %s\r\n../x eA==\r\n" "$(echo menu-a | base64)" "$(echo menu-b | base64)"; }
        stage1_record_menus'
    [ "$status" -eq 0 ]
    [ "$(cat "$BATS_TEST_TMPDIR/stage1-esp-fedora-grub.cfg")" = menu-a ]
    [ "$(cat "$BATS_TEST_TMPDIR/stage1-esp-wootc-grub.cfg")" = menu-b ]
    [ ! -e "$BATS_TEST_TMPDIR/stage1-esp-redhat-grub.cfg" ]
    # A guest that does not answer never fails the run.
    stage 'engine_install_esp_ps() { :; }; engine_install_esp_release_ps() { :; }
        qga_powershell() { return 1; }; stage1_record_menus'
    [ "$status" -eq 0 ]
}

# The tests above stub the ESP helpers; the run has to load the real ones.
@test "a stage run loads the helpers that read the ESP" {
    # shellcheck disable=SC2016 # expanded in the inner shell
    run env BLOCK="$(sed -n '/^if \[ "\$OWN_KERNEL" = true \].*; then$/,/^fi$/p' "$E2E_DIR/run-e2e.sh")" \
        SCRIPT_DIR="$E2E_DIR" bash -c 'set -euo pipefail; OWN_KERNEL=false STAGE1=true
        eval "$BLOCK"; declare -F engine_install_esp_ps engine_install_esp_release_ps'
    echo "$output"
    [ "$status" -eq 0 ]
    [[ "$output" == *engine_install_esp_release_ps* ]]
}

@test "the stage's serial lines are recorded" {
    printf 'noise\r\n\033[0mwootc: small startup stage (unproven)\r\nwootc: memory sample after copy_files: y\r\nwootc: STOPPED: x\r\n' > "$BATS_TEST_TMPDIR/pty"
    PTY="$BATS_TEST_TMPDIR/pty" stage stage1_record_serial
    [ "$status" -eq 0 ]
    [ "$(cat "$BATS_TEST_TMPDIR/stage1-serial.txt")" = 'wootc: small startup stage (unproven)
wootc: memory sample after copy_files: y
wootc: STOPPED: x' ]
}

# changed <commands>: the changed-file case against a fake volume. The guest
# keeps one byte and the file's size; the serial grows when Linux is booted.
# Knobs: SERIAL (the text the boot prints), LATER (text the next copy of the
# serial log adds), LINUX, WINDOWS (it answers after the reboot), NO_RETURN,
# DIRTY, ARM_FAIL, BAD_RESTORE, DEAD_SERIAL (no copy after the reboot),
# STALE_SERIAL (no copy at all).
changed() {
    export SUM
    SUM=$(printf 'good' | sha256sum | cut -d' ' -f1)
    rm -f "$BATS_TEST_TMPDIR/stage1-changed-file.txt"
    : > "$CALLS"
    echo 7 > "$BATS_TEST_TMPDIR/byte"
    printf 'wootc: STOPPED: /wootc/stage/initrd-%s.img has the wrong SHA-256\r\n' "$SUM" > "$BATS_TEST_TMPDIR/pty"
    # shellcheck disable=SC2016 # expanded in the inner shell
    PTY="$BATS_TEST_TMPDIR/pty" stage '
        STAGE1_BOOT_PASSED=${PASSED:-true}
        STAGE1_CMDLINE="x wootc.stage.initrd=/wootc/stage/initrd-$SUM.img,4,$SUM"
        for f in pass info step product_pass product_fail infra_fail; do
            eval "$f() { echo \"$f \$*\" >> \"\$CALLS\"; }"
        done
        fake="${PTY%/pty}/byte"
        guest_wootc_root_wait() { echo C:; }
        qga_powershell() {
            case "$1" in
                *"dirty query"*) echo "${DIRTY-Volume - C: is NOT Dirty}" ;;
                *WriteByte*)
                    local value=${1##*WriteByte(}; value=${value%%)*}
                    [ "${BAD_RESTORE:-}${value}" != 17 ] || return 1
                    echo "$value" > "$fake"; echo "write $value" >> "$CALLS"
                    printf "4 %s\r\n" "$([ "$value" = 7 ] && echo "$SUM" || echo other)" ;;
                *ReadByte*) printf "4 %s %s\r\n" "$(cat "$fake")" "$SUM" ;;
                *"/set {fwbootmgr}"*) [ -z "${ARM_FAIL:-}" ] ;;
                *"/enum {fwbootmgr}"*) [ -n "${ARM_FAIL:-}" ] || echo "{g}" ;;
                *shutdown.exe*)
                    echo "boot with byte $(cat "$fake")" >> "$CALLS"
                    : > "$fake.booted"
                    [ -n "${LINUX:-}${WINDOWS:-}${DEAD_SERIAL:-}" ] ||
                        printf "%s" "${SERIAL-wootc: STOPPED: /wootc/stage/initrd-$SUM.img has the wrong SHA-256$nl}" >> "$PTY" ;;
            esac
        }
        nl=$'\''\r\n'\''
        rm -f "$fake.booted"
        snapshot_serial() {
            [ -z "${STALE_SERIAL:-}" ] || return 1
            [ -e "$fake.booted" ] || return 0
            [ -z "${DEAD_SERIAL:-}" ] || return 1
            copies=$((${copies:-0} + 1))
            [ "$copies" != 2 ] || printf "%s" "${LATER:-}" >> "$PTY"
        }
        qga_windows_probe() { [ -n "${WINDOWS:-}" ]; }
        qga_wait_down() { :; }
        qga_linux_probe() { [ -n "${LINUX:-}" ]; }
        qga_call() { echo "linux reboot" >> "$CALLS"; }
        qga_wait_windows() { [ -z "${NO_RETURN:-}" ]; }
        deadline_in() { echo 3; }
        past_deadline() { ticks=$((${ticks:-0} + 1)); [ "$ticks" -gt "$1" ]; }
        sleep() { :; }
        reset() { echo reset >> "$CALLS"; }
        '"${1:-stage1_changed_file_check '{g}' reset}"
}

changed_passed() { grep -q '^product_pass stage1-changed-file ' "$CALLS"; }
restored() { [ "$(cat "$BATS_TEST_TMPDIR/byte")" = 7 ]; }

@test "a changed file that stops the boot records stage1-changed-file and is restored" {
    changed
    echo "$output"; cat "$CALLS"
    [ "$status" -eq 0 ]
    changed_passed
    restored
    grep -qx 'boot with byte 248' "$CALLS"
    grep -qx reset "$CALLS"
    local record="$BATS_TEST_TMPDIR/stage1-changed-file.txt"
    grep -q "^file=C:\\\\wootc\\\\stage\\\\initrd-$SUM.img$" "$record"
    grep -q '^serial=wootc: STOPPED: .* has the wrong SHA-256$' "$record"
    grep -q '^volume=Volume - C: is NOT Dirty$' "$record"
    grep -q "^restored_sha256=$SUM$" "$record"
}

@test "a changed file that does not stop as required records no pass and is restored" {
    local knobs
    for knobs in 'SERIAL=wootc: STOPPED: Windows is hibernated' LINUX=1 ARM_FAIL=1; do
        export "${knobs?}"
        changed
        unset "${knobs%%=*}"
        [ "$status" -eq 0 ] || { echo "$knobs: $output"; return 1; }
        if changed_passed; then echo "$knobs passed"; return 1; fi
        grep -qE '^(product|infra)_fail' "$CALLS"
        restored || { echo "$knobs: not restored"; return 1; }
    done
}

# failed_as <infra|product>: one failure of that kind, no other, and no pass.
failed_as() {
    cat "$CALLS"
    ! changed_passed && [ "$(grep -cE '^(product|infra)_fail' "$CALLS")" = 1 ] &&
        grep -q "^${1}_fail" "$CALLS"
}

stop_line() { echo "wootc: STOPPED: /wootc/stage/initrd-$(printf 'good' | sha256sum | cut -d' ' -f1).img has the wrong SHA-256"; }

@test "a stop line that is copied while it is written is read to its end" {
    local full
    full=$(stop_line)
    SERIAL=${full:0:40} LATER="${full:40}"$'\r\n' changed
    cat "$CALLS"
    [ "$status" -eq 0 ]
    changed_passed
}

@test "a stop line mixed with the kernel log copy still counts its clean copy" {
    local full mixed
    full=$(stop_line)
    mixed="${full:0:40}[    9.1] $full"$'\r\n'"${full:40}"$'\r\n'
    SERIAL="$mixed"'wootc: Linux did not start. Windows was not changed.' changed
    cat "$CALLS"
    [ "$status" -eq 0 ]
    changed_passed
    # The mixed copy alone, before the clean one has arrived.
    SERIAL="${full:0:40}[    9.1] wootc: STOPPED: ${full:40}"$'\r\n' LATER="[    9.2] $full"$'\r\n' changed
    cat "$CALLS"
    changed_passed
}

@test "no reset when Windows answers instead of the stage" {
    WINDOWS=1 changed
    [ "$status" -eq 0 ]
    failed_as product
    if grep -qx reset "$CALLS"; then return 1; fi
    restored
}

@test "no reset when nothing identifies itself and there is no stop line" {
    SERIAL='' changed
    [ "$status" -ne 0 ]
    failed_as product
    if grep -qx reset "$CALLS"; then return 1; fi
}

@test "a serial console that cannot be read is not called a product failure" {
    DEAD_SERIAL=1 changed
    [ "$status" -ne 0 ]
    failed_as infra
    if grep -qx reset "$CALLS"; then return 1; fi
    # Without a copy from before the reboot, no boot is made.
    STALE_SERIAL=1 changed
    [ "$status" -eq 0 ]
    failed_as infra
    if grep -q '^boot ' "$CALLS"; then return 1; fi
    restored
}

@test "a boot that could not be made is not called a product failure" {
    ARM_FAIL=1 changed
    [ "$status" -eq 0 ]
    grep -q '^infra_fail' "$CALLS"
    if grep -q '^product_' "$CALLS"; then cat "$CALLS"; return 1; fi
    restored
}

@test "a dirty volume or a failed restore records no stage1-changed-file" {
    DIRTY='Volume - C: is Dirty' changed
    [ "$status" -eq 0 ]
    if changed_passed; then return 1; fi
    grep -q '^product_fail' "$CALLS"
    restored
    BAD_RESTORE=1 changed
    if changed_passed; then return 1; fi
    grep -q '^infra_fail' "$CALLS"
}

@test "no Windows after the changed file fails the check" {
    NO_RETURN=1 changed
    [ "$status" -ne 0 ]
    if changed_passed; then return 1; fi
}

@test "no file is changed before stage1-boot passed" {
    PASSED=false changed
    [ "$status" -eq 0 ]
    [ ! -s "$CALLS" ]
}

@test "the run makes the changed-file check only with the switch on" {
    local block
    block=$(sed -n '/^    # A changed file must stop the stage (ADR 0007)/,/^    fi$/p' "$E2E_DIR/run-e2e.sh")
    [ -n "$block" ]
    # shellcheck disable=SC2016 # expanded in the inner shell
    run env BLOCK="$block" bash -c 'set -euo pipefail
        stage1_changed_file_check() { echo "check $*"; }
        PHASE2_GUID={g}; STAGE1=true; eval "$BLOCK"; STAGE1=false; eval "$BLOCK"'
    [ "$status" -eq 0 ]
    [ "$output" = "check {g} phase2_monitor_reset" ]
}

# run-e2e.sh's own lines, from the switch to the required assertions.
required() {
    # shellcheck disable=SC2016 # expanded in the inner shell
    run env BLOCK="$(sed -n '/^# The same for the boot through the small startup stage/,/^fi$/p' "$E2E_DIR/run-e2e.sh")" \
        STAGE1="$1" RESULT_REQUIRED="$2" bash -c 'set -u; eval "$BLOCK"; echo "$RESULT_REQUIRED"'
    [ "$status" -eq 0 ]
}

@test "a run with the switch on cannot pass without stage1-boot" {
    required true ''
    [ "$output" = stage1-boot,stage1-changed-file ]
    required true gui-install
    [ "$output" = gui-install,stage1-boot,stage1-changed-file ]
    required false gui-install
    [ "$output" = gui-install ]
    # The ledger takes the name only if results.py knows it.
    python3 -I "$E2E_DIR/lib/results.py" init "$BATS_TEST_TMPDIR/ledger" r --required stage1-boot,stage1-changed-file
}

@test "only the stage workflow turns the stage on, with Secure Boot and the normal ESP" {
    local manual="$WORKFLOWS/windows-e2e-stage1.yml"
    grep -q 'stage1: { type: boolean, default: false }' "$WORKFLOWS/windows-e2e-hosted.yml"
    [ "$(grep -c "WOOTC_E2E_STAGE1: \${{ inputs.stage1 && '1' || '0' }}" "$WORKFLOWS/windows-e2e-hosted.yml")" = 2 ]
    run grep -lE '^ +stage1: true' "$WORKFLOWS"/*.yml
    [ "$output" = "$manual" ]
    run grep -E '^  (push|pull_request|pull_request_target|workflow_run|workflow_call):|: write|secrets|own_kernel|small_esp' "$manual"
    [ "$status" -eq 1 ]
}

@test "the stage workflow runs weekly on its own slot, with defaults for a run without inputs" {
    local manual="$WORKFLOWS/windows-e2e-stage1.yml" slot
    slot=$(sed -n "s/^ *- cron: *'\(.*\)'.*/\1/p" "$manual")
    # One day of the week, so weekly.
    [[ "$slot" =~ ^[0-9]+\ [0-9]+\ \*\ \*\ [0-6]$ ]]
    [ "$(grep -lF "cron: '$slot'" "$WORKFLOWS"/*e2e*.yml)" = "$manual" ]
    grep -q '^  workflow_dispatch:' "$manual"
    grep -qF "image:       \${{ inputs.image || 'ghcr.io/projectbluefin/dakota:stable' }}" "$manual"
    grep -qF "win_version: \${{ inputs.win_version || '11' }}" "$manual"
}

@test "the Linux and the returned Windows each get a screen capture after their check" {
    local linux windows name
    linux=$(grep -E '^ +if \[ "\$STAGE1" = true \]; then stage1_linux_check' "$E2E_DIR/run-e2e.sh")
    windows=$(grep -E '^ +if \[ "\$STAGE1" = true \]; then stage1_windows_check' "$E2E_DIR/run-e2e.sh")
    for name in linux windows; do
        : > "$CALLS"
        # shellcheck disable=SC2016 # expanded in the inner shell
        run env LINE="${!name}" CALLS="$CALLS" bash -c 'set -euo pipefail
            for f in stage1_linux_check stage1_windows_check vm_screendump; do
                eval "$f() { echo \"$f \$*\" >> \"\$CALLS\"; }"
            done
            STAGE1=true; eval "$LINE"; STAGE1=false; eval "$LINE"'
        [ "$status" -eq 0 ]
        [ "$(cat "$CALLS")" = "stage1_${name}_check 
vm_screendump stage1-$name" ]
    done
}

@test "a capture that fails does not fail the run" {
    # shellcheck disable=SC2016 # expanded in the inner shell
    run env FUNCTION="$(sed -n '/^vm_screendump() {$/,/^}$/p' "$E2E_DIR/run-e2e.sh")" \
        ARTIFACT_DIR="$BATS_TEST_TMPDIR" bash -c 'set -euo pipefail; DOCKER=false CONTAINER_NAME=c
        eval "$FUNCTION"; vm_screendump stage1-linux; echo ran'
    [ "$status" -eq 0 ]
    [ "$output" = ran ]
}

@test "a stage run uploads its small records as an artifact of their own" {
    run python3 -I - "$WORKFLOWS/windows-e2e-hosted.yml" <<'PY'
import re, sys
steps = re.split(r'^ {6}- ', open(sys.argv[1]).read(), flags=re.M)
sanitizer = next(i for i, s in enumerate(steps) if re.search(r'^ +id: safe_logs$', s, re.M))
own = [i for i, s in enumerate(steps)
       if 'uses: actions/upload-artifact@' in s and re.search(r'^ +name: stage1-records-', s, re.M)]
assert len(own) == 1 and own[0] > sanitizer
step = steps[own[0]]
condition = re.search(r'^ +if: (.*)$', step, re.M)[1]
assert {p.strip() for p in condition.split('&&')} == {
    'always()', 'inputs.stage1', "steps.safe_logs.outcome == 'success'"}
assert re.search(r'^ +retention-days: 90$', step, re.M)
for part in ('case_name', 'github.run_id', 'github.run_attempt'):
    assert part in re.search(r'^ +name: (stage1-records-.*)$', step, re.M)[1]
paths = re.search(r'^( +)path: \|\n((?:\1 +.*\n)+)', step, re.M)[2].split()
run_dir = ['results.jsonl', 'stage1-boot.txt', 'stage1-changed-file.txt', 'stage1-sha256.txt', 'stage1-serial.txt',
           'stage1-linux.png', 'stage1-linux.ppm', 'stage1-windows.png', 'stage1-windows.ppm']
assert sorted(paths) == sorted('/tmp/evidence/*/' + n for n in run_dir + ['stage1-esp-*-grub.cfg'])
PY
    echo "$output"
    [ "$status" -eq 0 ]
}
