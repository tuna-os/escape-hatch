#!/usr/bin/env bats
# phase2-luks-deploy.bats: what deploy.sh does so that Phase 2 of an encrypted
# install can ask for the passphrase (#604): time to type it, crypt support in
# the initramfs, and the rd.luks argument in every boot entry. These tests run
# the shipped functions and commands, not a copy of them.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    DEPLOY="$REPO_ROOT/payload/deployer/deploy.sh"
    T="$BATS_TEST_TMPDIR"
    log() { echo "LOG $*"; }
    err() { echo "ERR $*"; }
    for fn in phase2_timeout_karg phase2_dracut_modules phase2_crypt_guard bls_luks_args_check; do
        sed -n "/^$fn() {/,/^}/p" "$DEPLOY" > "$T/$fn.sh"
        [ -s "$T/$fn.sh" ] || { echo "deploy.sh has no $fn"; return 1; }
        # shellcheck disable=SC1090
        source "$T/$fn.sh"
    done
}

# ── rd.timeout ───────────────────────────────────────────────────────────────

@test "only a passphrase install waits longer for its root device" {
    for LUKS_TYPE in luks-passphrase tpm2-luks-passphrase; do
        [ "$(phase2_timeout_karg)" = rd.timeout=900 ]
    done
    for LUKS_TYPE in none tpm2-luks; do
        [ "$(phase2_timeout_karg)" = rd.timeout=120 ]
    done
}

@test "the Phase-2 arguments carry the chosen timeout" {
    MGMT_KARG=a SSHD_KARG='' LUKS_TYPE=luks-passphrase
    eval "$(grep -E '^(TIMEOUT_KARG|LOOP_KARG|PHASE2_KARGS)=' "$DEPLOY")"
    [[ " $PHASE2_KARGS " == *" rd.timeout=900 "* ]]
}

# ── the dracut calls ─────────────────────────────────────────────────────────

