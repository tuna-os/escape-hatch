#!/usr/bin/env bats
#
# The Linux-side finish of a missed MokManager countdown
# (payload/migration/wootc-mok-rearm).
#
# Bluefin and Aurora boot a Fedora-signed kernel, so a missed countdown
# starts Linux without the Universal Blue key and only the modules signed
# with it are refused (wootc run 39886118219: systemd-modules-load.service
# failed under Secure Boot). GRUB records no refused start, so the Windows
# recovery (#286) never runs. The helper asks for the key again from Linux,
# tells the person, and removes itself once the key is enrolled.
#
# mokutil is a stub here. Its --test-key answers are the texts of mokutil
# 0.7.2 (Fedora 45), whose exit codes are the reverse of later releases, so
# the stub exits as 0.7.2 does and the helper must read only the text.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    HELPER="$REPO_ROOT/payload/migration/wootc-mok-rearm"
    DEPLOY="$REPO_ROOT/payload/deployer/deploy.sh"
    WORK="$(mktemp -d)"
    mkdir -p "$WORK/bin" "$WORK/root/etc/wootc/mok/certs" "$WORK/efivars" "$WORK/keys"
    export CALLS="$WORK/calls" KEYS="$WORK/keys"
    : > "$CALLS"
    export WOOTC_MOK_ROOT="$WORK/root"
    export WOOTC_MOK_DIR="$WORK/root/etc/wootc/mok"
    export WOOTC_MOK_STATE="$WORK/run/wootc/mok-rearm.json"
    export WOOTC_MOK_EFIVARS="$WORK/efivars"
    export WOOTC_MOK_WAIT=0
    export SB_STATE="SecureBoot enabled"
    export PATH="$WORK/bin:$PATH"
    cat > "$WORK/bin/mokutil" <<'EOF'
#!/usr/bin/env bash
echo "mokutil $*" >> "$CALLS"
case "$1" in
    --sb-state) echo "$SB_STATE" ;;
    --test-key)
        case "$(cat "$KEYS/$(basename "$2")" 2>/dev/null)" in
            enrolled) echo "$2 is already enrolled"; exit 1 ;;
            pending) echo "$2 is already in the enrollment request"; exit 1 ;;
            missing) echo "$2 is not enrolled"; exit 0 ;;
            *) echo "Failed to open $2" >&2; exit 255 ;;
        esac ;;
    --import)
        cat > "$CALLS.password"
        [ -e "$KEYS/import-fails" ] && exit 1
        echo pending > "$KEYS/$(basename "$2")" ;;
esac
EOF
    cat > "$WORK/bin/efibootmgr" <<'EOF'
#!/usr/bin/env bash
echo "efibootmgr $*" >> "$CALLS"
EOF
    chmod +x "$WORK/bin/mokutil" "$WORK/bin/efibootmgr"
    printf 'MOK_PASSWORD=universalblue\n' > "$WOOTC_MOK_DIR/mok.conf"
    cp "$HELPER" "$WOOTC_MOK_DIR/wootc-mok-rearm"
    # The other files the deployer installs, so removal can be observed.
    mkdir -p "$WORK/root/etc/systemd/system/multi-user.target.wants" "$WORK/root/etc/xdg/autostart"
    : > "$WORK/root/etc/systemd/system/wootc-mok-rearm.service"
    ln -s ../wootc-mok-rearm.service "$WORK/root/etc/systemd/system/multi-user.target.wants/wootc-mok-rearm.service"
    : > "$WORK/root/etc/xdg/autostart/wootc-mok-rearm-notice.desktop"
}

teardown() {
    rm -rf "$WORK"
}

key() {  # <name> <enrolled|pending|missing>
    printf 'cert' > "$WOOTC_MOK_DIR/certs/$1"
    echo "$2" > "$KEYS/$1"
}

state() {
    sed -n 's/.*"state": *"\([a-z-]*\)".*/\1/p' "$WOOTC_MOK_STATE"
}

