#!/usr/bin/env bats
# vault-lifecycle.bats — vault.json holds the only copy of the person's
# account. deploy.sh once shredded it at ingest, before the image pull, so
# "Try again" after a failure deployed a Linux with no account to sign in to
# (#612). These tests run the production ingest block and shred
# helper, and check the order of the script: the vault survives everything that can still fail, and a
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

# ingest <wootc.vault value> — run the ingest block against $T/ntfs.
ingest() {
    { prelude
      printf 'VAULT_PATH=%q\n' "$1"
      sed -n '/^VAULT_USER=""$/,/^# What the Phase-2 boot menu calls/p' "$DEPLOY" | sed "s#/mnt/ntfs#$T/ntfs#g"
      echo 'echo "CONTINUED user=$VAULT_USER hash=$VAULT_PASSWORD_HASH host=$HOSTNAME"'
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
    for marker in '^fisherman "\$RECIPE"' 'done <<< "\$VAULT_SECONDARY_USERS"' '/etc/wootc/profile-map.tsv"; then' \
                  'write_ntfs_state "deployed"' '^losetup -d "\$VERIFY_LOOP"' '^queue_mok_enrollment'; do
        last=$(grep -nE "$marker" "$DEPLOY" | tail -1 | cut -d: -f1)
        [ -n "$last" ]
        [ "$last" -lt "$call" ]
    done
    # Nothing else in the script destroys it.
    run grep -nE '^[^#]*(shred|rm) .*VAULT_FILE' "$DEPLOY"
    [ "$status" -ne 0 ]
}