# The --add value of every dracut call in deploy.sh, one for each line.
dracut_adds() { # <luks type>
    LUKS_TYPE="$1"
    chroot() {
        while [ $# -gt 0 ]; do
            [ "$1" != --add ] || echo "$2" >> "$T/adds"
            shift
        done
    }
    timeout() { shift; "$@"; }
    DEPLOY_ROOT=/x KVER=k INITRD_CHROOT_PATH=/i DRACUT_OMIT=o
    DRACUT_INSTALL_ARGS=() DRACUT_INCLUDE_ARGS=()
    : > "$T/adds"
    sed -n '/timeout 900 chroot "\$DEPLOY_ROOT" dracut --force --no-hostonly/,/dracut-regen\.log/p' "$DEPLOY" \
        | sed 's| > /tmp/dracut-regen.log 2>&1||' > "$T/regen.sh"
    sed -n 's/.*if ! \(timeout 900 chroot .*--regenerate-all.*\); then/\1/p' "$DEPLOY" >> "$T/regen.sh"
    # shellcheck disable=SC1091
    source "$T/regen.sh"
    cat "$T/adds"
}

@test "both dracut calls ask for crypt on an encrypted install" {
    for type in luks-passphrase tpm2-luks tpm2-luks-passphrase; do
        run dracut_adds "$type"
        [ "${#lines[@]}" -eq 2 ]
        for l in "${lines[@]}"; do [ "$l" = 'ostree wootc-boot crypt' ]; done
    done
}

@test "both dracut calls are unchanged on an unencrypted install" {
    run dracut_adds none
    [ "${#lines[@]}" -eq 2 ]
    for l in "${lines[@]}"; do [ "$l" = 'ostree wootc-boot' ]; done
}

# ── the initramfs guard ──────────────────────────────────────────────────────

HEAD='Image: /boot/initramfs.img: 90M
========================================================================'
DIR='drwxr-xr-x   3 root     root            0 Jan  1  1970 usr/lib/systemd'
CRYPT='-rwxr-xr-x   1 root     root       100000 Jan  1  1970 usr/lib/systemd/systemd-cryptsetup'
CRYPT_BIN='-rwxr-xr-x   1 root     root       100000 Jan  1  1970 usr/bin/systemd-cryptsetup'
CRYPT_LINK='lrwxrwxrwx   1 root     root           28 Jan  1  1970 usr/lib/systemd/systemd-cryptsetup -> ../../bin/systemd-cryptsetup'
GENERATOR='-rwxr-xr-x   1 root     root        50000 Jan  1  1970 usr/lib/systemd/system-generators/systemd-cryptsetup-generator'
DMCRYPT='-rw-r--r--   1 root     root        30000 Jan  1  1970 usr/lib/modules/6.12/kernel/drivers/md/dm-crypt.ko.xz'

guard() { LUKS_TYPE="${2:-luks-passphrase}"; run phase2_crypt_guard "$1"; }

@test "an initramfs that can unlock the root passes" {
    guard "$HEAD"$'\n'"$DIR"$'\n'"$CRYPT"$'\n'"$DMCRYPT"
    [ "$status" -eq 0 ]
    [[ "$output" != *ERR* ]]
    guard "$HEAD"$'\n'"$DIR"$'\n'"$CRYPT_BIN"$'\n'"$CRYPT_LINK"$'\n'"$DMCRYPT"
    [ "$status" -eq 0 ]
    [[ "$output" != *ERR* ]]
}

@test "an initramfs without the systemd-cryptsetup binary fails the deploy" {
    # A generator, or a link to a program that is not there, unlocks nothing.
    for rest in "$DMCRYPT" "$GENERATOR" "$CRYPT_LINK"; do
        guard "$HEAD"$'\n'"$DIR"$'\n'"$rest"
        [ "$status" -ne 0 ]
        [[ "$output" == *'[FAIL]'* ]]
    done
}

@test "a dm-crypt module that is not listed is only logged" {
    guard "$HEAD"$'\n'"$DIR"$'\n'"$CRYPT"
    [ "$status" -eq 0 ]
    [[ "$output" == *dm-crypt* && "$output" != *'[FAIL]'* ]]
}

@test "a listing that cannot be read is a warning, not a verdict" {
    # lsinitrd prints its header even when it cannot read the archive.
    for listing in '' "$HEAD"; do
        guard "$listing"
        [ "$status" -eq 0 ]
        [[ "$output" == *'[WARN]'* && "$output" != *'[FAIL]'* && "$output" != *'[PASS]'* ]]
    done
}

@test "an unencrypted install has no crypt guard" {
    guard "$HEAD"$'\n'"$DIR" none
    [ "$status" -eq 0 ]
    [ -z "$output" ]
}

# ── the boot entries ─────────────────────────────────────────────────────────

entry() { printf 'title x\noptions root=UUID=1 %s\n' "$2" > "$T/entries/$1.conf"; }
bls() { LUKS_TYPE="${1:-luks-passphrase}"; run bls_luks_args_check "$T/entries"; }

@test "boot entries that name the LUKS container pass" {
    mkdir "$T/entries"
    entry a 'rd.luks.name=c0c0-1=root'
    entry b 'rd.luks.uuid=c0c0-1 quiet'
    bls
    [ "$status" -eq 0 ]
    [[ "$output" == *'[PASS]'* ]]
}

@test "one boot entry without the LUKS argument fails the deploy and is named" {
    mkdir "$T/entries"
    entry a 'rd.luks.name=c0c0-1=root'
    # Another rd.luks argument, or the text outside the options, unlocks nothing.
    entry second 'rd.luks.options=discard'
    echo '# rd.luks.name=c0c0-1=root' >> "$T/entries/second.conf"
    bls
    [ "$status" -ne 0 ]
    [[ "$output" == *'[FAIL]'*second.conf* && "$output" != *'[PASS]'* ]]
}

@test "no boot entry at all is not a pass" {
    mkdir "$T/entries"
    bls
    [ "$status" -ne 0 ]
    [[ "$output" != *'[PASS]'* ]]
}

@test "an unencrypted install needs no LUKS argument" {
    mkdir "$T/entries"
    entry a quiet
    bls none
    [ "$status" -eq 0 ]
    [ -z "$output" ]
}

@test "a failed guard or a failed entry check stops the deploy" {
    # The shipped call lines, with a failing check behind them.
    LUKS_TYPE=luks-passphrase
    for fn in phase2_crypt_guard bls_luks_args_check; do
        call=$(grep -E "^ +$fn .*\|\| exit 1\$" "$DEPLOY")
        [ "$(wc -l <<<"$call")" -eq 1 ]
        run bash -c "chroot() { :; }; $fn() { return 1; }; DEPLOY_ROOT=/x INITRD_CHROOT_PATH=/i; $call
            echo went-on"
        [ "$status" -eq 1 ]
        [ -z "$output" ]
    done
}