efivar() {  # <name> <low byte> <high byte>: a UINT16 Boot#### variable
    printf "\\x07\\x00\\x00\\x00\\x$2\\x$3" > "$WOOTC_MOK_EFIVARS/$1-8be4df61-93ca-11d2-aa0d-00e098032b8c"
}

# `! cmd` does not fail a bats test (set -e ignores it); a function does.
not() { ! "$@"; }

helper_files_present() {
    [ -e "$WORK/root/etc/systemd/system/wootc-mok-rearm.service" ] \
        || [ -L "$WORK/root/etc/systemd/system/multi-user.target.wants/wootc-mok-rearm.service" ] \
        || [ -e "$WORK/root/etc/xdg/autostart/wootc-mok-rearm-notice.desktop" ] \
        || [ -e "$WOOTC_MOK_DIR" ]
}

@test "enrolled: no request, and the helper removes every file it was installed with" {
    key akmods-ublue.der enrolled
    run bash "$HELPER" boot
    [ "$status" -eq 0 ]
    [ "$(state)" = enrolled ]
    not grep -q -- '--import' "$CALLS"
    not helper_files_present
    [[ "$output" == *"removed itself"* ]]
}

@test "not enrolled, nothing pending: asks again with the catalog password" {
    key akmods-ublue.der missing
    run bash "$HELPER" boot
    [ "$status" -eq 0 ]
    grep -q -- "--import $WOOTC_MOK_DIR/certs/akmods-ublue.der" "$CALLS"
    [ "$(cat "$CALLS.password")" = "$(printf 'universalblue\nuniversalblue')" ]
    [ "$(state)" = requeued ]
    grep -q '"password": "universalblue"' "$WOOTC_MOK_STATE"
    helper_files_present
}

@test "the password comes from mok.conf, not from the helper" {
    key akmods-ublue.der missing
    printf 'MOK_PASSWORD=another\n' > "$WOOTC_MOK_DIR/mok.conf"
    run bash "$HELPER" boot
    [ "$(cat "$CALLS.password")" = "$(printf 'another\nanother')" ]
}

@test "Secure Boot off: nothing is asked and the helper stays" {
    key akmods-ublue.der missing
    SB_STATE="SecureBoot disabled" run bash "$HELPER" boot
    [ "$status" -eq 0 ]
    [ "$(state)" = sb-off ]
    not grep -q -- '--import' "$CALLS"
    helper_files_present
}

@test "a request already pending is not asked twice" {
    key akmods-ublue.der pending
    run bash "$HELPER" boot
    [ "$status" -eq 0 ]
    [ "$(state)" = pending ]
    not grep -q -- '--import' "$CALLS"
    helper_files_present
}

@test "one key enrolled and one missing: only the missing one is asked for" {
    key a-enrolled.der enrolled
    key b-missing.der missing
    run bash "$HELPER" boot
    grep -q -- "--import $WOOTC_MOK_DIR/certs/b-missing.der" "$CALLS"
    not grep -q -- "--import $WOOTC_MOK_DIR/certs/a-enrolled.der" "$CALLS"
    [ "$(state)" = requeued ]
}

@test "an import that fails is recorded, and nothing is removed" {
    key akmods-ublue.der missing
    : > "$KEYS/import-fails"
    run bash "$HELPER" boot
    [ "$status" -eq 0 ]
    [ "$(state)" = requeue-failed ]
    helper_files_present
}

@test "an answer mokutil does not usually give: wait, never remove or import" {
    key akmods-ublue.der garbled
    run bash "$HELPER" boot
    [ "$(state)" = unknown ]
    not grep -q -- '--import' "$CALLS"
    helper_files_present
}

@test "the decision reads the text, not mokutil's exit code" {
    # shellcheck disable=SC1090
    source "$HELPER"
    [ "$(key_status '/x.der is not enrolled')" = missing ]
    [ "$(key_status '/x.der is already enrolled')" = enrolled ]
    [ "$(key_status '/x.der is already in db')" = enrolled ]
    [ "$(key_status '/x.der is already in the enrollment request')" = pending ]
    [ "$(key_status 'Failed to open /x.der')" = unknown ]
    [ "$(decide 'SecureBoot disabled' missing)" = sb-off ]
    [ "$(decide 'SecureBoot enabled' enrolled enrolled)" = enrolled ]
    [ "$(decide 'SecureBoot enabled' enrolled missing)" = requeue ]
    [ "$(decide 'SecureBoot enabled' missing pending)" = pending ]
    [ "$(decide 'SecureBoot enabled')" = no-keys ]
}

