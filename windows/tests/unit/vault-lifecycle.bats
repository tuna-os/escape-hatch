#!/usr/bin/env bats
# vault-lifecycle.bats — vault.json holds the only copy of the person's
# account. deploy.sh once shredded it at ingest, before the image pull, so
# "Try again" after a failure deployed a Linux with no account to sign in to
# (#612). These tests run the production ingest block, the shred helper and the
# end of the script: the vault survives everything that can still fail, and a
# deploy that was promised a vault stops when it has none.

setup() {
    DEPLOY="$BATS_TEST_DIRNAME/../../payload/deployer/deploy.sh"
    T="$BATS_TEST_TMPDIR"
    VAULT="$T/ntfs/wootc/install/vault.json"
    mkdir -p "${VAULT%/*}"
}

# prelude — the shell options, log stubs and vault helpers of deploy.sh.
prelude() {
    echo 'set -Eeuo pipefail; log() { echo "LOG $*"; }; err() { echo "ERR $*"; }; splash_set() { :; }; HOSTNAME=cmdline-host'
    local f
    for f in sanitize_full_name vault_full_name shred_vault; do sed -n "/^$f() {/,/^}/p" "$DEPLOY"; done
}

# ingest <wootc.vault value> [wootc.luks value] — run the ingest block against
# $T/ntfs. The passphrase it reads goes to $T/passphrase byte for byte.
ingest() {
    { prelude
      printf 'VAULT_PATH=%q; LUKS_TYPE=%q; LUKS_PASSPHRASE=""\n' "$1" "${2:-none}"
      sed -n '/^VAULT_USER=""$/,/^# What the Phase-2 boot menu calls/p' "$DEPLOY" | sed "s#/mnt/ntfs#$T/ntfs#g"
      echo 'echo "CONTINUED user=$VAULT_USER hash=$VAULT_PASSWORD_HASH host=$HOSTNAME"'
      printf 'printf %%s "$LUKS_PASSPHRASE" > %q\n' "$T/passphrase"
    } > "$T/ingest.sh"
    grep -q 'VAULT_PASSWORD_HASH=\$(jq' "$T/ingest.sh"
    run bash "$T/ingest.sh"
}

@test "ingest reads the account and leaves the vault for a retry" {
    echo '{"username":"ann","password_hash":"$6$s$h","hostname":"annpc"}' > "$VAULT"
    cp "$VAULT" "$T/before"
    ingest /wootc/install/vault.json
    [ "$status" -eq 0 ]
    [[ "$output" == *'CONTINUED user=ann hash=$6$s$h host=annpc'* ]]
    diff "$T/before" "$VAULT"
}

@test "a missing vault stops the deploy when the command line names one" {
    ingest /wootc/install/vault.json
    [ "$status" -ne 0 ]
    [[ "$output" != *CONTINUED* ]]
    [[ "$output" == *ERR* ]]
}

@test "a vault without a usable account stops the deploy" {
    for bad in '' 'garbage' '{"username":"ann"}' '{"password_hash":"$6$s$h"}'; do
        printf '%s' "$bad" > "$VAULT"
        ingest /wootc/install/vault.json
        [ "$status" -ne 0 ]
        [[ "$output" != *CONTINUED* ]]
        [ -e "$VAULT" ]
    done
}

@test "a deploy with no wootc.vault argument still runs" {
    ingest ""
    [ "$status" -eq 0 ]
    [[ "$output" == *'CONTINUED user= hash= host=cmdline-host'* ]]
}

@test "ingest reads the exact disk passphrase, and never prints it" {
    printf 'a"b\\c $HOME `id`\nsecond line\n' > "$T/want"
    jq -n --rawfile p "$T/want" '{username: "ann", password_hash: "$6$s$h", luks_passphrase: $p}' > "$VAULT"
    ingest /wootc/install/vault.json luks-passphrase
    [ "$status" -eq 0 ]
    diff "$T/want" "$T/passphrase"
    [[ "$output" != *'second line'* ]]
}

@test "passphrase encryption without a passphrase in the vault stops the deploy" {
    for member in '' ', "luks_passphrase": ""'; do
        printf '{"username":"ann","password_hash":"$6$s$h"%s}' "$member" > "$VAULT"
        for type in luks-passphrase tpm2-luks-passphrase; do
            ingest /wootc/install/vault.json "$type"
            [ "$status" -ne 0 ]
            [[ "$output" == *"ERR $type "* ]]
            [[ "$output" != *CONTINUED* ]]
        done
        ingest /wootc/install/vault.json tpm2-luks
        [ "$status" -eq 0 ]
    done
}

@test "the command line checks do not ask for a passphrase before the vault is read" {
    { prelude; echo 'LUKS_TYPE=luks-passphrase; LUKS_PASSPHRASE=""'
      sed -n '/^case "\$LUKS_TYPE" in$/,/^if \[\[ -z "\$IMAGE" \]\]; then$/p' "$DEPLOY" | sed '$d'
      echo 'echo CONTINUED'; } > "$T/early.sh"
    grep -q 'unsupported wootc.luks type' "$T/early.sh"
    run bash "$T/early.sh"
    [ "$status" -eq 0 ]
    [[ "$output" == *CONTINUED* ]]
}

