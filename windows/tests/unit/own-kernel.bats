#!/usr/bin/env bats
# own-kernel.bats — WOOTC_E2E_OWN_KERNEL=1 (#717): the E2E boot of the
# "(own kernel, experimental)" entry with Secure Boot off.
#
# The guest is a stub around a directory that stands for the Windows ESP: the
# PowerShell writes really change it, so the tests read what GRUB would read.
# No VM, no QGA.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    WORKFLOWS="$REPO_ROOT/../.github/workflows"
    E2E_DIR="$REPO_ROOT/tests/e2e"
    E2E="$E2E_DIR/run-e2e.sh"
    CHECK="$E2E_DIR/own-kernel-check.py"
    CALLS="$BATS_TEST_TMPDIR/calls"
    ESP="$BATS_TEST_TMPDIR/esp"
    STORAGE_DIR="$BATS_TEST_TMPDIR/storage"
    ARTIFACT_DIR="$BATS_TEST_TMPDIR/artifacts"
    mkdir -p "$ESP/EFI/fedora" "$ESP/EFI/wootc" "$ESP/EFI/redhat" "$STORAGE_DIR" "$ARTIFACT_DIR"
    : > "$CALLS"
    menu > "$ESP/EFI/fedora/grub.cfg"
    menu > "$ESP/EFI/wootc/grub.cfg"
    # Another system's menu: never read as ours, never written.
    printf 'set default=3\n' > "$ESP/EFI/redhat/grub.cfg"
    export REPO_ROOT E2E_DIR E2E CALLS ESP STORAGE_DIR ARTIFACT_DIR
}

absent() {
    if grep "$@"; then echo "unexpected match: $*" >&2; return 1; fi
}

# The shape wootc-cfs-boot writes, with the hook's own indented default line.
menu() {
    cat <<'CFG'
# wootc Phase 2 (composefs): bootc's entries from /sysroot/boot/loader/entries
set default=0
set timeout=5
if [ -n "${wootc_graduate}" ]; then
    set default=0
fi

menuentry 'Dakota & Co 1.0' {
    linux /EFI/wootc/deployer-vmlinuz root=UUID=1 loop=/wootc/disks/root.disk
}

menuentry 'Dakota & Co 1.0 (own kernel, experimental)' {
    linux /EFI/wootc/bootc_composefs-abc-vmlinuz root=UUID=1 loop=/wootc/disks/root.disk
}
CFG
}

OWN_CMDLINE='BOOT_IMAGE=(hd0,gpt1)/EFI/wootc/bootc_composefs-abc-vmlinuz root=UUID=1 loop=/wootc/disks/root.disk'