@test "shutdown with a request pending points the next boot at this system" {
    key akmods-ublue.der pending
    efivar BootCurrent 04 00
    run bash "$HELPER" shutdown
    [ "$status" -eq 0 ]
    grep -qx 'efibootmgr -q -n 0004' "$CALLS"
}

@test "shutdown leaves a BootNext set by someone else alone" {
    key akmods-ublue.der pending
    efivar BootCurrent 04 00
    efivar BootNext 00 00
    run bash "$HELPER" shutdown
    not grep -q efibootmgr "$CALLS"
    [[ "$output" == *"Boot0000; left alone"* ]]
}

@test "shutdown arms nothing once the key is enrolled, or with Secure Boot off" {
    key akmods-ublue.der enrolled
    efivar BootCurrent 04 00
    run bash "$HELPER" shutdown
    not grep -q efibootmgr "$CALLS"
    echo pending > "$KEYS/akmods-ublue.der"
    SB_STATE="SecureBoot disabled" run bash "$HELPER" shutdown
    not grep -q efibootmgr "$CALLS"
}

@test "the notice shows while a request waits, with the password and the guide" {
    key akmods-ublue.der missing
    bash "$HELPER" boot
    run bash "$HELPER" notice --check
    [ "$status" -eq 0 ]
    [[ "$output" == notify:* ]]
    [[ "$output" == *"Enroll MOK"* ]]
    [[ "$output" == *"universalblue"* ]]
    grep -q 'tuna-os.github.io/escape-hatch/mok/' "$HELPER"
}

@test "the notice is quiet once enrolled, with Secure Boot off, or with no state" {
    run bash "$HELPER" notice --check
    [ "$status" -eq 1 ]
    key akmods-ublue.der enrolled
    bash "$HELPER" boot
    run bash "$HELPER" notice --check
    [ "$status" -eq 1 ]
    [[ "$output" == quiet:* ]]
}

@test "Restart in the notice restarts the PC; Show me how opens the guide" {
    key akmods-ublue.der pending
    bash "$HELPER" boot
    printf '#!/usr/bin/env bash\necho "notify-send $*" >> "$CALLS"; echo "$ANSWER"\n' > "$WORK/bin/notify-send"
    printf '#!/usr/bin/env bash\necho "systemctl $*" >> "$CALLS"\n' > "$WORK/bin/systemctl"
    printf '#!/usr/bin/env bash\necho "xdg-open $*" >> "$CALLS"\n' > "$WORK/bin/xdg-open"
    chmod +x "$WORK/bin/notify-send" "$WORK/bin/systemctl" "$WORK/bin/xdg-open"
    ANSWER=restart run bash "$HELPER" notice
    grep -q -- '--action=restart=Restart now' "$CALLS"
    grep -qx 'systemctl reboot' "$CALLS"
    ANSWER=guide run bash "$HELPER" notice
    grep -qx 'xdg-open https://tuna-os.github.io/escape-hatch/mok/' "$CALLS"
}

# ── The deployer side ───────────────────────────────────────────────────────

load_install() {
    {
        echo 'err() { echo "ERR $*"; }'
        sed -n '/^MOK_PASSWORD=/p' "$DEPLOY"
        sed -n '/^install_mok_rearm() {/,/^}/p' "$DEPLOY"
    } > "$WORK/install.sh"
    # shellcheck disable=SC1091
    source "$WORK/install.sh"
    export WOOTC_MIGRATION_SRC="$REPO_ROOT/payload/migration"
}