@test "shred_vault removes the vault, and a failure does not fail a finished deploy" {
    echo secret > "$VAULT"
    { prelude; echo 'shred_vault "$1"; [ ! -e "$1" ]; shred_vault "$1"; shred_vault ""; echo DONE'; } > "$T/shred.sh"
    run bash "$T/shred.sh" "$VAULT"
    [ "$status" -eq 0 ]
    [[ "$output" == *DONE* ]]

    echo secret > "$VAULT"
    { prelude; echo 'shred() { return 1; }; rm() { return 1; }; shred_vault "$1"; echo DONE'; } > "$T/stuck.sh"
    run bash "$T/stuck.sh" "$VAULT"
    [ "$status" -eq 0 ]
    [[ "$output" == *ERR*DONE* ]]
}

@test "deploy.sh shreds the vault once, after the last step that can fail" {
    # The script cannot run whole here, so its order is checked by line.
    local calls call last
    calls=$(grep -nE '^[[:space:]]*shred_vault ' "$DEPLOY")
    [ "$(printf '%s\n' "$calls" | wc -l)" -eq 1 ]
    call=${calls%%:*}
    for marker in '^[[:space:]]*fisherman "\$RECIPE"' '^[[:space:]]*bootc_install$' 'done <<< "\$VAULT_SECONDARY_USERS"' '/etc/wootc/profile-map.tsv"; then' \
                  'write_ntfs_state "deployed"' '^losetup -d "\$VERIFY_LOOP"' '^queue_mok_enrollment' \
                  '^phase "reboot"' '^rm -f "\$SCRATCH_IMG"'; do
        last=$(grep -nE "$marker" "$DEPLOY" | tail -1 | cut -d: -f1)
        [ -n "$last" ]
        [ "$last" -lt "$call" ]
    done
    # The volume is still mounted when the vault goes.
    [ "$call" -lt "$(grep -nE '^unmount_ntfs ' "$DEPLOY" | tail -1 | cut -d: -f1)" ]
    # Nothing else in the script destroys it.
    run grep -nE '^[^#]*(shred|rm) .*VAULT_FILE' "$DEPLOY"
    [ "$status" -ne 0 ]
}

# finish <stub overrides> — run the real end of deploy.sh, from the MOK step to
# the reboot, under the real EXIT trap, with every command that touches the
# machine stubbed. /mnt/ntfs counts as mounted to the end: a lazy unmount can
# fail too, and that is when the trap can still write to the volume.
finish() {
    echo secret > "$VAULT"
    echo deployed > "$T/state"
    { prelude
      printf 'VAULT_FILE=%q; SCRATCH_IMG=%q; T=%q\n' "$VAULT" "$T/scratch.img" "$T"
      cat <<'STUBS'
BITLOCKER_KEY_COPIED=""; shred_bitlocker_key() { :; }
SCRATCH_LOOP=""; MOK_QUEUED=0; WOOTC_OBSERVED=1; DISTRO_NAME=Linux; DEBUG=1
JOURNAL_STREAM_PID=""; HEARTBEAT_PID=""; VERIFY_CRYPT=""; VERIFY_LOOP=""; LOOP_DEV=""
phase() { :; }; queue_mok_enrollment() { :; }; rearm_bootnext() { :; }; splash_stop() { :; }
sleep() { :; }; sync() { :; }; umount() { :; }; losetup() { :; }; report_ntfs_holders() { :; }
unmount_ntfs() { [ -e "$VAULT_FILE" ] || echo "UNMOUNT without vault"; }
mountpoint() { [ "${*: -1}" = "$T/ntfs" ]; }; journalctl() { :; }; wootc_diagnostic_finish() { :; }
write_ntfs_state() { echo "$1" > "$T/state"; }
reboot() { echo REBOOT; exit 0; }
STUBS
      sed -n '/^cleanup() {/,/^trap cleanup EXIT/p' "$DEPLOY"
      echo "$1"
      sed -n '/^queue_mok_enrollment || true/,$p' "$DEPLOY"
    } | sed "s#/mnt/ntfs#$T/ntfs#g" > "$T/finish.sh"
    grep -q '^trap cleanup EXIT' "$T/finish.sh"
    run bash "$T/finish.sh"
}

@test "the end of the deploy shreds the vault before it unmounts the volume" {
    finish ''
    [ "$status" -eq 0 ]
    [[ "$output" == *"UNMOUNT without vault"*REBOOT* ]]
    [ "$(cat "$T/state")" = deployed ]
}

@test "a failure before the deploy is finished records failed and keeps the vault" {
    finish 'phase() { return 1; }'
    [ "$status" -ne 0 ]
    [ "$(cat "$T/state")" = failed ]
    [ -e "$VAULT" ]
}

@test "a failure after the deploy is finished never records failed" {
    # The vault is gone by the reboot. "failed" would then tell the person to
    # remove a verified system. The first case fails before the shred.
    finish 'rearm_bootnext() { return 1; }'
    [ "$status" -ne 0 ]
    [ "$(cat "$T/state")" = deployed ]
    [ -e "$VAULT" ]

    finish 'reboot() { echo "REBOOT $*"; return 1; }'
    [ "$status" -ne 0 ]
    [[ "$output" == *"REBOOT -ff"*"REBOOT -f"* ]]
    [ "$(cat "$T/state")" = deployed ]
    [ ! -e "$VAULT" ]
}

@test "a small step that fails at the end does not stop the reboot" {
    for stub in 'rm() { case "$*" in *scratch.img*) return 1 ;; esac; command rm "$@"; }' \
                'unmount_ntfs() { return 1; }; report_ntfs_holders() { return 1; }' \
                'sleep() { return 1; }; sync() { return 1; }'; do
        finish "$stub"
        [ "$status" -eq 0 ]
        [[ "$output" == *REBOOT* ]]
        [ "$(cat "$T/state")" = deployed ]
        [ ! -e "$VAULT" ]
    done
}