# drive <linux|windows|none>, with the guest's answers from the environment.
drive() {
    SEEN="$1" CMDLINE="${CMDLINE-$OWN_CMDLINE}" run bash -c '
        set -uo pipefail
        SCRIPT_DIR="$E2E_DIR" PTY="$STORAGE_DIR/qemu.pty" BOOTED=windows
        source "$E2E_DIR/lib/engine-install.sh"
        source "$E2E_DIR/lib/linux-graduation.sh"
        source "$E2E_DIR/lib/own-kernel.sh"
        rec() { printf "%s\n" "$*" >> "$CALLS"; }
        step() { :; }; pass() { :; }; info() { :; }; warn() { rec "warn $*"; }
        product_pass() { rec "product_pass $1"; }
        product_fail() { rec "product_fail $*"; }
        infra_fail() { rec "infra_fail $*"; }
        deadline_in() { echo 3; }
        T=0; past_deadline() { T=$((T + 1)); [ "$T" -gt "$1" ]; }
        sleep() { :; }
        snapshot_serial() { echo "Kernel panic - not syncing" > "$PTY"; }
        list_esp() {
            local rel
            for rel in EFI/fedora/grub.cfg EFI/redhat/grub.cfg EFI/wootc/grub.cfg; do
                [ ! -f "$ESP/$rel" ] || echo "CFG $rel $(base64 -w0 < "$ESP/$rel")"
            done
            [ "${FREE-1234567}" = "" ] || echo "FREE ${FREE-1234567}"
            echo "SIZE 42 deployer-vmlinuz"
            local size n=0
            for size in ${INITRDS:-}; do n=$((n + 1)); echo "SIZE $size bootc_composefs-d$n-initrd"; done
            echo END
        }
        qga_powershell() {
            local rel data
            case "$1" in
                *WriteAllBytes*)
                    rel=$(grep -oE "EFI/[a-z]+/grub\.cfg" <<<"$1" | head -1)
                    data=$(sed -n "s/.*FromBase64String(\"\([^\"]*\)\").*/\1/p" <<<"$1")
                    rec "write $rel"
                    base64 -d <<<"$data" > "$ESP/$rel" ;;
                *ReadAllBytes*) list_esp | sed "s/\$/\r/" ;;
                *"/enum {fwbootmgr}"*) [ "${BCD:-yes}" = no ] || echo "bootsequence {guid-1}" ;;
                *shutdown.exe*)
                    rec "windows-reboot"
                    cp "$ESP/EFI/fedora/grub.cfg" "$ARTIFACT_DIR/booted.cfg"
                    BOOTED="$SEEN" ;;
                *Length*) echo 1024 ;;
            esac
            return 0
        }
        qga_wait_down() { :; }
        qga_linux_probe() { [ "$BOOTED" = linux ]; }
        qga_windows_probe() { [ "$BOOTED" = windows ]; }
        qga_call() {
            case "$*" in
                *"systemctl reboot"*) rec "linux-reboot"; BOOTED=windows ;;
                *modprobe*)
                    echo "cmdline=$CMDLINE"
                    echo "release=7.9.1"
                    echo "modules_dir=${MODULES_DIR:-present}"
                    [ "${MODULE-dummy}" = "" ] || {
                        echo "module=${MODULE-dummy}"
                        echo "module_file=/lib/modules/7.9.1/kernel/${MODULE-dummy}.ko.zst"
                        echo "modprobe_exit=${MODPROBE:-0}"
                        echo "module_loaded=${LOADED:-yes}"
                    }
                    echo END ;;
                *ExecMainExitTimestampMonotonic*)
                    if [ "${SYNC:-ok}" = never ]; then
                        printf "ActiveState=inactive\nExecMainExitTimestampMonotonic=0\n"
                    else
                        [ "${SYNC:-ok}" = broken ] || sed -i "s/^set default=.*/set default=0/" "$ESP/EFI/fedora/grub.cfg" "$ESP/EFI/wootc/grub.cfg"
                        printf "ActiveState=inactive\nExecMainExitTimestampMonotonic=99\n"
                    fi ;;
                *HOST_ESP_UUID*) list_esp ;;
            esac
            return 0
        }
        p2_reboot_observe() { echo windows; }
        qga_wait_windows() { [ "$BOOTED" = windows ]; }
        own_kernel_boot_check "{guid-1}" "C:" true
        echo "rc=$?"
    '
    echo "$output"
    cat "$CALLS"
}

defaults_are_zero() {
    [ "$(grep -c '^set default=0$' "$ESP/EFI/fedora/grub.cfg")" = 1 ]
    [ "$(grep -c '^set default=0$' "$ESP/EFI/wootc/grub.cfg")" = 1 ]
}

@test "the own-kernel entry boots, the menu is reset, Windows returns: own-kernel-boot is recorded" {
    drive linux
    [[ "$output" == *"rc=0"* ]]
    grep -qx 'product_pass own-kernel-boot' "$CALLS"
    absent -qE '^(product|infra)_fail' "$CALLS"
    grep -qx 'linux-reboot' "$CALLS"
    # What GRUB read on that boot selected the entry by its exact title.
    grep -qxF "set default='Dakota & Co 1.0 (own kernel, experimental)'" "$ARTIFACT_DIR/booted.cfg"
    defaults_are_zero
    absent -q '^write EFI/redhat' "$CALLS"
}