@test "the deployer installs the helper, the certs and the password into /etc" {
    load_install
    local stash="$WORK/stash" target="$WORK/target"
    mkdir -p "$stash/etc/pki/akmods/certs" "$target"
    printf 'der' > "$stash/etc/pki/akmods/certs/akmods-ublue.der"
    run install_mok_rearm "$stash" "$target"
    [ "$status" -eq 0 ]
    [ -x "$target/etc/wootc/mok/wootc-mok-rearm" ]
    [ "$(cat "$target/etc/wootc/mok/certs/akmods-ublue.der")" = der ]
    [ "$(cat "$target/etc/wootc/mok/mok.conf")" = "MOK_PASSWORD=universalblue" ]
    [ -f "$target/etc/systemd/system/wootc-mok-rearm.service" ]
    [ "$(readlink "$target/etc/systemd/system/multi-user.target.wants/wootc-mok-rearm.service")" = ../wootc-mok-rearm.service ]
    [ -f "$target/etc/xdg/autostart/wootc-mok-rearm-notice.desktop" ]
    # Nothing under /usr: bootc updates replace it.
    [ ! -e "$target/usr" ]
}

@test "no harvested cert: no helper" {
    load_install
    mkdir -p "$WORK/stash" "$WORK/target"
    run install_mok_rearm "$WORK/stash" "$WORK/target"
    [ "$status" -eq 0 ]
    [ ! -e "$WORK/target/etc/wootc/mok" ]
    [ ! -e "$WORK/target/etc/systemd/system/wootc-mok-rearm.service" ]
}

@test "an initramfs without the helper still deploys" {
    load_install
    export WOOTC_MIGRATION_SRC="$WORK/empty"
    mkdir -p "$WORK/stash" "$WORK/target" "$WORK/empty"
    printf 'der' > "$WORK/stash/akmods-ublue.der"
    run install_mok_rearm "$WORK/stash" "$WORK/target"
    [ "$status" -eq 0 ]
    [[ "$output" == *"not in this initramfs"* ]]
}

@test "the deployer installs it only for mokEnroll images, before the SELinux relabel" {
    local harvest install relabel
    harvest=$(grep -n 'if \[\[ "$(read_cmdline wootc.mok "")" == "enroll" \]\]; then' "$DEPLOY" | head -1 | cut -d: -f1)
    install=$(grep -n '^        install_mok_rearm "$MOK_CERT_STASH" "$DEPLOY_ROOT" || true' "$DEPLOY" | cut -d: -f1)
    relabel=$(grep -n 'setfiles -F "$SELINUX_FILE_CONTEXTS"' "$DEPLOY" | head -1 | cut -d: -f1)
    [ -n "$harvest" ] && [ -n "$install" ] && [ -n "$relabel" ]
    [ "$harvest" -lt "$install" ]
    [ "$install" -lt "$relabel" ]
    # The relabel covers every directory the helper writes.
    grep -q '^            /etc/wootc \\$' "$DEPLOY"
    grep -q '^            /etc/systemd/system \\$' "$DEPLOY"
    grep -q '^            /etc/xdg/autostart \\$' "$DEPLOY"
    # The initramfs carries the files.
    grep -q 'inst /usr/lib/wootc/migration/wootc-mok-rearm || return 1' "$REPO_ROOT/payload/deployer/module-setup.sh"
}

@test "the unit runs the helper through bash, before logins, and again at shutdown" {
    local unit="$REPO_ROOT/payload/migration/wootc-mok-rearm.service"
    grep -qx 'ExecStart=/usr/bin/bash /etc/wootc/mok/wootc-mok-rearm boot' "$unit"
    grep -qx 'ExecStop=-/usr/bin/bash /etc/wootc/mok/wootc-mok-rearm shutdown' "$unit"
    grep -qx 'RemainAfterExit=yes' "$unit"
    grep -qx 'Before=systemd-user-sessions.service' "$unit"
    grep -qx 'Exec=/usr/bin/bash /etc/wootc/mok/wootc-mok-rearm notice' \
        "$REPO_ROOT/payload/migration/wootc-mok-rearm-notice.desktop"
}