@test "the default-line edit changes only that line, with LF ends and no BOM" {
    menu > "$BATS_TEST_TMPDIR/in.cfg"
    python3 "$CHECK" select "$BATS_TEST_TMPDIR/in.cfg" "$BATS_TEST_TMPDIR/out.cfg" own
    run diff "$BATS_TEST_TMPDIR/in.cfg" "$BATS_TEST_TMPDIR/out.cfg"
    [ "$(grep -c '^[<>]' <<<"$output")" = 2 ]
    [[ "$output" == *"> set default='Dakota & Co 1.0 (own kernel, experimental)'"* ]]
    absent -q $'\r' "$BATS_TEST_TMPDIR/out.cfg"
    [ "$(head -c 7 "$BATS_TEST_TMPDIR/out.cfg")" = '# wootc' ]
    # And back again, byte for byte.
    python3 "$CHECK" select "$BATS_TEST_TMPDIR/out.cfg" "$BATS_TEST_TMPDIR/back.cfg" 0
    cmp "$BATS_TEST_TMPDIR/in.cfg" "$BATS_TEST_TMPDIR/back.cfg"
}

@test "a missing, a second, or an already-default entry fails before anything is written" {
    for change in '/own kernel, experimental/,/^}/d' \
                  "s/^menuentry 'Dakota & Co 1.0' {/menuentry 'Two (own kernel, experimental)' {/" \
                  's/^set default=0$/set default=1/'; do
        : > "$CALLS"
        menu | sed "$change" > "$ESP/EFI/fedora/grub.cfg"
        drive linux
        grep -q '^product_fail' "$CALLS"
        absent -qE '^(product_pass|write|windows-reboot)' "$CALLS"
    done
}

@test "a missing entry reports the free space and the file sizes of the ESP" {
    menu | sed '/own kernel, experimental/,/^}/d' > "$ESP/EFI/fedora/grub.cfg"
    drive linux
    [[ "$output" == *1234567* ]]
    [[ "$output" == *deployer-vmlinuz* ]]
}

# missing_entry: the run without the entry must fail and write nothing.
missing_entry() {
    : > "$CALLS"
    menu | sed '/own kernel, experimental/,/^}/d' > "$ESP/EFI/fedora/grub.cfg"
    drive linux
    [ "$(grep -c '^product_fail' "$CALLS")" = 1 ]
    absent -qE '^(product_pass|write|windows-reboot)' "$CALLS"
}

@test "a missing entry on an ESP without the reserve fails and names the shortage" {
    FREE=16777215 INITRDS=224395264 missing_entry
    grep '^product_fail' "$CALLS" | grep 'too small' | grep -w 16777215 | grep -qw 16777216
}

@test "a missing entry on an ESP with the reserve does not blame a later initrd" {
    # The free space of run 51558714042, less than one more initrd.
    for free in 16777216 187781120; do
        FREE=$free INITRDS=224395264 missing_entry
        absent -q 'too small' "$CALLS"
        grep '^product_fail' "$CALLS" | grep -q SecureBoot
    done
}

@test "a missing entry without a recorded free space fails and guesses no cause" {
    FREE='' missing_entry
    absent -qE 'too small|SecureBoot' "$CALLS"
    grep '^product_fail' "$CALLS" | grep -q unknown
}

@test "a second or an already-default entry is not blamed on the space" {
    menu | sed 's/^set default=0$/set default=1/' > "$ESP/EFI/fedora/grub.cfg"
    FREE=1 INITRDS=224395264 drive linux
    grep -q '^product_fail' "$CALLS"
    absent -q 'too small' "$CALLS"
}

@test "a boot of the deployer kernel fails" {
    CMDLINE='BOOT_IMAGE=(hd0,gpt1)/EFI/wootc/deployer-vmlinuz root=UUID=1' drive linux
    grep -q '^product_fail' "$CALLS"
    absent -q '^product_pass' "$CALLS"
    grep -qx 'linux-reboot' "$CALLS"
}

@test "a missing module tree or a module that does not load fails" {
    MODULES_DIR=absent drive linux
    grep -q '^product_fail' "$CALLS"
    absent -q '^product_pass' "$CALLS"
    : > "$CALLS"
    MODPROBE=1 LOADED=no drive linux
    grep -q '^product_fail' "$CALLS"
    absent -q '^product_pass' "$CALLS"
}

@test "without a module to load the run has no pass and no product verdict" {
    MODULE='' drive linux
    grep -q '^infra_fail' "$CALLS"
    absent -q '^product_' "$CALLS"
}

@test "Windows instead of Linux fails with the serial tail, and the default is put back" {
    drive windows
    [[ "$output" == *"rc=0"* ]]
    [[ "$output" == *"Kernel panic"* ]]
    grep -q '^product_fail' "$CALLS"
    absent -q '^product_pass' "$CALLS"
    defaults_are_zero
}

@test "no agent at all fails, and says that Windows did not come back" {
    drive none
    [[ "$output" == *"rc=1"* ]]
    [[ "$output" == *"Kernel panic"* ]]
    grep -q '^product_fail' "$CALLS"
}

@test "an unverified bootsequence does not restart, and the default is put back" {
    BCD=no drive linux
    absent -qx 'windows-reboot' "$CALLS"
    grep -q '^infra_fail' "$CALLS"
    defaults_are_zero
}

@test "a menu that the sync did not reset, or a sync that never ran, fails" {
    for sync in broken never; do
        : > "$CALLS"
        menu > "$ESP/EFI/fedora/grub.cfg"
        menu > "$ESP/EFI/wootc/grub.cfg"
        SYNC="$sync" drive linux
        grep -q '^product_fail' "$CALLS"
        absent -q '^product_pass' "$CALLS"
        defaults_are_zero
    done
}

@test "the entry that wootc-cfs-boot really writes is the one this test selects" {
    local boot="$BATS_TEST_TMPDIR/boot" dir=bootc_composefs-abc
    mkdir -p "$boot/loader/entries" "$boot/$dir"
    printf 'title Dakota 1.0\nlinux /boot/%s/vmlinuz\ninitrd /boot/%s/initrd\noptions root=UUID=1 loop=/wootc/disks/root.disk\n' \
        "$dir" "$dir" > "$boot/loader/entries/a.conf"
    echo kernel > "$boot/$dir/vmlinuz"
    echo initrd > "$boot/$dir/initrd"
    : > "$ESP/EFI/wootc/wootc-owned.txt"
    echo deployer > "$ESP/EFI/wootc/deployer-vmlinuz"
    echo overlay > "$ESP/EFI/wootc/phase2-overlay.cpio"
    printf '\006\000\000\000\000' > "$BATS_TEST_TMPDIR/sb"
    WOOTC_SECURE_BOOT_VAR="$BATS_TEST_TMPDIR/sb" \
        bash "$REPO_ROOT/payload/migration/wootc-cfs-boot" sync --boot "$boot" --esp "$ESP"
    python3 "$CHECK" entry "$ESP/EFI/fedora/grub.cfg"
    drive linux
    grep -qx 'product_pass own-kernel-boot' "$CALLS"
}

# ── The knob ─────────────────────────────────────────────────────────────────

@test "the knob refuses every combination that would change what it proves" {
    knob() { env WOOTC_E2E_OWN_KERNEL=1 "$@" 2>&1; }
    for args in 'WOOTC_E2E_FIRMWARE_DB=2023 bash RUN' 'WOOTC_E2E_BITLOCKER=on bash RUN' \
                'bash RUN --offline' 'bash RUN --gui-install --replace-windows' \
                'bash RUN --gui-install --msix-package' 'bash RUN --gui-install --engine-install' \
                'WOOTC_E2E_GUI_FRONTEND=native bash RUN --gui-install --small-esp-refusal ghcr.io/projectbluefin/dakota:stable' \
                'bash RUN --phase3' 'bash RUN --recovery-check' 'bash RUN --mok-miss-first' \
                'WOOTC_E2E_SNAPSHOT_OUT=/nowhere bash RUN'; do
        # shellcheck disable=SC2086
        run knob ${args/RUN/$E2E}
        echo "$args -> $status $output"
        [ "$status" -eq 2 ]
        [[ "$output" == *WOOTC_E2E_OWN_KERNEL* ]]
    done
    run env WOOTC_E2E_OWN_KERNEL=yes bash "$E2E"
    [ "$status" -eq 2 ]
}

@test "the knob gives the EFI partition 1024 MiB before the VM starts" {
    line() { grep -nE "$1" "$E2E" | tail -1 | cut -d: -f1; }
    cp "$E2E_DIR/autounattend.xml" "$BATS_TEST_TMPDIR/answer.xml"
    bash -c 'source "$E2E_DIR/lib/engine-install.sh"; source "$E2E_DIR/lib/own-kernel.sh"
        answer_esp_render "$1" "$OWN_KERNEL_ESP_MIB"' _ "$BATS_TEST_TMPDIR/answer.xml"
    run diff "$E2E_DIR/autounattend.xml" "$BATS_TEST_TMPDIR/answer.xml"
    [ "$(grep -c '^[<>]' <<<"$output")" = 2 ]
    grep -qE '^> +<Size>1024</Size>' <<<"$output"
    [ "$(line 'answer_esp_render .*OWN_KERNEL_ESP_MIB')" -lt "$(line '^if ! compose_up_windows; then')" ]
}

@test "own-kernel-boot is required only with the knob" {
    local block
    block=$(sed -n '/^# The own-kernel boot (#717)/,/^fi$/p' "$E2E")
    [ -n "$block" ]
    required() { OWN_KERNEL="$1" RESULT_REQUIRED="$2" bash -c "$block"$'\nprintf %s "$RESULT_REQUIRED"'; }
    [ "$(required false '')" = '' ]
    [ "$(required false gui-install)" = gui-install ]
    [ "$(required true '')" = own-kernel-boot ]
    [ "$(required true gui-install)" = gui-install,own-kernel-boot ]
    python3 "$E2E_DIR/lib/results.py" init "$BATS_TEST_TMPDIR/ledger" run --scenario full-cycle --required own-kernel-boot
}

# ── The firmware ─────────────────────────────────────────────────────────────

# seed <true|false>: the calls run-e2e.sh makes before the VM starts. As on a
# fresh runner, the image can be read only after ensure_ssh_image built it.
seed() {
    OWN_KERNEL="$1" run bash -c '
        set -uo pipefail
        SCRIPT_DIR="$E2E_DIR" FIRMWARE_DB="${FIRMWARE_DB:-}" DOCKER=template
        info() { :; }; infra_fail() { echo "infra_fail $*"; }
        ensure_ssh_image() {
            echo ensure-image >> "$CALLS"
            [ "${BUILD:-ok}" = ok ] || return 1
            IMAGE_BUILT=true
        }
        template() {
            echo "container $*" >> "$CALLS"
            [ "${IMAGE_BUILT:-false}" = true ] || return 125
            echo template-vars
        }
        virt-fw-vars() { echo "virt-fw-vars $*" >> "$CALLS"; }
        source "$E2E_DIR/lib/own-kernel.sh"
        eval "$(sed -n "/^firmware_vars_from_template() {/,/^}/p;/^seed_firmware_db() {/,/^}/p" "$E2E")"
        eval "$(sed -n "/^own_kernel_discard_vars/p;/^seed_firmware_db ||/p;/^own_kernel_seed_vars ||/p" "$E2E")"
    '
    echo "$output"
}

@test "the knob turns Secure Boot off in the vars file and marks the file" {
    local vars="$STORAGE_DIR/windows_secure.vars"
    seed true
    [ "$status" -eq 0 ]
    [ "$(cat "$vars")" = template-vars ]
    grep -q -- "--inplace $vars .*--set-false SecureBootEnable" "$CALLS"
    # Vars that Windows already booted from are kept, not replaced.
    echo booted > "$vars"
    seed true
    [ "$(cat "$vars")" = booted ]
    # The next run without the knob gets Dockur's stock vars.
    seed false
    [ "$status" -eq 0 ]
    [ ! -e "$vars" ]
    [ -z "$(ls "$STORAGE_DIR")" ]
}

@test "the seeding builds the missing VM image before it reads the template" {
    seed true
    [ "$status" -eq 0 ]
    [ "$(cat "$STORAGE_DIR/windows_secure.vars")" = template-vars ]
    [ "$(sed -n 1p "$CALLS")" = ensure-image ]
    [[ "$(sed -n 2p "$CALLS")" == "container run "* ]]
}

@test "a failed image build stops the seeding and leaves no vars file" {
    BUILD=failed seed true
    [ "$status" -ne 0 ]
    grep -qx ensure-image "$CALLS"
    absent -qE '^(container|virt-fw-vars)' "$CALLS"
    [ -z "$(ls "$STORAGE_DIR")" ]
}

@test "an existing vars file causes no image build" {
    echo booted > "$STORAGE_DIR/windows_secure.vars"
    seed true
    [ "$status" -eq 0 ]
    [ "$(cat "$STORAGE_DIR/windows_secure.vars")" = booted ]
    absent -qE '^(ensure-image|container)' "$CALLS"
}

@test "without the knob a vars file that is not ours stays as it is" {
    echo dockur > "$STORAGE_DIR/windows_secure.vars"
    seed false
    [ "$(cat "$STORAGE_DIR/windows_secure.vars")" = dockur ]
    [ ! -s "$CALLS" ]
    [ "$(ls "$STORAGE_DIR")" = windows_secure.vars ]
}

@test "the knob never edits the db cell that an earlier run left" {
    echo stripped > "$STORAGE_DIR/windows_secure.vars"
    echo none > "$STORAGE_DIR/windows_secure.vars.firmware-db"
    seed true
    [ "$(cat "$STORAGE_DIR/windows_secure.vars")" = template-vars ]
}

@test "only False from Windows counts as Secure Boot off" {
    observed() {
        run env ANSWER="$2" OWN_KERNEL="$1" bash -c '
            source "$E2E_DIR/lib/own-kernel.sh"
            infra_pass() { echo pass; }; infra_fail() { echo "infra_fail"; }
            qga_powershell() { printf "%s\r\n" "$ANSWER"; }
            own_kernel_assert_secure_boot_off'
    }
    observed true False
    [ "$status" -eq 0 ]
    for answer in True error ''; do
        observed true "$answer"
        [ "$status" -ne 0 ]
        [[ "$output" == infra_fail ]]
    done
    observed false True
    [ "$status" -eq 0 ]
    [ -z "$output" ]
}

@test "run-e2e seeds before the VM, asserts in Windows, and boots the entry before uninstall" {
    line() { grep -nE "$1" "$E2E" | tail -1 | cut -d: -f1; }
    [ "$(line '^own_kernel_seed_vars \|\|')" -lt "$(line '^if ! compose_up_windows; then')" ]
    [ "$(line '^own_kernel_assert_secure_boot_off \|\|')" -gt "$(line '^assert_firmware_db \|\|')" ]
    [ "$(line 'own_kernel_boot_check "\$PHASE2_GUID"')" -gt "$(line '^    first_boot_summary_check$')" ]
    [ "$(line 'own_kernel_boot_check "\$PHASE2_GUID"')" -lt "$(line '^    uninstall_check$')" ]
}

# ── The workflows ────────────────────────────────────────────────────────────

@test "the manual workflow turns the knob on; every other caller leaves it off" {
    grep -q 'own_kernel: { type: boolean, default: false }' "$WORKFLOWS/windows-e2e-hosted.yml"
    grep -q "WOOTC_E2E_OWN_KERNEL: \${{ inputs.own_kernel && '1' || '0' }}" "$WORKFLOWS/windows-e2e-hosted.yml"
    grep -A1 'Install virt-fw-vars' "$WORKFLOWS/windows-e2e-hosted.yml" | grep -q 'inputs.own_kernel'
    # Its ESP is 512 MiB: a base image would only be downloaded and dropped.
    grep -A1 'name: Pull pre-installed Windows base image' "$WORKFLOWS/windows-e2e-hosted.yml" | grep -qF '&& !inputs.own_kernel '
    run grep -lE '^ +own_kernel: true' "$WORKFLOWS"/*.yml
    [ "$output" = "$WORKFLOWS/windows-e2e-own-kernel.yml" ]
    absent -qE '^  (schedule|push|pull_request|workflow_run|workflow_call):|: write|secrets' "$WORKFLOWS/windows-e2e-own-kernel.yml"
    absent -q 'own.kernel' "$E2E_DIR/matrix.tsv"
}

# ── Secure Boot after the Windows install ────────────────────────────────────

# Dockur's full install replaces the seeded vars with the stock ones (run
# 51586969563). after_install <true|false> runs the step that follows it, with
# a runtime stub that keeps the state of the container in files.
after_install() {
    local vars="$STORAGE_DIR/windows_secure.vars"
    [ "${VARS:-yes}" = no ] || echo windows-boot-entries > "$vars"
    cat > "$BATS_TEST_TMPDIR/docker" <<'SH'
#!/usr/bin/env bash
case "$1" in
    exec)
        case "$3" in
            pkill) echo hold-loop >> "$CALLS" ;;
            ps) if [ -e "$ESP/powered-off" ]; then echo tini; else echo qemu-system-x86_64; fi ;;
        esac ;;
    stop) echo container-stop >> "$CALLS" ;;
    start) echo container-start >> "$CALLS" ;;
esac
SH
    chmod +x "$BATS_TEST_TMPDIR/docker"
    OWN_KERNEL="$1" run bash -c '
        set -uo pipefail
        DOCKER="$BATS_TEST_TMPDIR/docker" CONTAINER_NAME=vm
        rec() { echo "$*" >> "$CALLS"; }
        info() { :; }; step() { :; }; warn() { echo "warn $*"; }
        infra_fail() { rec "infra_fail $*"; }
        sleep() { :; }
        deadline_in() { echo 3; }
        polls=0
        past_deadline() { polls=$((polls + 1)); [ "$polls" -gt "$1" ]; }
        qga_powershell() {
            case "$1" in
                *Confirm-SecureBootUEFI*) printf "%s\r\n" "${SB:-True}" ;;
                *"shutdown.exe /s"*)
                    rec windows-shutdown
                    [ "${POWEROFF:-ok}" != ok ] || : > "$ESP/powered-off"
                    # Dockur writes its marker when QEMU has exited.
                    [ "${INSTALLED:-yes}" = no ] || : > "$STORAGE_DIR/windows.boot" ;;
            esac
        }
        qga_wait_windows() { rec qga-wait; [ "${BACK:-yes}" = yes ]; }
        qga_call() { rec "qga $*"; }
        qga_wait_settled() { rec qga-settled; }
        virt-fw-vars() { rec "virt-fw-vars $*"; }
        source "$E2E_DIR/lib/vm-start.sh"
        wootc_vm_configure "$DOCKER" "$CONTAINER_NAME" "$E2E_DIR" compose.yml false
        source "$E2E_DIR/lib/own-kernel.sh"
        own_kernel_secure_boot_off_after_install
    '
    echo "$output"
    cat "$CALLS"
}

@test "after the install the VM is stopped, the vars are edited, and it starts again" {
    after_install true
    [ "$status" -eq 0 ]
    local vars="$STORAGE_DIR/windows_secure.vars"
    printf '%s\n' hold-loop windows-shutdown container-stop \
        "virt-fw-vars --loglevel warning --inplace $vars --set-false SecureBootEnable" \
        container-start qga-wait 'qga settime' qga-settled | diff - "$CALLS"
    # The file that Windows booted from is edited, not replaced.
    [ "$(cat "$vars")" = windows-boot-entries ]
    [ -e "$vars.own-kernel" ]
}

@test "without Dockur's install marker the container is not stopped" {
    INSTALLED=no after_install true
    [ "$status" -ne 0 ]
    grep -q '^infra_fail .*windows\.boot' "$CALLS"
    absent -qE '^(container-|virt-fw-vars)' "$CALLS"
}

@test "a Windows that does not power off is not stopped or edited" {
    POWEROFF=no after_install true
    [ "$status" -ne 0 ]
    grep -q '^infra_fail .*did not power off' "$CALLS"
    absent -qE '^(container-|virt-fw-vars)' "$CALLS"
}

@test "a missing vars file fails before Windows is shut down" {
    VARS=no after_install true
    [ "$status" -ne 0 ]
    grep -q '^infra_fail .*windows_secure\.vars' "$CALLS"
    absent -qE '^(windows-shutdown|container-|virt-fw-vars)' "$CALLS"
}

@test "a VM that does not come back fails" {
    BACK=no after_install true
    [ "$status" -ne 0 ]
    grep -q '^infra_fail .*did not come back' "$CALLS"
}

@test "without the knob, or with Secure Boot already off, the VM is not touched" {
    after_install false
    [ "$status" -eq 0 ]
    [ ! -s "$CALLS" ]
    SB=False after_install true
    [ "$status" -eq 0 ]
    [ ! -s "$CALLS" ]
}

@test "run-e2e turns Secure Boot off after Windows settled and before it asserts that" {
    line() { grep -nE "$1" "$E2E" | head -1 | cut -d: -f1; }
    local step
    step=$(line '^own_kernel_secure_boot_off_after_install \|\|')
    [ "$step" -gt "$(line '^qga_wait_settled$')" ]
    [ "$step" -lt "$(line '^wootc_layer_qga ')" ]
    [ "$step" -lt "$(line '^own_kernel_assert_secure_boot_off \|\|')" ]
}
